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

    def test_owner_can_continue_an_inspected_tracked_patch_and_follow_it(self):
        self.owner_recovery('queued from the inspected patch',1)

    def test_owner_slack_recovery_preserves_attempt_and_rejects_replay(self):
        self.timeout()
        self.owner_recovery('queued from the retained edits',1)

    def owner_recovery(self, message, attempt):
        from kodi.slack import Gateway
        from unittest.mock import Mock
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
        self.assertIn(message,client.chat_postMessage.call_args.kwargs['text'])
        self.assertEqual(gateway.db.execute('SELECT count(*) FROM watches').fetchone()[0],1)
        gateway.handle(dict(team_id='T',event=event), 'repeat')
        self.assertEqual(self.c.store.get(1)['state'],'queued')
        self.assertEqual(self.c.store.get(1)['attempt'],attempt)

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

    def test_stalled_legacy_session_requires_identical_edits_and_is_single_use(self):
        from kodi import agent
        from kodi.model_options import bind_author
        c=self.c
        c.config['max_attempts']=5
        bind_author(c.config,c.store,c.store.get(1))
        incomplete.resume(c,1,incomplete.preview(c,1)['digest'],'owner')
        def stall(attempt):
            c.board.move(c.config['board'],c.store.get(1)['board_id'],'Blocked')
            c.store.update(1,state='blocked',attempt=attempt,error='delivery_incomplete: partial')
            incomplete.failures.record(c.store,1,'author',str(attempt),incomplete.failures.DeliveryFailure(),completed=True)
            c.store.evidence(1,'','delivery_rejected',dict(contract=c.store.delivery_contract(1),
                             author_report=json.dumps(dict(delivery_status='incomplete'))))
            before=agent.edits(self.file.parent,incomplete.git)[0]
            agent.checkpoint(c.store,c.store.get(1),self.file.parent,incomplete.git,5,require_change_from=before)
        stall(2)
        plan=incomplete.preview(c,1)
        self.assertTrue(plan['adopt'])
        self.file.write_text('changed')
        with self.assertRaises(ValueError):
            incomplete.resume(c,1,plan['digest'],'owner')
        self.file.write_text('partial')
        self.owner_recovery('first persistent coding session',2)
        stall(3)
        with self.assertRaises(ValueError):
            incomplete.preview(c,1)

    def test_legacy_no_change_after_continue_uses_previous_verified_patch_once(self):
        from kodi import agent
        from kodi.model_options import bind_author
        c=self.c
        c.config['max_attempts']=10
        c.store.update(1,attempt=5)
        bind_author(c.config,c.store,c.store.get(1))
        incomplete.resume(c,1,incomplete.preview(c,1)['digest'],'owner')
        c.store.update(1,state='coding',attempt=6)
        turn=agent.checkpoint(c.store,c.store.get(1),self.file.parent,incomplete.git,10)
        self.assertEqual(turn['outcome'],'continue')
        c.board.move(c.config['board'],c.store.get(1)['board_id'],'Blocked')
        c.store.update(1,state='blocked',attempt=7,error='delivery_incomplete: unfinished')
        report=dict(summary='Retained tests passed',no_change=True,no_change_reason='Feature incomplete',
                    delivery_status='incomplete',acceptance_evidence=[],test_steps=['Run checks'],
                    behavioral_evidence=['Offline build passed'])
        def reject(**fields):
            c.store.evidence(1,'','delivery_rejected',dict(contract=c.store.delivery_contract(1),
                             author_report=json.dumps(dict(report,**fields))))
        reject()
        with self.assertRaises(ValueError):
            incomplete.preview(c,1)
        incomplete.failures.record(c.store,1,'author','7',incomplete.failures.DeliveryFailure(),completed=True)
        for field in ('permission_request','blocker','needs_input','question','status'):
            reject(**{field:'stop'})
            with self.assertRaises(ValueError):
                incomplete.preview(c,1)
        reject()
        self.assertFalse(incomplete.correctable(report))
        plan=incomplete.preview(c,1)
        self.assertTrue(plan['adopt'])
        self.file.write_text('different')
        with self.assertRaises(ValueError):
            incomplete.resume(c,1,plan['digest'],'owner')
        self.file.write_text('partial')
        c.store.update(1,attempt=8)
        incomplete.failures.record(c.store,1,'author','8',incomplete.failures.DeliveryFailure(),completed=True)
        with self.assertRaises(ValueError):
            incomplete.preview(c,1)
        c.store.update(1,attempt=7)
        self.owner_recovery('first persistent coding session',7)
        self.assertTrue(incomplete.continuation(Intake(c),c.store.get(1)))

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

    def second_rejection(self, **fields):
        self.file.write_text('original')
        store = self.c.store
        report = dict(contract=store.delivery_contract(1),
                      author_report=json.dumps(dict(delivery_status='not implemented')))
        store.evidence(1,'','delivery_rejected',report)
        incomplete.resume(self.c,1,incomplete.preview(self.c,1)['digest'],'owner','First diagnosis')
        self.c.board.move(self.c.config['board'],store.get(1)['board_id'],'Blocked')
        store.update(1,state='blocked',attempt=2,error='delivery_incomplete: no implementation')
        incomplete.failures.record(store,1,'author','2',incomplete.failures.DeliveryFailure(),completed=True)
        report['author_report'] = json.dumps(dict(delivery_status='blocked',**fields))
        store.evidence(1,'','delivery_rejected',report)

    def test_guided_clean_retry_requires_new_diagnosis_and_is_single_use(self):
        self.second_rejection()
        plan = incomplete.preview(self.c,1)
        self.assertTrue(plan['guided'])
        for note in ('', '  FIRST   diagnosis '):
            with self.assertRaises(ValueError):
                incomplete.resume(self.c,1,plan['digest'],'owner',note)
        incomplete.resume(self.c,1,plan['digest'],'owner','Verified a smaller implementation path')
        job = self.c.store.get(1)
        self.assertEqual((job['state'],job['attempt']),('queued',2))
        self.assertIn('smaller implementation',incomplete.continuation(Intake(self.c),job)['feedback'])
        self.c.store.update(1,state='blocked',attempt=3,error='delivery_incomplete: again')
        self.c.config['max_attempts']=5
        incomplete.failures.record(self.c.store,1,'author','3',incomplete.failures.DeliveryFailure(),completed=True)
        self.c.store.evidence(1,'','delivery_rejected',dict(contract=self.c.store.delivery_contract(1),
                              author_report=json.dumps(dict(delivery_status='blocked'))))
        with self.assertRaises(ValueError):
            incomplete.preview(self.c,1)

    def test_clean_recovery_with_later_partial_work_reenters_only_once(self):
        self.second_rejection()
        c=self.c
        c.config['max_attempts']=6
        incomplete.resume(c,1,incomplete.preview(c,1)['digest'],'owner','Try a focused implementation')
        c.board.move(c.config['board'],c.store.get(1)['board_id'],'Blocked')
        self.file.write_text('regression test')
        def reject(attempt):
            c.store.update(1,state='blocked',attempt=attempt,error='delivery_incomplete: partial')
            incomplete.failures.record(c.store,1,'author',str(attempt),incomplete.failures.DeliveryFailure(),completed=True)
            c.store.evidence(1,'','delivery_rejected',dict(contract=c.store.delivery_contract(1),
                             author_report=json.dumps(dict(delivery_status='incomplete'))))
        reject(4)
        plan=incomplete.preview(c,1)
        self.assertFalse(plan['clean_start'])
        self.file.write_text('other')
        with self.assertRaises(ValueError):
            incomplete.resume(c,1,plan['digest'],'owner')
        self.file.write_text('regression test')
        incomplete.resume(c,1,plan['digest'],'owner')
        self.assertTrue(incomplete.continuation(Intake(c),c.store.get(1)))
        reject(5)
        with self.assertRaises(ValueError):
            incomplete.preview(c,1)

    def test_bare_block_requires_evidence_and_no_stop_fields(self):
        report=dict(delivery_status='blocked',behavioral_evidence=['New test passed'])
        self.assertTrue(incomplete.partial_block(report))
        for key in ('blocker','permission_request','needs_input','question','status','unknown_stop'):
            self.assertFalse(incomplete.partial_block(dict(report,**{key:'stop'})))
        self.assertFalse(incomplete.partial_block(dict(report,behavioral_evidence=[])))

    def test_old_partial_report_requires_changed_patch_and_current_inspection(self):
        c=self.c
        c.config['max_attempts']=6
        incomplete.resume(c,1,self.digest,'owner')
        def reject(attempt):
            c.board.move(c.config['board'],c.store.get(1)['board_id'],'Blocked')
            c.store.update(1,state='blocked',attempt=attempt,error='delivery_incomplete: partial')
            incomplete.failures.record(c.store,1,'author',str(attempt),incomplete.failures.DeliveryFailure(),completed=True)
            c.store.evidence(1,'','delivery_rejected',dict(contract=c.store.delivery_contract(1),
                         author_report=json.dumps(dict(delivery_status='blocked',behavioral_evidence=['Test passed']))))
        reject(2)
        with self.assertRaises(ValueError):
            incomplete.preview(c,1)
        self.file.write_text('test coverage')
        plan=incomplete.preview(c,1)
        self.assertTrue(plan['partial'])
        self.file.write_text('other')
        with self.assertRaises(ValueError):
            incomplete.resume(c,1,plan['digest'],'owner')
        self.file.write_text('test coverage')
        incomplete.resume(c,1,plan['digest'],'owner')
        self.assertTrue(incomplete.continuation(Intake(c),c.store.get(1)))
        self.file.write_text('new edit')
        reject(3)
        with self.assertRaises(ValueError):
            incomplete.preview(c,1)

    def test_guidance_cannot_replace_permission_or_clarification(self):
        self.second_rejection(permission_request=True)
        with self.assertRaises(ValueError):
            incomplete.preview(self.c,1)

    def test_guidance_refuses_checkout_drift(self):
        self.second_rejection()
        self.file.write_text('retained work')
        with self.assertRaises(ValueError):
            incomplete.preview(self.c,1)

    def test_stale_diff(self):
        self.file.write_text('another change')
        with self.assertRaises(ValueError):
            incomplete.resume(self.c,1,self.digest,'old')
        self.assertEqual(self.c.store.get(1)['state'],'blocked')

    def test_budget(self):
        self.c.config['max_attempts'] = 1
        with self.assertRaises(ValueError):
            incomplete.preview(self.c,1)

    def test_gemini_recovery_keeps_recorded_provider(self):
        from kodi.model_options import bind_author
        c = self.c
        job = c.store.get(1)
        c.config['repos']['demo']['coding_provider'] = 'antigravity'
        bind_author(c.config,c.store,dict(job, attempt=0))
        with self.assertRaises(ValueError):
            incomplete.recovery_profile(c,job)
        pin = dict(model='gemini-4-neon-high')
        c.config['top_coding_profiles'] = dict(antigravity=pin)
        self.assertEqual(incomplete.recovery_profile(c,job),pin)
        c.config['repos']['demo']['coding_provider'] = 'codex'
        with self.assertRaises(ValueError):
            incomplete.recovery_profile(c,job)

    def test_exhausted_upgrade_scoped_to_ticket_and_reviewed_files(self):
        from kodi import agent
        from kodi.model_options import bind_author
        c = self.c
        c.config.update(max_attempts=10, coding_routing=dict(mode='active', profiles={
            name:dict(model='gpt-6.1-'+name.lower(), effort='medium')
            for name in ('Sol','Terra','Luna')}))
        bind_author(c.config,c.store,c.store.get(1))
        c.board.move(c.config['board'],c.store.get(1)['board_id'],'Blocked')
        c.store.update(1,state='blocked',attempt=10,error='delivery_incomplete: unfinished')
        c.store.evidence(1,'','delivery_rejected',dict(contract=c.store.delivery_contract(1),
                         author_report=json.dumps(dict(delivery_status='incomplete'))))
        incomplete.failures.record(c.store,1,'author','10',incomplete.failures.DeliveryFailure(),completed=True)
        new = self.file.parent/' new'
        new.write_text('A')
        job = c.store.get(1)
        before = agent.edits(new.parent,incomplete.git)[0]
        new.write_text('B')
        self.assertNotEqual(before,agent.edits(new.parent,incomplete.git)[0])
        agent.checkpoint(c.store,job,new.parent,incomplete.git,10)
        for turns in (0,6,-1):
            with self.assertRaises(ValueError):
                incomplete.preview(c,1,extra_turns=turns)
        c.config['repos']['demo']['superprivate'] = True
        with self.assertRaises(ValueError):
            incomplete.preview(c,1,extra_turns=5)
        c.config['repos']['demo']['superprivate'] = False
        plan = incomplete.preview(c,1,extra_turns=5)
        with self.assertRaises(ValueError):
            incomplete.resume(c,1,plan['digest'],'owner',extra_turns=4)
        incomplete.resume(c,1,plan['digest'],'owner',extra_turns=5)
        self.assertEqual(incomplete.attempt_limit(c.config,c.store,1),15)
        self.assertEqual(incomplete.attempt_limit(c.config,c.store,2),10)
        self.assertEqual(incomplete.continuation(Intake(c),c.store.get(1))['route']['profile'],
                         dict(model='gpt-6.1-sol',effort='medium'))
        new.write_text('C')
        with self.assertRaises(ValueError):
            incomplete.continuation(Intake(c),c.store.get(1))
        new.write_text('B')
        c.store.update(1,state='blocked',error='delivery_incomplete: unfinished')
        with self.assertRaises(ValueError):
            incomplete.preview(c,1,extra_turns=5)
