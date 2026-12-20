"""Build scoped Slack summaries and render references from trusted board data."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import html
import re
from urllib.parse import quote, urlsplit

from .failures import POLICIES


def missing_tool(store, job):
    from .job_control import latest
    if job.get('state') != 'blocked' or not (job.get('error') or '').startswith('delivery_incomplete:'):
        return None
    report = latest(store, job['id'], 'delivery_rejected') or {}
    text = str(report.get('author_report',''))[:16000].lower()
    from .incomplete import unimplemented
    import json
    try:
        author = json.loads(text)
        job['unimplemented'] = unimplemented(author)
        if isinstance(author, dict) and author.get('delivery_status') == 'blocked':
            job['reported_block'] = True
            job['reported_no_edits'] = bool(re.search(
                r'\bno (?:files|code)(?: were| was)? changed\b', str(author.get('summary', ''))))
    except ValueError:
        pass
    if any(term in text for term in ('java_home was not set','java_home is not set',
                                    'java is unavailable','java: command not found')):
        return 'jdk'
    if 'sdk location not found' in text or 'android sdk not found' in text:
        return 'android_sdk'
    return None


def timeout_context(c, job):
    from .incomplete import author_timeout, extension, attempt_limit
    from .job_control import latest
    current = c.store.get(job['id'])
    if not current or current['attempt'] != job['attempt'] or not author_timeout(c.store, current):
        return 'A delivery step exceeded its time limit. Check the failed stage before retrying.'
    number = job['id']
    previous = latest(c.store, number, 'author_extension') or {}
    seconds = (previous['seconds'] if previous.get('attempt') == job['attempt']
               else c.config.get('worker_timeout', 900))
    detail = (f"Coding attempt {job['attempt']} of {attempt_limit(c.config, c.store, job['id'])} timed out "
              f"before the worker returned a report. Coding limit: {seconds} seconds. "
              "This does not establish whether tests passed or failed. ")
    if c.store.db.execute('SELECT 1 FROM capacity_claims WHERE job=? AND released IS NULL',
                          (number,)).fetchone():
        return detail + 'The worker slot is still reserved. An operator must verify worker exit before releasing it.'
    budget = extension(c, current)
    if budget:
        return detail + (f"Next step: verify the retained changes and retry with a {budget['seconds']}-second limit. "
                         "The owner can request this with ‘unblock #" + str(number) + "’.")
    return detail + 'No automatic extension remains available. Inspect the retained work and split or narrow the failing step.'


def blocker(job):
    category = (job.get('error') or '').partition(':')[0]
    if job.get('review_evidence'):
        return job['review_evidence']
    if category == 'timeout':
        return job.get('timeout_context') or 'A delivery step exceeded its deadline. Verify worker exit before retrying.'
    if category == 'delivery_incomplete':
        progress = job.get('engineering_turn')
        if progress and progress['attempt'] == job['attempt']:
            count = f"Attempt {progress['attempt']} of {progress['limit']}."
            if progress['outcome'] == 'budget':
                return count + ' Coding budget exhausted. An operator must inspect the checkout before any extra attempts.'
            if progress['outcome'] == 'stalled':
                return count + ' No new checkout state. Check the retained edits and failing step before retrying.'
        tool = {'jdk':'Java', 'android_sdk':'the Android SDK'}.get(job.get('missing_tool'))
        if tool:
            return f'The worker reported missing {tool}. Verify the worker image and rerun the affected tests.'
        if job.get('reported_block'):
            outcome = 'reported no code changes' if job.get('reported_no_edits') else 'stopped before delivery'
            return (f"The worker {outcome} on attempt {job['attempt']}. "
                    "Inspect the implementation constraint and supply a new technical diagnosis before retrying.")
        if job.get('unimplemented'):
            return 'The worker reported no implementation. An implementation attempt is needed before QA and review.'
        return 'Implementation or verification is incomplete. The retained changes need technical inspection before another attempt.'
    return POLICIES.get(category, POLICIES['unknown'])[0] + '.'


def reference(task):
    job = task.get('job')
    if job:
        return '#' + str(job['id'])
    key = task['id']
    prefix = key[:8] if re.fullmatch('[a-zA-Z0-9_-]+', key) else hashlib.sha256(key.encode()).hexdigest()[:8]
    return 'D-' + prefix


def completion(events):
    """First observation in the last uninterrupted run of terminal states."""
    stamp = None
    for event in reversed(events):
        if event['owner'] != 'coordinator':
            continue
        if event['phase'] != 'done':
            break
        stamp = event['start']
    return datetime.fromtimestamp(stamp, timezone.utc) if stamp is not None else None


def snapshot(tasks, timing, now=None):
    now = now or datetime.now(timezone.utc)
    start = now - timedelta(days=7)
    tickets, recent = [], []
    unknown = 0
    for task in tasks.values():
        job = task.get('job') or {}
        row = {k: task[k] for k in ('id', 'repo', 'title', 'stage')}
        row.update(ref=reference(task), state=job.get('state'))
        if job.get('state') == 'blocked':
            row['blocker'] = blocker(job)
        tickets.append(row)
        if task['stage'] != 'Done' or job.get('state') == 'cancelled':
            continue
        done = completion(timing.read(job['id'])['events']) if job.get('state') == 'done' else None
        if done is None:
            unknown += 1
        else:
            row['done_at'] = done.isoformat(timespec='seconds')
            if start <= done <= now:
                recent.append(row)
    recent.sort(key=lambda row: row['done_at'], reverse=True)
    counts = Counter(row['stage'] for row in tickets
                     if row['stage'] not in ('Discarded', 'Done') and row['state'] != 'cancelled')
    return dict(tickets=tickets, as_of=now.isoformat(timespec='seconds'),
                active_stage_counts=dict(counts), recent_done_count=len(recent),
                recent_done=[r['ref'] for r in recent], undated_done=unknown)


def render(text, tasks, base):
    # Escape user/model content before constructing any Slack control sequences.
    text = html.escape(text, quote=False)
    text = re.sub(r'\*\*([^*\n]+)\*\*', r'*\1*', text)
    refs = {}
    for task in tasks.values():
        ref = reference(task)
        refs[ref] = task['id'] if ref not in refs else None
    try:
        url = urlsplit(base or '')
    except ValueError:
        url = urlsplit('')
    safe = (url.scheme == 'https' and url.hostname and not url.username and
            not url.password and not url.query and not url.fragment and
            not re.search(r'[\s<>|&]', base))

    def link(match):
        ref = match[1]
        key = refs.get(ref)
        if not key:
            return 'unverified ticket'
        if safe:
            return '<' + base + '#ticket=' + quote(key, safe='') + '|' + ref + '>'
        return ref

    result = re.sub(r'\[\[(#[0-9]+|D-[a-zA-Z0-9_-]+)\]\]', link, text)
    if len(result) > 3500:
        cut = result[:3490]
        if '\n' in cut:
            cut = cut.rsplit('\n', 1)[0]
        elif cut.rfind('<') > cut.rfind('>'):
            cut = cut[:cut.rfind('<')]
        result = cut + '\n…'
    return result


def observation(c, task):
    """Allowlisted Engine facts only. No raw reports, checkout contents or diagnostics."""
    from . import agent, incomplete
    result = dict(ticket=task['id'], ref=reference(task), repo=task['repo'], stage=task['stage'])
    job = task.get('job')
    if not job:
        return result
    current = c.store.get(job['id'])
    if (not current or current['board_id'] != task['id'] or current['repo'] != task['repo']
            or current['updated'] != job['updated'] or current['state'] != job['state']):
        raise ValueError('Ticket changed during inspection')
    result.update(state=current['state'], attempt=current['attempt'],
                  limit=incomplete.attempt_limit(c.config, c.store, job['id']),
                  last_checkpoint=agent.public_progress(c.store,current),
                  pr=current['pr_url'], commit=current['commit_sha'])
    if current['commit_sha']:
        result['recorded_qa'] = c.store.candidate_qa(job['id'],current['commit_sha'])[0]
    if current['state'] == 'blocked':
        result['blocker'] = blocker(job)
    if current['state'] == 'queued':
        owner = c.store.repository_blocker(current)
        if owner and owner['repo'] == task['repo']:
            result['waiting_for'] = '#' + str(owner['id'])
    return result
