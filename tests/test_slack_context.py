from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import Mock

from kodi.conversation import RULES
from kodi.slack_context import reference, render, snapshot


class SlackContextTests(unittest.TestCase):
    def test_week_is_based_on_observed_completion(self):
        now = datetime(2026, 1, 20, tzinfo=timezone.utc)
        def event(days):
            return dict(owner='coordinator', phase='done', start=(now - timedelta(days=days)).timestamp())
        timing = Mock()
        events = {1: [event(7)], 2: [event(10), event(1)], 3: [], 4: [event(0)]}
        timing.read.side_effect = lambda n: dict(events=events[n])
        tasks = {n: dict(id=str(n), repo='demo', stage='Done', title='Test',
                         job=dict(id=n, state='done', updated=now.isoformat())) for n in range(1,6)}
        tasks[5]['job']['state'] = 'cancelled'
        tasks[0] = dict(id='draft', repo='demo', stage='Backlog', title='Draft', job=None)
        data = snapshot(tasks, timing, now)
        self.assertEqual(data['active_stage_counts'], {'Backlog':1})
        self.assertEqual(data['recent_done_count'], 2)
        self.assertEqual(data['recent_done'], ['#4', '#1'])
        self.assertEqual(data['undated_done'], 1)
        self.assertEqual(data['tickets'][0]['done_at'], '2026-01-13T00:00:00+00:00')
        self.assertEqual(data['tickets'][4]['state'], 'cancelled')
        self.assertIn('recent_done', RULES)

    def test_render_scoped_references_only(self):
        tasks = {'a': dict(id='a',job=dict(id=42)), 'b': dict(id='abc12345-0123')}
        text = render('**Backlog** [[D-abc12345]] [[#42]] [[#99]] <!channel> <@U1>',tasks,'https://board.test/')
        self.assertEqual(text, '*Backlog* <https://board.test/#ticket=abc12345-0123|D-abc12345> '
                         '<https://board.test/#ticket=a|#42> unverified ticket &lt;!channel&gt; &lt;@U1&gt;')
        self.assertEqual(render('[[#42]]',tasks,None),'#42')
        self.assertEqual(render('[[#42]]',tasks,'https://board.test/?token=x'),'#42')
        self.assertNotIn('<',render('[[#42]]',tasks,'https://user:secret@board.test'))
        tasks['c'] = dict(id='abc12345-other')
        self.assertNotIn('<',render('[[D-abc12345]]',tasks,'https://board.test'))
        self.assertEqual(reference(tasks['a']), '#42')

    @unittest.skipUnless(shutil.which('node'), 'requires Node')
    def test_dashboard_opens_ticket_after_authenticated_load_only_once(self):
        app = Path(__file__).resolve().parents[1] / 'kodi/dashboard_static/app.js'
        code = app.read_text().split('function openLinkedTicket()')[1].split('async function loadState')[0]
        script = """
const state = {}, location = {hash:'#ticket=board%2Ftask'};
let opened = [], errors = 0;
const openDetail = id => opened.push(id), notify = () => errors++;
const history = {replaceState: () => location.hash=''};
function openLinkedTicket()""" + code + """
openLinkedTicket();
state.data={tasks:[{id:'board/task'}]};
openLinkedTicket(); openLinkedTicket();
location.hash='#ticket=absent'; openLinkedTicket();
console.log(JSON.stringify([opened, errors]));
"""
        self.assertEqual(json.loads(subprocess.check_output(['node','-e',script])), [['board/task'],1])
