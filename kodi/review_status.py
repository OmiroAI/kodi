"""Read-only evidence for conversations and a guarded return to human review."""
import re

from .host_recovery import latest, validate_authoritative_task
from .job_control import inspect


def observed(c, job):
    """A prior validated handoff is evidence of past checks, never live approval."""
    observation = latest(c, job, 'approval_candidate') or {}
    key = observation.get('identity')
    if (isinstance(key, list) and len(key) == 4 and key[:2] == [job['pr_url'], job['commit_sha']]
            and key[3] == c.store.requirements_digest(job['id'])):
        return key[2]


def describe(c, job):
    sha, url = job['commit_sha'], job['pr_url']
    if not sha or not url:
        return None
    repo = c.config['repos'][job['repo']].get('github_repo')
    if not repo or not re.fullmatch(re.escape('https://github.com/'+repo+'/pull/')+r'[1-9]\d*', url):
        return None
    facts = [f'PR {url} · commit {sha[:8]}.']
    accepted = c.store.gate(job['id'], sha)
    if accepted:
        facts.append('Independent QA and different-model review passed for this commit.')
    else:
        facts.append('Independent acceptance is missing or stale for this commit.')
    if observed(c, job):
        facts.append('Required GitHub checks passed at the last recorded review handoff. Live approval must be rechecked.')
    if c.store.delivery_ownership(job)['active']:
        facts.append('Delivery ownership is unresolved. Verify remote activity before another action.')
    elif job['state'] == 'blocked':
        if latest(c, job, 'failure:coordinator'):
            facts.append('The coordinator recorded a failure during PR handling.')
        facts.append('Recheck the PR head, base, checks and approval before further work.')
    return ' '.join(facts)


def restore(c, job, origin):
    """Under delivery.lock, revalidate an idle candidate. Never publish or approve."""
    from . import github
    number, sha = job['id'], job['commit_sha']
    repo = c.config['repos'][job['repo']]
    plan = inspect(c.store, number)
    if (job['state'] != 'blocked' or not sha or not job['pr_url'] or not job['board_id']
            or not getattr(c.board, 'native', False) or not repo.get('enabled', True)
            or repo.get('superprivate') or not describe(c, job)
            or not (job['error'] or '').startswith('unknown:')
            or not latest(c, job, 'failure:coordinator')
            or c.store.delivery_ownership(job)['active'] or plan['capacity']
            or any(i['status'] == 'running' for i in plan['invocations'])):
        return False
    base = observed(c, job)
    if not base:
        return False
    validate_authoritative_task(c, job)
    if c.approval_candidate(job) != (base, False):
        return False
    pr = github.pull(job['pr_url'])
    if (pr['state'] != 'OPEN' or pr['isDraft'] or pr.get('autoMergeRequest', True) is not None
            or pr['headRefOid'] != sha or pr['reviewDecision'] != 'REVIEW_REQUIRED'):
        return False
    validate_authoritative_task(c, job)
    with c.store.write(number):
        if (dict(c.store.get(number)) != dict(job) or c.store.delivery_ownership(job)['active']
                or not c.store.gate(number, sha)):
            return False
        c.store.evidence(number, sha, 'review_revalidated', {'source':origin,'base':base})
        c.store.update(number, state='human_review', error=None)
    c.move(c.store.get(number), 'Human review')
    return True
