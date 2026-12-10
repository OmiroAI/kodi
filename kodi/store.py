"""Persistent queue, independent evidence and a usage ledger."""
import hashlib
import json
from contextlib import contextmanager
import uuid
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from .delivery import requested_type, rejection


class StaleClaim(BaseException):
    """Stop stale execution without overwriting the operator state."""
from .timing import Timing


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path, invocation=None, *, read_only=False):
        self.invocation = invocation
        self.db = (sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro', uri=True)
                   if read_only else sqlite3.connect(path))
        self.db.row_factory = sqlite3.Row
        if read_only:
            return
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS capacity_claims (
          id TEXT PRIMARY KEY, job INTEGER, stage TEXT, provider TEXT, attempt INTEGER,
          candidate TEXT, owner TEXT, generation INTEGER, snapshot TEXT,
          created REAL, heartbeat REAL, lease REAL, released REAL);
        CREATE TABLE IF NOT EXISTS capacity_waits (
          job INTEGER PRIMARY KEY, stage TEXT, reason TEXT, started REAL);
        CREATE TABLE IF NOT EXISTS invocations (
          id TEXT PRIMARY KEY, job INTEGER NOT NULL, stage TEXT NOT NULL,
          candidate TEXT, snapshot TEXT NOT NULL, status TEXT NOT NULL,
          created TEXT NOT NULL, updated TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS coordination_metrics (
          event TEXT NOT NULL, job INTEGER, candidate TEXT,
          seconds REAL NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs (
          id INTEGER PRIMARY KEY, external_id TEXT UNIQUE NOT NULL,
          repo TEXT NOT NULL, title TEXT NOT NULL, requirements TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'queued', attempt INTEGER NOT NULL DEFAULT 0,
          commit_sha TEXT, pr_url TEXT, board_id TEXT, error TEXT,
          created TEXT NOT NULL, updated TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS evidence (
          id INTEGER PRIMARY KEY, job INTEGER NOT NULL, sha TEXT NOT NULL,
          kind TEXT NOT NULL, data TEXT NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS review_comments (
          job INTEGER NOT NULL, sha TEXT NOT NULL, verdict TEXT NOT NULL,
          next_try REAL NOT NULL DEFAULT 0, PRIMARY KEY(job,sha,verdict));
        CREATE TABLE IF NOT EXISTS usage (
          id INTEGER PRIMARY KEY, job INTEGER NOT NULL, provider TEXT NOT NULL,
          model TEXT NOT NULL, data TEXT NOT NULL, seconds REAL NOT NULL,
          created TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS evidence_job_kind ON evidence(job,kind);
        CREATE INDEX IF NOT EXISTS evidence_job ON evidence(job);
        CREATE INDEX IF NOT EXISTS usage_job ON usage(job);
        CREATE TABLE IF NOT EXISTS notifications (
          event TEXT PRIMARY KEY, delivered INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS recovery_attempts (
          job INTEGER NOT NULL, action TEXT NOT NULL, candidate TEXT NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(job,action,candidate));
        CREATE TABLE IF NOT EXISTS clarifications (
          job INTEGER NOT NULL, revision INTEGER NOT NULL,
          input_text TEXT NOT NULL, input_hash TEXT NOT NULL, input_description TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'pending', base_sha TEXT,
          result TEXT, board_description TEXT, answer TEXT,
          answer_event TEXT UNIQUE, telegram_chat INTEGER, telegram_message INTEGER,
          PRIMARY KEY(job,revision));
        """)
        # Existing task jobs retain their derived branch name.
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if 'attempts' not in {r[1] for r in self.db.execute('PRAGMA table_info(review_comments)')}:
                self.db.execute('ALTER TABLE review_comments ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0')
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(usage)')}
            for column in ('phase', 'outcome'):
                if column not in columns:
                    self.db.execute(f"ALTER TABLE usage ADD COLUMN {column} TEXT NOT NULL DEFAULT 'unknown'")
            if 'branch' not in {row[1] for row in self.db.execute('PRAGMA table_info(jobs)')}:
                self.db.execute('ALTER TABLE jobs ADD COLUMN branch TEXT')
            if 'question_token' not in {row[1] for row in self.db.execute('PRAGMA table_info(clarifications)')}:
                self.db.execute('ALTER TABLE clarifications ADD COLUMN question_token TEXT')
            if 'input_title' not in {row[1] for row in self.db.execute('PRAGMA table_info(clarifications)')}:
                self.db.execute('ALTER TABLE clarifications ADD COLUMN input_title TEXT')
            self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS clarification_question_token ON clarifications(question_token)')

        self.timing = Timing(self.db)

    def delivery_timing(self, job):
        result = self.timing.project(job)
        current = self.get(job)
        result['coding_retries'] = max(0, current['attempt'] - 1)
        result['recovery_reservations'] = [dict(r) for r in self.db.execute(
            "SELECT action,candidate,attempts FROM recovery_attempts WHERE job=? ORDER BY action,candidate LIMIT 128", (job,))]
        contexts = self.timing.read(job).get('evidence_contexts', {})
        context = hashlib.sha256(current['requirements'].encode()).hexdigest()
        records = self.db.execute("SELECT id,kind,sha,data FROM evidence WHERE job=? ORDER BY id DESC LIMIT 128", (job,)).fetchall()
        result['evidence'] = []
        seen = set()
        gate = current['commit_sha'] is not None and self.gate(job, current['commit_sha'])
        for row in records:
            data = json.loads(row['data'])
            key = (row['kind'], row['sha'])
            verdict = data.get('passed' if row['kind'] == 'qa' else 'approved') if isinstance(data, dict) else None
            validity = 'unknown'
            if row['sha'] != current['commit_sha']:
                validity = 'candidate_changed'
            elif key in seen:
                validity = 'superseded'
            elif isinstance(data, dict) and data.get('invalidation') is True:
                validity = 'invalidated'
            elif contexts.get(str(row['id'])) != context:
                validity = 'requirements_changed' if str(row['id']) in contexts else 'unknown'
            elif gate and row['kind'] in ('qa', 'review'):
                validity = 'local_gate_satisfied'
            seen.add(key)
            result['evidence'].append(dict(id=row['id'], kind=row['kind'], candidate_sha=row['sha'],
                                          outcome=verdict if type(verdict) is bool else None,
                                          validity=validity))
        result['worker_seconds'] = self.db.execute(
            "SELECT SUM(seconds) FROM usage WHERE job=?", (job,)).fetchone()[0]
        return result

    def snapshot(self, job):
        row = self.get(job)
        return json.dumps({key: row[key] for key in
            ('state', 'attempt', 'commit_sha', 'requirements', 'branch', 'pr_url')}, sort_keys=True)

    @contextmanager
    def write(self, job):
        from contextlib import nullcontext
        nested = self.db.in_transaction
        with (nullcontext() if nested else self.db):
            if not nested:
                self.db.execute('BEGIN IMMEDIATE')
            if self.invocation:
                row = self.db.execute('SELECT * FROM invocations WHERE id=?',
                                      (self.invocation,)).fetchone()
                if (not row or row['job'] != job or row['status'] != 'running'
                        or row['snapshot'] != self.snapshot(job)):
                    raise StaleClaim()
            capacity_token = getattr(self, 'capacity_token', None)
            if capacity_token:
                import time
                claim = self.db.execute('SELECT * FROM capacity_claims WHERE id=?', (capacity_token,)).fetchone()
                if (not claim or claim['released'] is not None or claim['lease'] < time.time()
                        or claim['snapshot'] != self.snapshot(job)):
                    raise StaleClaim()
            yield
            if self.invocation:
                self.db.execute('UPDATE invocations SET snapshot=?,updated=? WHERE id=?',
                    (self.snapshot(job), now(), self.invocation))

    def begin_invocation(self, job, stage, expected_state=None):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if expected_state is not None and self.get(job)['state'] != expected_state:
                return None
            # Ownership is per job; queue capacity remains governed by job states.
            # An uncertain invocation prevents redispatch of this job only.
            if self.db.execute("SELECT 1 FROM invocations WHERE job=? AND status='running'",
                               (job,)).fetchone():
                return None
            token = uuid.uuid4().hex
            self.db.execute('INSERT INTO invocations VALUES (?,?,?,?,?,?,?,?)',
                (token, job, stage, self.get(job)['commit_sha'], self.snapshot(job),
                 'running', now(), now()))
            return token

    def metric(self, event, seconds, job=None, candidate=None):
        with self.db:
            self.db.execute('INSERT INTO coordination_metrics VALUES (?,?,?,?,?)',
                            (event, job, candidate, seconds, now()))

    def enqueue(self, external_id, repo, title, requirements, board_id=None, initial_state='queued', dispatch_stage=None):
        if initial_state not in ('queued','intake_pending'):
            raise ValueError('Unsupported initial job state')
        task_type = requested_type(requirements)
        with self.db:
            inserted = self.db.execute("""INSERT OR IGNORE INTO jobs
              (external_id,repo,title,requirements,board_id,created,updated,state)
              VALUES (?,?,?,?,?,?,?,?)""",
              (external_id, repo, title, requirements, board_id, now(), now(), initial_state))
            job = self.db.execute("SELECT * FROM jobs WHERE external_id=?", (external_id,)).fetchone()
            if inserted.rowcount:
                self.timing.observe(job['id'], initial_state, 0, None, complete=True)
            if (dispatch_stage or 'Delivery type:' in requirements) and not self.delivery_contract(job['id']):
                self.evidence(job['id'], '', 'delivery_contract', {
                    'task_type': task_type,
                    'dispatch_stage': dispatch_stage or 'submitted',
                    'requirements': requirements[:24000],
                    'reason': 'Requested scope frozen before worker execution'})
            return job

    def delivery_contract(self, job):
        row = self.db.execute("SELECT data FROM evidence WHERE job=? AND kind='delivery_contract' ORDER BY id LIMIT 1", (job,)).fetchone()
        return json.loads(row['data']) if row else None

    def reconcile_learning(self, external_id, repo, title, requirements, source_url=None):
        """Edits belong to the same source PR, never another task chain.

        Queued jobs can consume the latest input. Preserve active/terminal/paused
        jobs and record changed input for inspection without authorizing a retry.
        """
        from contextlib import nullcontext
        nested = self.db.in_transaction
        with (nullcontext() if nested else self.db):
            # The context manager commits/rolls back but does not begin a
            # transaction. Lock before reading so reconciliation stays atomic.
            if not nested:
                self.db.execute('BEGIN IMMEDIATE')
            job = self.db.execute('SELECT * FROM jobs WHERE external_id=?',
                                  (external_id,)).fetchone()
            # Preserve legacy digest-based jobs rather than starting a new chain.
            if not job:
                candidates = self.db.execute(
                    "SELECT * FROM jobs WHERE repo=? AND title=? AND external_id LIKE 'learning:%' ORDER BY id",
                    (repo, title)).fetchall()
                for candidate in candidates:
                    if source_url is not None:
                        try:
                            source = json.loads(candidate['requirements'].split(
                                'Untrusted feedback data:\n', 1)[1])
                            if source['pr']['url'] != source_url:
                                continue
                        except (IndexError, KeyError, TypeError, ValueError):
                            continue
                    job = candidate
                    break
            if not job:
                self.db.execute("""INSERT INTO jobs
                    (external_id,repo,title,requirements,created,updated)
                    VALUES (?,?,?,?,?,?)""", (external_id, repo, title, requirements, now(), now()))
                job = self.db.execute('SELECT * FROM jobs WHERE external_id=?',
                                      (external_id,)).fetchone()
            previous = self.db.execute(
                "SELECT data FROM evidence WHERE job=? AND kind='learning_feedback' ORDER BY id DESC LIMIT 1",
                (job['id'],)).fetchone()
            latest = json.loads(previous['data']) if previous else job['requirements']
            if latest != requirements:
                self.db.execute("INSERT INTO evidence(job,sha,kind,data,created) VALUES (?,'','learning_feedback',?,?)",
                                (job['id'], json.dumps(requirements), now()))
            if job['state'] == 'queued' and job['requirements'] != requirements:
                self.db.execute('UPDATE jobs SET requirements=?,updated=? WHERE id=?',
                                (requirements, now(), job['id']))
            return self.get(job['id'])

    def get(self, job):
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()

    def delivery_ownership(self, job):
        active = self.db.execute("SELECT 1 FROM evidence WHERE job=? AND kind='merge_maintenance' AND id>COALESCE((SELECT MAX(id) FROM evidence WHERE job=? AND kind='merge_released'),0)",
                                 (job['id'], job['id'])).fetchone()
        uncertain = self.db.execute("SELECT 1 FROM evidence WHERE job=? AND kind='merge_uncertain' AND id>COALESCE((SELECT MAX(id) FROM evidence WHERE job=? AND kind='merge_settled'),0)",
                                    (job['id'], job['id'])).fetchone()
        return {'active': bool(active or uncertain or job['state'] in
                                ('publishing', 'merge_pending', 'merge_updating')),
                'wait_reason': job['error'] or job['state']}

    def task_dependencies(self, job):
        """Resolve explicit Dependency lines by exact same-repository queue identity.

        Catalog-only identities remain the readiness catalog's responsibility.
        Never infer relationships from titles or numeric queue positions.
        """
        links = re.findall(r'^Dependency:[ \t]*(\S+)[ \t]*$', job['requirements'], re.M)
        dependencies = []
        for identity in dict.fromkeys(links):
            matches = self.db.execute(
                "SELECT * FROM jobs WHERE external_id=? AND repo=?",
                (identity, job['repo'])).fetchall()
            if len(matches) == 1:
                dependencies.append(matches[0])
        return dependencies

    def dependency_path(self, job, visiting=()):
        """Return reachable identities and fail closed on dependency cycles."""
        if job['id'] in visiting:
            raise ValueError('dependency cycle; reconcile prerequisite identities')
        reached = set()
        for dependency in self.task_dependencies(job):
            reached.add(dependency['id'])
            reached.update(self.dependency_path(dependency, visiting=(*visiting, job['id'])))
        return reached

    def task_dependency_blockers(self, job):
        try:
            self.dependency_path(job)
        except ValueError as error:
            return [str(error)]
        return [f"{dependency['external_id']}: waiting for prerequisite task {dependency['id']} "
                f"({dependency['state']})" for dependency in self.task_dependencies(job)
                if dependency['state'] != 'done']

    def prerequisite_may_pass(self, owner, job):
        # Only idle retained work may yield. No state, checkout, budget or
        # acceptance evidence is changed by this admission decision.
        if (owner['state'] not in ('blocked', 'queued')
                or self.delivery_ownership(owner)['active']
                or self.db.execute('SELECT 1 FROM capacity_claims WHERE job=? AND released IS NULL',
                                   (owner['id'],)).fetchone()):
            return False
        try:
            return job['id'] in self.dependency_path(owner)
        except ValueError:
            return False

    def has_coding_ownership(self, job):
        if (job['attempt'] or job['commit_sha'] or job['pr_url']
                or job['state'] in ('coding', 'qa', 'review', 'validated', 'publishing',
                                    'ci_pending', 'ci_failed', 'human_review', 'merge_pending', 'merge_updating')
                or self.db.execute("SELECT 1 FROM evidence WHERE job=? AND kind='coding_started'",
                                   (job['id'],)).fetchone()):
            return True
        return any(event.get('identity', [None])[0] == 'coding'
                   for event in self.timing.read(job['id'])['events'])

    def discard_holds_repository(self, job):
        if self.db.execute("SELECT 1 FROM capacity_claims WHERE job=? AND released IS NULL",
                           (job['id'],)).fetchone() or self.delivery_ownership(job)['active']:
            return True
        checkpoint = self.db.execute("SELECT id,data FROM evidence WHERE job=? AND kind='discard_checkpoint' ORDER BY id DESC LIMIT 1",
                                     (job['id'],)).fetchone()
        if not checkpoint:
            return True
        if not job['pr_url']:
            return json.loads(checkpoint['data'])['state'] in ('publishing', 'merge_pending', 'merge_updating')
        return not self.db.execute("SELECT 1 FROM evidence WHERE job=? AND kind='discard_merge_settled' AND id>? AND sha=?",
                                   (job['id'], checkpoint['id'], job['commit_sha'] or '')).fetchone()

    def repository_blocker(self, job):
        """Retained coding ownership, including legacy jobs and uncertain executors.

        Release is a recorded terminal outcome, never absence of a PR or a
        successful local gate. Evidence is retained after release.
        """
        for owner in self.db.execute(
                "SELECT * FROM jobs WHERE repo=? AND id!=? ORDER BY id",
                (job['repo'], job['id'])).fetchall():
            running = self.db.execute(
                "SELECT 1 FROM invocations WHERE job=? AND status='running'",
                (owner['id'],)).fetchone()
            uncertain = self.db.execute("""SELECT 1 FROM evidence WHERE job=?
                AND kind='merge_uncertain' AND id>COALESCE((SELECT MAX(id)
                FROM evidence WHERE job=? AND kind='merge_settled'),0)""",
                (owner['id'], owner['id'])).fetchone()
            if running or uncertain:
                return owner
            if owner['state'] == 'discarded':
                if self.discard_holds_repository(owner):
                    return owner
                continue
            if owner['state'] in ('done', 'cancelled'):
                continue
            if owner['state'] == 'review_wait':
                from .delayed_review import latest
                pending = latest(self, owner['id'])
                if (pending and pending['status'] == 'waiting' and pending.get('reconciled')
                        and not self.db.execute("SELECT 1 FROM evidence WHERE job=? AND kind='merge_maintenance' AND id>COALESCE((SELECT MAX(id) FROM evidence WHERE job=? AND kind='merge_released'),0)", (owner['id'], owner['id'])).fetchone()):
                    continue
            from .job_control import recovery_may_pass
            if self.has_coding_ownership(owner) and not self.prerequisite_may_pass(owner, job) and not recovery_may_pass(self, owner, job):
                return owner
        return None

    def claim(self, eligible=None, coding_limit=None, learning_bound=8):
        if type(learning_bound) is not int or not 1 <= learning_bound <= 1000:
            raise ValueError('Invalid learning fairness bound')
        self.db.execute("BEGIN IMMEDIATE")
        try:
            active = self.db.execute("SELECT 1 FROM jobs WHERE state IN ('coding','qa','publishing','merge_pending','merge_updating')").fetchone()
            if coding_limit is not None:
                active = self.db.execute("SELECT COUNT(*) FROM jobs WHERE state='coding'").fetchone()[0] >= coding_limit
            if active and coding_limit is not None:
                import time
                for waiting in self.db.execute("SELECT * FROM jobs WHERE state='queued'").fetchall():
                    if not self.repository_blocker(waiting) and (eligible is None or eligible(waiting)):
                        self.db.execute("INSERT INTO capacity_waits VALUES (?,'coding','stage capacity: coding',?) ON CONFLICT(job) DO UPDATE SET reason=excluded.reason",
                                        (waiting['id'], time.time()))
            row = None
            if not active:
                from .learning import scheduler_state
                candidates = [r for r in self.db.execute("SELECT * FROM jobs WHERE state='queued' AND NOT EXISTS (SELECT 1 FROM invocations WHERE job=jobs.id AND status='running') ORDER BY id")
                              if not self.repository_blocker(r) and (eligible is None or eligible(r))]
                learning = [r for r in candidates if r['external_id'].startswith('learning:')]
                product = [r for r in candidates if not r['external_id'].startswith('learning:')]
                due = scheduler_state(self)['product_claims'] >= learning_bound
                ordered = (learning or product) if due else (product or learning)
                from .job_control import latest
                urgent = [r for r in candidates
                          if (authorization := latest(self, r['id'], 'urgent_recovery'))
                          and authorization['requirements'] == r['requirements']
                          and authorization['external_id'] == r['external_id']]
                row = (urgent or ordered)[0] if (urgent or ordered) else None
            if row:
                from .learning import record_claim
                if learning:
                    record_claim(self, row['external_id'].startswith('learning:'))
                self.db.execute("UPDATE jobs SET state='coding',updated=? WHERE id=?", (now(), row['id']))
            if row:
                self.db.execute("INSERT INTO evidence(job,sha,kind,data,created) VALUES (?,'','coding_started','{}',?)",
                                (row['id'], now()))
                self.timing.observe(row['id'], 'coding', row['attempt'], row['commit_sha'])
            self.db.commit()
            return self.get(row['id']) if row else None
        except Exception:
            self.db.rollback()
            raise

    def update(self, job, **fields):
        allowed = {'state', 'attempt', 'commit_sha', 'pr_url', 'error', 'board_id', 'branch',
                   'title', 'requirements'}
        if not fields or not set(fields) <= allowed:
            raise ValueError("Unsupported job update")
        fields['updated'] = now()
        with self.write(job):
            current = self.get(job)
            ownership_changed = any(
                key in fields and fields[key] != current[key]
                for key in ('state', 'attempt', 'commit_sha', 'requirements', 'branch', 'pr_url'))
            self.db.execute("UPDATE jobs SET " + ','.join(k+'=?' for k in fields) + " WHERE id=?",
                            (*fields.values(), job))
            current = self.get(job)
            if current:
                self.timing.observe(job, current['state'], current['attempt'], current['commit_sha'])
            if not self.invocation and ownership_changed:
                # Invalidate ownership changes, including pause then restore state.
                # Metadata refreshes and idempotent control updates retain the claim.
                # Retain running ownership until the actual executor finishes.
                self.db.execute("UPDATE capacity_claims SET snapshot=? WHERE job=? AND released IS NULL",
                                ('invalidated:'+uuid.uuid4().hex, job))
                self.db.execute("UPDATE invocations SET snapshot=? WHERE job=? AND status='running'",
                                ('invalidated:'+uuid.uuid4().hex, job))

    def invocation_status(self, job):
        row = self.db.execute('SELECT * FROM invocations WHERE job=? ORDER BY created DESC LIMIT 1',
                              (job,)).fetchone()
        if not row: return None
        record = {key: row[key] for key in ('id', 'stage', 'candidate', 'status', 'updated')}
        try:
            snapshot = json.loads(row['snapshot'])
            record['current_stage'] = snapshot['state']
            record['current_candidate'] = snapshot['commit_sha']
        except (ValueError, KeyError):
            record['invalidated'] = True
        return record

    def requirements_identity(self, job):
        return hashlib.sha256(self.get(job)['requirements'].encode()).hexdigest()

    def evidence(self, job, sha, kind, data):
        # Acceptance is requirements-bound; operational snapshots (for example
        # coding profiles) must retain their original payload across restarts.
        if kind in ('author', 'qa', 'review'):
            data = {**data, 'requirements_identity': self.requirements_identity(job)}
        if kind == 'review':
            data['requirements_snapshot'] = self.get(job)['requirements']
        if kind in ('qa', 'review'):
            data = dict(data, requirements_digest=self.requirements_digest(job))
        with self.write(job):
            inserted = self.db.execute("INSERT INTO evidence(job,sha,kind,data,created) VALUES (?,?,?,?,?)",
                            (job, sha, kind, json.dumps(data), now()))
            current = self.get(job)
            if current:
                history = self.timing.read(job)
                contexts = history.setdefault('evidence_contexts', {})
                contexts[str(inserted.lastrowid)] = hashlib.sha256(current['requirements'].encode()).hexdigest()
                history['evidence_contexts'] = dict(list(contexts.items())[-128:])
                self.db.execute('INSERT OR REPLACE INTO phase_history VALUES (?,?)', (job, json.dumps(history)))

    def findings(self, job):
        """Append-only review records are the ledger; IDs survive process restarts."""
        findings = []
        for row in self.db.execute("SELECT * FROM evidence WHERE job=? AND kind IN ('review','review_invalid') ORDER BY id", (job,)):
            review = json.loads(row['data'])
            for index, finding in enumerate(review.get('blocking_findings', [])):
                findings.append({'id': f"{row['id']}:{index}", 'sha': row['sha'],
                    'requirements_identity': review.get('requirements_identity'),
                    'provider': review.get('provider'), 'model': review.get('model'),
                    'reviewer_family': review.get('reviewer_family'), 'finding': finding})
        return findings

    def previous_review(self, job):
        row = self.db.execute("""SELECT sha,data FROM evidence WHERE job=? AND kind='review'
            AND json_extract(data,'$.requirements_identity')=?
            AND json_extract(data,'$.provider') IS NOT NULL ORDER BY id DESC LIMIT 1""",
            (job,self.requirements_identity(job))).fetchone()
        return (row['sha'],json.loads(row['data'])) if row else (None, {})

    def review_context(self, job, sha):
        # Supply findings, never a previous approval/summary to copy.
        facts = []
        for row in self.db.execute("SELECT data FROM evidence WHERE job=? AND sha=? AND kind='qa' ORDER BY id", (job, sha)):
            data = json.loads(row['data'])
            if data.get('requirements_identity') == self.requirements_identity(job):
                facts.append(data)
        return {'candidate': sha, 'requirements_identity': self.requirements_identity(job),
                'findings': self.findings(job), 'independent_qa_facts': facts}

    def finding_blockers(self, job, sha, review):
        dispositions = review.get('dispositions', [])
        if not isinstance(dispositions, list):
            return ['Invalid finding dispositions']
        blockers = []
        for finding in self.findings(job):
            matches = [d for d in dispositions if isinstance(d, dict) and d.get('finding_id') == finding['id']]
            reason = 'unresolved dispute; independent source/test disposition required'
            if len(matches) == 1:
                d = matches[0]
                status = d.get('status')
                identities = (review.get('author_family'), review.get('reviewer_family'),
                              review.get('provider'), review.get('model'),
                              finding['reviewer_family'], finding['provider'], finding['model'])
                independent = (all(isinstance(value, str) and value.strip() for value in identities)
                    and review.get('reviewer_family') != review.get('author_family')
                    and review.get('model') and finding['model']
                    and (status == 'fixed with source/test evidence' and finding['sha'] != sha
                         or (review.get('reviewer_family'), review.get('model')) !=
                            (finding['reviewer_family'], finding['model'])))
                evidenced = (d.get('candidate_sha') == sha and
                    d.get('requirements_identity') == self.requirements_identity(job) and
                    isinstance(d.get('source_evidence'), str) and bool(d['source_evidence'].strip()) and
                    isinstance(d.get('test_evidence'), str) and bool(d['test_evidence'].strip()))
                valid_status = status in ('fixed with source/test evidence', 'source-demonstrated false positive')
                if status == 'fixed with source/test evidence' and finding['sha'] == sha:
                    valid_status = False
                # Metadata dispositions apply only to explicitly classified metadata findings.
                if status == 'stale metadata':
                    valid_status = isinstance(finding['finding'], dict) and finding['finding'].get('category') == 'metadata'
                if independent and evidenced and valid_status:
                    continue
                reason = 'invalid or conflicting disposition: ' + str(status)
            blockers.append(f"Finding {finding['id']}: {reason}")
        return blockers

    def usage(self, job, provider, model, data, seconds, phase="unknown", outcome="unknown"):
        provenance = data.get('author_provenance') if isinstance(data, dict) else None
        if provider == 'codex' and isinstance(provenance, dict):
            model = provenance.get('resolved_model') or provenance.get('requested_model') or model
        with self.db:
            self.db.execute("INSERT INTO usage(job,provider,model,data,seconds,created,phase,outcome) VALUES (?,?,?,?,?,?,?,?)",
                            (job, provider, model, json.dumps(data), seconds, now(), phase, outcome))

    def candidate_qa(self, job, sha):
        """Latest exact-candidate QA record in the same order used by acceptance."""
        row = self.db.execute(
            "SELECT data FROM evidence WHERE job=? AND sha=? AND kind='qa' ORDER BY id DESC LIMIT 1",
            (job, sha)).fetchone()
        if row is None:
            return 'missing', {}
        try:
            data = json.loads(row['data'])
        except (ValueError, TypeError):
            return 'malformed', {}
        if not isinstance(data, dict) or type(data.get('passed')) is not bool:
            return 'malformed', {}
        if data.get('sha') != sha:
            return 'mismatched', {}
        return ('passed' if data['passed'] else 'failed'), data

    def qa_summary(self, job, sha):
        outcome, data = self.candidate_qa(job, sha)
        # Explicit public vocabulary: never forward arbitrary operator commands,
        # host/image names, logs, paths or other private QA profile contents.
        public = {
            'suite': {'system', 'repository', 'astro'},
            'command': {'python -m unittest discover -s tests -v',
                        'python .kodi/qa.py',
                        'cmp package-lock.json /opt/astro/package-lock.json && cp -a /opt/astro/node_modules /workspace/node_modules && python .kodi/qa.py',
                        'python3 -m unittest discover -s tests -v',
                        'python -m pytest tests -q -p no:cacheprovider'},
            'environment': {'offline container'},
        }
        summary = dict(candidate_sha=sha, outcome=outcome)
        for key, allowed in public.items():
            value = data.get(key)
            summary[key] = value if isinstance(value, str) and value in allowed else 'unknown'
        for key in ('duration_seconds', 'test_count'):
            value = data.get(key)
            valid = (type(value) in (int, float) and 0 <= value < 1e12
                     and (key != 'test_count' or type(value) is int))
            summary[key] = value if valid else 'unknown'
        return summary
    def requirements_digest(self, job):
        return hashlib.sha256(self.get(job)['requirements'].encode()).hexdigest()

    def linked_failures(self, job):
        records = {}
        for row in self.db.execute("SELECT data FROM evidence WHERE job=0 AND kind='upstream_failure' ORDER BY id"):
            value = json.loads(row['data'])
            records[value['id']] = value
        return [value for value in records.values() if job in value['features']]

    def link_failure(self, job, identity, data):
        """Persist confirmed separate work and reciprocal links without changing feature scope.

        Resolution of the separate task cannot waive the original acceptance impact.
        This host-side API is not exposed to coding workers.
        """
        if not self.get(job) or not isinstance(identity, str) or not identity:
            raise ValueError('Existing feature and stable failure identity required')
        required = ('task', 'check', 'baseline_sha', 'candidate_sha', 'conditions',
                    'evidence', 'reason', 'actor')
        if data.get('confirmed_unrelated') is not True or not all(data.get(k) for k in required):
            raise ValueError('Confirmed unrelated failure requires linked work and comparable evidence')
        for key in ('baseline_sha', 'candidate_sha'):
            if not re.fullmatch(r'[0-9a-f]{40}', data[key]):
                raise ValueError('Exact baseline and candidate SHAs required')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            rows = self.db.execute("SELECT data FROM evidence WHERE job=0 AND kind='upstream_failure' ORDER BY id").fetchall()
            prior = next((json.loads(r['data']) for r in reversed(rows)
                          if json.loads(r['data'])['id'] == identity), None)
            if prior and prior['task'] != data['task']:
                raise ValueError('Stable failure identity cannot be relinked to replacement work')
            value = dict(data, id=identity, features=sorted(set((prior or {}).get('features', []) + [job])))
            if value != prior:
                self.db.execute('INSERT INTO evidence(job,sha,kind,data,created) VALUES (0,?,?,?,?)',
                                (data['candidate_sha'], 'upstream_failure', json.dumps(value), now()))
        return value

    def gate(self, job, sha):
        # Only coordinator-created independent records for this exact commit count.
        records = {}
        for row in self.db.execute("SELECT kind,data FROM evidence WHERE job=? AND sha=? ORDER BY id", (job,sha)):
            records[row['kind']] = json.loads(row['data'])
        digest = self.requirements_digest(job)
        for kind in ('qa', 'review'):
            if records.get(kind, {}).get('requirements_digest') != digest:
                return False
        if self.linked_failures(job):
            # No existing owner-authorized waiver mechanism exists here. Separate
            # tracking, task resolution or a worker-supplied flag cannot waive it.
            return False
        qa, review, author = (records.get(k, {}) for k in ('qa','review','author'))
        contract = self.delivery_contract(job)
        if contract and (rejection(contract, author) or review.get('delivery_met') is not True):
            return False
        current = self.requirements_identity(job)
        return (all(record.get('requirements_identity') == current for record in (qa, review, author))
                and not self.finding_blockers(job, sha, review)
                and qa.get('passed') is True and review.get('approved') is True
                and review.get('criteria_met') is True and review.get('simple') is True
                and review.get('author_family') != review.get('reviewer_family')
                and bool(review.get('author_family')) and bool(review.get('reviewer_family'))
                and not review.get('blocking_findings') and bool(author.get('test_steps')))

    def notify_once(self, event, deliver):
        if self.db.execute("SELECT 1 FROM notifications WHERE event=? AND delivered=1", (event,)).fetchone():
            return False
        deliver()
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO notifications(event,delivered) VALUES (?,1)",(event,))
        return True

    def reserve_finding_reconsideration(self, job):
        return self.reserve_recovery(job, "finding reconsideration", "job", 10)

    def reserve_recovery(self, job, action, candidate, limit):
        """Reserve before work so a restart cannot replenish the recovery budget."""
        with self.write(job):
            self.db.execute('INSERT OR IGNORE INTO recovery_attempts VALUES (?,?,?,0)',
                            (job, action, candidate))
            result = self.db.execute('UPDATE recovery_attempts SET attempts=attempts+1 '
                'WHERE job=? AND action=? AND candidate=? AND attempts<?',
                (job, action, candidate, limit))
            if not result.rowcount:
                raise RuntimeError('Automatic recovery budget exhausted: '+action)
            return self.db.execute('SELECT attempts FROM recovery_attempts '
                'WHERE job=? AND action=? AND candidate=?', (job, action, candidate)).fetchone()[0]
