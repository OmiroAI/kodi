"""Disposable Codex containers with a synthetic offline Responses endpoint."""
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socketserver
import subprocess
import tempfile
import threading
import unittest

from kodi.ticket_thread import binding, TicketThread


class TicketThreadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.job = dict(id=1, repo='demo', external_id='board:1', board_id='a')
        self.key = binding(self.job)

    def test_invalid_and_wrong_thread(self):
        session = TicketThread(self.root,self.key)
        with self.assertRaises(ValueError):
            session.confirm('{"type":"thread.started","thread_id":"--last"}')
        event = dict(type='thread.started',thread_id='00000000-0000-0000-0000-000000000001')
        rollout = session.sessions/('rollout-example-'+event['thread_id']+'.jsonl')
        rollout.touch()
        session.confirm(json.dumps(event))
        rollout.unlink()
        with self.assertRaises(ValueError):
            TicketThread(self.root,self.key)
        rollout.touch()
        resumed = TicketThread(self.root,self.key)
        with self.assertRaises(ValueError):
            resumed.confirm(json.dumps(event).replace('001','002'))
        self.assertNotEqual(self.key, binding(dict(self.job,repo='other')))

    @unittest.skipUnless(os.environ.get('KODI_OFFLINE_IMAGE'),'Opt-in offline Codex integration')
    def test_history_survives_container_replacement_but_is_private_to_ticket(self):
        path = self.root/'model.sock'
        history = []
        models = []

        class Model(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers['content-length']))
                models.append(json.loads(data)['model'])
                history.append(b'synthetic-checkpoint' in data)
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream')
                self.end_headers()
                item = dict(type='message',role='assistant',id='msg1',
                            content=[dict(type='output_text',text='{"ok":true}')])
                for frame in [dict(type='response.created',response=dict(id='r1')),
                              dict(type='response.output_item.done',item=item),
                              dict(type='response.completed',response=dict(id='r1'))]:
                    self.wfile.write(('data: '+json.dumps(frame)+'\n\n').encode())

        def invoke(key, prompt, model='gpt-6.1-terra'):
            session = TicketThread(self.root,key)
            home = self.root/"home"
            (home/".codex").mkdir(parents=True,exist_ok=True)
            image = os.environ['KODI_OFFLINE_IMAGE']
            if not history:
                image = os.environ.get('KODI_PREVIOUS_IMAGE', image)
            args = ['docker','run','--rm','--network','none','-i','--read-only',
                    '--user',f'{os.getuid()}:{os.getgid()}','--cap-drop','ALL',
                    '--security-opt','no-new-privileges','--tmpfs','/tmp',
                    '-v',str(home)+':/home/worker',
                    '-v',str(path)+':/run/model.sock:ro',image]
            command = ['codex','exec','--ignore-user-config','--ignore-rules','--ephemeral',
                       '--dangerously-bypass-approvals-and-sandbox','--json','--skip-git-repo-check','--model',model,
                       '-c','model_provider="fake"','-c','model_providers.fake.name="Offline"',
                       '-c','model_providers.fake.wire_api="responses"',
                       '-c','model_providers.fake.base_url="http://127.0.0.1:8080/v1"',
                       '-o','/tmp/report','-']
            session.configure(args,command)
            result = subprocess.run(args+['sh','-c',
                'socat TCP-LISTEN:8080,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/run/model.sock & exec "$@"',
                'test',*command],input=prompt,text=True,capture_output=True,timeout=45)
            self.assertEqual(result.returncode,0,result.stderr[:600])
            session.confirm(result.stdout)

        with socketserver.UnixStreamServer(str(path),Model) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                invoke(self.key,'synthetic-checkpoint')
                invoke(self.key,'Continue','gpt-6.1-sol')
                invoke(binding(dict(self.job,id=2)),'Continue')
                self.assertEqual(models, ['gpt-6.1-terra','gpt-6.1-sol','gpt-6.1-terra'])
                self.assertEqual(history,[True,True,False])
            finally:
                server.shutdown()
