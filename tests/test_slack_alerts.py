import json
import tempfile
import unittest
from unittest.mock import Mock, patch

from kodi.slack import Gateway, coordinator


class OwnerAlertTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = dict(state_dir=folder.name, board_backend='native',
                           repos={'demo': dict(enabled=True, github_repo='Example/demo')})
        self.p = dict(team='T', bot='U0', approver='U1', owner_alerts=True,
                      humans={'U1':['demo']}, channels={}, read_apps=['API'])
        self.client = Mock()
        self.client.chat_postMessage.return_value = dict(channel='D1', ts='10')
        self.g = Gateway(self.config, self.p, self.client)
        self.addCleanup(self.g.db.close)
        self.c = self.enterContext(coordinator(self.config))
        task = self.g.dashboard.mutate('/api/tasks', dict(title='Repair',repo='demo',description='Test'))
        self.job = self.c.store.enqueue('test','demo','Repair','Test',task['id'])['id']
        self.c.store.update(self.job,state='blocked',error='delivery_incomplete: private diagnostics')

    def reply(self, text, **kwargs):
        event = dict(type='message',channel='D1',channel_type='im',user='U1',ts='11',
                     thread_ts='10',text=text,client_msg_id='abc')
        self.g.handle(dict(team_id='T', event={**event,**kwargs}), 'event')

    def question(self, revision):
        self.c.store.update(self.job, state='needs_input')
        with self.c.store.db:
            self.c.store.db.execute("""INSERT INTO clarifications
                (job,revision,input_text,input_hash,input_description,state,result)
                VALUES(?,?,'a','b','c','waiting',?)""",
                (self.job,revision,json.dumps(dict(question='Which region?'))))

    @patch('kodi.slack.conversation.ask')
    def test_alert_followups_are_scoped_questions(self, ask):
        from kodi import incomplete
        self.c.store.update(self.job,attempt=1,error='timeout: private diagnostics')
        incomplete.failures.record(self.c.store,self.job,'author','1',incomplete.WorkerTimeout())
        self.g.tick()
        self.assertIn('Coding attempt 1',self.client.chat_postMessage.call_args.kwargs['text'])
        ask.return_value=('thread',dict(action='reply',reply='The coding limit expired.'))
        self.reply("What's blocked exactly?")
        prompt=json.loads(ask.call_args.args[4])
        self.assertTrue(prompt['alert_read_only'])
        self.assertEqual(prompt['linked'][0]['job']['id'],self.job)
        self.assertIn('900 seconds',prompt['linked'][0]['job']['error'])
        self.assertNotIn('private diagnostics',ask.call_args.args[4])
        ask.return_value=('thread',dict(action='start',reply='done'))
        self.reply('Can you analyse it and give me solution?')
        self.assertEqual(ask.call_count,2)
        self.assertEqual(self.c.store.get(self.job)['state'],'blocked')

    def test_no_edits_report_is_explained_without_raw_output(self):
        self.c.store.update(self.job, attempt=2)
        self.c.store.evidence(self.job,'','delivery_rejected',dict(author_report=json.dumps(
            dict(delivery_status='blocked',summary='No files were changed. private diagnostic'))))
        self.g.tick()
        text=self.client.chat_postMessage.call_args.kwargs['text']
        self.assertIn('reported no code changes on attempt 2',text)
        self.assertNotIn('private diagnostic',text)

    def test_missing_build_tool_without_private_diagnostics(self):
        self.c.store.evidence(self.job,'','delivery_rejected',dict(
            author_report='Java is unavailable on PATH, private path'))
        self.g.tick()
        message = self.client.chat_postMessage.call_args.kwargs['text']
        self.assertIn('missing Java',message)
        self.assertNotIn('private',message)

    def test_unwatched_blocker_and_no_decision_prompt(self):
        self.g.tick()
        other = Gateway(self.config, self.p, self.client)
        self.addCleanup(other.db.close)
        other.tick()
        self.client.chat_postMessage.assert_called_once()
        message = self.client.chat_postMessage.call_args.kwargs
        self.assertEqual(message['channel'], 'U1')
        self.assertNotIn('Continue',message['text'])
        self.assertNotIn('Hold',message['text'])
        self.assertIn('verification',message['text'])
        self.assertNotIn('private diagnostics',message['text'])
        self.reply('Continue #1',app_id='API')
        self.reply('Continue #1',user='U2')
        self.reply('Continue #2')
        self.reply('Hold #1')
        self.reply('Continue #1')
        decisions = [json.loads(r[0])['reason'] for r in self.c.store.db.execute(
            "SELECT data FROM evidence WHERE kind='blocker_decision'")]
        self.assertEqual(decisions, [])
        self.assertEqual(self.c.store.get(self.job)['state'], 'blocked')

    @patch('kodi.slack.conversation.ask')
    def test_clarification_only_for_current_question(self, ask):
        self.question(1)
        self.g.tick()
        self.assertIn('Which region?',self.client.chat_postMessage.call_args.kwargs['text'])
        self.question(2)
        self.reply('Answer: old')
        self.client.chat_postMessage.return_value = dict(channel='D1',ts='12')
        self.g.tick()
        self.reply('Answer: East',thread_ts='12')
        self.reply('Answer: West',thread_ts='12')
        rows = self.c.store.db.execute('SELECT answer FROM clarifications ORDER BY revision')
        self.assertEqual([r[0] for r in rows],[None,'East'])
        ask.assert_not_called()

    def test_no_unscoped_or_paused_alerts(self):
        self.p['owner_alerts'] = False
        self.g.tick()
        self.p['owner_alerts'] = True
        for flag, value in [('superprivate',True),('enabled',False)]:
            with patch.dict(self.config['repos']['demo'],{flag:value}):
                self.g.tick()
        with patch.dict(self.p['humans'],{'U1':[]}):
            self.g.tick()
        self.c.store.update(self.job,state='paused')
        self.g.tick()
        self.client.chat_postMessage.assert_not_called()

    def test_ambiguous_send_is_not_repeated(self):
        self.client.chat_postMessage.side_effect = TimeoutError
        self.g.tick()
        self.g.tick()
        self.client.chat_postMessage.assert_called_once()
