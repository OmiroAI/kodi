import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from kodi.routing import decision, escalate, settings, implementation_failure
from kodi.runner import docker_args, WorkerTimeout
from kodi.store import Store


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root/'state.sqlite')
        self.addCleanup(self.store.db.close)
        self.job = self.store.enqueue('task', 'example', 'Edit', 'Explicit requirements')
        self.config = {'coding_routing': {'mode':'active', 'profiles':{
            name:{'model':'example-'+name.lower(), 'effort':'medium'}
            for name in ('Sol', 'Terra', 'Luna')}}}
        self.git = patch('kodi.runner.git', return_value='base').start()
        self.addCleanup(patch.stopall)

    def invoke(self, profile='Luna', **changes):
        value = dict(profile=profile, category='mechanical', reason='explicit edit',
                     uncertain=False, needs_clarification=False)
        value.update(changes)
        return Mock(return_value=(value, {}, 1))

    def route(self, invoke):
        return decision(self.config,self.store,self.job,self.root,self.root,invoke)

    def test_short_concurrent_and_retry_tasks_override_cheap_recommendation(self):
        for title in ("Process while capture continues", "Ordered retries for uploads", "Persist checkpoints"):
            self.job = dict(self.job, title=title)
            route = self.route(self.invoke())
            self.assertEqual(route["applied_route"],"Sol")
            self.assertTrue(route["signals"])

    def test_highest_tier_is_optional_and_provider_bound(self):
        from kodi.routing import gemini_decision
        self.job = dict(self.job, title='Ordered uploads with offline retries')
        self.assertEqual(self.route(self.invoke())['applied_route'], 'Sol')
        astra = dict(model='gpt-6.3-astra',effort='medium')
        gemini = dict(model='gemini-4-neon-high')
        self.config['top_coding_profiles'] = dict(codex=astra, antigravity=gemini)
        route = self.route(self.invoke())
        self.assertEqual(route['profile'],astra)
        self.assertEqual(escalate(self.config,self.store,self.job,route,'failure',substantive=True),route)
        def choose(**options):
            return gemini_decision(self.config,self.store,self.job,self.root,**options)
        self.assertEqual(choose()['profile'],gemini)
        self.job = dict(self.job, title='Adjust label')
        self.assertIsNone(choose())
        self.assertEqual(choose(substantive=True)['profile'],gemini)
        self.config['top_coding_profiles']['antigravity'] = astra
        with self.assertRaises(ValueError):
            choose()

    def test_routes_and_restart(self):
        for name in ('Sol', 'Terra', 'Luna'):
            with self.subTest(name=name):
                self.store.db.execute('DELETE FROM evidence')
                invoke = self.invoke(name)
                result = self.route(invoke)
                self.assertEqual(result['applied_route'], name)
                self.assertEqual(self.route(invoke), result)
                self.assertEqual(invoke.call_count, 1)

    def test_invalid_uncertain_timeout_permission(self):
        for invoke in (self.invoke('Invented'), self.invoke(uncertain=True),
                       Mock(side_effect=WorkerTimeout()),
                       self.invoke(permissions=['publish'])):
            self.store.db.execute('DELETE FROM evidence')
            result = self.route(invoke)
            self.assertEqual(result['applied_route'], 'Sol')
            self.assertTrue(result['fallback_reason'])
            self.route(invoke)
            self.assertEqual(invoke.call_count, 1)

    def test_modes_and_complex_override(self):
        invoke=self.invoke()
        self.config['coding_routing']['mode']='off'
        self.assertIsNone(self.route(invoke))
        invoke.assert_not_called()
        self.config['coding_routing']['mode']='shadow'
        self.assertEqual(self.route(invoke)['applied_route'], 'Sol')
        self.config['coding_routing']['mode']='active'
        self.assertEqual(self.route(self.invoke(category='complex'))['applied_route'], 'Sol')

    def test_clarification_and_material_change(self):
        invoke=self.invoke(needs_clarification=True)
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, 'clarification'):
                self.route(invoke)
        self.assertEqual(invoke.call_count, 1)
        self.store.update(self.job['id'], requirements='Changed requirements')
        self.job=self.store.get(self.job['id'])
        self.assertEqual(self.route(self.invoke())['applied_route'], 'Luna')

    def test_escalation_preserves_budget_and_reuses(self):
        route=self.route(self.invoke())
        self.store.update(self.job['id'], attempt=2)
        self.store.reserve_recovery(self.job['id'], 'author', '2', 2)
        result=escalate(self.config,self.store,self.job,route,'QA failure', substantive=True)
        self.assertEqual(result['applied_route'], 'Sol')
        self.assertEqual(escalate(self.config,self.store,self.job,result,'again'), result)
        self.assertEqual(self.route(self.invoke()), result)
        self.assertEqual(self.store.get(self.job['id'])['attempt'], 2)
        self.assertEqual(self.store.db.execute('SELECT attempts FROM recovery_attempts').fetchone()[0], 1)

    def test_only_substantive_feedback_escalates(self):
        for profile in ('Luna', 'Terra'):
            self.store.db.execute('DELETE FROM evidence')
            route=self.route(self.invoke(profile))
            self.assertEqual(escalate(self.config,self.store,self.job,route,'unknown'), route)
            for message in ('authentication failed', 'quota exhausted', 'connection reset',
                            'transport failure', 'infrastructure failure', 'timed out',
                            'permission denied', 'docker: failed to start', 'HTTP 401',
                            'HTTP 403', 'sign in required', 'refresh_token expired', 'EOF'):
                for stage, evidence in (
                    ('qa', {'passed':False, 'returncode':1, 'log':'FAILED: '+message}),
                    ('review', {'blocking_findings':[message]})):
                    with self.subTest(profile=profile, stage=stage, message=message):
                        substantive=implementation_failure(stage,evidence)
                        self.assertFalse(substantive)
                        self.assertEqual(escalate(self.config,self.store,self.job,route,
                            message, substantive=substantive), route)
            for evidence in ({'passed':False, 'log':'FAILED'},
                             {'passed':False, 'returncode':125, 'log':'FAILED'},
                             {'passed':False, 'returncode':1, 'log':'unknown error'}):
                self.assertFalse(implementation_failure('qa', evidence))
            self.assertFalse(implementation_failure('review', {'blocking_findings':[]}))
            for stage, evidence in (
                ('qa', {'passed':False, 'returncode':1, 'log':'AssertionError: wrong result'}),
                ('review', {'blocking_findings':['Returned value violates requirements']})):
                self.assertTrue(implementation_failure(stage,evidence))

    def test_readonly_mount(self):
        config=dict(proxy_dir='/example/proxy', worker_image='example-worker')
        args=docker_args(config,'triage',self.root,self.root,self.root,True)
        self.assertIn('type=bind,src='+str(self.root)+',dst=/workspace,readonly', args)

    def test_bad_operator_config(self):
        self.config['coding_routing']['profiles']['Luna']['effort']='invented'
        with self.assertRaises(ValueError):
            settings(self.config)

    def test_triage_worker_configuration_and_usage(self):
        invoke=self.invoke()
        self.route(invoke)
        args, kwargs=invoke.call_args
        self.assertEqual(args[0]['worker_timeout'], 30)
        self.assertEqual(args[0]['codex_profile'], self.config['coding_routing']['profiles']['Luna'])
        self.assertEqual(args[4:6], ('triage', 'codex'))
        self.assertEqual(kwargs['usage_phase'], 'triage')
        kwargs['on_usage_event']({'input_tokens':1}, 1, {'phase':'triage', 'outcome':'succeeded'})
        row=self.store.db.execute('SELECT * FROM usage').fetchone()
        self.assertEqual(row['phase'], 'triage')
        self.assertEqual(self.store.get(self.job['id'])['attempt'], 0)

    def test_worker_enforces_readonly_and_explicit_model(self):
        from kodi.runner import _run_worker
        config=dict(state_dir=str(self.root), proxy_dir='/example/proxy', worker_image='example-worker',
                    codex_profile={'model':'example-luna', 'effort':'low'})
        calls=[]
        outputs=[]
        def run(args, **kwargs):
            calls.append(args)
            if args[:2] == ['docker', 'run']:
                mount = next(arg for arg in args if 'dst=/output' in arg)
                output = Path(mount.split('src=', 1)[1].split(',dst=')[0])
                outputs.append(output)
                self.assertTrue(output.is_dir())
                self.assertNotEqual(output, self.root/'triage-output')
                (output/'result.json').write_text('{}')
            return Mock(stdout='', stderr='', returncode=0)
        with patch('kodi.runner.subprocess.run', side_effect=run):
            _run_worker(config,self.root,self.root,'requirements','triage','codex')
        command=calls[0]
        self.assertIn('type=bind,src='+str(self.root)+',dst=/workspace,readonly',command)
        self.assertIn('example-luna', command)
        self.assertIn('model_reasoning_effort="low"', command)
        self.assertEqual(len(outputs), 1)
