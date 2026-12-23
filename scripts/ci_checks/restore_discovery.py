"""Require complete enabled native discovery of exact locked entrypoints."""


METADATA_ERROR = 'Malformed native skill metadata'
SKILL_FIELDS = {'name', 'path', 'enabled', 'scope', 'pluginId'}
LOCKED_ERROR = 'Locked skill is disabled, duplicated, or not the exact project entrypoint'


def project_skills(response, project):
    if not isinstance(response, dict) or not isinstance(response.get('data'), list):
        raise ValueError('Missing native discovery result')
    if len(response['data']) != 1:
        raise ValueError('Missing native discovery result')
    entry = response['data'][0]
    if not isinstance(entry, dict) or entry.get('cwd') != str(project):
        raise ValueError('Native project discovery returned errors or the wrong cwd')
    if entry.get('errors') != [] or not isinstance(entry.get('skills'), list):
        raise ValueError('Native project discovery returned errors or the wrong cwd')
    return entry['skills']


def validate_metadata(skill):
    if not isinstance(skill, dict) or not SKILL_FIELDS <= set(skill):
        raise ValueError(METADATA_ERROR)
    if not isinstance(skill['name'], str) or not isinstance(skill['path'], str):
        raise ValueError(METADATA_ERROR)
    if type(skill['enabled']) is not bool:
        raise ValueError(METADATA_ERROR)
    if skill['scope'] not in {'repo', 'user', 'system', 'admin'}:
        raise ValueError(METADATA_ERROR)
    if skill['pluginId'] is not None and not isinstance(skill['pluginId'], str):
        raise ValueError(METADATA_ERROR)


def validate_locked(skill, path):
    if skill['enabled'] is not True or skill['scope'] != 'repo':
        raise ValueError(LOCKED_ERROR)
    if skill['pluginId'] is not None or skill['path'] != str(path):
        raise ValueError(LOCKED_ERROR)


def validate_discovery(response, project, installed):
    found = set()
    for skill in project_skills(response, project):
        validate_metadata(skill)
        name = skill['name']
        if name not in installed:
            continue
        if name in found:
            raise ValueError(LOCKED_ERROR)
        validate_locked(skill, installed[name])
        found.add(name)
    if found != set(installed):
        raise ValueError('Native discovery is missing locked skills')
    return len(found)
