#!/usr/bin/env python3
"""Frozen Vercel restore plus native Codex discovery and explicit offline skill loading.

Run only on disposable hosted runners. PRs supply lock DATA, never executable code.
No candidate Markdown, CLI output, native events or session bodies are printed.
"""
import argparse
import asyncio
import os
from pathlib import Path
import tempfile
import sys


# Isolated Python (-I) excludes script siblings; admit only this trusted tree.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_checks.process import tool
from ci_checks.restore_environment import install_tools, isolated_env, quiet_run
from ci_checks.restore_hash import installed_skills
from ci_checks.restore_lock import MAX_LOCK, parse_lock
from ci_checks.restore_native import native_probe
from ci_checks.restore_package import VERSION, download_native


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--lock', type=Path, required=True)
    parser.add_argument('--trusted', type=Path, required=True)
    args = parser.parse_args()
    stage = 'lock safety preflight'
    try:
        if (args.lock.is_symlink() or not args.lock.is_file()
                or args.lock.stat().st_size > MAX_LOCK):
            raise ValueError('Candidate lock must be a bounded regular data file')
        raw = args.lock.read_bytes()
        entries = parse_lock(raw)['skills']  # Before npm, GitHub, or native downloads.
        with tempfile.TemporaryDirectory(prefix='skill-restore-') as temporary:
            root = Path(temporary).resolve()
            env = isolated_env(root)
            project = root / 'project'
            project.mkdir()
            quiet_run([tool('git', path=env['PATH']), 'init', '--quiet', str(project)],
                      root, env, 'Disposable project initialization')
            lock_path = project / 'skills-lock.json'
            lock_path.write_bytes(raw)
            stage = 'trusted-base CLI installation'
            cli = install_tools(args.trusted.resolve(), root, env)
            stage = 'complete real frozen restore'
            quiet_run([tool('node', path=env['PATH']), str(cli), 'install', '--frozen-lockfile', '--agent', 'codex'],
                      project, env, 'Real frozen skill restore', timeout=600)
            if lock_path.read_bytes() != raw:
                raise ValueError('Frozen restore changed the proposed lock')
            stage = 'complete installed entrypoint and folder hash verification'
            installed = installed_skills(project, entries)
            stage = 'integrity-pinned native package acquisition'
            binary = download_native(root)
            stage = 'OS-isolated native discovery and explicit full-body load evidence'
            discovered, loaded = asyncio.run(native_probe(binary, project, installed, entries, env))
            if lock_path.read_bytes() != raw:
                raise ValueError('Native loading changed the proposed lock')
        report = (f'Frozen restore: {len(entries)} locked skills installed and hash-verified; '
                  f'native Codex {VERSION}: {discovered} enabled exact project entrypoints, '
                  f'{loaded} full explicit skill bodies observed. OS network denied; no model evaluated.')
        print(report)
        summary = os.environ.get('GITHUB_STEP_SUMMARY')
        if summary:
            with open(summary, 'a') as stream:
                stream.write(report + '\n')
        return 0
    except (ValueError, OSError, KeyError, TypeError):
        # These processes read untrusted PR/source text. Never forward exception
        # details, stderr, protocol JSON or Markdown as Actions commands/summaries.
        print(f'Frozen/native skill gate failed during {stage}. Lock safety, complete install/hash evidence, pinned native protocol, and OS network isolation are required.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
