import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from kodi.coordinator import REVIEW_CONTRACT, author_prompt
from kodi.delivery import TDD_SKILL_DIR
from kodi.recovery import candidate_repair_prompt, rebase_prompt
from kodi.runner import run_worker


class CodingGuidanceTests(unittest.TestCase):
    job = {'title': 'Task', 'requirements': 'Requested outcome'}

    def test_coding_scope_and_repair_paths(self):
        for contract in (None, {'task_type': 'IMPLEMENTATION'}):
            initial = author_prompt(contract, self.job)
            self.assertNotIn("no_change", initial)
            self.assertIn(TDD_SKILL_DIR, initial)
            self.assertIn('actual observation', initial)
            self.assertIn('alternate comparable runs', initial)
            self.assertNotIn('earlier repairs', initial)
            for repair in (author_prompt(contract, self.job, 'finding'),
                           candidate_repair_prompt(contract, self.job, 'finding')):
                self.assertIn(TDD_SKILL_DIR, repair)
                self.assertIn('test that assumption', repair)
            self.assertNotIn(TDD_SKILL_DIR, rebase_prompt(contract, self.job, ['app.py']))
        for scope in ('BENCHMARK', 'DESIGN', 'DOCUMENTATION', 'CONFIGURATION'):
            contract = {'task_type': scope}
            for prompt in (author_prompt(contract, self.job),
                           candidate_repair_prompt(contract, self.job, 'finding')):
                self.assertNotIn(TDD_SKILL_DIR, prompt)
                self.assertEqual('alternate comparable runs' in prompt, scope == 'BENCHMARK')
        self.assertNotIn(TDD_SKILL_DIR, REVIEW_CONTRACT)
        self.assertIn('trace one concrete case', REVIEW_CONTRACT)

    def test_only_coding_workers_receive_bundled_readonly_skill(self):
        class CapturedLaunch(Exception):
            pass

        for role, provider, revision, expected in (
                ('author', 'codex', None, True), ('review', 'gemini', None, False),
                ('report', 'codex', None, False), ('triage', 'codex', None, False),
                ('author', 'codex', 'a' * 40, False)):
            with self.subTest(role=role, revision=revision), TemporaryDirectory() as tmp:
                root = Path(tmp)
                config = {'state_dir': tmp, 'proxy_dir': tmp, 'worker_image': 'worker'}
                def capture(args, **kwargs):
                    if args[:2] != ['docker', 'run']:
                        return
                    mounts = [arg for arg in args if f'dst={TDD_SKILL_DIR},' in arg]
                    self.assertEqual(len(mounts), int(expected))
                    if mounts:
                        self.assertTrue(mounts[0].endswith(',readonly'))
                        skill = Path(mounts[0].split('src=')[1].split(',dst=')[0])
                        self.assertTrue((skill/'SKILL.md').is_file())
                        self.assertIn('allow_implicit_invocation: false',
                                      (skill/'agents/openai.yaml').read_text())
                    raise CapturedLaunch
                with patch('kodi.workspace.context_text', return_value=''), \
                        patch('kodi.runner.subprocess.run', side_effect=capture), \
                        self.assertRaises(CapturedLaunch):
                    run_worker(config, root, root, 'task', role, provider,
                               context_revision=revision,
                               usage_phase='rebase_conflict_repair' if revision else None)
