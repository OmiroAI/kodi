"""Summarize committed changes without sending a patch to chat."""
import re
import subprocess


def changes(checkout, sha):
    if not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('Invalid candidate')
    def diff(*args):
        return subprocess.check_output(
            ['git','diff','--no-ext-diff','--no-textconv','--no-renames',*args,'main...'+sha,'--'],
            cwd=checkout, timeout=20).decode('utf8','replace')
    rows = [line.split('\t',2) for line in diff('--numstat','-z').split('\0') if line]
    added, removed = [sum(int(row[i]) for row in rows if row[i].isdigit()) for i in (0,1)]
    result = [f'{len(rows)} files · +{added} / −{removed} · net {added-removed:+d} (binary lines excluded)']
    important = re.compile(r'agents\.md|skill\.md|docker|compose|\.github/|\.env|migration|schema|security|auth|permission|deploy|systemd|config|lock|requirements|pyproject|package\.json|gradle|policy|prompt|review|/qa', re.I)
    flagged = [path for _,_,path in rows if important.search(path)]
    if flagged:
        result.append('Inspect: '+', '.join(flagged)[:600])
    if any(path.lower().split('/')[-1]=='agents.md' for path in flagged):
        patch = subprocess.check_output(['git','diff','--no-ext-diff','--no-textconv',
            '--no-renames','-U0','main...'+sha,'--',':(glob,icase)**/AGENTS.md'],
            cwd=checkout, timeout=20).decode('utf8','replace')
        instructions = [line for line in patch.splitlines() if line.startswith(('+','-'))
                        and not line.startswith(('+++','---')) and line[1:].strip()]
        result.append('AGENTS.md instructions (excerpt, verify on GitHub)\n'+
                      '\n'.join(instructions)[:460])
    return '\n'.join(result)
