"""Read weekly allowances with the worker image's signed-in provider CLIs."""
import json
import math
import re
import subprocess
import sys


def coder_remaining(reply):
    buckets = reply.get('rateLimitsByLimitId') or {}
    snapshot = buckets.get('codex', reply.get('rateLimits') or {})
    if snapshot.get('limitId') not in ('codex', None):
        return None
    for key in ('primary', 'secondary'):
        window = snapshot.get(key) or {}
        used = window.get('usedPercent')
        if window.get('windowDurationMins') == 7 * 24 * 60 and type(used) is int and 0 <= used <= 100:
            return 100 - used
    return None


def reviewer_remaining(reply):
    command = reply.get('command') or {}
    if reply.get('status') != 'SUCCESS' or command.get('name') != 'usage':
        return None
    for group in command['data']['groups']:
        for bucket in group.get('buckets', []):
            if bucket.get('id') == 'gemini-weekly' and bucket.get('window', 'weekly') == 'weekly':
                fraction = bucket.get('remaining_fraction')
                if type(fraction) in (int, float) and math.isfinite(fraction) and 0 <= fraction <= 1:
                    return fraction * 100
    return None


def codex_limits():
    with subprocess.Popen(['codex', 'app-server'], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as cli:
        def request(message):
            cli.stdin.write(json.dumps(message) + '\n')
            cli.stdin.flush()

        def response(request_id):
            for line in cli.stdout:
                event = json.loads(line)
                if event.get('id') == request_id:
                    return event['result']
            raise ValueError('Incomplete provider response')

        try:
            request({'id': 1, 'method': 'initialize', 'params': {
                'clientInfo': {'name': 'kodi_quota', 'version': '1'}}})
            response(1)
            request({'method': 'initialized'})
            request({'id': 2, 'method': 'account/rateLimits/read', 'params': {'excludeResetCreditDetails': True}})
            return coder_remaining(response(2))
        finally:
            cli.terminate()


if __name__ == '__main__':
    if sys.argv[1] == 'codex':
        value = codex_limits()
    elif sys.argv[1] == 'antigravity':
        version = subprocess.check_output(['agy', '--version'], text=True, timeout=4).strip()
        match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', version)
        if not match or tuple(map(int, match.groups())) < (1, 1, 11):
            raise SystemExit(1)  # Older CLIs can treat /usage as an inference prompt.
        raw = subprocess.check_output(['agy', '-p', '/usage', '--output-format', 'json'],
                                      stderr=subprocess.DEVNULL, timeout=20)
        value = reviewer_remaining(json.loads(raw))
    else:
        raise SystemExit(2)
    print(json.dumps(value))
