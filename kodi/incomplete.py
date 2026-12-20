"""Scoped operator recovery of unpublished, tracked edits on the native board."""
import hashlib
import json
import subprocess
from pathlib import Path

from .job_control import inspect, latest, uncertain_merge
from .runner import git, WorkerTimeout
from . import failures


def unimplemented(author):
    return isinstance(author, dict) and str(author.get('delivery_status')).strip().casefold() in (
        'not implemented', 'not_implemented', 'unimplemented')


def implementation_report(author):
    return (isinstance(author, dict)
            and author.get('task_type', 'IMPLEMENTATION') == 'IMPLEMENTATION'
            and not any(author.get(k) for k in ('permission_request', 'blocker', 'blockers',
                                                'needs_input', 'no_change')))


def correctable(author):
    return implementation_report(author) and (author.get('delivery_status') == 'incomplete' or unimplemented(author))


def partial_block(author):
    """A bare delivery label can describe unfinished work. Never override a structured stop."""
    from .delivery import AUTHOR_SCHEMA
    return (implementation_report(author) and author.get('delivery_status') == 'blocked'
            and set(author) <= set(AUTHOR_SCHEMA) | {'task_type'}
            and isinstance(author.get('behavioral_evidence'), list)
            and any(isinstance(item, str) and item.strip() for item in author['behavioral_evidence']))


def completed_rejection(c, job):
    result = failures.latest(c.store, job['id'], 'author', str(job['attempt']))
    if not result or result.get('completed') is not True:
        return False
    # The rejection must come after the prior recovery, not from a previous run.
    return bool(c.store.db.execute(
        "SELECT 1 FROM evidence WHERE job=? AND kind='delivery_rejected' AND id > "
        "(SELECT COALESCE(MAX(id),0) FROM evidence WHERE job=? AND kind='incomplete_resume')",
        (job['id'], job['id'])).fetchone())


def guided_retry(c, job, author, prior):
    # Only a host diagnosis can restart a previously recovered, still empty
    # attempt. The claim must describe the same checkout before and after it.
    if (not prior or not prior.get('clean_start') or prior.get('guided')
            or not implementation_report(author) or author.get('status')
            or not (correctable(author) or author.get('delivery_status') == 'blocked')):
        return False
    previous = prior['identity']
    if previous['attempt'] + 1 != job['attempt']:
        return False
    return completed_rejection(c, job)


def fingerprint(intake, job, *, clean_start=False, upgrade=False):
    identity = intake.checkout_identity(job)
    path = Path(intake.config['state_dir'])/'jobs'/str(job['id'])/'checkout'
    if (identity['head'] != identity['base'] or identity['checkout_branch'] != 'kodi/task-'+str(job['id'])
            or (not upgrade and git(path, 'ls-files', '--others', '--exclude-standard'))
            or git(path, 'ls-files', '--unmerged')):
        raise ValueError('Inspect changed checkout before recovery')
    diff = git(path, 'diff', '--binary', '--no-ext-diff', '--no-textconv', 'HEAD')
    if clean_start:
        if diff or git(path, 'status', '--porcelain', '--ignored'):
            raise ValueError('Expected a clean unimplemented checkout')
    elif not diff:
        raise ValueError('No tracked changes to recover')
    if upgrade:
        from .agent import new_files
        identity['new_files'] = new_files(path, git)
    identity['index'] = hashlib.sha256(git(path, 'ls-files', '--stage', '-z').encode()).hexdigest()
    identity['patch'] = hashlib.sha256(diff.encode()).hexdigest()
    identity['requirements'] = job['requirements']
    return identity


def author_timeout(store, job):
    failure = failures.latest(store, job['id'], 'author', str(job['attempt']))
    return bool(failure and failure.get('reason') == 'execution_deadline')


def extension(c, job):
    """One longer author attempt. Never change review, QA or global deadlines."""
    seconds = c.config.get('worker_timeout', 900)
    if (type(seconds) is not int or not 0 < seconds < 1800
            or latest(c.store, job['id'], 'author_extension')
            or not author_timeout(c.store, job)
            or job['attempt'] >= c.config.get('max_attempts', 3)
            or job['commit_sha'] or job['pr_url'] or job['external_id'].startswith('learning:')
            or uncertain_merge(c.store, job['id'])
            or (c.store.delivery_contract(job['id']) or {}).get('task_type') != 'IMPLEMENTATION'
            or c.store.db.execute('SELECT 1 FROM capacity_claims WHERE job=? AND released IS NULL',
                                  (job['id'],)).fetchone()):
        return None
    return dict(attempt=job['attempt']+1, seconds=min(seconds*2, 1800))


TIMEOUT_GUIDANCE = ('The previous coding worker timed out. Continue from the existing diff. '
                    'Check remaining requirements, run focused tests early, avoid repeated full builds '
                    'and reserve time to submit an accurate report before the deadline.')


def extend_running(c, intake, job, stopped):
    budget = extension(c, job)
    if not stopped or not budget:
        return None
    try:
        fingerprint(intake, job)
    except (ValueError, OSError, subprocess.SubprocessError):
        return None
    c.store.evidence(job['id'], '', 'author_extension', budget)
    return budget


def stalled_report(turn, attempt, author):
    """Legacy no-change reports were rejected before checkpoint creation."""
    from .delivery import AUTHOR_SCHEMA
    if turn['attempt'] == attempt:
        return turn['outcome'] == 'stalled' and correctable(author) and not author.get('status')
    return (turn['attempt'] + 1 == attempt and turn['outcome'] == 'continue'
            and isinstance(author, dict) and set(author) == set(AUTHOR_SCHEMA) | {'no_change', 'no_change_reason'}
            and author['delivery_status'] == 'incomplete' and author['no_change'] is True
            and isinstance(author['no_change_reason'], str) and bool(author['no_change_reason'].strip())
            and author['acceptance_evidence'] == [])


def adoptable(c, job, prior, author):
    """Move a stalled ephemeral checkout into its first persistent session once."""
    from . import agent, ticket_thread
    from .model_options import author_provider, recorded_author
    if (not prior or prior.get('adopt')
            or job['attempt'] <= prior['identity']['attempt']
            or author_provider(c.config, job) != 'codex' or recorded_author(c.store, job) != 'codex'):
        return False
    turn = latest(c.store, job['id'], 'engineering_turn')
    if (not turn or turn['scope'] != agent.scope(job) or not turn['edits']
            or turn['attempt'] <= prior['identity']['attempt']
            or not stalled_report(turn, job['attempt'], author) or not completed_rejection(c, job)):
        return False
    directory = Path(c.config['state_dir'])/'jobs'/str(job['id'])
    return (not ticket_thread.location(directory, ticket_thread.binding(job)).exists()
            and agent.edits(directory/'checkout', git)[0] == turn['seen'][-1])


def attempt_limit(config, store, number):
    grant = latest(store, number, 'turn_grant')
    return grant['limit'] if grant else config.get('max_attempts', 3)


def recovery_profile(c, job):
    from . import planning, routing
    from .model_options import author_provider, recorded_author, implementation_selection
    provider = author_provider(c.config, job)
    if (recorded_author(c.store, job) != provider or planning.enabled(c.config, provider)
            or implementation_selection(c.store, job)):
        raise ValueError('Cannot replace an existing plan or change providers')
    if provider == 'antigravity':
        profile = routing.top_profile(c.config, provider)
        if profile:
            return profile
    if provider == 'codex':
        settings = routing.settings(c.config)
        if settings.get('mode') == 'active':
            return settings['profiles']['Sol']
    raise ValueError('No trusted recovery route for this provider')


def upgrade_plan(c, job, author, turns):
    from . import agent
    number = job['id']
    turn = latest(c.store, number, 'engineering_turn')
    attempt = job['attempt']
    if (type(turns) is not int or not 1 <= turns <= 5 or latest(c.store, number, 'turn_grant')
            or attempt != c.config.get('max_attempts', 3) or not correctable(author)
            or author.get('status') or not completed_rejection(c, job)
            or not turn or turn['outcome'] != 'budget' or turn['attempt'] != attempt
            or turn['limit'] != attempt or turn['scope'] != agent.scope(job) or not turn['edits']):
        raise ValueError('Expected an exhausted, incomplete implementation')
    checkout = Path(c.config['state_dir'])/'jobs'/str(number)/'checkout'
    if turn['seen'][-1] != agent.edits(checkout, git, legacy=not turn.get('content_hash'))[0]:
        raise ValueError('Retained edits changed')
    return dict(limit=attempt+turns, profile=recovery_profile(c, job))


def preview(c, number, *, extra_turns=0):
    from .clarification import Intake
    job = c.store.get(number)
    plan = inspect(c.store, number)
    timeout = (job['error'] or '').startswith('timeout:')
    budget = extension(c, job) if timeout else None
    guided = retained = adopt = False
    upgrade = None
    if timeout and extra_turns:
        raise ValueError('Cannot upgrade a timeout')
    if not timeout:
        report = latest(c.store, number, 'delivery_rejected') or {}
        author = json.loads(report.get('author_report') or '{}')
        prior = latest(c.store, number, 'incomplete_resume')
        if extra_turns:
            upgrade = upgrade_plan(c, job, author, extra_turns)
        # Older versions stopped before recording a turn for partial work.
        # Require a different tracked patch on the same checkout and a fresh inspection.
        retained = bool(prior and not author.get('status')
                        and ((prior.get('guided') and prior.get('clean_start') and correctable(author))
                             or (not prior.get('clean_start') and not prior.get('partial') and partial_block(author)))
                        and job['attempt'] > prior['identity']['attempt']
                        and not latest(c.store, number, 'engineering_turn')
                        and completed_rejection(c, job))
        guided = guided_retry(c, job, author, prior)
        adopt = adoptable(c, job, prior, author)
        if (not (job['error'] or '').startswith('delivery_incomplete:')
                or (not upgrade and not guided and not retained and not adopt and (prior or not correctable(author)))
                or report.get('contract') != c.store.delivery_contract(number)
                or (report.get('contract') or {}).get('task_type') != 'IMPLEMENTATION'):
            raise ValueError('No eligible incomplete implementation')
    if (not getattr(c.board, 'native', False) or not job['board_id'] or job['state'] != 'blocked'
            or job['commit_sha'] or job['pr_url'] or job['external_id'].startswith('learning:')
            or (timeout and not budget)
            or not 0 < job['attempt'] < (upgrade['limit'] if upgrade else c.config.get('max_attempts', 3))
            or plan['capacity'] or any(r['status']=='running' for r in plan['invocations'])
            or uncertain_merge(c.store, number)):
        raise ValueError('Not an idle incomplete implementation with remaining attempts')
    clean_start = guided or (not timeout and job['attempt'] == 1 and unimplemented(author))
    identity = fingerprint(Intake(c), job, clean_start=clean_start, upgrade=bool(upgrade))
    if retained and (identity['patch'] == prior['identity']['patch'] or
                     identity != dict(prior['identity'], attempt=job['attempt'], patch=identity['patch'])):
        raise ValueError('Checkout or frozen requirements changed since the last recovery')
    if (guided or adopt) and identity != dict(prior['identity'], attempt=job['attempt']):
        raise ValueError('Checkout or frozen requirements changed since the last recovery')
    digest = hashlib.sha256(json.dumps([plan['digest'], identity, budget, guided, adopt, upgrade], sort_keys=True).encode()).hexdigest()
    return dict(digest=digest, upgrade=upgrade, identity=identity, extension=budget, clean_start=clean_start,
                guided=guided, adopt=adopt, partial=retained and partial_block(author))


def resume(c, number, digest, reference, diagnosis='', *, extra_turns=0):
    if len(diagnosis) > 1200:
        raise ValueError('Diagnosis must be at most 1200 characters')
    with c.store.write(number):
        plan = preview(c, number, extra_turns=extra_turns)
        if plan['digest'] != digest or not reference.strip():
            raise ValueError('Inspect the current patch and supply an operator reference')
        if plan['guided']:
            prior = latest(c.store, number, 'incomplete_resume')
            def normalize(text):
                return ' '.join(text.casefold().split())
            if not normalize(diagnosis) or normalize(diagnosis) == normalize(prior.get('diagnosis','')):
                raise ValueError('A new operator diagnosis is required for the unchanged checkout')
        job = c.store.get(number)
        row = c.store.db.execute('SELECT data FROM dashboard_tasks WHERE id=?', (job['board_id'],)).fetchone()
        task = json.loads(row[0])
        steps = c.config['board']['steps']
        if (task.get('discarded') or task['workflow_step_id'] != steps['Blocked']
                or task['description'].split('\n\n---\nKodi status:')[0].rstrip() != job['requirements'].rstrip()):
            raise ValueError('Blocked task or requirements changed')
        task['workflow_step_id'] = steps['Ready']
        c.store.db.execute('UPDATE dashboard_tasks SET data=? WHERE id=?', (json.dumps(task), job['board_id']))
        if plan['upgrade']:
            c.store.evidence(number, '', 'turn_grant', plan['upgrade'])
        if plan['extension']:
            c.store.evidence(number, '', 'author_extension', plan['extension'])
        c.store.evidence(number, '', 'incomplete_resume', dict(plan, reference=reference, diagnosis=diagnosis))
        c.store.update(number, state='queued', error=None)


def continuation(intake, job):
    plan = latest(intake.store, job['id'], 'incomplete_resume')
    if not plan or plan['identity']['attempt'] != job['attempt']:
        return None
    upgrade = plan.get('upgrade')
    route = None
    if upgrade:
        if (upgrade != latest(intake.store, job['id'], 'turn_grant')
                or upgrade['profile'] != recovery_profile(intake.c, job)):
            raise ValueError('Recovery route changed')
        route = dict(applied_route='recovery', profile=upgrade['profile'], escalated=True,
                     base_commit=plan['identity']['head'], fallback_reason='operator recovery')
    if (plan['identity'] != fingerprint(intake, job, clean_start=plan.get('clean_start',False),
                                        upgrade=bool(upgrade)) or uncertain_merge(intake.store, job['id'])
            or job['attempt'] >= attempt_limit(intake.config, intake.store, job['id'])):
        raise ValueError('Recovery identity or attempt budget changed')
    task = intake.c.board.request('/tasks/'+job['board_id'])
    if (task.get('discarded') or task['workflow_step_id'] != intake.config['board']['steps']['Ready']
            or task['description'].split('\n\n---\nKodi status:')[0].rstrip() != job['requirements'].rstrip()):
        raise ValueError('Recovery task changed')
    guidance = (TIMEOUT_GUIDANCE if plan.get('extension') else
                'Continue the retained changes. Inspect outstanding requirements and rerun verification.')
    if plan.get('clean_start'):
        guidance = ('Implement the frozen requirements in small testable steps. Start with a focused '
                    'regression test and run it, then implement and check the behavior. A design proposal '
                    'alone is insufficient. Keep any verified partial work if a genuine blocker remains.')
    if plan.get('diagnosis'):
        guidance += '\nDiagnostic evidence only. Verify against the checkout and preserve scope:\n' + plan['diagnosis']
    return {'route': route, 'feedback': guidance, 'extension': plan.get('extension')}
