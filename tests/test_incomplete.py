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

    def test_stale_diff(self):
        self.file.write_text('another change')
        with self.assertRaises(ValueError):
            incomplete.resume(self.c,1,self.digest,'old')
        self.assertEqual(self.c.store.get(1)['state'],'blocked')

    def test_budget(self):
        self.c.config['max_attempts'] = 1
        with self.assertRaises(ValueError):
            incomplete.preview(self.c,1)
