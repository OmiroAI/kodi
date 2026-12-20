import os
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kodi.conversation import exchange, FIELDS
from kodi.slack import Gateway, admit, scope, coordinator, validate_access
from kodi.report import changes


class SlackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = dict(state_dir=tmp.name,board_backend='native',repos={
            'demo':dict(github_repo='example/demo',reviewers=['reviewer'])})
        self.p = dict(team='T',app='A',bot='U0',approver='U1',github_approver='reviewer',
            humans={'U1':['demo']},channels={'C':dict(members=['U0','U1','U2'],repos=['demo'])},
            peers={'U2':dict(bot='B',app='P',channels=['C'])})
        self.client = Mock()
        self.client.conversations_info.return_value={'channel':{'is_member':True}}
        self.client.conversations_members.return_value={'members':['U0','U1','U2']}
        self.client.chat_postMessage.return_value={'ts':'123'}
        self.client.chat_update.return_value={'ts':'123'}
        self.g = Gateway(self.config,self.p,self.client)
        self.addCleanup(self.g.db.close)
        self.e = dict(type='message',ts='1',channel='C',text='<@U0> fix demo',user='U1',client_msg_id='abc')
        self.body = dict(team_id='T',event=self.e)
        self.plan = dict.fromkeys(FIELDS,'')
        self.plan.update(action='start',repo='demo',title='Repair',requirements='Fix demo',reply='Checking')

    def live_channel(self):
        self.p['channels']['C'] = dict(membership='live', repos=['demo'])
        self.e['user'] = 'U3'
        self.client.users_info.return_value = {
            'user': dict(id='U3', team_id='T', deleted=False, is_bot=False)}
        self.client.conversations_members.return_value = {'members': ['U0', 'U3']}

    @patch('kodi.slack.conversation.ask')
    def test_channel_invite_removal_and_reporting(self, ask):
        self.live_channel()
        ask.return_value = ('session', self.plan)
        self.g.handle(self.body, 'first')
        self.assertEqual(len(self.g.tasks(['demo'])), 1)
        self.g.tick()
        self.assertTrue(self.client.chat_postMessage.called)
        self.client.reset_mock()
        self.client.conversations_members.return_value = {'members': ['U0']}
        self.e.update(thread_ts='1', ts='2', text='fix demo')
        with self.assertRaises(PermissionError):
            self.g.handle(self.body, 'second')
        self.assertEqual(ask.call_count, 1)
        with coordinator(self.config) as c:
            c.sync()
        self.g.tick()
        self.client.chat_update.assert_not_called()
        self.client.chat_postMessage.assert_not_called()

    @patch('kodi.slack.conversation.ask')
    def test_removal_during_turn_blocks_dispatch(self, ask):
        self.live_channel()
        self.client.conversations_members.side_effect = [
            {'members': ['U0'], 'response_metadata': {'next_cursor': 'next'}},
            {'members': ['U3']}, {'members': ['U0']}]
        ask.return_value = ('session', self.plan)
        with self.assertRaises(PermissionError):
            self.g.handle(self.body, 'first')
        ask.assert_called_once()
        self.assertFalse(self.g.tasks(['demo']))
        self.client.chat_postMessage.assert_not_called()

    def test_membership_does_not_grant_other_permissions(self):
        self.live_channel()
        self.p['read_apps'] = ['API']
        for change in [dict(channel='D1', channel_type='im'), dict(channel='other'),
                       dict(app_id='API'), dict(bot_id='B'), dict(text='hello')]:
            self.assertIsNone(admit(self.p, dict(self.body, event=dict(self.e, **change)), False))
        with self.assertRaises(PermissionError):
            self.g.approve({'user': {'id': 'U3'}})
        for change in [dict(is_bot=True), dict(deleted=True), dict(team_id='other'),
                       dict(is_app_user=True), dict(id='U4')]:
            with patch.dict(self.client.users_info.return_value['user'], change):
                with self.assertRaises(PermissionError):
                    scope(self.client, self.p, 'C', 'U3')
        for flag in ['is_shared', 'is_ext_shared', 'is_archived', 'is_pending_ext_shared']:
            with patch.dict(self.client.conversations_info.return_value['channel'], {flag: True}):
                with self.assertRaises(PermissionError):
                    scope(self.client, self.p, 'C', 'U3')

    def test_inference_login_does_not_set_slack_permissions(self):
        self.p.update(chatgpt_home='dedicated', read_apps=['API'])
        self.p['humans']['U4'] = ['demo']
        validate_access(self.p)
        self.e['user'] = 'U3'
        self.assertIsNone(admit(self.p, self.body, False))
        self.live_channel()
        validate_access(self.p)
        self.assertEqual(admit(self.p, self.body, False), 'human')
        self.assertEqual(scope(self.client, self.p, 'C', 'U3'), ['demo'])
        self.e.update(channel='other')
        self.assertIsNone(admit(self.p, self.body, False))
        self.e.update(channel='C', user='U1', app_id='API')
        self.assertEqual(admit(self.p, self.body, False), 'api')
        with self.assertRaises(PermissionError):
            self.g.apply(self.plan, {}, ['demo'], 'event', 'api', 'fix demo')
        self.p['channels']['C']['members'] = ['U3']
        with self.assertRaises(ValueError):
            validate_access(self.p)
        self.live_channel()
        self.p['humans']['U2'] = ['demo']
        with self.assertRaises(PermissionError):
            validate_access(self.p)

    def test_no_ambient_or_forged_calls(self):
        for change in [dict(text='hi'),dict(user='U0'),dict(user='U3'),dict(bot_id='B'),
                       dict(app_id='A'),dict(edited=True),dict(subtype='message_changed')]:
            self.assertIsNone(admit(self.p,dict(self.body,event=dict(self.e,**change)),False))
        self.e.update(user='U2',app_id='P',bot_id='B')
        self.assertEqual(admit(self.p,self.body,False),'agent')
        self.e.update(app_id='wrong')
        self.assertIsNone(admit(self.p,self.body,False))
        self.client.conversations_members.return_value={'members':['U1','stranger']}
        with self.assertRaises(PermissionError):
            scope(self.client,self.p,'C','U1')

    @patch('kodi.slack.conversation.ask')
    def test_continuation_and_reporting(self,ask):
        ask.return_value=('session',self.plan)
        self.g.handle(self.body,'first')
        self.e.update(thread_ts='1',ts='2',text='fix demo')
        self.g.handle(self.body,'second')
        self.assertEqual(ask.call_args.args[3],'session')
        self.assertEqual(len(self.g.tasks(['demo'])),1)
        self.g.tick()
        self.g.tick()
        self.client.chat_update.assert_not_called()
        with coordinator(self.config) as c:
            c.sync()
        self.g.tick()
        self.client.chat_update.assert_called_once()
        self.e.update(thread_ts='3',ts='4',text='hello')
        self.g.handle(self.body,'third')
        self.assertEqual(ask.call_count,2)
        self.p['status_export']=dict(path=str(Path(self.config['state_dir'])/'export'),repos=[])
        self.g.tick()
        self.assertEqual(json.loads(Path(self.p['status_export']['path']).read_text())['tasks'],[])

    @patch('kodi.slack.conversation.ask')
    def test_dashboard_links_follow_draft_to_job(self, ask):
        self.g.config['public_url'] = 'https://board.test'
        ask.return_value = ('session', self.plan)
        self.g.handle(self.body, 'initial')
        task, = self.g.tasks(['demo']).values()
        url = 'https://board.test#ticket=' + task['id']
        posted = self.client.chat_postMessage.call_args.kwargs
        self.assertIn('<'+url+'|D-', posted['text'])
        self.assertTrue(posted['mrkdwn'])
        with coordinator(self.config) as c:
            c.sync()
        task, = self.g.tasks(['demo']).values()
        ref = '#' + str(task['job']['id'])
        self.e.update(text='<@U0> status '+ref, ts='2')
        self.g.handle(self.body, 'lookup')
        self.assertIn('<'+url+'|'+ref+'>', self.client.chat_postMessage.call_args.kwargs['text'])
        ask.assert_called_once()

    @patch('kodi.slack.conversation.ask')
    def test_general_status_without_a_ticket_is_read_only(self, ask):
        self.p['read_apps'] = ['API']
        self.e.update(text='<@U0> What was completed this week?')
        ask.return_value = ('session', dict(self.plan,action='status',ticket='',reply='*Done* — none'))
        for actor in ['native', 'api']:
            if actor == 'api':
                self.e.update(app_id='API', ts='2')
            self.g.handle(self.body, actor)
            self.assertEqual(self.client.chat_postMessage.call_args.kwargs['text'], '*Done* — none')
        self.assertEqual(self.client.chat_postMessage.call_count, 2)
        self.assertFalse(self.g.tasks(['demo']))
        self.assertIsNone(self.g.db.execute('SELECT 1 FROM watches').fetchone())
        with self.assertRaises(PermissionError):
            self.g.apply(dict(self.plan,action='status',ticket='outside'),{},['demo'],'3','api','status')
        with self.assertRaises(PermissionError):
            self.g.apply(dict(self.plan,action='start',ticket=''),{},['demo'],'4','api','start demo')

    @patch('kodi.slack.conversation.ask')
    def test_inspect_dependencies_then_report_from_same_session(self, ask):
        from kodi import agent
        with coordinator(self.config) as c:
            def enqueue(title):
                task = self.g.dashboard.mutate('/api/tasks',dict(title=title,repo='demo',description='Scope'))
                return task['id'], c.store.enqueue(title,'demo',title,'Scope',task['id'])['id']
            first, job = enqueue('First')
            second, _ = enqueue('Second')
            c.store.update(job,state='blocked',attempt=3,error='delivery_incomplete: private diagnostics')
            c.store.evidence(job,'','engineering_turn',dict(scope=agent.scope(c.store.get(job)),
                attempt=3,limit=3,outcome='budget',edits=True))
        self.e['text']='<@U0> Why is Second waiting?'
        ask.side_effect = [('thread',dict(self.plan,action='inspect',ticket=ticket))
                           for ticket in (second,first)] + [
            ('thread',dict(self.plan,action='status',ticket=second,reply='Waiting on First'))]
        self.g.handle(self.body,'lookup')
        self.assertEqual(ask.call_count,3)
        second_call, third_call = ask.call_args_list[1:]
        self.assertEqual(second_call.args[3],'thread')
        self.assertEqual(json.loads(second_call.args[4])['engine_observation']['waiting_for'],'#'+str(job))
        facts = json.loads(third_call.args[4])['engine_observation']
        self.assertEqual(facts['last_checkpoint']['outcome'],'budget')
        self.assertIn('budget exhausted',facts['blocker'])
        self.assertNotIn('private diagnostics',third_call.args[4])
        self.client.chat_postMessage.assert_called_once()
        self.assertIn('Waiting on First',self.client.chat_postMessage.call_args.kwargs['text'])

    @patch('kodi.slack.conversation.ask')
    def test_inspection_is_bounded_and_not_authority(self, ask):
        t = self.g.dashboard.mutate('/api/tasks',dict(title='Task',repo='demo',description='Check'))
        self.e['text']='<@U0> Investigate'
        inspect = dict(self.plan,action='inspect',ticket=t['id'])
        ask.return_value = ('thread',inspect)
        self.g.handle(self.body,'loop')
        self.assertEqual(ask.call_count,2)
        self.assertIn('limit reached',self.client.chat_postMessage.call_args.kwargs['text'])
        ask.return_value = ('thread',dict(inspect,ticket='foreign'))
        with self.assertRaises(PermissionError):
            self.g.handle(self.body,'scope')
        ask.side_effect = [('thread',inspect),('thread',dict(self.plan,ticket=t['id']))]
        with self.assertRaises(ValueError):
            self.g.handle(self.body,'injection')
        self.assertEqual(self.g.tasks(['demo'])[t['id']]['stage'],'Backlog')

    @patch('kodi.slack.conversation.ask')
    def test_receipt_uses_observed_stage_and_no_speculative_reply(self, ask):
        ask.return_value = ('thread',dict(self.plan,reply='Already deployed'))
        self.g.handle(self.body,'new')
        text=self.client.chat_postMessage.call_args.kwargs['text']
        self.assertNotIn('Already deployed',text)
        self.assertIn('Ready',text)
        self.assertIn('Repair',text)

    @patch('kodi.slack.conversation.ask')
    def test_membership_checked_before_returning_engine_observations(self,ask):
        self.live_channel()
        t = self.g.dashboard.mutate('/api/tasks',dict(title='Task',repo='demo',description='Check'))
        ask.return_value=('thread',dict(self.plan,action='inspect',ticket=t['id']))
        self.client.conversations_members.side_effect=[{'members':['U0','U3']},{'members':['U0']}]
        with self.assertRaises(PermissionError):
            self.g.handle(self.body,'removed')
        ask.assert_called_once()
        self.client.chat_postMessage.assert_not_called()

    @patch('kodi.slack.conversation.ask')
    def test_explicit_reference_after_inspection_can_start_one_draft(self,ask):
        from kodi.slack_context import reference
        t = self.g.dashboard.mutate('/api/tasks',dict(title='Task',repo='demo',description='Check'))
        ref = reference(self.g.tasks(['demo'])[t['id']])
        self.e['text']='<@U0> start '+ref
        ask.side_effect=[('thread',dict(self.plan,action=action,ticket=t['id'])) for action in ('inspect','start')]
        self.g.handle(self.body,'start')
        self.assertEqual(self.g.tasks(['demo'])[t['id']]['stage'],'Ready')
        self.assertEqual(ask.call_count,2)
        self.assertIn('Ready',self.client.chat_postMessage.call_args.kwargs['text'])

    @patch('kodi.slack.slack_alerts.recover')
    @patch('kodi.slack.conversation.ask')
    def test_retry_in_active_owner_watch_only(self,ask,recover):
        ask.return_value=('thread',self.plan)
        self.g.handle(self.body,'new')
        self.e.update(ts='2',thread_ts='1',text='retry it')
        recover.return_value='No retry was started.'
        self.g.handle(self.body,'owner')
        recover.assert_called_once()
        self.g.db.execute("UPDATE watches SET actor='other'")
        self.g.handle(self.body,'another')
        recover.assert_called_once()
        self.assertIn('Specify one ticket',self.client.chat_postMessage.call_args.kwargs['text'])

    def test_no_inferred_authority(self):
        for role,text in [('human','investigate'),('api','fix this'),('agent','assess')]:
            with self.assertRaises((PermissionError,ValueError)):
                self.g.apply(self.plan,{},['demo'],'id',role,text)

    @patch('kodi.slack.owner_review.approve')
    def test_button_bound_to_actor_head_base_and_once(self,submit):
        with coordinator(self.config) as c:
            job = c.store.enqueue('test','demo','title','req')
            url='https://github.com/example/demo/pull/3'
            c.store.update(job['id'],commit_sha='a'*40,state='human_review',pr_url=url)
        self.g.db.execute('INSERT INTO actions VALUES(?,?,?,?,?,?,?,0)',
            ('action',json.dumps(['C','1']),job['id'],'a'*40,'base',url,9999999999))
        body = dict(team={'id':'T'},api_app_id='A',channel={'id':'C'},message={'thread_ts':'1'},
            user={'id':'U2'},actions=[dict(action_id='kodi_approve',value='action')])
        with self.assertRaises(PermissionError):
            self.g.approve(body)
        body['user']['id']='U1'
        with patch('kodi.coordinator.Coordinator.approval_candidate',return_value=('changed',False)):
            with self.assertRaises(PermissionError):
                self.g.approve(body)
        submit.assert_not_called()
        submit.return_value=dict(state='APPROVED',commit_id='a'*40,user={'login':'reviewer'})
        with patch('kodi.coordinator.Coordinator.approval_candidate',side_effect=[('base',False),('base',True)]):
            self.g.approve(body)
            with self.assertRaises(PermissionError):
                self.g.approve(body)
        submit.assert_called_once()

    def test_app_server_protocol(self):
        responses = [dict(id=1,result={}),dict(id=2,result={'thread':{'id':'t'}}),
            dict(id=3,result={'turn':{'id':'n'}}),
            dict(method='item/completed',params=dict(threadId='t',turnId='n',
                item=dict(type='agentMessage',text=json.dumps(self.plan)))),
            dict(method='turn/completed',params=dict(threadId='t',turn=dict(id='n',status='completed')))]
        proc=Mock(stdin=io.StringIO(),stdout=io.StringIO(''.join(json.dumps(r)+'\n' for r in responses)))
        self.assertEqual(exchange(proc,'t','hello',[]),('t',self.plan))
        self.assertIn('thread/resume',proc.stdin.getvalue())
        responses[3]['params']['item']['text'] = json.dumps(dict(self.plan,action=''))
        proc.stdout = io.StringIO(''.join(json.dumps(r)+'\n' for r in responses))
        with self.assertRaisesRegex(ValueError,'Unsupported Kodi action'):
            exchange(proc,'t','hello',[])

    def test_stats(self):
        with patch('subprocess.check_output',return_value=b'2\t1\tAGENTS.md\x003\t2\tother\x00'):
            report=changes('.', 'a'*40)
            self.assertIn('+5 / −3',report)
            self.assertIn('AGENTS.md',report)

    @patch('kodi.slack.conversation.ask')
    def test_peer_dispatch_bounded(self,ask):
        self.p['chatgpt_home'] = 'dedicated'
        validate_access(self.p)
        ask.return_value=('s',self.plan)
        self.client.users_info.return_value={'user':dict(is_bot=True,team_id='T',
            profile=dict(api_app_id='P',bot_id='B'))}
        self.e.update(user='U2',app_id='P',bot_id='B',thread_ts='1')
        for number in range(3):
            self.e['ts']=str(number+2)
            self.g.handle(self.body,str(number))
        self.assertEqual(ask.call_count,2)
        self.assertEqual(len(self.g.tasks(['demo'])),1)

    def test_remote_file_never_receives_token(self):
        from kodi.slack import attachments
        self.client.files_info.return_value={'file':{'url_private_download':'https://example.com/file'}}
        with patch('urllib.request.build_opener') as net,self.assertRaises(ValueError):
            attachments(self.client,[{'id':'file'}],Path('.'))
        net.assert_not_called()

    def test_status_does_not_call_model(self):
        with patch('kodi.slack.conversation.ask') as ask:
            self.e.update(text='<@U0> status unknown')
            self.g.handle(self.body,'id')
        ask.assert_not_called()

    def test_direct_message_cannot_reuse_channel_session(self):
        with patch('kodi.slack.conversation.ask',return_value=('s',dict(self.plan,action='reply'))) as ask:
            self.g.handle(self.body,'first')
            self.e.update(channel='D1',channel_type='im')
            self.g.handle(self.body,'second')
            self.assertIsNone(ask.call_args.args[3])
            self.assertNotEqual(ask.call_args_list[0].args[2],ask.call_args.args[2])

    @unittest.skipUnless(os.environ.get('KODI_OFFLINE_IMAGE'), 'Opt-in local Docker test')
    def test_offline_app_server(self):
        import socketserver
        import threading
        from http.server import BaseHTTPRequestHandler

        root = Path(self.config['state_dir'])
        source = root/'demo'
        source.mkdir()
        (source/'README.md').write_text('Synthetic lab project')
        path = root/'model.sock'
        self.p.update(image=os.environ['KODI_OFFLINE_IMAGE'],responses_socket=str(path),
                      snapshots={'demo':str(source)},session_home=str(root),model='gpt-5')
        calls = []
        observations = []
        plan = self.plan

        class Model(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_POST(self):
                request = self.rfile.read(int(self.headers['content-length']))
                observations.append(b'engine_observation' in request and b'queued' in request)
                calls.append(self.path)
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream')
                self.end_headers()
                item = dict(type='message',role='assistant',id='msg1',
                            content=[dict(type='output_text',text=json.dumps(dict(plan,action='inspect') if len(calls)==2 else plan))])
                for frame in [dict(type='response.created',response=dict(id='r1')),
                              dict(type='response.output_item.done',item=item),
                              dict(type='response.completed',response=dict(id='r1'))]:
                    self.wfile.write(('data: '+json.dumps(frame)+'\n\n').encode())

        with socketserver.UnixStreamServer(str(path),Model) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                self.g.handle(self.body,'first')
                session = self.g.db.execute('SELECT thread FROM sessions').fetchone()[0]
                task, = self.g.tasks(['demo']).values()
                self.assertEqual(task['stage'],'Ready')
                with coordinator(self.config) as engine:
                    engine.sync()
                plan.update(action='status',ticket=task['id'])
                self.e.update(text='How is it going?',thread_ts='1',ts='2')
                self.g.handle(self.body,'second')
                self.assertEqual(self.g.db.execute('SELECT thread FROM sessions').fetchone()[0],session)
                task, = self.g.tasks(['demo']).values()
                self.assertEqual(task['job']['state'],'queued')
                self.g.tick()
                self.g.tick()
                self.assertEqual(calls,['/v1/responses']*3)
                self.assertTrue(observations[-1])
                self.assertEqual(self.client.chat_postMessage.call_count,3)
            finally:
                server.shutdown()

    def test_no_subscription_fallback(self):
        for account in (None,{'type':'apiKey'}):
            proc = Mock(stdin=io.StringIO(),stdout=io.StringIO(
                json.dumps(dict(id=1,result={}))+'\n'+json.dumps(dict(id=4,result=dict(account=account)))+'\n'))
            with self.assertRaises(PermissionError):
                exchange(proc,None,'hello',[],subscription=True)
            self.assertNotIn('thread/start',proc.stdin.getvalue())
