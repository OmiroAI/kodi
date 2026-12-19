"""Scoped operator recovery of unpublished, tracked edits on the native board."""
import hashlib
import json
from pathlib import Path

from .job_control import inspect, latest, uncertain_merge
from .runner import git


def correctable(author):
    return (isinstance(author, dict) and author.get('delivery_status') == 'incomplete'
            and author.get('task_type', 'IMPLEMENTATION') == 'IMPLEMENTATION'
            and not any(author.get(k) for k in ('permission_request', 'blocker', 'blockers',
                                                'needs_input', 'no_change')))


def fingerprint(intake, job):
    identity = intake.checkout_identity(job)
    path = Path(intake.config['state_dir'])/'jobs'/str(job['id'])/'checkout'
    if (identity['head'] != identity['base'] or identity['checkout_branch'] != 'kodi/task-'+str(job['id'])
            or git(path, 'ls-files', '--others', '--exclude-standard')
            or git(path, 'ls-files', '--unmerged')):
        raise ValueError('Inspect changed checkout before recovery')
    diff = git(path, 'diff', '--binary', '--no-ext-diff', '--no-textconv', 'HEAD')
    if not diff:
        raise ValueError('No tracked changes to recover')
    identity['index'] = hashlib.sha256(git(path, 'ls-files', '--stage', '-z').encode()).hexdigest()
    identity['patch'] = hashlib.sha256(diff.encode()).hexdigest()
    identity['requirements'] = job['requirements']
    return identity


def preview(c, number):
    from .clarification import Intake
    job = c.store.get(number)
    plan = inspect(c.store, number)
    report = latest(c.store, number, 'delivery_rejected') or {}
    author = json.loads(report.get('author_report') or '{}')
    if (not getattr(c.board, 'native', False) or not job['board_id'] or job['state'] != 'blocked'
            or job['commit_sha'] or job['pr_url'] or job['external_id'].startswith('learning:')
            or not (job['error'] or '').startswith('delivery_incomplete:')
            or not 0 < job['attempt'] < c.config.get('max_attempts', 3)
            or plan['capacity'] or any(r['status']=='running' for r in plan['invocations'])
            or uncertain_merge(c.store, number) or latest(c.store, number, 'incomplete_resume')
            or not correctable(author)
            or report.get('contract') != c.store.delivery_contract(number)
            or (report.get('contract') or {}).get('task_type') != 'IMPLEMENTATION'):
        raise ValueError('Not an idle incomplete implementation with remaining attempts')
    identity = fingerprint(Intake(c), job)
    digest = hashlib.sha256(json.dumps([plan['digest'], identity], sort_keys=True).encode()).hexdigest()
    return dict(digest=digest, identity=identity)


def resume(c, number, digest, reference):
    with c.store.write(number):
        plan = preview(c, number)
        if plan['digest'] != digest or not reference.strip():
            raise ValueError('Inspect the current patch and supply an operator reference')
        job = c.store.get(number)
        row = c.store.db.execute('SELECT data FROM dashboard_tasks WHERE id=?', (job['board_id'],)).fetchone()
        task = json.loads(row[0])
        steps = c.config['board']['steps']
        if (task.get('discarded') or task['workflow_step_id'] != steps['Blocked']
                or task['description'].split('\\n\\n---\\nKodi status:')[0].rstrip() != job['requirements'].rstrip()):
            raise ValueError('Blocked task or requirements changed')
        task['workflow_step_id'] = steps['Ready']
        c.store.db.execute('UPDATE dashboard_tasks SET data=? WHERE id=?', (json.dumps(task), job['board_id']))
        c.store.evidence(number, '', 'incomplete_resume', dict(plan, reference=reference))
        c.store.update(number, state='queued', error=None)


def continuation(intake, job):
    plan = latest(intake.store, job['id'], 'incomplete_resume')
    if not plan or plan['identity']['attempt'] != job['attempt']:
        return None
    if (plan['identity'] != fingerprint(intake, job) or uncertain_merge(intake.store, job['id'])
            or job['attempt'] >= intake.config.get('max_attempts', 3)):
        raise ValueError('Recovery identity or attempt budget changed')
    task = intake.c.board.request('/tasks/'+job['board_id'])
    if (task.get('discarded') or task['workflow_step_id'] != intake.config['board']['steps']['Ready']
            or task['description'].split('\\n\\n---\\nKodi status:')[0].rstrip() != job['requirements'].rstrip()):
        raise ValueError('Recovery task changed')
    return {'feedback': 'Continue the retained changes. Inspect outstanding requirements and rerun verification.'}
