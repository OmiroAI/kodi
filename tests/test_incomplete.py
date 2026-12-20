import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from kodi import incomplete
from kodi.clarification import Intake
from kodi.coordinator import Coordinator


class ResumeTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        c = self.c = Coordinator(dict(board_backend='native', state_dir=str(root),
                                      repos={'demo': {'github_repo':'Example/demo'}}))
        self.addCleanup(c.store.db.close)
        settings = c.config['board']
        task = c.board.create(settings, 'Fix', 'Fix it', 'demo')
        c.board.description(task['id'], 'Fix it\n\n---\nKodi status: Previous dependency')
        c.board.move(settings, task['id'], 'Blocked')
        job = c.store.enqueue('board:demo','demo','Fix','Fix it',task['id'],dispatch_stage='Ready')
        c.store.update(1, attempt=1, state='blocked', error='delivery_incomplete: verification')
        c.store.evidence(1,'','delivery_rejected',dict(contract=c.store.delivery_contract(1),
                         author_report=json.dumps(dict(delivery_status='incomplete'))))
        path = root/'jobs'/'1'/'checkout'
        path.mkdir(parents=True)
        def git(*args):
            subprocess.run(['git','-c','user.name=Tester','-c','user.email=test@example.org',
                            '-c','commit.gpgsign=false',*args], cwd=path,check=True,capture_output=True)
        git('init','-b','main')
        self.file = path/'example'
        self.file.write_text('original')
        git('add','example')
        git('commit','-m','baseline')
        git('checkout','-b','kodi/task-1')
        self.file.write_text('partial')
        self.digest = incomplete.preview(c,1)['digest']

    def timeout(self):
        self.c.store.update(1,error='timeout: technical failure')
        incomplete.failures.record(self.c.store,1,'author','1',incomplete.WorkerTimeout())

    def test_owner_slack_recovery_preserves_attempt_and_rejects_replay(self):
        from kodi.slack import Gateway
        from unittest.mock import Mock
        self.timeout()
        policy = dict(team='T', bot='B', approver='U', owner_alerts=True,
                      humans={'U':['demo']}, channels={}, read_apps=['app'])
        client=Mock()
        client.chat_postMessage.return_value=dict(channel='D1',ts='1')
        gateway=Gateway(self.c.config, policy, client)
        self.addCleanup(gateway.db.close)
        gateway.tick()
        event=dict(type='message', channel='D1', channel_type='im', user='U', ts='2',
                   thread_ts='1', text='Can you unblock #1?', client_msg_id='id')
        gateway.handle(dict(team_id='T',event=dict(event,app_id='app')), 'api')
        self.assertEqual(self.c.store.get(1)['state'],'blocked')
        gateway.handle(dict(team_id='T',event=event), 'owner')
        self.assertIn('queued from the retained edits',client.chat_postMessage.call_args.kwargs['text'])
        gateway.handle(dict(team_id='T',event=event), 'repeat')
        self.assertEqual(self.c.store.get(1)['state'],'queued')
        self.assertEqual(self.c.store.get(1)['attempt'],1)

    def test_extension_requires_author_timeout(self):
        self.c.store.update(1,error='timeout: technical failure')
        with self.assertRaises(ValueError):
            incomplete.preview(self.c,1)
        self.timeout()
        plan=incomplete.preview(self.c,1)
        self.assertEqual(plan['extension'], dict(attempt=2,seconds=1800))
        incomplete.resume(self.c,1,plan['digest'],'test','Compilation failed')
        self.assertIn('Compilation failed',incomplete.continuation(Intake(self.c),self.c.store.get(1))['feedback'])
        self.assertEqual(incomplete.continuation(Intake(self.c),self.c.store.get(1))['extension'],plan['extension'])
        self.assertIsNone(incomplete.extension(self.c,self.c.store.get(1)))

    def test_automatic_extension_requires_stopped_worker(self):
        self.timeout()
        self.c.store.update(1,state='coding')
        job=self.c.store.get(1)
        self.assertIsNone(incomplete.extend_running(self.c,Intake(self.c),job,False))
        self.assertEqual(incomplete.extend_running(self.c,Intake(self.c),job,True)['seconds'],1800)
        self.assertIsNone(incomplete.extend_running(self.c,Intake(self.c),job,True))

    def test_continue_once(self):
        incomplete.resume(self.c,1,self.digest,'toolchain restored')
        job = self.c.store.get(1)
        self.assertEqual((job['state'],job['attempt']),('queued',1))
        self.assertTrue(incomplete.continuation(Intake(self.c),job))
        with self.assertRaises(ValueError):
            incomplete.resume(self.c,1,self.digest,'repeat')
        self.file.write_text('replacement')
        with self.assertRaises(ValueError):
            incomplete.continuation(Intake(self.c),job)

    def test_changed_requirements(self):
        self.c.board.description(self.c.store.get(1)['board_id'], 'Changed requirements')
        with self.assertRaises(ValueError):
            incomplete.resume(self.c,1,self.digest,'old')

    def test_inspected_first_attempt_without_changes(self):
        self.file.write_text('original')
        self.c.store.evidence(1,'','delivery_rejected',dict(contract=self.c.store.delivery_contract(1),
            author_report=json.dumps(dict(delivery_status='not implemented'))))
        plan = incomplete.preview(self.c,1)
        self.assertTrue(plan['clean_start'])
        incomplete.resume(self.c,1,plan['digest'],'owner')
        self.assertIn('Implement',incomplete.continuation(Intake(self.c),self.c.store.get(1))['feedback'])
        self.file.write_text('changed')
        with self.assertRaises(ValueError):
            incomplete.continuation(Intake(self.c),self.c.store.get(1))
        self.assertFalse(incomplete.correctable(dict(delivery_status='not implemented',blocker='permission')))

    def test_stale_diff(self):
        self.file.write_text('another change')
        with self.assertRaises(ValueError):
            incomplete.resume(self.c,1,self.digest,'old')
        self.assertEqual(self.c.store.get(1)['state'],'blocked')

    def test_budget(self):
        self.c.config['max_attempts'] = 1
        with self.assertRaises(ValueError):
            incomplete.preview(self.c,1)
