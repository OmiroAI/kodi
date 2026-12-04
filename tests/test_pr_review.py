import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kodi import pr_review
from kodi.coordinator import Coordinator
from kodi.store import Store


class PrReviewTests(unittest.TestCase):
    def setUp(self):
        self.c = Coordinator.__new__(Coordinator)
        self.c.store = Store(':memory:')
        self.addCleanup(self.c.store.db.close)
        self.repo = 'Example/project'
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.c.config = {'state_dir':tmp.name,'repos': {'example': {'github_repo': self.repo}}}
        job = self.c.store.enqueue('issue', 'example', 'Fix retry', 'Private task')
        self.job = job['id']
        self.branch = self.c.job_branch(job)
        self.sha = 'a'*40
        self.url = 'https://github.com/Example/project/pull/1'
        self.checkout = Path('/checkout')
        self.pull = dict(state='OPEN',baseRefName='main',headRefName=self.branch,headRefOid=self.sha,
                         headRepository={'name':'project'},headRepositoryOwner={'login':'Example'},number=1)
        self.c.store.update(self.job,commit_sha=self.sha,state='qa')
        self.c.store.evidence(self.job,self.sha,'qa',dict(sha=self.sha,passed=True))

    def test_draft_then_commit_review_and_idempotent_retry(self):
        with patch('kodi.pr_review.github') as gh, patch('kodi.pr_review.git') as git:
            gh.remote_head.return_value=None
            gh.publish.return_value=self.url
            gh.pull.return_value=self.pull
            git.side_effect=[self.sha,'','',self.branch,'https://github.com/'+self.repo+'.git']
            job=pr_review.prepare(self.c,self.c.store.get(self.job),self.checkout,self.sha)
            self.assertEqual(job['pr_url'],self.url)
            self.assertIn('pending',gh.publish.call_args.args[-1])
            verdict=dict(approved=False,blocking_findings=['Private task: retry failure in src/example.py'])
            git.side_effect=None
            git.return_value='src/example.py'
            gh.api_pages.return_value=[]
            pr_review.comment(self.c,job,self.checkout,self.sha,verdict)
            payload=json.loads(gh.gh.call_args.kwargs['stdin'])
            self.assertEqual((payload['commit_id'],payload['event']),(self.sha,'COMMENT'))
            self.assertIn('src/example.py',payload['body'])
            self.assertNotIn('Private task',payload['body'])
            gh.api_pages.return_value=[[dict(body=payload['body'],commit_id=self.sha,user=dict(type='Bot'))]]
            pr_review.comment(self.c,job,self.checkout,self.sha,verdict)
            gh.gh.assert_called_once()

    def test_delivery_failure_only_retries_the_comment(self):
        self.c.config['state_dir']='/unused'
        verdict=json.dumps({'approved':False,'blocking_findings':['a regression']})
        self.c.store.evidence(self.job,self.sha,'review',json.loads(verdict))
        self.c.store.db.execute('INSERT INTO review_comments(job,sha,verdict) VALUES (?,?,?)',
                                (self.job,self.sha,verdict))
        self.c.store.db.commit()
        with patch('kodi.pr_review.comment',side_effect=[ConnectionError('offline'),None]) as publish:
            pr_review.deliver_pending(self.c)
            self.assertGreater(self.c.store.db.execute('SELECT next_try FROM review_comments').fetchone()[0],0)
            pr_review.deliver_pending(self.c)
            self.assertEqual(publish.call_count,1)
            self.c.store.db.execute('UPDATE review_comments SET next_try=0')
            pr_review.deliver_pending(self.c)
        self.assertEqual(self.c.store.db.execute('SELECT count(*) FROM review_comments').fetchone()[0],0)
        self.assertEqual(self.c.store.db.execute("SELECT count(*) FROM evidence WHERE kind='review'").fetchone()[0],1)

    def test_repair_recovers_after_remote_push_before_receipt(self):
        old='b'*40
        self.c.store.update(self.job,pr_url=self.url,branch=self.branch)
        self.c.store.evidence(self.job,old,'submission',dict(head=old))
        job=self.c.store.get(self.job)
        with patch('kodi.pr_review.github') as gh, patch('kodi.pr_review.git',side_effect=[self.sha,'','']*3):
            gh.pull.return_value=dict(self.pull,headRefOid='c'*40)
            with self.assertRaisesRegex(RuntimeError,'changed outside'):
                pr_review.prepare(self.c,job,self.checkout,self.sha)
            gh.refresh_pull.assert_not_called()
            gh.pull.return_value=dict(self.pull,headRefOid=old)
            gh.refresh_pull.side_effect=ConnectionError()
            with self.assertRaises(ConnectionError):
                pr_review.prepare(self.c,job,self.checkout,self.sha)
            gh.pull.return_value=self.pull
            pr_review.prepare(self.c,job,self.checkout,self.sha)
            gh.refresh_pull.assert_called_once()
            gh.gh.assert_called_once()
        row=self.c.store.db.execute("SELECT data FROM evidence WHERE kind='submission' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(json.loads(row[0])['head'],self.sha)

    def test_rebase_comments_require_known_head(self):
        self.c.store.update(self.job,pr_url=self.url,branch=self.branch)
        job=self.c.store.get(self.job)
        with patch('kodi.pr_review.github') as gh, patch('kodi.pr_review.git',return_value='file.py'):
            gh.pull.return_value=self.pull
            gh.api_pages.return_value=[]
            verdict=dict(approved=False,resolution_blockers=['unverified'])
            with self.assertRaisesRegex(RuntimeError,'PR changed'):
                pr_review.comment(self.c,job,self.checkout,'c'*40,verdict)
            for kind,data in [('merge_maintenance',{'expected_head':self.sha}),('submission',{'head':self.sha})]:
                self.c.store.evidence(self.job,self.sha,kind,data)
                pr_review.comment(self.c,job,self.checkout,'c'*40,verdict)
                self.assertIn('repos/Example/project/issues/1/comments',gh.gh.call_args.args)
                self.assertIn('verification',gh.gh.call_args.kwargs['stdin'])

    def test_permanent_comment_failure_is_retired(self):
        self.c.store.db.execute('INSERT INTO review_comments(job,sha,verdict) VALUES (?,?,?)',
                                (self.job,self.sha,'{}'))
        with patch('kodi.pr_review.comment',side_effect=ValueError('closed')):
            pr_review.deliver_pending(self.c)
        self.assertFalse(self.c.store.db.execute('SELECT 1 FROM review_comments').fetchone())
        self.assertTrue(self.c.store.db.execute("SELECT 1 FROM evidence WHERE kind='review_comment_undelivered'").fetchone())

    def test_fenced_job_cannot_publish_a_draft(self):
        from kodi.store import StaleClaim
        job=self.c.store.get(self.job)
        self.c.store.update(self.job,state='discarded')
        with patch('kodi.pr_review.github') as gh, self.assertRaises(StaleClaim):
            pr_review.prepare(self.c,job,self.checkout,self.sha)
        gh.publish.assert_not_called()
        gh.refresh_pull.assert_not_called()

    def test_pending_pause_prevents_publication(self):
        from kodi.job_control import Paused
        self.c.store.evidence(self.job,self.sha,'pause_request',{'reference':'operator'})
        with patch('kodi.pr_review.github') as gh, self.assertRaises(Paused):
            pr_review.prepare(self.c,self.c.store.get(self.job),self.checkout,self.sha)
        self.assertEqual(self.c.store.get(self.job)['state'],'paused')
        gh.publish.assert_not_called()
        gh.refresh_pull.assert_not_called()

    def test_outbox_and_verdict_commit_together(self):
        import sqlite3
        self.c.store.update(self.job,pr_url=self.url)
        job=self.c.store.get(self.job)
        verdict=dict(approved=True,criteria_met=True,simple=True,blocking_findings=[],summary='Checked')
        self.c.store.db.execute("CREATE TRIGGER fail_outbox BEFORE INSERT ON review_comments BEGIN SELECT raise(ABORT,'fixture'); END")
        with patch('kodi.coordinator.run_worker',return_value=(verdict,{},0)), patch.object(
                self.c.store,'finding_blockers',return_value=['Earlier finding unresolved']):
            with self.assertRaises(sqlite3.IntegrityError):
                self.c._review_provider(job,self.checkout,self.sha,'fixture','antigravity')
            self.assertFalse(self.c.store.db.execute("SELECT 1 FROM evidence WHERE kind='review'").fetchone())
            self.c.store.db.execute('DROP TRIGGER fail_outbox')
            self.c._review_provider(job,self.checkout,self.sha,'fixture','antigravity')
        queued=json.loads(self.c.store.db.execute('SELECT verdict FROM review_comments').fetchone()[0])
        self.assertFalse(queued['approved'])
        self.assertEqual(queued['resolution_blockers'],['Earlier finding unresolved'])

    def test_failed_qa_cannot_publish(self):
        self.c.store.evidence(self.job,self.sha,'qa',dict(sha=self.sha,passed=False))
        with patch('kodi.pr_review.github.authenticated',return_value=True), patch('kodi.pr_review.github.publish') as publish, self.assertRaisesRegex(RuntimeError,'passing QA'):
            pr_review.prepare(self.c,self.c.store.get(self.job),self.checkout,self.sha)
        publish.assert_not_called()
