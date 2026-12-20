"""Native Codex history for one coordinator-owned ticket. No Slack or review mounts."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


def binding(job):
    # Approved clarifications and review feedback evolve within the same identity.
    identity = [job[key] for key in ('id', 'repo', 'external_id', 'board_id')]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def location(directory, key):
    if not re.fullmatch('[a-f0-9]{64}', key):
        raise ValueError('Invalid ticket identity')
    return Path(directory)/('codex-'+key)


class TicketThread:
    def __init__(self, directory, key):
        root = location(directory, key)
        root.mkdir(mode=0o700, exist_ok=True)
        if root.is_symlink():
            raise ValueError('Invalid ticket directory')
        self.record = root/'thread'
        self.sessions = root/'sessions'
        self.state = root/'state'
        for path in (self.sessions, self.state):
            path.mkdir(mode=0o700, exist_ok=True)
            if path.is_symlink():
                raise ValueError('Invalid ticket mount')
        self.thread = None
        if self.record.exists():
            self.thread = self.record.read_text()
            if not UUID.fullmatch(self.thread) or not self.saved(self.thread):
                raise ValueError('Missing or invalid Codex ticket session')

    def saved(self, thread):
        # Never parse conversation content. A missing rollout must fail before
        # launching a resume that could silently fall back to a new session.
        return any(p.is_file() and not p.is_symlink()
                   for p in self.sessions.rglob(f'rollout-*-{thread}.jsonl'))

    def configure(self, args, command):
        # Only these child directories are writable by the author. The pin stays
        # outside the container. Keep the existing provider login and model flags.
        args[-1:-1] = [
            '--mount', f'type=bind,src={self.sessions},dst=/home/worker/.codex/sessions',
            '--mount', f'type=bind,src={self.state},dst=/ticket-state',
            '-e', 'CODEX_SQLITE_HOME=/ticket-state',
        ]
        command.remove('--ephemeral')
        command[2:2] = ['-c', 'history.persistence="none"', '-c', 'features.memories=false']
        if self.thread:
            command[-1:-1] = ['resume', self.thread]

    def confirm(self, events):
        ids = []
        for line in events.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get('type') == 'thread.started':
                ids.append(event.get('thread_id'))
        if len(ids) != 1 or not isinstance(ids[0], str) or not UUID.fullmatch(ids[0]):
            raise ValueError('Expected one Codex ticket thread')
        if self.thread is not None and ids[0] != self.thread:
            raise ValueError('Codex did not resume the assigned thread')
        if not self.saved(ids[0]):
            raise ValueError('Codex did not save the ticket session')
        if self.thread is None:
            with tempfile.NamedTemporaryFile(dir=self.record.parent, mode='w', delete=False) as f:
                f.write(ids[0])
            os.replace(f.name, self.record)
