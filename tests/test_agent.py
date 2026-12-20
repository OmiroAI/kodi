import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kodi import agent


class AgentTests(unittest.TestCase):
    def test_library_optional_read_only_and_rejects_workspace_or_link(self):
        self.assertEqual(agent.library({}), [])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = dict(agent_library=folder)
            (root/'AGENTS.md').write_text('Guide')
            self.assertTrue(agent.library(config)[1].endswith('dst=/kodi-library,readonly'))
            (root/'repos').mkdir()
            with self.assertRaises(ValueError):
                agent.library(config)
            (root/'repos').rmdir()
            (root/'link').symlink_to(root/'AGENTS.md')
            with self.assertRaises(ValueError):
                agent.library(config)

    def test_partial_report_cannot_reuse_retained_edits_as_new_progress(self):
        from unittest.mock import Mock
        job = dict(id=1,repo='demo',title='Example',requirements='Example',attempt=2)
        git = lambda *_:'existing patch'
        before = agent.edits(None,git)[0]
        with patch('kodi.agent.latest',return_value=None):
            turn = agent.checkpoint(Mock(),job,None,git,5,require_change_from=before)
            self.assertEqual(turn['outcome'],'stalled')

    def test_stop_cycles_and_share_only_scoped_progress(self):
        job = dict(id=1, repo='demo', title='Example', requirements='Example', attempt=1)
        from unittest.mock import Mock
        store = Mock()
        previous = None
        with patch('kodi.agent.latest', side_effect=lambda *_:previous):
            for attempt, edit, outcome in [(1,'A','continue'),(2,'B','continue'),(3,'A','stalled'),(4,'C','budget')]:
                job['attempt'] = attempt
                previous = agent.checkpoint(store,job,None,lambda *_:edit,4)
                self.assertEqual(agent.public_progress(store,job),
                                 dict(attempt=attempt,limit=4,outcome=outcome,edits=True))
                self.assertIsNone(agent.public_progress(store,dict(job,requirements='changed')))
