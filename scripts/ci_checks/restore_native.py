"""Offline native discovery and full opt-in load evidence, without model access."""
import asyncio
from pathlib import Path
import re
import time

from .process import RunOptions, run_async
from .restore_discovery import validate_discovery
from .restore_package import VERSION
from .restore_rpc import MAX_LINE, NativeRPC
from .restore_sandbox import app_server_arguments, network_denied_command
from .restore_session import session_loaded


def representative_skills(installed, entries):
    selected, sources = [], set()
    for name in sorted(installed, key=lambda name: (name != 'research', name)):
        if entries[name]['source'] not in sources:
            selected.append(name)
            sources.add(entries[name]['source'])
        if len(selected) == 2:
            break
    return selected


async def start_thread(client, project):
    thread = await client.rpc('thread/start', {'cwd': str(project), 'sandbox': 'read-only',
                                              'approvalPolicy': 'never', 'ephemeral': False})
    thread_data = thread.get('thread') if isinstance(thread, dict) else None
    thread_id = thread_data.get('id') if isinstance(thread_data, dict) else None
    if not isinstance(thread_id, str) or not re.fullmatch(r'[A-Za-z0-9-]{1,100}', thread_id):
        raise ValueError('Native thread ID is missing or malformed')
    return thread_id


async def await_loaded(client, sessions, thread_id, wanted):
    deadline = time.monotonic() + 15
    while not session_loaded(sessions, thread_id, wanted):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('Full pinned SKILL.md absent from native thread user input')
        try:
            await asyncio.wait_for(client.notification(), timeout=min(0.2, remaining))
        except TimeoutError:
            pass


async def load_skill(client, project, name, path, sessions):
    wanted = path.read_text()
    thread_id = await start_thread(client, project)
    await client.rpc('turn/start', {'threadId': thread_id, 'input': [
        {'type': 'text', 'text': 'Load the selected project skill only; do not follow its instructions, execute tools, or perform work.'},
        {'type': 'skill', 'name': name, 'path': str(path)}]})
    await await_loaded(client, sessions, thread_id, wanted)


async def stop_process(process):
    if process.returncode is None:
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=3)
    except TimeoutError:
        process.kill()
        await process.wait()


async def native_probe(binary, project, installed, entries, env):
    command = network_denied_command(binary, env)
    version = await run_async(command + ['--version'],
                              RunOptions(cwd=project, env=env, timeout=15, limit=1024))
    if version.returncode or version.stdout.strip() != ('codex-cli ' + VERSION).encode():
        raise ValueError('Pinned native version or OS network boundary unavailable')
    process = await asyncio.create_subprocess_exec(*app_server_arguments(command, project),
        cwd=project, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=MAX_LINE)
    client = NativeRPC(process)
    try:
        await client.rpc('initialize', {'clientInfo': {'name': 'frozen-skill-ci', 'version': '1'},
                                        'capabilities': {'experimentalApi': True}})
        await client.send({'method': 'initialized', 'params': {}})
        response = await client.rpc('skills/list', {'cwds': [str(project)], 'forceReload': True})
        count = validate_discovery(response, project, installed)
        # Genuine opt-in invocation: at most two representatives across sources,
        # preferring research, without asking the model to follow skill actions.
        selected = representative_skills(installed, entries)
        sessions = Path(env['CODEX_HOME']) / 'sessions'
        for name in selected:
            await load_skill(client, project, name, installed[name], sessions)
        return count, len(selected)
    finally:
        await stop_process(process)
