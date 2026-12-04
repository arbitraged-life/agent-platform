"""Run fixed CI tools without a shell, with bounded pipes and a killable process group."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import signal
from typing import NamedTuple


@dataclass(frozen=True, slots=True)
class RunOptions:
    cwd: Path | None = None
    env: dict | None = None
    timeout: float = 90
    limit: int = 20 * 1024 * 1024
    merge_stderr: bool = False


class Result(NamedTuple):
    returncode: int
    stdout: bytes
    stderr: bytes


def tool(name, path=None):
    """Select from the runner's toolchain, never from the candidate working directory."""
    if name not in {'git', 'node', 'npm', 'sudo', 'unshare'}:
        raise ValueError('Unexpected CI executable name')
    search = os.environ['PATH'] if path is None else path
    roots = [entry for entry in search.split(os.pathsep) if os.path.isabs(entry)]
    found = shutil.which(name, path=os.pathsep.join(roots)) if roots else None
    if found is None:
        raise FileNotFoundError(f'Required CI executable not found: {name}')
    return found


async def _read(stream, limit):
    if stream is None:
        return b''
    data = bytearray()
    while chunk := await stream.read(min(65536, limit - len(data) + 1)):
        data.extend(chunk)
        if len(data) > limit:
            raise ValueError('Tool output exceeded bound')
    return bytes(data)


async def _feed(stream, data):
    if stream is not None:
        try:
            with suppress(BrokenPipeError, ConnectionResetError):
                stream.write(data)
                await stream.drain()
        finally:
            stream.close()


async def stop_group(proc, tasks=()):
    # A child may outlive its direct parent while still holding an output pipe.
    with suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    # Draining closed pipes lets the asyncio transport finish reaping a killed child.
    await proc.communicate()


async def run_async(argv, options=RunOptions(), *, input_data=None):
    if not argv or not os.path.isabs(argv[0]):
        raise ValueError('CI commands require an absolute executable')
    if options.limit < 0 or options.timeout <= 0:
        raise ValueError('Invalid CI command bounds')
    pipe, discard = asyncio.subprocess.PIPE, asyncio.subprocess.DEVNULL
    output = pipe if options.limit else discard
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=options.cwd, env=options.env, start_new_session=True,
        stdin=pipe if input_data is not None else discard, stdout=output,
        stderr=asyncio.subprocess.STDOUT if options.merge_stderr else output)
    tasks = [asyncio.create_task(coro) for coro in (
        _read(proc.stdout, options.limit), _read(proc.stderr, options.limit),
        _feed(proc.stdin, input_data), proc.wait())]
    complete = False
    try:
        async with asyncio.timeout(options.timeout):
            out, err, _, returncode = await asyncio.gather(*tasks)
        complete = True
        return Result(returncode, out, err)
    finally:
        if not complete:
            await stop_group(proc, tasks)


def run(argv, options=RunOptions(), *, input_data=None):
    return asyncio.run(run_async(argv, options, input_data=input_data))
