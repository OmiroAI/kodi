"""Opt-in Kodi Slack gateway. Run with python -m kodi.slack ENGINE POLICY."""
import hashlib
import html
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import tempfile
import time
import urllib.request

from . import review_status, conversation, owner_review, slack_alerts, slack_soul
from .clarification import Intake
from .slack_context import blocker, missing_tool, timeout_context, reference, render, snapshot, observation
from .dashboard import Dashboard, coordinator
from .delivery_lock import acquire


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def live_membership(p, channel):
    rule = p['channels'].get(channel, {})
    return (not channel.startswith('D') and rule.get('membership') == 'live'
            and 'members' not in rule)


def admit(p, body, active):
    e = body.get('event',{})
    user, channel = e.get('user'), e.get('channel')
    if (body.get('team_id') != p['team'] or body.get('is_ext_shared_channel')
            or e.get('team',p['team']) != p['team'] or user == p['bot']
            or e.get('type') not in ('app_mention','message') or e.get('edited')
            or e.get('hidden') or e.get('subtype') not in (None,'file_share','bot_message')
            or not user or not channel or not e.get('ts')):
        return
    mention = '<@'+p['bot']+'>' in e.get('text','')
    actor = p.get('peers',{}).get(user)
    if actor:
        if not actor.get('bot') or not actor.get('app'):
            return
        if not (mention and channel in actor['channels'] and e.get('bot_id') == actor['bot']
                and e.get('app_id') == actor['app'] and not e.get('files')):
            return
        return 'agent'
    if user not in p['humans'] and not live_membership(p, channel):
        return
    if e.get('bot_id') or e.get('bot_profile') or e.get('subtype')=='bot_message':
        return
    if channel.startswith('D') and e.get('channel_type') == 'im':
        pass
    elif channel not in p['channels'] or not (mention or (active and e.get('thread_ts'))):
        return
    if e.get('app_id') or not e.get('client_msg_id'):
        return 'api' if user in p['humans'] and e.get('app_id') in p.get('read_apps',[]) else None
    return 'human'


def scope(client,p,channel,user):
    if channel.startswith('D') and user in p['humans']:
        return p['humans'][user]
    rule = p['channels'][channel]
    info = client.conversations_info(channel=channel)['channel']
    if not info.get('is_member') or info.get('is_shared') or info.get('is_archived'):
        raise PermissionError
    if live_membership(p, channel):
        if info.get('is_ext_shared') or info.get('is_pending_ext_shared'):
            raise PermissionError
        if user not in p.get('peers', {}):
            profile = client.users_info(user=user)['user']
            if (profile.get('id') != user or profile.get('team_id') != p['team']
                    or profile.get('deleted', True) or profile.get('is_bot', True)
                    or profile.get('is_app_user') or profile.get('is_stranger')):
                raise PermissionError
        cursor = ''
        seen = set()
        while True:
            page = client.conversations_members(channel=channel, limit=200, cursor=cursor)
            if user in page['members']:
                return rule['repos']
            cursor = page.get('response_metadata', {}).get('next_cursor')
            if not cursor or cursor in seen:
                raise PermissionError
            seen.add(cursor)
    members = client.conversations_members(channel=channel,limit=200)
    if members.get('response_metadata',{}).get('next_cursor') or set(members['members']) != set(rule['members']):
        raise PermissionError
    if user not in rule['members']:
        raise PermissionError
    return rule['repos']


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def attachments(client, files, root):
    if len(files)>4:
        raise ValueError('Too many files')
    images = []
    types = {'image/png':'png','image/jpeg':'jpg','text/plain':'txt','text/markdown':'md'}
    for n, ref in enumerate(files):
        f = client.files_info(file=ref['id'])['file']
        url = f['url_private_download']
        if f.get('is_external') or not url.startswith('https://files.slack.com/'):
            raise ValueError('Unsupported file host')
        suffix = types[f['mimetype']]
        request = urllib.request.Request(url,headers={'Authorization':'Bearer '+client.token})
        with urllib.request.build_opener(NoRedirect).open(request,timeout=15) as response:
            data = response.read(5000001)
        if len(data)>5000000:
            raise ValueError('File too large')
        path = root/f'{n}.{suffix}'
        path.write_bytes(data)
        if suffix in ('png','jpg'):
            images.append('/inputs/'+path.name)
    return images


class Gateway:
    def __init__(self, config, policy, client):
        self.p, self.client = policy, client
        self.config = dict(config,slack=True)
        self.dashboard = Dashboard(self.config)
        self.db = sqlite3.connect(Path(config['state_dir'])/'slack.sqlite',isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS peer_events(channel TEXT, seen REAL);
        CREATE TABLE IF NOT EXISTS cooldown(channel TEXT PRIMARY KEY, until_time REAL);
        CREATE TABLE IF NOT EXISTS inbox(id TEXT PRIMARY KEY, payload TEXT, state TEXT);
        CREATE TABLE IF NOT EXISTS sessions(k TEXT PRIMARY KEY, thread TEXT, expires REAL, hops INTEGER);
        CREATE TABLE IF NOT EXISTS watches(k TEXT, ticket TEXT, actor TEXT, ts TEXT, last TEXT,
          PRIMARY KEY(k,ticket));
        CREATE TABLE IF NOT EXISTS owner_alerts(
          event TEXT PRIMARY KEY, actor TEXT, ticket TEXT, revision INTEGER,
          thread TEXT UNIQUE, answered INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY,k TEXT,job INTEGER,sha TEXT,
          base TEXT,url TEXT,expires REAL,used INTEGER DEFAULT 0);
        ''')

    def post(self,k,text,ts=None,buttons=None,*,tasks=None):
        channel,root = json.loads(k)
        args = dict(channel=channel,text=html.escape(text[:3500],quote=False),mrkdwn=False)
        if tasks is not None and not buttons:
            base = self.p.get('dashboard_url', self.config.get('public_url'))
            args.update(text=render(text, tasks, base), mrkdwn=True, parse='none', link_names=False)
        if buttons:
            args['blocks']=[dict(type='section',text=dict(type='plain_text',text=text[:2950])),
                            dict(type='actions',elements=buttons)]
        if ts:
            return self.client.chat_update(ts=ts,**args)['ts']
        return self.client.chat_postMessage(thread_ts=root,unfurl_links=False,unfurl_media=False,**args)['ts']

    def tasks(self,repos):
        tasks = {}
        for t in self.dashboard.state()['tasks']:
            if t['repo'] in repos:
                tasks[t['id']] = t
        blocked = [t['job'] for t in tasks.values() if (t.get('job') or {}).get('state') == 'blocked']
        if blocked:
            with coordinator(self.config) as c:
                for job in blocked:
                    from .agent import public_progress
                    live = c.store.get(job['id'])
                    if live and live['updated'] == job['updated']:
                        job['engineering_turn'] = public_progress(c.store, live)
                    job['missing_tool'] = missing_tool(c.store, job)
                    if job.get('pr_url') and job.get('commit_sha'):
                        if live and live['updated'] == job['updated']:
                            job['review_evidence'] = review_status.describe(c, live)
                    if (job.get('error') or '').startswith('timeout:'):
                        job['timeout_context'] = timeout_context(c, job)
        return tasks

    def review_evidence(self, tasks):
        with coordinator(self.config) as c:
            for task in tasks:
                job = task.get('job') or {}
                if not job.get('pr_url') or not job.get('commit_sha') or 'review_evidence' in job:
                    continue
                live = c.store.get(job['id'])
                if (live and live['repo'] == task['repo'] and live['board_id'] == task['id']
                        and live['updated'] == job['updated']):
                    job['review_evidence'] = review_status.describe(c, live)

    def question(self,t):
        if t['stage']=='Needs input' and t['job']:
            with coordinator(self.config) as c:
                row = Intake(c).latest(t['job']['id'])
                if row and row['state']=='waiting' and row['answer'] is None:
                    return dict(revision=row['revision'],question=json.loads(row['result'])['question'])

    def apply(self,plan,tasks,repos,origin,role,text):
        action = plan['action']
        if action=='reply' or (action=='status' and not plan['ticket']):
            return None
        t = tasks.get(plan['ticket'])
        if action=='status' and t:
            return t['id']
        if role=='api':
            raise PermissionError
        if action=='answer' and not t:
            raise ValueError('Reference a pending question')
        # A model cannot turn a research prompt into a dashboard mutation.
        verbs = {'start':'implement|fix|start|execute|build|ship','draft':'create|draft|file',
                 'prioritize':'prioritize','pause':'pause','resume':'resume'}
        if action in verbs and not re.match(r'^(?:please\s+)?(?:'+verbs[action]+r')\b',text,re.I):
            raise ValueError('Explicit instruction required')
        if action in ('draft','start') and not plan['ticket']:
            repo = plan['repo']
            if len(repos)>1 and not re.search(r'(?<![\w-])'+re.escape(repo)+r'(?![\w-])',text,re.I):
                raise ValueError('Name the repository explicitly')
            if repo not in repos or self.config['repos'][repo].get('enabled',True) is not True:
                raise PermissionError
            title = plan['title'].strip()
            if not 1 <= len(title) <= 60:
                raise ValueError
            for old in tasks.values():
                if old['repo']==repo and old['title'].casefold()==title.casefold():
                    return old['id']
            desc = self.dashboard.requirements(self.config,repo,plan['requirements'])
            with coordinator(self.config) as c:
                settings = c.config['board']
                task = c.board.create(settings,title,desc,'slack:'+origin,
                    settings.get('repository_ids',{}).get(repo),ready=action=='start')
                return task['id']
        if not t or plan['repo']!=t['repo']:
            raise ValueError
        ref = reference(t)
        named = t['id'] in text or (re.search(r'(?<![\w-])'+re.escape(ref)+r'(?![\w-])',text)
                                     and sum(reference(item) == ref for item in tasks.values()) == 1)
        if action in ('start','pause','resume','prioritize') and not t.get('linked') and not named:
            raise ValueError('Reference the ticket explicitly')
        if action=='start' and t['stage']=='Backlog':
            self.dashboard.mutate('/api/tasks/'+t['id']+'/stage',{'stage':'Ready'})
        elif action in ('pause','resume','prioritize') and t['job']:
            jid = t['job']['id']
            self.dashboard.mutate(f'/api/jobs/{jid}/control',dict(action=action,
                digest=self.dashboard.detail(jid)['control']['digest']))
        elif action=='answer' and (t.get('linked') or t['id'] in text) and t.get('question') and str(t['question']['revision'])==plan['revision']:
            with coordinator(self.config) as c, acquire(self.config['state_dir'],'Slack clarification'):
                if not Intake(c).answer(t['job']['id'],int(plan['revision']),text,'slack:'+origin):
                    raise ValueError
        elif action not in ('start','draft'):
            raise ValueError
        return t['id']

    def handle(self,body,origin):
        e = body['event']
        channel,user = e['channel'],e['user']
        k = json.dumps([channel,e.get('thread_ts') or e['ts']])
        session = self.db.execute('SELECT * FROM sessions WHERE k=?',(k,)).fetchone()
        role = admit(self.p,body,session and session['expires']>time.time())
        if not role:
            return
        direct = e.get('text','').strip().removeprefix('<@'+self.p['bot']+'>').strip()
        edit = slack_soul.COMMAND.fullmatch(direct)
        if edit:
            if role != 'human':
                return
            scope(self.client,self.p,channel,user)
            self.post(k,slack_soul.command(self.config,self.p,e,role,edit))
            return
        alert = None
        if channel.startswith('D') and e.get('thread_ts'):
            alert = self.db.execute('SELECT * FROM owner_alerts WHERE thread=?', (k,)).fetchone()
            if alert:
                if (role != 'human' or user != self.p['approver'] or user != alert['actor']
                        or e.get('files') or self.p.get('owner_alerts') is not True):
                    return
                if alert['revision'] is not None:
                    self.post(k,slack_alerts.respond(self,alert,direct,origin))
                    return
        hops = session['hops'] if session and role=='api' else 0
        if role=='agent':
            now = time.time()
            self.db.execute('DELETE FROM peer_events WHERE seen<?',(now-300,))
            if self.db.execute('SELECT 1 FROM cooldown WHERE channel=? AND until_time>?',(channel,now)).fetchone():
                return
            if self.db.execute('SELECT count(*) FROM peer_events WHERE channel=?',(channel,)).fetchone()[0]>=20:
                self.db.execute('REPLACE INTO cooldown VALUES(?,?)',(channel,now+600))
                return
            self.db.execute('INSERT INTO peer_events VALUES(?,?)',(channel,now))
            actor = self.p['peers'][user]
            profile = self.client.users_info(user=user)['user']
            if (profile.get('deleted') or not profile.get('is_bot') or profile['team_id']!=self.p['team']
                    or profile['profile']['api_app_id']!=actor['app'] or profile['profile']['bot_id']!=actor['bot']):
                return
            hops = (session['hops'] if session else 0)+1
            if hops>2:
                return
        repos = scope(self.client,self.p,channel,user)
        if any(not re.fullmatch('[A-Za-z0-9_-]+',r) or self.config['repos'][r].get('superprivate') for r in repos):
            raise PermissionError
        audience = self.p['channels'].get(channel,{'dm':user})
        isolation = digest([self.p['team'],k,repos,audience])
        tasks = self.tasks(repos)
        text = e.get('text','').replace('<@'+self.p['bot']+'>','').strip()
        if re.match(r'^<@[^>]+>',text) or text.casefold() in {'thanks','thanks!','ok','thank you','👍'}:
            return
        if not text and not e.get('files'):
            return
        if role=='agent' and not e.get('text','').strip().startswith('<@'+self.p['bot']+'>'):
            return
        if alert:
            target = tasks.get(alert['ticket'])
            if not target or not slack_alerts.permitted(self, target['repo']):
                return
        command = slack_alerts.RECOVER.fullmatch(direct)
        links = [r[0] for r in self.db.execute('SELECT ticket FROM watches WHERE k=?',(k,)) if r[0] in tasks]
        explicit = command and (command[1] or '').startswith('#')
        if command and (alert or explicit or (session and session['expires'] > time.time()
                and session['thread'].startswith(isolation+':') and links)):
            if role != 'human' or user != self.p.get('approver') or e.get('files'):
                self.post(k, 'Only the owner can request recovery.')
                return
            if not alert and not explicit:
                if len(links) != 1 or not self.db.execute(
                        'SELECT 1 FROM watches WHERE k=? AND ticket=? AND actor=?',
                        (k,links[0],user)).fetchone():
                    self.post(k, 'Specify one ticket number to retry.')
                    return
                target = tasks[links[0]]
            elif not alert:
                target = next((t for t in tasks.values() if reference(t) == command[1]), None)
            if not target or ((command[1] or '').startswith('#') and reference(target) != command[1]):
                self.post(k, 'No matching ticket in this scope or alert.')
                return
            if scope(self.client,self.p,channel,user)!=repos:
                raise PermissionError
            result = slack_alerts.recover(self,target,origin,alert)
            observed = self.tasks(repos).get(target['id'])
            if observed and observed['repo'] == target['repo'] and observed.get('job'):
                before = target.get('job') or {}
                after = observed['job']
                if (before.get('state') == 'blocked' and before['id'] == after['id']
                        and after['state'] != 'blocked'):
                    self.db.execute('INSERT OR IGNORE INTO watches VALUES(?,?,?,NULL,NULL)',(k,target['id'],user))
                    result += '\nTracking [['+reference(observed)+']] · '+observed['stage']
            self.post(k, result,tasks=tasks)
            return
        if alert and re.fullmatch(r'hold(?: #\d+)?',direct,re.I):
            self.post(k,'No change made. Use the ticket controls to pause work.')
            return
        if re.fullmatch(r'(?i)status #?[a-z0-9-]+',text):
            query = text.split()[1]
            matches = [t for t in tasks.values() if query == t['id'] or query.lower() == reference(t).lower()]
            task = matches[0] if len(matches) == 1 else None
            if task:
                self.db.execute('INSERT OR IGNORE INTO watches VALUES(?,?,?,NULL,NULL)',(k,task['id'],user))
                self.post(k,'[['+reference(task)+']] '+task['title']+' · '+task['stage']+
                          ' '+str((task['job'] or {}).get('pr_url') or '')+
                          (' '+blocker(task['job'] or {}) if task['stage']=='Blocked' else ''),tasks=tasks)
            else:
                self.post(k,'No matching ticket in this scope.')
            return
        if alert:
            links = [alert['ticket']]
        for t in tasks.values():
            t['linked'] = t['id'] in links
            t['question']=self.question(t)
        with coordinator(self.config) as c:
            context = snapshot(tasks, c.store.timing)
            from .agent import public_progress
            for task in tasks.values():
                job = task.get('job')
                if job and job.get('state') in ('coding','blocked'):
                    current = c.store.get(job['id'])
                    if current and current['repo'] == task['repo']:
                        task['engineering_turn'] = public_progress(c.store, current)
        details = []
        for t in tasks.values():
            if (t['id'] in links or t['id'] in text or re.search(re.escape(reference(t)) + r'\b', text)
                    or (t.get('job') and re.search(r'(?i)\b(?:ticket|evidence for)\s+'+str(t['job']['id'])+r'\b',text))):
                if t.get('job') and t['job'].get('state') == 'blocked':
                    reason = blocker(t['job'])
                    t = dict(t, job=dict(t['job'], error=reason), wait_reason=reason)
                details.append(t)
        if any(t.get('job') and t['job'].get('pr_url') for t in details):
            self.review_evidence(details)
        if alert:
            for item in details:
                item['waiting_tickets'] = [reference(other) for other in tasks.values()
                        if other['stage'] == 'Ready' and other.get('wait_reason')
                        and 'Waiting for task '+reference(item)+' in this repository' in other['wait_reason']]
        prompt = json.dumps(dict(actor=role,projects=repos,alert_read_only=bool(alert),linked=details,**context,
                                 reply_preferences=slack_soul.preferences(self.config,self.p),
                                 attachments='/inputs',request=text))
        with tempfile.TemporaryDirectory() as folder:
            images = attachments(self.client,e.get('files',[]),Path(folder))
            resume = None
            if session and session['thread'].startswith(isolation+':'):
                resume = session['thread'].split(':',1)[1]
            policy = dict(self.p, agent_library=self.config.get("agent_library"))
            inspected = {}
            while True:
                thread, plan = conversation.ask(policy,repos,isolation,resume,prompt,folder,images)
                if plan['action'] != 'inspect':
                    break
                if scope(self.client,self.p,channel,user) != repos:
                    raise PermissionError
                ticket = plan['ticket']
                if (ticket not in tasks or tasks[ticket]['repo'] != plan['repo']
                        or (alert and ticket != alert['ticket'])):
                    raise PermissionError
                if ticket in inspected or len(inspected) >= 2:
                    self.post(k, 'Inspection limit reached. No action taken. Specify one ticket to investigate.')
                    return
                fresh = self.tasks(repos).get(ticket)
                if not fresh or fresh['repo'] != plan['repo']:
                    raise PermissionError
                inspected[ticket] = fresh
                with coordinator(self.config) as c:
                    facts = observation(c, fresh)
                resume, images = thread, []
                prompt = json.dumps(dict(engine_observation=facts, inspections_remaining=2-len(inspected),
                                         original_request=text, alert_read_only=bool(alert)))
            if inspected and not alert and plan['action'] not in ('reply','status'):
                # The original message and links alone determine authority.
                ticket = plan['ticket']
                if ticket:
                    if ticket not in inspected:
                        raise PermissionError
                    current = self.tasks(repos).get(ticket)
                    if current != inspected[ticket]:
                        self.post(k, 'The ticket changed during inspection. No action taken.')
                        return
        if scope(self.client,self.p,channel,user)!=repos:
            raise PermissionError
        self.db.execute('REPLACE INTO sessions VALUES(?,?,?,?)',(k,isolation+':'+thread,time.time()+86400,hops))
        if alert and plan['action'] not in ('reply','status'):
            self.post(k, blocker(target['job']) if target.get('job') else target['stage'])
            return
        ticket = None if alert else self.apply(plan,tasks,repos,origin,role,text)
        if ticket:
            self.db.execute('INSERT OR IGNORE INTO watches VALUES(?,?,?,NULL,NULL)',(k,ticket,user))
        suffix = ''
        if ticket:
            observed = self.tasks(repos)[ticket]
            tasks[ticket] = observed
            suffix = '\nTracking [['+reference(observed)+']] · '+observed['stage']
        if ticket and plan['action'] not in ('reply','status'):
            # A proposed action may have matched an existing task or raced dispatch.
            # Ground the receipt in the board readback, never the model's prediction.
            job = observed.get('job') or {}
            receipt = observed['title'] + suffix
            if job.get('pr_url'):
                receipt += '\n' + job['pr_url']
            self.post(k,receipt,tasks=tasks)
        else:
            self.post(k,plan['reply'][:3100]+suffix,tasks=tasks)

    def approve(self,body):
        user = body['user']['id']
        if (user!=self.p['approver'] or user not in self.p['humans']
                or body['team']['id']!=self.p['team'] or body['api_app_id']!=self.p['app']
                or body['actions'][0]['action_id']!='kodi_approve'):
            raise PermissionError
        token = body['actions'][0]['value']
        item = self.db.execute('SELECT * FROM actions WHERE id=? AND used=0 AND expires>?',
                               (token,time.time())).fetchone()
        if not item:
            raise PermissionError
        k = item['k']
        channel,root = json.loads(k)
        if channel!=body['channel']['id'] or body['message'].get('thread_ts')!=root:
            raise PermissionError
        login = self.p['github_approver']
        with coordinator(self.config) as c, acquire(self.config['state_dir'],'Slack approval'):
            job = c.store.get(item['job'])
            repo = self.config['repos'][job['repo']]
            if (job['repo'] not in scope(self.client,self.p,channel,user)
                    or not repo.get('enabled',True) or job['state']!='human_review'
                    or job['commit_sha']!=item['sha'] or job['pr_url']!=item['url']
                    or login not in repo.get('reviewers',self.config.get('reviewers',[]))
                    or c.approval_candidate(job)!=(item['base'],False)):
                raise PermissionError
            number = int(item['url'].rsplit('/',1)[1])
            if item['url']!='https://github.com/'+repo['github_repo']+'/pull/'+str(number):
                raise PermissionError
            if not self.db.execute('UPDATE actions SET used=1 WHERE id=? AND used=0',(token,)).rowcount:
                raise PermissionError
            review = owner_review.approve(repo['github_repo'],number,item['sha'],login,'slack-'+digest(token))
            if (review.get('state')!='APPROVED' or review.get('commit_id')!=item['sha']
                    or review.get('user',{}).get('login')!=login
                    or c.approval_candidate(job)!=(item['base'],True)):
                raise RuntimeError('Verify approval on GitHub')
        self.db.execute('UPDATE actions SET used=2 WHERE id=?',(token,))
        self.post(k,'Verified GitHub approval for '+item['sha'])

    def report(self,w,t):
        job = t['job'] or {}
        question = self.question(t)
        fingerprint = digest([t['stage'],job.get('state'),job.get('commit_sha'),job.get('attempt'),
                              job.get('pr_url'),t['wait_reason'],question])
        if fingerprint==w['last']:
            if job.get('state')!='human_review':
                return
            active = self.db.execute('SELECT 1 FROM actions WHERE k=? AND job=? AND sha=? AND (expires>? OR used>0)',
                (w['k'],job['id'],job['commit_sha'],time.time())).fetchone()
            if active:
                return
        k = w['k']
        channel,_ = json.loads(k)
        if w['actor'] in self.p.get('peers',{}):
            if channel not in self.p['peers'][w['actor']]['channels']:
                return
        elif w['actor'] not in self.p['humans'] and not live_membership(self.p, channel):
            return
        if t['repo'] not in scope(self.client,self.p,channel,w['actor']):
            return
        text = f"[[{reference(t)}]] {t['repo']} · {t['title']} · {t['stage']}"
        if job:
            text += f"\n{job['state']} · attempt {job['attempt']} "+(job['pr_url'] or '')
        buttons = None
        notice = None
        if question:
            notice = question['question']
        elif t['stage']=='Blocked':
            notice = blocker(job or {})
        elif t['stage']=='Done':
            notice = text+'\nDeployment has not been independently verified here.'
        elif job.get('state')=='human_review':
            with coordinator(self.config) as c, acquire(self.config['state_dir'],'Slack review card'):
                current = c.store.get(job['id'])
                if current['state']!='human_review' or current['commit_sha']!=job['commit_sha']:
                    return
                base,approved = c.approval_candidate(current)
                if not approved:
                    token = secrets.token_urlsafe(24)
                    self.db.execute('INSERT INTO actions VALUES(?,?,?,?,?,?,?,0)',
                        (token,k,job['id'],job['commit_sha'],base,current['pr_url'],time.time()+86400))
                    notice = c.ready_text(current)
                    buttons = [dict(type='button',text=dict(type='plain_text',text='Approve'),
                                    action_id='kodi_approve',value=token),
                               dict(type='button',text=dict(type='plain_text',text='View PR'),
                                    action_id='view_pr',url=current['pr_url'])]
        ts = self.post(k,text,w['ts'],tasks={t['id']:t})
        self.db.execute('UPDATE watches SET ts=? WHERE k=? AND ticket=?',(ts,k,t['id']))
        if notice:
            receipt = digest([k,t['id'],fingerprint,token if buttons else ''])
            if self.db.execute("INSERT OR IGNORE INTO inbox VALUES(?,NULL,'sending')",(receipt,)).rowcount:
                self.post(k,notice,buttons=buttons,tasks={t['id']:t} if t['stage']=='Done' else None)
                self.db.execute("UPDATE inbox SET state='delivered' WHERE id=?",(receipt,))
        self.db.execute('UPDATE watches SET last=? WHERE k=? AND ticket=?',(fingerprint,k,t['id']))

    def tick(self):
        watches = self.db.execute('SELECT * FROM watches').fetchall()
        export = self.p.get('status_export')
        if not watches and not export and not self.p.get('owner_alerts'):
            return
        tasks = self.tasks(self.config['repos'])
        if export:
            destination = Path(export['path'])
            rows = []
            for t in tasks.values():
                if t['repo'] in export['repos']:
                    job = t['job'] or {}
                    rows.append(dict(id=t['id'],repo=t['repo'],title=t['title'],stage=t['stage'],
                        state=job.get('state'),pr=job.get('pr_url'),commit=job.get('commit_sha')))
            with tempfile.NamedTemporaryFile(dir=destination.parent,mode='w',delete=False) as f:
                json.dump(dict(observed=time.time(),tasks=rows),f)
            os.replace(f.name,destination)
        if self.p.get('owner_alerts') is True:
            for task in tasks.values():
                try:
                    slack_alerts.alert(self,task)
                except Exception as exc:
                    print('Inspect Slack owner alert', type(exc).__name__, flush=True)
        for w in watches:
            try:
                self.report(w,tasks[w['ticket']])
            except Exception as exc:
                print('Status pending',type(exc).__name__,flush=True)


def validate_access(p):
    for channel, rule in p['channels'].items():
        if 'membership' in rule and not live_membership(p, channel):
            raise ValueError('Use live membership on a channel without a static member list')
    if p['approver'] in p.get('peers',{}) or set(p['humans']) & set(p.get('peers',{})):
        raise PermissionError


def serve(config,p):
    validate_access(p)
    from slack_sdk import WebClient
    from slack_sdk.socket_mode import SocketModeClient
    from slack_sdk.socket_mode.response import SocketModeResponse
    import fcntl
    os.umask(0o077)
    lock = (Path(config['state_dir'])/'slack.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    client = WebClient(token=os.environ['KODI_SLACK_BOT_TOKEN'],retry_handlers=[])
    me = client.auth_test()
    if (me['team_id'],me['user_id'])!=(p['team'],p['bot']):
        raise PermissionError
    approver = client.users_info(user=p['approver'])['user']
    if (approver.get('is_bot',True) or approver.get('deleted') or approver.get('is_app_user')
            or approver['team_id']!=p['team'] or approver['id']!=p['approver']):
        raise PermissionError
    g = Gateway(config,p,client)
    socket = SocketModeClient(app_token=os.environ['KODI_SLACK_APP_TOKEN'],web_client=client)
    def accept(conn,req):
        b = req.payload
        e = b.get('event',{})
        key = None
        if req.type=='events_api' and e.get('ts') and e.get('user'):
            active = False
            if e.get('thread_ts'):
                with sqlite3.connect(Path(config['state_dir'])/'slack.sqlite') as db:
                    active = db.execute('SELECT 1 FROM sessions WHERE k=? AND expires>?',
                        (json.dumps([e.get('channel'),e['thread_ts']]),time.time())).fetchone()
            if admit(p,b,active):
                key = digest([p['team'],e['channel'],e['ts']])
        elif req.type=='interactive' and b.get('actions') and b['actions'][0]['action_id']=='kodi_approve':
            key = digest(b['trigger_id'])
        if key:
            with sqlite3.connect(Path(config['state_dir'])/'slack.sqlite') as db:
                db.execute("INSERT OR IGNORE INTO inbox VALUES(?,?,'pending')",(key,json.dumps(b)))
        conn.send_socket_mode_response(SocketModeResponse(envelope_id=req.envelope_id))
    socket.socket_mode_request_listeners.append(accept)
    socket.connect()
    next_poll = 0
    while True:
        try:
            if next_poll<time.monotonic():
                next_poll = time.monotonic()+30
                g.tick()
            row = g.db.execute("SELECT * FROM inbox WHERE state='pending' ORDER BY rowid LIMIT 1").fetchone()
            if not row:
                time.sleep(.5)
                continue
            b = json.loads(row['payload'])
            g.db.execute("UPDATE inbox SET state='uncertain',payload=NULL WHERE id=?",(row['id'],))
            try:
                if 'actions' in b:
                    g.approve(b)
                else:
                    g.handle(b,row['id'])
            except Exception:
                e = b.get('event') or b.get('message',{})
                channel = e.get('channel') or b['channel']['id']
                if 'actions' in b and b.get('user',{}).get('id')==p['approver'] and channel in p['channels']:
                    client.chat_postEphemeral(user=p['approver'],channel=channel,
                        text='Approval could not be verified. Check the current GitHub review before retrying.')
                if 'actions' not in b and not e.get('bot_id') and (channel.startswith('D') or channel in p['channels']):
                    g.post(json.dumps([channel,e.get('thread_ts') or e['ts']]),
                           'Could not confirm this action. Check current state before retrying. Reference '+row['id'][:10])
                raise
            g.db.execute("UPDATE inbox SET state='done' WHERE id=?",(row['id'],))
        except Exception as exc:
            print('Reconcile Slack event',type(exc).__name__,flush=True)


if __name__=='__main__':
    serve(*(json.loads(Path(path).read_text()) for path in sys.argv[1:]))
