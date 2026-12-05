"""On-demand dashboard observations independent of dispatch and usage accounting."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import threading
import time


def remaining(config, provider):
    if provider not in ('codex', 'antigravity'):
        return None
    home = Path(config['state_dir']).resolve() / 'auth' / provider
    if not home.is_dir() or not config.get('worker_image') or not config.get('proxy_dir'):
        return None
    script = Path(__file__).with_name('quota_probe.py').resolve()
    # Use the provider's own login and refresh handling, as in normal worker runs.
    # No task checkout, output directory, operator token or Docker socket is mounted.
    args = ['docker', 'run', '--rm', '--pull=never', '--network', 'none', '--read-only',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--pids-limit', '128',
            '--cpus', '1', '--memory', '512m', '--user', f'{os.getuid()}:{os.getgid()}',
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m', '--workdir', '/tmp',
            '--mount', f'type=bind,src={home},dst=/home/worker',
            '--mount', f'type=bind,src={config["proxy_dir"]},dst=/run/kodi-proxy,readonly',
            '--mount', f'type=bind,src={script},dst=/opt/quota_probe.py,readonly',
            config['worker_image'], 'timeout', '-k', '2', '25', 'python3', '-B',
            '/opt/quota_probe.py', provider]
    try:
        output = subprocess.check_output(args, stderr=subprocess.DEVNULL, timeout=35)
        value = json.loads(output)
        if type(value) in (int, float) and 0 <= value <= 100:
            return value
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


class WeeklyQuota:
    def __init__(self, config, demo):
        self.config = config
        self.demo = demo
        self.lock = threading.Lock()
        self.observation = None
        self.expires = 0

    def read(self):
        with self.lock:
            if self.observation is None or time.monotonic() >= self.expires:
                if self.demo:
                    coder, reviewer = 74, 38
                else:
                    reviewer_provider = self.config.get('reviewer', 'antigravity')
                    providers = ['codex', 'antigravity' if reviewer_provider == 'antigravity' else None]
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        coder, reviewer = pool.map(lambda provider: remaining(self.config, provider), providers)
                self.observation = {'coder': coder, 'reviewer': reviewer,
                                    'checked_at': datetime.now(timezone.utc).isoformat()}
                self.expires = time.monotonic() + 600
            return self.observation
