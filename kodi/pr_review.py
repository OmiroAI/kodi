"""Host-side publication of draft candidates and public review feedback."""
import fcntl
from contextlib import nullcontext
import hashlib
import json
import re
import time
from pathlib import Path

from . import github
from .job_control import boundary
from .store import StaleClaim
from .failures import DeliveryFailure, classify
from .runner import git
from .submission import validate_pull


def prepare(c, job, checkout, sha):
    repo = c.config.get('repos', {}).get(job['repo'], {}).get('github_repo')
    if not repo:
        return job
    # The host may be driving a checkpoint outside the control cycle. Take the
    # same publication lock used by the operator controls before checking the fence.
    held = getattr(c,'_delivery_handle',None)
    handle = nullcontext(held) if held else (Path(c.config['state_dir'])/'delivery.lock').open('a+')
    with handle as lock:
        if not held:
            fcntl.flock(lock,fcntl.LOCK_EX)
        current = c.store.get(job['id'])
        if current['state'] != 'qa' or current['commit_sha'] != sha:
            raise StaleClaim()
        boundary(c.store,job['id'],'qa')
        if not github.authenticated():
            raise RuntimeError('Dedicated GitHub App required for draft publication')
        return _publish_draft(c,current,checkout,sha,repo)


def _publish_draft(c,job,checkout,sha,repo):
    outcome, _ = c.store.candidate_qa(job['id'], sha)
    if outcome != 'passed' or git(checkout,'rev-parse','HEAD') != sha or git(checkout,'status','--porcelain'):
        raise RuntimeError('Draft publication requires a clean candidate with passing QA')
    branch = c.job_branch(job)
    body = f'Independent QA passed for `{sha}`. Source review is pending.'
    if git(checkout,'diff','--name-only','main...'+sha,'--',':(glob,icase)**/AGENTS.md'):
        body = c.agents_warning+'\n\n'+body
    url = job['pr_url']
    if not url:
        if git(checkout,'symbolic-ref','--short','HEAD') != branch or git(checkout,'remote','get-url','origin') != 'https://github.com/'+repo+'.git':
            raise RuntimeError('Draft branch or repository changed before publication')
        remote = github.remote_head(repo,branch)
        if remote and remote != sha:
            raise RuntimeError('Draft branch already exists at a different commit')
        url = github.publish(repo,checkout,branch,job['title'],body)
    pull = github.pull(url)
    old = pull['headRefOid']
    validate_pull(repo,pull,branch,old)
    if old != sha:
        row = c.store.db.execute("SELECT data FROM evidence WHERE job=? AND kind='submission' ORDER BY id DESC LIMIT 1",
                                 (job['id'],)).fetchone()
        if not row or json.loads(row['data']).get('head') != old:
            raise RuntimeError('PR head changed outside Kodi; resubmit the new head')
        github.refresh_pull(repo,checkout,branch,old,sha,pull['number'],body)
    receipt = c.store.db.execute("SELECT data FROM evidence WHERE job=? AND kind='submission' ORDER BY id DESC LIMIT 1",
                                 (job['id'],)).fetchone()
    if not receipt or json.loads(receipt['data']).get('head') != sha:
        if job['pr_url'] and old == sha and receipt:
            # The branch push succeeded on a previous attempt, but the body or
            # local receipt may not have been persisted.
            github.gh('api','--method','PATCH',f"repos/{repo}/pulls/{pull['number']}",
                      '--input','-',stdin=json.dumps({'body':body}))
        c.store.evidence(job['id'],sha,'submission',dict(head=sha,branch=branch,pr_url=url))
    if job['pr_url'] != url or job['branch'] != branch:
        c.store.update(job['id'],pr_url=url,branch=branch)
    return c.store.get(job['id'])


def comment(c, job, checkout, sha, verdict):
    repo = c.config.get('repos', {}).get(job['repo'], {}).get('github_repo')
    if not repo or not job['pr_url']:
        return
    pull = github.pull(job['pr_url'])
    remote_sha = pull['headRefOid']
    validate_pull(repo,pull,c.job_branch(job),remote_sha,allow_auto_merge=True)
    if remote_sha != sha:
        # Merge maintenance can review a local rebase before publishing the new head.
        # Post that result on the PR conversation only when its head is still ours.
        row = c.store.db.execute("SELECT data FROM evidence WHERE job=? AND kind='submission' ORDER BY id DESC LIMIT 1",
                                 (job['id'],)).fetchone()
        if row:
            known = json.loads(row['data']).get('head') == remote_sha
        else:
            # Older managed PRs retained the verified pre-rebase head in the merge intent.
            intent = c.store.db.execute("SELECT data FROM evidence WHERE job=? AND kind='merge_maintenance' ORDER BY id DESC LIMIT 1",
                                        (job['id'],)).fetchone()
            known = intent and json.loads(intent['data']).get('expected_head') == remote_sha
        if not known:
            raise RuntimeError('PR changed while the candidate was under review')
    findings = verdict.get('blocking_findings', [])
    passed = verdict['approved'] and not verdict.get('resolution_blockers')
    body = f"Independent source review {'passed' if passed else 'requires changes'} for `{sha}`."
    # Only echo paths already present in the public candidate and fixed descriptions.
    # Model prose can contain private requirements, QA data, or shell output.
    paths = git(checkout,'diff','--name-only','-z','main...'+sha).split('\0')
    for index, finding in enumerate(findings,1):
        note = str(finding)
        locations = [p for p in paths if p and p in note and re.fullmatch(r'[\w./-]+',p)]
        categories = [('test','Verify regression coverage'), ('document','Update affected documentation'),
                      ('retry','Check retry behavior'), ('race','Check concurrent access'),
                      ('error','Check error handling')]
        label = next((label for term,label in categories if term in note.lower()),'Review the implementation')
        body += f'\n\n{index}. {label}' + (': '+', '.join(f'`{p}`' for p in locations[:4]) if locations else '.')
    if verdict.get('resolution_blockers'):
        body += '\n\nEarlier findings still require independent verification.'
    marker = '<!-- kodi-review-'+hashlib.sha256(body.encode()).hexdigest()+' -->'
    endpoint = f"repos/{repo}/pulls/{pull['number']}/reviews"
    payload = dict(commit_id=sha,event='COMMENT',body=body+'\n\n'+marker)
    if remote_sha != sha:
        endpoint = f"repos/{repo}/issues/{pull['number']}/comments"
        payload = dict(body=body+'\n\nCandidate reviewed before the PR branch update.\n\n'+marker)
    for page in github.api_pages(endpoint):
        if any(marker in (r.get('body') or '') and
               (r.get('user') or {}).get('type')=='Bot' for r in page):
            return
    github.gh('api','--method','POST',endpoint,'--input','-',
              stdin=json.dumps(payload))


def deliver_pending(c):
    # Called by the serialized control cycle, outside worker admission.
    row = c.store.db.execute('SELECT * FROM review_comments WHERE next_try<=? ORDER BY next_try,rowid LIMIT 1',
                             (time.time(),)).fetchone()
    if row is None:
        return
    key = (row['job'],row['sha'],row['verdict'])
    job = c.store.get(row['job'])
    checkout = Path(c.config['state_dir'])/'jobs'/str(row['job'])/'checkout'
    try:
        if job['state'] not in ('done','cancelled','discarded'):
            comment(c,job,checkout,row['sha'],json.loads(row['verdict']))
    except Exception as error:
        temporary = isinstance(error,(TimeoutError,ConnectionError)) or (
            isinstance(error,DeliveryFailure) and classify(error)['retry_eligible'])
        if temporary and row['attempts'] < 4:
            with c.store.db:
                c.store.db.execute('UPDATE review_comments SET next_try=?, attempts=attempts+1 WHERE job=? AND sha=? AND verdict=?',
                                   (time.time()+60*(2**row['attempts']),*key))
            return
        c.store.evidence(job['id'],row['sha'],'review_comment_undelivered',
                         {'attempts':row['attempts']+1,'error_type':type(error).__name__})
    with c.store.db:
        c.store.db.execute('DELETE FROM review_comments WHERE job=? AND sha=? AND verdict=?',key)
