"""Disposable allowlisted restore environment and pinned trusted Vercel CLI."""
import json
import os
import re
import shutil

from .process import RunOptions, run, tool


DEV_NULL = os.devnull
PACKAGE_JSON = 'package.json'
PACKAGE_LOCK = 'package-lock.json'
PIN_ERROR = 'Trusted base must pin Vercel skills 1.9.0 with registry integrity'
VERCEL_VERSION = '1.9.0'


def isolated_env(root):
    home = root / 'home'
    home.mkdir()
    (home / '.codex').mkdir()
    temp = root / 'tmp'
    temp.mkdir()
    # No inherited keys, providers, NODE_OPTIONS, git rewrites, npm user config,
    # SSH agent, proxy, host plugins or user skill directories.
    env = {'PATH': os.environ['PATH'], 'HOME': str(home), 'TMPDIR': str(temp),
           'XDG_CONFIG_HOME': str(home / '.config'), 'XDG_CACHE_HOME': str(home / '.cache'),
           'CODEX_HOME': str(home / '.codex'), 'CI': '1', 'TERM': 'dumb', 'NO_COLOR': '1',
           'DISABLE_TELEMETRY': '1', 'DO_NOT_TRACK': '1', 'GIT_TERMINAL_PROMPT': '0',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': DEV_NULL, 'GIT_LFS_SKIP_SMUDGE': '1',
           'GIT_TEMPLATE_DIR': str(root / 'empty-template'), 'NPM_CONFIG_USERCONFIG': str(home / '.npmrc'),
           'NPM_CONFIG_GLOBALCONFIG': DEV_NULL, 'NPM_CONFIG_UPDATE_NOTIFIER': 'false',
           'NPM_CONFIG_CACHE': str(root / 'npm-cache'), 'NPM_CONFIG_REGISTRY': 'https://registry.npmjs.org',
           'GIT_SSH_COMMAND': '/usr/bin/false', 'LC_ALL': 'C', 'LANG': 'C.UTF-8'}
    (root / 'empty-template').mkdir()
    # Exclude all submodules: upstream .gitmodules cannot add arbitrary remotes.
    # No hooks/filters, credential helpers, redirects or host configs are admitted.
    config = [('core.hooksPath', DEV_NULL), ('credential.helper', ''),
              ('http.followRedirects', 'false'), ('submodule.active', ':(exclude)**'),
              ('protocol.allow', 'never'), ('protocol.https.allow', 'always'),
              # Preserve only public GitHub HTTPS under longest-prefix rewrites,
              # even if a CLI fallback overrides GIT_ALLOW_PROTOCOL.
              ('url.https://github.com/.insteadOf', 'https://github.com/'),
              *(('url.denied://.insteadOf', prefix) for prefix in
                ('https://', 'http://', 'ssh://', 'git://', 'file://', 'git@', '/'))]
    env['GIT_CONFIG_COUNT'] = str(len(config))
    for index, (key, value) in enumerate(config):
        env[f'GIT_CONFIG_KEY_{index}'] = key
        env[f'GIT_CONFIG_VALUE_{index}'] = value
    return env


def quiet_run(command, cwd, env, stage, timeout=300):
    try:
        result = run(command, RunOptions(cwd=cwd, env=env, timeout=timeout, limit=0))
    except OSError as error:
        raise ValueError(stage + ' could not complete') from error
    if result.returncode:
        raise ValueError(stage + ' failed (untrusted tool output suppressed)')


def validate_cli_manifests(tools):
    package = json.loads((tools / PACKAGE_JSON).read_bytes())
    lock = json.loads((tools / PACKAGE_LOCK).read_bytes())
    cli_lock = lock.get('packages', {}).get('node_modules/skills', {})
    if package.get('devDependencies', {}).get('skills') != VERCEL_VERSION:
        raise ValueError(PIN_ERROR)
    expected = (VERCEL_VERSION, 'https://registry.npmjs.org/skills/-/skills-1.9.0.tgz')
    if (cli_lock.get('version'), cli_lock.get('resolved')) != expected:
        raise ValueError(PIN_ERROR)
    if not re.fullmatch(r'sha512-[A-Za-z0-9+/]+=*', cli_lock.get('integrity', '')):
        raise ValueError(PIN_ERROR)


def install_tools(trusted, root, env):
    tools = root / 'tools'
    tools.mkdir()
    for name in (PACKAGE_JSON, PACKAGE_LOCK):
        path = trusted / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('Trusted base CLI manifests are missing')
        shutil.copyfile(path, tools / name)
    validate_cli_manifests(tools)
    quiet_run([tool('npm', path=env['PATH']), 'ci', '--ignore-scripts', '--no-audit', '--no-fund'],
              tools, env, 'Trusted npm ci')
    cli = tools / 'node_modules/skills/bin/cli.mjs'
    if not cli.is_file() or json.loads((cli.parent.parent / PACKAGE_JSON).read_bytes()).get('version') != VERCEL_VERSION:
        raise ValueError('The actual pinned Vercel CLI was not installed')
    return cli
