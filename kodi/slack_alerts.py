"""Private escalation of Kodi Engine blockers, independent of thread watches."""
import hashlib
import json
import re
from .clarification import Intake
from .dashboard import coordinator
from .delivery_lock import acquire
from .slack_context import reference, render, blocker, missing_tool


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
        body = blocker(job)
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
            return blocker(dict(current, missing_tool=missing_tool(c.store, dict(current))))
        g.db.execute('UPDATE owner_alerts SET answered=1 WHERE event=?', (row['event'],))
        return result


RECOVER = re.compile(
    r'(?:(?:can|could|would) you )?(?:please )?(?:retry|unblock|continue)'
    r'(?: (?:ticket )?(#\d+|this|it))?(?: please)?[?!.]?', re.I)


def recover(g, task, origin, alert=None):
    """Only an explicit, scoped native owner request reaches this function."""
    from . import incomplete
    import subprocess
    job = task['job']
    ref = '[[' + reference(task) + ']]'
    if not job or job['state'] != 'blocked':
        url = (job or {}).get('pr_url') or ''
        return f"{ref} is {task['stage']}. {url} No retry was started."
    published = bool(job.get('pr_url') and job.get('commit_sha'))
    if not published and not job.get('unimplemented') and not (job.get('error') or '').startswith(('timeout:', 'delivery_incomplete:')):
        return f'{ref} · {blocker(job)} No eligible worker retry.'
    try:
        with coordinator(g.config) as c, acquire(g.config['state_dir'], 'Slack recovery'):
            live = c.store.get(job['id'])
            if (not live or live['board_id'] != task['id'] or live['repo'] != task['repo']
                    or identity(live, None) != identity(job, None)
                    or (alert and alert['event'] != identity(live, None))):
                return f'{ref} changed since the alert. No retry was started.'
            if published:
                from .review_status import restore
                try:
                    if restore(c, live, origin):
                        return f"{ref} revalidated. Awaiting human review on {job['pr_url']}."
                except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
                    pass
                return f'{ref} · {blocker(job)} Could not safely restore the review stage.'
            plan = incomplete.preview(c, job['id'])
            if plan.get('adopt'):
                incomplete.resume(c, job['id'], plan['digest'], 'slack:'+origin)
                return f'{ref} queued for its first persistent coding session. Retained edits and attempt limits still apply.'
            if plan.get('guided'):
                return f'{ref} · No code changes were retained. Recovery requires a new operator diagnosis.'
            if plan.get('clean_start'):
                incomplete.resume(c, job['id'], plan['digest'], 'slack:'+origin)
                return f'{ref} queued for implementation from the verified clean checkout. QA and review still apply.'
            if not plan['extension']:
                incomplete.resume(c, job['id'], plan['digest'], 'slack:'+origin)
                return f'{ref} queued from the inspected patch within the existing attempt limit. QA and review still apply.'
            incomplete.resume(c, job['id'], plan['digest'], 'slack:'+origin)
            return (f"{ref} queued from the retained edits. Attempt {job['attempt']+1} "
                    f"has a {plan['extension']['seconds']}-second coding limit. QA and review still apply.")
    except BlockingIOError:
        return f'{ref} · Engine maintenance is active. No retry was queued.'
    except (ValueError, OSError, subprocess.SubprocessError):
        return f'{ref} · No retry was queued. Verify the retained branch, pending worker claims, attempt budget and unchanged ticket.'
