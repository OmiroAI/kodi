import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from kodi.dashboard_quota import WeeklyQuota, remaining
from kodi.quota_probe import coder_remaining, reviewer_remaining


class DashboardQuotaTests(unittest.TestCase):
    def test_coder_selects_codex_weekly_and_preserves_zero(self):
        weekly = {'windowDurationMins': 10080, 'usedPercent': 100}
        short = {'windowDurationMins': 300, 'usedPercent': 3}
        snapshot = {'primary': short, 'secondary': weekly}
        self.assertEqual(coder_remaining({'rateLimitsByLimitId': {'codex': snapshot},
                                         'rateLimits': {'primary': short}}), 0)
        weekly['usedPercent'] = 17
        self.assertEqual(coder_remaining({'rateLimits': {'primary': weekly}}), 83)
        for value in (-1, 101, True, None):
            self.assertIsNone(coder_remaining({'rateLimits': {'primary': dict(weekly, usedPercent=value)}}))
        self.assertIsNone(coder_remaining({'rateLimits': {'primary': short}}))
        self.assertIsNone(coder_remaining({'rateLimits': dict(snapshot, limitId='other')}))

    def test_reviewer_selects_shared_gemini_weekly_bucket_only(self):
        bucket = {'id': 'gemini-weekly', 'remaining_fraction': 0}
        buckets = [{'id': 'gemini-5h', 'remaining_fraction': 1},
                   {'id': '3p-weekly', 'remaining_fraction': 1}, bucket]
        result = {'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': [{'buckets': buckets}]}}}
        self.assertEqual(reviewer_remaining(result), 0)
        bucket['remaining_fraction'] = 0.625
        self.assertEqual(reviewer_remaining(result), 62.5)
        for value in (False, None, '0.9', float('nan'), 1.1):
            bucket['remaining_fraction'] = value
            self.assertIsNone(reviewer_remaining(result))
        self.assertIsNone(reviewer_remaining({'status': 'ERROR'}))

    def test_concurrent_tabs_share_results_and_unavailable_readings_expire(self):
        quota = WeeklyQuota({'reviewer': 'antigravity'}, False)
        def lookup(config, provider):
            return 45 if provider == 'codex' else None
        with patch('kodi.dashboard_quota.remaining', side_effect=lookup) as read, \
                patch('kodi.dashboard_quota.time.monotonic', return_value=10) as clock:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: quota.read(), range(4)))
            self.assertTrue(all(r == results[0] for r in results))
            self.assertEqual((results[0]['coder'], results[0]['reviewer']), (45, None))
            self.assertEqual(read.call_count, 2)
            clock.return_value = 611
            quota.read()
            self.assertEqual(read.call_count, 4)

    def test_demo_and_unsupported_provider_do_not_launch_workers(self):
        with patch('kodi.dashboard_quota.subprocess.check_output') as launch:
            self.assertEqual(WeeklyQuota({}, True).read()['coder'], 74)
            self.assertIsNone(remaining({}, 'qwen'))
            with tempfile.TemporaryDirectory() as root:
                self.assertIsNone(remaining({'state_dir': root}, 'codex'))
                self.assertFalse((Path(root)/'auth').exists())
            launch.assert_not_called()
