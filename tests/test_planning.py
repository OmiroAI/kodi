import socket
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from kodi import planning
from kodi.failures import DeliveryFailure
from kodi.model_options import bind_author, independent_provider
from kodi.store import Store


class PlanningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root/'state.sqlite')
        self.addCleanup(self.store.db.close)
        self.job = self.store.enqueue('task','sample','Edit','Fix the counter')
        self.repo = {}
        self.config = dict(repos={'sample':self.repo},task_planning_enabled=True,
                           local_qwen_model='local-model',local_qwen_socket=str(self.root/'model.sock'),
                           coding_routing={'profiles':{name:dict(model='gpt-test-'+name.lower(),effort='medium')
                           for name in ('Luna','Terra','Sol')}})
        self.socket = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.socket.close)
        self.socket.bind(self.config['local_qwen_socket'])
        self.git = patch('kodi.planning.git',side_effect=lambda _,command,*args:'base' if command=='rev-parse' else '').start()
        self.addCleanup(patch.stopall)

    def plan(self, tier):
        self.worker = Mock(return_value=({'complexity':tier,'plan':'Inspect counter and verify zero.'},{},1))
        return planning.plan_task(self.config,self.store,self.job,self.root,self.root,self.worker)

    def run_author(self, route, worker):
        return planning.implement(self.config,self.store,self.job,self.root,route,worker)

    def test_optional_astra_planner_and_complexity_floor(self):
        self.config["codex_planner_model"] = "gpt-6.3-astra"
        self.job = dict(self.job,title="Upload during recording")
        route = self.plan("simple")
        self.assertEqual(route["planner_model"],"gpt-6.3-astra")
        self.assertEqual(route["applied_route"],"Sol")
        self.config["codex_planner_model"] = "unknown"
        with self.assertRaises(ValueError):
            self.plan("simple")

    def test_top_author_is_distinct_from_planner(self):
        astra = dict(model='gpt-6.3-astra',effort='medium')
        self.config['top_coding_profiles'] = dict(codex=astra)
        self.job = dict(self.job,title='Ordered uploads with offline retries')
        route = self.plan('simple')
        self.assertEqual(route['profile'],astra)
        self.assertEqual(route['complexity'],'complex')
        self.config['codex_planner_model'] = astra['model']
        with self.assertRaises(ValueError):
            self.plan('complex')

    def test_cloud_plan_then_qwen_and_independent_codex(self):
        bind_author(self.config,self.store,self.job)
        route = self.plan('simple')
        self.assertEqual(self.worker.call_args.args[0]['codex_profile'],dict(model='gpt-6-astra',effort='high'))
        self.assertEqual(self.worker.call_args.args[4:6],('triage','codex'))
        self.assertEqual(route,self.plan('simple'))
        self.worker.assert_not_called()
        author = Mock(return_value='report')
        self.assertEqual(self.run_author(route,author),'report')
        self.assertEqual(author.call_args.args[0],'qwen')
        self.assertEqual(independent_provider(self.config,self.store,self.job),'codex')

    def test_clean_failure_pins_luna_for_retry(self):
        route = self.plan('simple')
        author = Mock(side_effect=[DeliveryFailure('provider_outage'),'ok','ok'])
        self.run_author(route,author)
        self.run_author(route,author)
        self.assertEqual([c.args[0] for c in author.call_args_list],['qwen','codex','codex'])
        self.assertEqual(author.call_args.args[1]['codex_profile']['model'],'gpt-test-luna')

    def test_failed_worker_with_edits_does_not_fall_back(self):
        route = self.plan('simple')
        self.git.side_effect=['',' M counter.py']
        author = Mock(side_effect=DeliveryFailure('provider_outage'))
        with self.assertRaises(DeliveryFailure):
            self.run_author(route,author)
        author.assert_called_once()

    def test_private_planner_and_all_efforts_are_local(self):
        self.repo['superprivate']=True
        for tier, effort in [('simple','low'),('moderate','high'),('complex','xhigh')]:
            self.store.db.execute('DELETE FROM evidence')
            route=self.plan(tier)
            self.assertEqual(self.worker.call_args.args[5],'qwen')
            self.assertEqual(self.worker.call_args.args[0]['local_qwen_effort'],'high')
            author=Mock(side_effect=DeliveryFailure('provider_outage'))
            with self.assertRaises(DeliveryFailure):
                self.run_author(route,author)
            author.assert_called_once()
            self.assertEqual(author.call_args.args[0],'qwen')
            self.assertEqual(author.call_args.args[1]['local_qwen_effort'],effort)

    def test_invalid_plan_blocks_author(self):
        with self.assertRaises(ValueError):
            self.plan('unknown')
