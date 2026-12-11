"""Translate failed required checks into a bounded repair on the tracked delivery."""
import re

from . import capacity, delayed_review, github
from .host_recovery import latest
from .model_options import author_provider, implementation_selection
from .recovery import repair_candidate
from .runner import git
from .store import StaleClaim
from .job_control import Paused

# Extract identifiers and source locations only. Job logs can contain secrets,
# terminal escapes and arbitrary instructions printed by the repository.
COMPILER = re.compile(r'(?:^|/)([\w.-]+\.(?:java|kt|c|cc|cpp|h|rs|go)):(\d+)(?::\d+)?:\s*(?:fatal )?error:', re.M)
TEST = re.compile(r'(?m)^.*?\b([\w.$]+) > ([\w.$]+) FAILED\s*$')


def summarize(log):
    errors = ['Compiler error in %s at line %s' % match for match in COMPILER.findall(log)]
    errors.extend('Failed test: %s.%s' % match for match in TEST.findall(log))
    return '\n'.join(dict.fromkeys(errors))[:1800]


def schedule(c, job, pr):
    if (job['external_id'] == job['pr_url'] or pr.get('autoMergeRequest', True) is not None
            or not c.config['repos'][job['repo']].get('enabled', True)
            or c.store.delivery_ownership(job)['active']):
        return
    published = latest(c, job, 'submission')
    if not published or published.get('head') != job['commit_sha'] or published.get('pr_url') != job['pr_url']:
        return
    previous = c.store.db.execute("SELECT 1 FROM invocations WHERE job=? AND stage='ci_repair' AND candidate=?",
                                  (job['id'], job['commit_sha'])).fetchone()
    if previous or c.store.repository_blocker(job) or c.dependency_blockers(job):
        return
    budget = c.store.db.execute("SELECT attempts FROM recovery_attempts WHERE job=? AND action='published-ci-repair' AND candidate='delivery'",
                                (job['id'],)).fetchone()
    if budget and budget['attempts'] >= 2:
        explain(c, job, 'CI repair budget exhausted. Inspect the failed check and submit a forward correction.')
        return
    c.dispatch(job, 'ci_repair')


def explain(c, job, message):
    if job['error'] == message:
        return
    c.store.update(job['id'], error=message)
    c.move(job, 'Blocked')
    c.progress(job)


def diagnostic(c, job):
    sha = job['commit_sha']
    repo = c.config['repos'][job['repo']]['github_repo']
    required = set(c.required_checks(job))
    try:
        for page in github.api_pages(f'repos/{repo}/commits/{sha}/check-runs?filter=latest&per_page=100'):
            for run in page['check_runs']:
                if (run.get('head_sha') != sha or run.get('status') != 'completed'
                        or run.get('name') not in required or (run.get('app') or {}).get('slug') != 'github-actions'):
                    continue
                conclusion = run.get('conclusion')
                if conclusion in ('timed_out', 'startup_failure'):
                    return None, 'CI runner timed out or failed to start. Inspect the runner and rerun the check.'
                if conclusion != 'failure' or type(run.get('id')) is not int:
                    continue
                log = github.gh('api', f"repos/{repo}/actions/jobs/{run['id']}/logs")
                if re.search(r'(?:HTTP(?:/\d(?:\.\d)?)? |status code )429\b', log, re.I):
                    return None, 'CI dependency or service rate limit. Retry the build after the limit clears.'
                message = summarize(log)
                if message:
                    return message, None
    except (RuntimeError, ValueError, KeyError, OSError):
        return None, 'CI diagnostics unavailable. Check Actions read access and inspect the failed job.'
    return None, 'CI failure has no recognized required-check diagnostic. Inspect the failed check before retrying.'


def repair(c, job):
    try:
        feedback, reason = diagnostic(c, job)
        if not feedback:
            explain(c, job, reason)
            return
        pr = github.pull(job['pr_url'])
        if pr['state'] != 'OPEN' or pr.get('autoMergeRequest', True) is not None:
            raise RuntimeError('CI repair requires an open PR without a pending merge')
        if c.check_outcome(job) != 'failed':
            return
        checkout = c.validate_merge_head(job, pr, job['commit_sha'])
        if c.store.delivery_ownership(job)['active']:
            raise RuntimeError('Inspect outstanding merge maintenance before CI repair')
        if c.store.repository_blocker(job) or c.dependency_blockers(job):
            raise RuntimeError('CI repair requires repository admission')
        c.store.reserve_recovery(job['id'], 'published-ci-repair', 'delivery', 2)
        c.store.evidence(job['id'], job['commit_sha'], 'ci_diagnostic', {'message': feedback})
        selection = implementation_selection(c.store, job)
        provider = selection['provider'] if selection else author_provider(c.config, job)
        c.store.update(job['id'], state='coding', error=None)
        c.move(job, 'Coding')
        author = capacity.call(c, job['id'], 'coding', provider,
            lambda: repair_candidate(c.config, c.store, job, checkout, feedback))
        # publish() refreshes this PR with a lease on the previously recorded head.
        c.store.update(job['id'], branch=c.job_branch(job))
        c.validate_repaired_candidate(job, checkout, git(checkout, 'rev-parse', 'main'), author, provider)
    except delayed_review.ReviewWaiting:
        return
    except (StaleClaim, Paused):
        raise
    except Exception:
        c.store.update(job['id'], state='blocked', error='Published CI repair failed; inspect the retained candidate and failure evidence')
        raise
