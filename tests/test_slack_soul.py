import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kodi.slack import Gateway
from kodi.slack_soul import location, preferences


class SlackSoulTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = dict(state_dir=folder.name,board_backend='native',
                           repos={'demo':dict(github_repo='Example/demo')})
        self.policy = dict(team='T',app='A',bot='U0',approver='U1',soul_editor='U1',
                           humans={'U1':['demo'],'U2':['demo']},read_apps=['API'],
                           peers={'U3':dict(app='B',bot='peer',channels=['C1'])},
                           channels={c:dict(members=['U0','U1','U2','U3'],repos=['demo'])
                                     for c in ('C1','C2')})
        self.client = Mock()
        self.client.conversations_info.return_value={'channel':{'is_member':True}}
        self.client.conversations_members.return_value={'members':['U0','U1','U2','U3']}
        self.client.chat_postMessage.return_value={'ts':'5'}
        self.restart()
        self.ask = self.enterContext(patch('kodi.slack.conversation.ask',
                       return_value=('session',dict(action='reply',reply='Hi'))))

    def restart(self):
        self.g = Gateway(self.config,self.policy,self.client)
        self.addCleanup(self.g.db.close)

    def send(self, text, **params):
        event = dict(type='message',channel='C1',user='U1',client_msg_id='id',text=text,ts='1')
        event.update(params)
        self.g.handle(dict(team_id='T',event=event),'test')

    def test_reply_applies_across_users_channels_dms_and_restarts(self):
        self.send('<@U0> Weekly update')
        self.send('Remember: Lead with risks.',thread_ts='1',ts='2')
        self.ask.assert_called_once()
        path = location(self.config,self.policy)
        self.assertEqual(path.name,'SOUL.md')
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        self.restart()
        self.send('<@U0> SOUL: Lead with risks.')
        self.send('<@U0> Weekly update',channel='C2',user='U2')
        self.assertEqual(json.loads(self.ask.call_args.args[4])['reply_preferences'],['Lead with risks.'])
        self.send('Update',channel='D2',user='U2',channel_type='im')
        self.assertEqual(json.loads(self.ask.call_args.args[4])['reply_preferences'],['Lead with risks.'])
        self.send('SOUL: Use fewer bullets.',channel='D1',channel_type='im')
        self.send('soul show',channel='D1',channel_type='im')
        self.assertIn('2. Use fewer bullets.',self.client.chat_postMessage.call_args.kwargs['text'])
        self.send('<@U0> soul undo')
        self.assertEqual(preferences(self.config,self.policy),['Lead with risks.'])
        self.send('Another update',thread_ts='1')
        self.assertEqual(self.ask.call_args.args[3],'session')
        self.assertEqual(json.loads(self.ask.call_args.args[4])['reply_preferences'],['Lead with risks.'])

    def test_only_explicit_native_owner_command(self):
        self.send('<@U0> Remember: Original.')
        for event in [dict(user='U2'),dict(user='U3',bot_id='peer',app_id='B'),
                      dict(app_id='API'),dict(edited=True),dict(channel='other'),
                      dict(client_msg_id=None),dict(files=[{}]),dict(attachments=[{}])]:
            self.send('<@U0> soul undo',**event)
        self.send('<@U0> soul show')
        self.assertNotIn('Original.',self.client.chat_postMessage.call_args.kwargs['text'])
        self.send('soul show',channel='D2',channel_type='im',user='U2')
        self.assertNotIn('Original.',self.client.chat_postMessage.call_args.kwargs['text'])
        for bad in ['','hello\nworld','<@U2>','x'*361]:
            self.send('<@U0> SOUL: '+bad)
        self.ask.assert_not_called()
        self.send('<@U0> Use shorter sentences please')
        self.assertEqual(preferences(self.config,self.policy),['Original.'])
        self.assertEqual(preferences(self.config,dict(self.policy,team='other')),[])
        self.assertEqual(preferences(self.config,dict(self.policy,soul_editor='U2')),[])

    def test_not_enabled_and_revocation(self):
        del self.policy['soul_editor']
        self.send('<@U0> Remember: Test')
        self.policy['soul_editor']='U1'
        self.client.conversations_members.return_value={'members':['U0']}
        with self.assertRaises(PermissionError):
            self.send('<@U0> Remember: Test')
        self.assertFalse(list(Path(self.config['state_dir']).rglob('SOUL.md')))
        self.ask.assert_not_called()
