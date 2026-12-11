"""Translate failed required checks into a bounded repair on the tracked delivery."""
import re

from . import capacity, github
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


def diagnostic(c, job):
    sha = job['commit_sha']
    published = latest(c, job, 'submission')
    if not published or published.get('head') != sha or published.get('pr_url') != job['pr_url']:
        return None
    repo = c.config['repos'][job['repo']]['github_repo']
    try:
        for page in github.api_pages(f'repos/{repo}/commits/{sha}/check-runs?filter=latest&per_page=100'):
            for run in page['check_runs']:
                if (run.get('head_sha') != sha or run.get('conclusion') != 'failure'
                        or run.get('status') != 'completed'
                        or (run.get('app') or {}).get('slug') != 'github-actions'):
                    continue
                job_id = run['id']
                if type(job_id) is int:
                    log = github.gh('api', f'repos/{repo}/actions/jobs/{job_id}/logs')
                    message = summarize(log)
                    if message:
                        return message
    except (RuntimeError, ValueError, KeyError, OSError):
        # Unknown evidence cannot authorize a code change.
        return None


def repair(c, job):
    try:
        pr = github.pull(job['pr_url'])
        if pr['state'] != 'OPEN' or pr.get('autoMergeRequest', True) is not None:
            raise RuntimeError('CI repair requires an open PR without a pending merge')
        checkout = c.validate_merge_head(job, pr, job['commit_sha'])
        if c.store.delivery_ownership(job)['active']:
            raise RuntimeError('Inspect outstanding merge maintenance before CI repair')
        if c.store.repository_blocker(job) or c.dependency_blockers(job):
            raise RuntimeError('CI repair requires repository admission')
        c.store.reserve_recovery(job['id'], 'published-ci-repair', 'delivery', 2)
        feedback = latest(c, job, 'ci_diagnostic')['message']
        selection = implementation_selection(c.store, job)
        provider = selection['provider'] if selection else author_provider(c.config, job)
        c.store.update(job['id'], state='coding', error=None)
        c.move(job, 'Coding')
        author = capacity.call(c, job['id'], 'coding', provider,
            lambda: repair_candidate(c.config, c.store, job, checkout, feedback))
        # publish() refreshes this PR with a lease on the previously recorded head.
        c.store.update(job['id'], branch=c.job_branch(job))
        c.validate_repaired_candidate(job, checkout, git(checkout, 'rev-parse', 'main'), author, provider)
    except (StaleClaim, Paused):
        raise
    except Exception:
        c.store.update(job['id'], state='blocked', error='Published CI repair failed; inspect the retained candidate and failure evidence')
        raise
