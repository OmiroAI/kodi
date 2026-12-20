import tempfile
import unittest
from unittest.mock import Mock, patch

from kodi import review_status
from kodi.coordinator import Coordinator
from kodi.slack import Gateway


class ReviewStatusTests(unittest.TestCase):
    def setUp(self):
        root=self.enterContext(tempfile.TemporaryDirectory())
        config=dict(state_dir=root,board_backend='native',repos={'demo':dict(github_repo='Example/demo',enabled=True)})
        c=self.c=Coordinator(config)
        self.addCleanup(c.store.db.close)
        task=c.board.create(config['board'],'Feature','Implement','example')
        c.board.move(config['board'],task['id'],'Blocked')
        c.store.enqueue('board:example','demo','Feature','Implement',task['id'])
        sha='a'*40
        url='https://github.com/Example/demo/pull/2'
        c.store.update(1,state='blocked',commit_sha=sha,pr_url=url,error='unknown: private')
        for kind, data in (
            ('author',dict(test_steps=['Check'])),('qa',dict(passed=True)),
            ('review',dict(approved=True,criteria_met=True,simple=True,author_family='one',reviewer_family='two')),
            ('approval_candidate',dict(identity=[url,sha,'base',c.store.requirements_digest(1)],approved=False)),
            ('failure:coordinator',dict(reason='private'))):
            c.store.evidence(1,sha,kind,data)
        self.client=Mock()
        self.client.chat_postMessage.return_value=dict(channel='D1',ts='10')
        self.gateway=Gateway(config,dict(team='T',bot='B',approver='U',owner_alerts=True,
                            humans={'U':['demo']},channels={}),self.client)
        self.addCleanup(self.gateway.db.close)
        self.gateway.tick()
        self.pr=dict(state='OPEN',headRefOid=sha,isDraft=False,autoMergeRequest=None,reviewDecision='REVIEW_REQUIRED')

    def test_alert_and_owner_revalidation(self):
        message=self.client.chat_postMessage.call_args.kwargs['text']
        self.assertIn('Independent QA',message)
        self.assertIn('last recorded',message)
        self.assertNotIn('private',message)
        event=dict(type='message',channel='D1',channel_type='im',user='U',ts='11',
                   thread_ts='10',text='Unblock please',client_msg_id='id')
        with patch.object(Coordinator,'approval_candidate',return_value=('base',False)), \
                patch('kodi.github.pull',return_value=self.pr), patch('kodi.github.auto_merge') as merge:
            self.gateway.handle(dict(team_id='T',event=event),'event')
            self.assertEqual(self.c.store.get(1)['state'],'human_review')
            merge.assert_not_called()

    def test_cannot_resume_changed_or_armed_pr(self):
        job=self.c.store.get(1)
        for change in (dict(autoMergeRequest={}),dict(headRefOid='changed'),dict(reviewDecision='APPROVED')):
            with patch.object(Coordinator,'approval_candidate',return_value=('base',False)), \
                    patch('kodi.github.pull',return_value=dict(self.pr,**change)):
                self.assertFalse(review_status.restore(self.c,job,'event'))
        self.c.store.evidence(1,job['commit_sha'],'merge_uncertain',dict(operation='merge'))
        self.assertFalse(review_status.restore(self.c,job,'event'))
        self.assertEqual(self.c.store.get(1)['state'],'blocked')
