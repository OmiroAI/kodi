import unittest
from kodi.ci_repair import summarize


class PublishedBuildDiagnosticTests(unittest.TestCase):
    def test_android_error_names_file_without_echoing_source_or_absolute_path(self):
        log = '/workspace/private/app/RecordingShare.java:48: error: cannot find symbol\nprivate source line'
        self.assertEqual(summarize(log), 'Compiler error in RecordingShare.java at line 48')

    def test_gradle_test_and_infrastructure_failure(self):
        self.assertEqual(summarize('ExampleTest > export FAILED'), 'Failed test: ExampleTest.export')
        self.assertEqual(summarize('Could not resolve example:dependency: HTTP 429'), '')

    def test_only_exact_required_actions_logs_can_trigger_repair(self):
        from unittest.mock import Mock, patch
        from kodi.ci_repair import diagnostic
        c = Mock(config={'repos': {'example': {'github_repo': 'Example/project'}}})
        c.required_checks.return_value = ['android']
        job = {'repo': 'example', 'commit_sha': 'a' * 40}
        run = dict(head_sha=job['commit_sha'], status='completed', conclusion='failure',
                   name='android', app={'slug': 'github-actions'}, id=7)
        with patch('kodi.github.api_pages') as pages, patch('kodi.github.gh') as read:
            for changed in ({'name': 'optional'}, {'head_sha': 'b'*40}, {'app': {'slug': 'other'}}):
                pages.return_value = [{'check_runs': [{**run, **changed}]}]
                self.assertIsNone(diagnostic(c, job)[0])
            read.assert_not_called()
            pages.return_value = [{'check_runs': [run]}]
            read.return_value = '/src/Export.java:48: error: cannot find symbol'
            self.assertEqual(diagnostic(c, job), ('Compiler error in Export.java at line 48', None))
            read.return_value = 'Received status code 429 from server'
            self.assertIn('rate limit', diagnostic(c, job)[1])
            read.side_effect = RuntimeError('denied')
            self.assertIn('Actions read access', diagnostic(c, job)[1])

    def test_repair_rechecks_ci_then_uses_capacity_and_fresh_validation(self):
        from unittest.mock import Mock, patch
        from kodi.ci_repair import repair
        c = Mock(config={})
        job = {'id': 1, 'commit_sha': 'a'*40, 'pr_url': 'pr'}
        c.store.delivery_ownership.return_value = {'active': False}
        c.store.repository_blocker.return_value = None
        c.dependency_blockers.return_value = []
        with patch('kodi.ci_repair.diagnostic', return_value=('Compiler error', None)), \
                patch('kodi.github.pull', return_value={'state': 'OPEN', 'autoMergeRequest': None}), \
                patch('kodi.ci_repair.implementation_selection', return_value={'provider':'qwen'}), \
                patch('kodi.ci_repair.git', return_value='base'), \
                patch('kodi.ci_repair.capacity.call', return_value={'test_steps':['test']}) as capacity:
            c.check_outcome.return_value = 'passed'
            repair(c, job)
            capacity.assert_not_called()
            c.check_outcome.return_value = 'failed'
            repair(c, job)
            c.store.reserve_recovery.assert_called_once_with(1, 'published-ci-repair', 'delivery', 2)
            self.assertEqual(capacity.call_args.args[1:4], (1,'coding','qwen'))
            c.validate_repaired_candidate.assert_called_once_with(
                job, c.validate_merge_head.return_value, 'base', {'test_steps':['test']}, 'qwen')

    def test_exhausted_budget_survives_reopen_and_new_candidate(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock
        from kodi.store import Store
        from kodi.ci_repair import schedule
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'store.sqlite'
            store = Store(path)
            job = store.enqueue('issue:7', 'project', 'title', 'goal')
            for _ in range(2):
                store.reserve_recovery(job['id'], 'published-ci-repair', 'delivery', 2)
            store.update(job['id'], state='ci_failed', commit_sha='new', pr_url='pr')
            store.evidence(job['id'], 'new', 'submission', {'head':'new','pr_url':'pr'})
            store.db.close()
            store = Store(path)
            self.addCleanup(store.db.close)
            c = Mock(config={'repos':{'project':{'enabled':True}}}, store=store)
            c.dependency_blockers.return_value = []
            schedule(c, store.get(job['id']), {'autoMergeRequest':None})
            c.dispatch.assert_not_called()
            self.assertIn('budget exhausted', store.get(job['id'])['error'])
