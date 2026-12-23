"""Whole-skill and external policy evidence selection."""
from pathlib import PurePosixPath

from .review_data import SKILL_ROOTS

POLICY_NAMES = {'agents.md', 'claude.md', 'gemini.md', 'instructions.md',
                'hooks.json', 'hooks.yaml', 'hooks.yml'}
GOVERNANCE_NAMES = POLICY_NAMES - {'instructions.md'} | {'copilot-instructions.md'}
GOVERNANCE = {'.claude', '.codex', '.cursor', '.github', '.opencode'}
POLICY_ROOTS = {'licenses', 'licences', 'hooks', '.githooks', 'instructions'}
SETTINGS = {'.claude/settings.json', '.claude/settings.local.json', '.codex/config.toml'}


def sensitive(path):
    p = PurePosixPath(path)
    name, root = p.name.casefold(), p.parts[0].casefold()
    if len(p.parts) == 1:
        if name in POLICY_NAMES or name.startswith(('license', 'licence', 'copying', 'notice')):
            return True
    if root in POLICY_ROOTS or path.casefold() in SETTINGS:
        return True
    if root not in GOVERNANCE:
        return False
    if any(part.casefold() in {'hooks', 'instructions'} for part in p.parts[1:-1]):
        return True
    return name in GOVERNANCE_NAMES or name.endswith('.instructions.md')


def scope(tree, entry):
    path = entry['skillPath']
    if path not in tree or tree[path]['mode'] not in {'100644', '100755'}:
        raise ValueError('Missing upstream skill entrypoint evidence')
    prefix = skill_prefix(entry)
    return {p: row for p, row in tree.items() if row['type'] != 'tree'
            and (p.startswith(prefix) or sensitive(p))}


def skill_prefix(entry):
    if entry is None:
        return ''
    directory = str(PurePosixPath(entry['skillPath']).parent)
    return '' if directory == '.' else directory + '/'


def external_policy(tree):
    return {p: r for p, r in tree.items() if not p.startswith(SKILL_ROOTS) and sensitive(p)}
