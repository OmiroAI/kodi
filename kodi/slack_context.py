"""Build scoped Slack summaries and render references from trusted board data."""
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import html
import re
from urllib.parse import quote, urlsplit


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
