"""Pinned argv-only native launch under an OS network-denial boundary."""
import json
import os
import platform

from .process import tool


def network_denied_command(binary, env):
    if platform.system() == 'Darwin':
        return ['/usr/bin/sandbox-exec', '-p', '(version 1) (allow default) (deny network*)', str(binary)]
    if platform.system() == 'Linux':
        # Hosted Ubuntu provides passwordless sudo. Enter a fresh network
        # namespace, drop root, then reapply the allowlist after sudo's reset.
        return [tool('sudo', path=env['PATH']), '-n', tool('unshare', path=env['PATH']),
                '--net', '--setgid', str(os.getgid()), '--setuid', str(os.getuid()),
                '--', '/usr/bin/env', '-i',
                *(key + '=' + value for key, value in env.items()), str(binary)]
    raise ValueError('No OS network-denial boundary for this runner')


def app_server_arguments(command, project):
    # This no-key, loopback-only provider is never served. The OS boundary
    # also denies other URLs if native provider configuration ever regresses.
    settings = [f'projects.{json.dumps(str(project))}.trust_level="trusted"',
                'analytics.enabled=false', 'feedback.enabled=false',
                'model_provider="offline"', 'model="offline-skill-load"',
                'model_providers.offline.name="Offline skill input inspection"',
                'model_providers.offline.base_url="http://127.0.0.1:9/v1"',
                'model_providers.offline.wire_api="responses"',
                'model_providers.offline.requires_openai_auth=false',
                'model_providers.offline.request_max_retries=0',
                'model_providers.offline.stream_max_retries=0']
    arguments = command + ['app-server']
    for setting in settings:
        arguments.extend(['-c', setting])
    return arguments
