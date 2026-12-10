import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kodi.coordinator import Coordinator
from kodi.model_options import author_provider, bind_author, independent_provider
from kodi.runner import run_worker
from kodi.store import Store


class ModelOptionsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.checkout = self.root / 'checkout'
        self.checkout.mkdir()
        (self.checkout / '.git').mkdir()
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.db.close)
        self.job = self.store.enqueue('task', 'example', 'Change', 'Requirements')
        self.repo = {'coding_provider': 'antigravity'}
        self.config = {'repos': {'example': self.repo}, 'state_dir': directory.name,
                       'worker_image': 'worker', 'proxy_dir': '/example/cloud-proxy'}

    def test_review_uses_recorded_family_and_private_flag_takes_precedence(self):
        self.assertIsNone(independent_provider(self.config, self.store, self.job))
        bind_author(self.config, self.store, self.job)
        self.assertEqual(independent_provider(self.config, self.store, self.job), 'codex')
        self.repo['superprivate'] = True
        with self.assertRaises(ValueError):
            bind_author(self.config, self.store, self.job)
        with self.assertRaises(ValueError):
            independent_provider(self.config, self.store, self.job)

    def test_local_policy_survives_retry_and_blocks_cloud_review(self):
        self.repo['superprivate'] = 'true'
        with self.assertRaises(ValueError):
            author_provider(self.config, self.job)
        self.repo['superprivate'] = True
        self.assertEqual(bind_author(self.config, self.store, self.job), 'qwen')
        del self.repo['superprivate']
        with self.assertRaises(ValueError):
            independent_provider(self.config, self.store, self.job)
        self.config.update(local_review_family='mistral', local_review_model='local-review')
        self.assertEqual(independent_provider(self.config, self.store, self.job), 'local_review')

    def test_local_worker_exposes_only_inference_and_has_no_cloud_login(self):
        endpoint = self.root / 'inference.sock'
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(endpoint))
            for provider, role, prefix in [('qwen', 'author', 'local_qwen'), ('local_review', 'review', 'local_review')]:
                self.config.update({prefix+'_socket': str(endpoint), prefix+'_model': 'model-id'})
                with patch('kodi.runner.subprocess.run', return_value=subprocess.CompletedProcess([],0,'','')) as run, patch(
                        'kodi.runner.read_worker_result',return_value='{}'):
                    run_worker(self.config,self.checkout,self.root,'task',role,provider)
                args = run.call_args_list[0].args[0]
                self.assertEqual(args[args.index('--network')+1], 'none')
                self.assertIn(f'type=bind,src={endpoint},dst=/run/local-inference.sock,readonly', args)
                self.assertFalse(any('cloud-proxy' in arg or '/auth/' in arg for arg in args))
                self.assertIn('type=bind,src='+str(self.checkout)+',dst=/workspace'+(',readonly' if role=='review' else ''), args)

    def test_gemini_job_reviews_with_codex_even_with_google_routing_enabled(self):
        coordinator = Coordinator.__new__(Coordinator)
        coordinator.config = dict(self.config, review_routing_enabled=True)
        coordinator.store = self.store
        bind_author(self.config, self.store, self.job)
        verdict = dict(approved=True, criteria_met=True, simple=True, blocking_findings=[], summary='Verified')
        with patch('kodi.coordinator.git', return_value='base'), patch(
                'kodi.coordinator.review_material', return_value=('diff','context',[])), patch(
                'kodi.coordinator.run_worker', return_value=(verdict,{},1)) as worker:
            result = coordinator.review(self.job,self.checkout,'candidate',{})
        self.assertEqual(worker.call_args.args[4:6], ('review', 'codex'))
        self.assertEqual((result['author_family'],result['reviewer_family']), ('google','openai'))

    def test_gemini_author_returns_author_report(self):
        report = {'summary': 'Implemented', 'test_steps': ['Verify']}
        event = {'event':'result','result':{'status':'SUCCESS','structured_output':report}}
        with patch('kodi.runner.subprocess.run',return_value=subprocess.CompletedProcess([],0,json.dumps(event),'')) as run:
            actual, _, _ = run_worker(self.config,self.checkout,self.root,'task','author','antigravity')
        self.assertEqual(actual, report)
        args = run.call_args_list[0].args[0]
        schema = json.loads(args[args.index('--json-schema')+1])
        self.assertIn('test_steps', schema['properties'])
        self.assertIn('type=bind,src='+str(self.checkout)+',dst=/workspace', args)
