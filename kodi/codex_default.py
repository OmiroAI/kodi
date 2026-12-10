"""Run inside the author container before inference, with no task data on the probe pipe."""
import json
import os
import re
import signal
import subprocess
import sys

PIN_MARKER = 'kodi-codex-default-pin '
MODEL_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}')


def default_model():
    def timeout(*_):
        raise TimeoutError('Codex model catalog timed out')

    signal.signal(signal.SIGALRM, timeout)
    probe = subprocess.Popen(['codex', 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, cwd='/tmp', text=True)
    signal.alarm(30)
    try:
        def request(number, method, params):
            probe.stdin.write(json.dumps(dict(id=number, method=method, params=params)) + '\n')
            probe.stdin.flush()
            for line in probe.stdout:
                event = json.loads(line)
                if event.get('id') == number:
                    return event['result']
            raise ValueError('Incomplete Codex model catalog reply')

        request(1, 'initialize', {'clientInfo': {'name':'kodi-model-selection', 'version':'1'}})
        cursor = None
        seen = set()
        defaults = []
        while True:
            params = {'includeHidden': True}
            if cursor:
                params['cursor'] = cursor
            page = request(2 + len(seen), 'model/list', params)
            defaults.extend(item['model'] for item in page['data'] if item.get('isDefault') is True)
            cursor = page.get('nextCursor')
            if not cursor:
                break
            if cursor in seen:
                raise ValueError('Repeated Codex model catalog page')
            seen.add(cursor)
        if len(defaults) != 1 or not isinstance(defaults[0], str) or not MODEL_ID.fullmatch(defaults[0]):
            raise ValueError('Codex did not identify one account default model')
        return defaults[0]
    finally:
        signal.alarm(0)
        probe.kill()
        probe.communicate()


if __name__ == '__main__':
    model = default_model()
    command = sys.argv[1:]
    print(PIN_MARKER + model, file=sys.stderr, flush=True)
    os.execvp(command[0], command[:2] + ['--model', model] + command[2:])
