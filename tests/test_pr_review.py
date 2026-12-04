import json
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
        self.c.config = {'repos': {'example': {'github_repo': self.repo}}}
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

    def test_failed_qa_cannot_publish(self):
        self.c.store.evidence(self.job,self.sha,'qa',dict(sha=self.sha,passed=False))
        with patch('kodi.pr_review.github.publish') as publish, self.assertRaises(RuntimeError):
            pr_review.prepare(self.c,self.c.store.get(self.job),self.checkout,self.sha)
        publish.assert_not_called()
