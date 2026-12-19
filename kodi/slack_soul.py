"""Owner-authored reply preferences. Only the serialized Slack gateway writes."""
import hashlib
import os
from pathlib import Path
import re
import tempfile

COMMAND = re.compile(r'(?:(?:remember|soul)\s*:\s*(.*)|soul\s+(show|undo))', re.I | re.S)
HEADER = '# Slack reply preferences\n\n'
LIMIT = 2400


def location(config, policy):
    editor = policy.get('soul_editor')
    if not editor or editor != policy['approver'] or editor not in policy['humans']:
        return None
    identity = [policy['team'], policy['app'], editor]
    key = hashlib.sha256('/'.join(identity).encode()).hexdigest()
    return Path(config['state_dir']) / 'slack-style' / key / 'SOUL.md'


def preferences(config, policy):
    path = location(config, policy)
    if path is None or not path.exists():
        return []
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * LIMIT:
        raise ValueError('Invalid Slack style file')
    text = path.read_text(encoding='utf-8')
    lines = text.removeprefix(HEADER).splitlines()
    if not text.startswith(HEADER) or len(text) > LIMIT or any(not line.startswith('- ') for line in lines):
        raise ValueError('Unexpected Slack style format')
    return [line[2:] for line in lines]


def command(config, policy, event, role, match):
    path = location(config, policy)
    if (path is None or role != 'human' or event['user'] != policy['soul_editor']
            or event.get('app_id') or event.get('bot_id') or event.get('subtype')
            or not event.get('client_msg_id') or event.get('files') or event.get('attachments')):
        return 'Only the configured owner can manage SOUL.md with a direct Slack message.'
    items = preferences(config, policy)
    action = (match[2] or '').lower()
    if action == 'show':
        if not event['channel'].startswith('D') or event.get('channel_type') != 'im':
            return 'Use soul show in a DM to review global preferences.'
        return '\n'.join(f'{n}. {item}' for n,item in enumerate(items,1)) or 'No global preferences saved.'
    if action == 'undo':
        if not items:
            return 'No global preference to undo.'
        items.pop()
        receipt = 'Removed the last global reply preference.'
    else:
        item = match[1].strip()
        if not 1 <= len(item) <= 360 or not item.isprintable() or re.search(r'<|https?://',item,re.I):
            return 'Use one plain-text preference up to 360 characters without links or mentions.'
        if item in items:
            return 'That global preference is already saved.'
        items.append(item)
        receipt = 'Saved to SOUL.md for all Slack channels and DMs. Use soul undo to remove it.'
    data = HEADER + ''.join('- '+item+'\n' for item in items)
    if len(data) > LIMIT:
        return 'SOUL.md is full. Review it with soul show in a DM and use soul undo.'
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8', delete=False) as f:
        f.write(data)
    os.replace(f.name, path)
    return receipt
