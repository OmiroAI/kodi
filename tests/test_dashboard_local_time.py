import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest


class DashboardLocalTimeLabelTests(unittest.TestCase):
    def test_daily_activity_subtitle_identifies_local_dates(self):
        html = (Path(__file__).resolve().parents[1] / 'kodi/dashboard_static/index.html').read_text()
        self.assertRegex(html, r'<h2>Daily model activity</h2>\s*<p>Recorded runs by local occurrence date</p>')


@unittest.skipUnless(shutil.which('node'), 'Node.js is required for dashboard JavaScript checks')
class DashboardLocalTimeTests(unittest.TestCase):
    def test_event_dates_and_daily_buckets_follow_each_browser_timezone(self):
        app = Path(__file__).resolve().parents[1] / 'kodi/dashboard_static/app.js'
        script = r'''const fs = require('fs'), vm = require('vm');
const code = fs.readFileSync(process.argv[1], 'utf8').split("$('new-task').onclick")[0];
const context = { Intl, Date, URL, URLSearchParams, document: {} };
vm.createContext(context);
vm.runInContext(code + `\nthis.result = {
  winter: localTimestamp('2026-01-01T01:30:00+00:00'),
  before: localTimestamp('2026-03-08T06:30:00Z'),
  after: localTimestamp('2026-03-08T07:30:00Z'),
  fallBefore: localTimestamp('2026-11-01T05:30:00Z'),
  fallAfter: localTimestamp('2026-11-01T06:30:00Z'),
  daily: localDaily(['2026-01-01T01:30:00Z', '2026-01-01T05:30:00Z'])
};`, context);
console.log(JSON.stringify(context.result));'''
        results = {}
        for zone in ('America/New_York', 'Asia/Tokyo'):
            env = {**os.environ, 'TZ': zone, 'LANG': 'en_US.UTF-8'}
            results[zone] = json.loads(subprocess.check_output(['node', '-e', script, str(app)], env=env, text=True))
        ny = results['America/New_York']
        self.assertIn('12/31/2025', ny['winter'])
        self.assertIn('1:30:00 AM', ny['before'])
        self.assertIn('3:30:00 AM', ny['after'])
        self.assertIn('1:30:00 AM', ny['fallBefore'])
        self.assertIn('1:30:00 AM', ny['fallAfter'])
        self.assertEqual(ny['daily'], [{'date': '2025-12-31', 'runs': 1}, {'date': '2026-01-01', 'runs': 1}])
        tokyo = results['Asia/Tokyo']
        self.assertIn('1/1/2026', tokyo['winter'])
        self.assertEqual(tokyo['daily'], [{'date': '2026-01-01', 'runs': 2}])
