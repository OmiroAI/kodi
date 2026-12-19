"""Private escalation of Kodi Engine blockers, independent of thread watches."""
import hashlib
import json
import re
from .clarification import Intake
from .dashboard import coordinator
from .delivery_lock import acquire
from .failures import POLICIES
from .slack_context import reference, render


def permitted(g, repo):
    owner = g.p['approver']
    config = g.config['repos'].get(repo)
    return (g.p.get('owner_alerts') is True and repo in g.p['humans'].get(owner, [])
            and config is not None and config.get('enabled', True) is True
            and not config.get('superprivate'))


def identity(job, revision):
    return hashlib.sha256(json.dumps([
        job['id'], job['state'], job['attempt'], job['commit_sha'], job['updated'], revision
    ]).encode()).hexdigest()


def alert(g, task):
    job = task.get('job')
    if (not job or job['state'] not in ('blocked', 'needs_input')
            or task['stage'] not in ('Blocked', 'Needs input') or not permitted(g, task['repo'])):
        return
    owner = g.p['approver']
    question = g.question(task)
    if job['state'] == 'needs_input' and not question:
        return
    revision = question['revision'] if question else None
    key = identity(job, revision)
    if g.db.execute('SELECT 1 FROM owner_alerts WHERE event=?', (key,)).fetchone():
        return
    ref = reference(task)
    header = f"*{task['stage']}* · [[{ref}]] · {task['repo']} · {task['title'][:100]}"
    if question:
        body = question['question'] + '\nReply in this thread with `Answer: your response`.'
    else:
        # Raw worker errors may contain private diagnostics. Only use known guidance.
        category = (job.get('error') or '').partition(':')[0]
        action = POLICIES.get(category, POLICIES['unknown'])[0]
        if category == 'delivery_incomplete':
            action = 'The worker did not verify all requirements. Inspect retained changes and tests before retrying'
        body = (f"{action}.\nShould recovery be investigated or left on hold? "
                f"Reply here with `Continue {ref}` or `Hold {ref}`. "
                "This records your decision only. It never restarts work or approves a PR.")
    base = g.p.get('dashboard_url', g.config.get('public_url'))
    message = render(header+'\n'+body, {task['id']: task}, base)
    # Reserve before sending. Ambiguous writes need inspection, never a blind replay.
    if not g.db.execute("INSERT OR IGNORE INTO owner_alerts(event,actor,ticket,revision) VALUES(?,?,?,?)",
                        (key, owner, task['id'], revision)).rowcount:
        return
    sent = g.client.chat_postMessage(channel=owner, text=message, mrkdwn=True, parse='none',
                                     link_names=False, unfurl_links=False, unfurl_media=False)
    if not sent['channel'].startswith('D'):
        raise PermissionError
    thread = json.dumps([sent['channel'], sent['ts']])
    g.db.execute('UPDATE owner_alerts SET thread=? WHERE event=?', (thread, key))


def respond(g, row, text, origin):
    """Only called for a native owner DM in the original alert thread."""
    stale = 'This alert is no longer current. Check the dashboard for the latest state.'
    with coordinator(g.config) as c, acquire(g.config['state_dir'], 'Slack blocker response'):
        current = c.store.db.execute('SELECT * FROM jobs WHERE board_id=? ORDER BY id DESC LIMIT 1',
                                     (row['ticket'],)).fetchone()
        if (not current or row['answered'] or not permitted(g, current['repo'])
                or identity(current, row['revision']) != row['event']):
            return stale
        if row['revision'] is not None:
            answer = re.fullmatch(r'answer:\s*(.+)', text, re.I | re.S)
            if not answer or not answer[1].strip():
                return 'Reply with `Answer: your response` to answer this question.'
            if not Intake(c).answer(current['id'], row['revision'], answer[1].strip(), 'slack:'+origin):
                return stale
            result = 'Answer recorded for Kodi Engine.'
        else:
            choice = re.fullmatch(r'(continue|hold) #'+str(current['id']), text, re.I)
            if not choice:
                return f"Reply with Continue #{current['id']} or Hold #{current['id']}."
            decision = choice[1].lower()
            c.store.evidence(current['id'], current['commit_sha'] or '', 'blocker_decision',
                             dict(reason=decision, alert=row['event'], source='slack:'+origin))
            result = f"Recorded {decision} for #{current['id']}. The job remains blocked pending operator action."
        g.db.execute('UPDATE owner_alerts SET answered=1 WHERE event=?', (row['event'],))
        return result
