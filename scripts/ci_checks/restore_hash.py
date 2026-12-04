"""Exact Vercel 1.9.0 folder hashing and installed regular-file evidence."""
import hashlib
import os
from pathlib import Path


MAX_SKILL = 256 * 1024
ENTRYPOINT_ERROR = 'A locked project SKILL.md is absent or unsafe'
IGNORED_DIRECTORIES = {'.git', '__pycache__', '__pypackages__'}


def unreadable_directory(error):
    raise ValueError('Installed evidence directory is unreadable') from error


def evidence_files(folder):
    files = []
    for parent, dirs, names in os.walk(folder, onerror=unreadable_directory, followlinks=False):
        for name in dirs + names:
            if (Path(parent) / name).is_symlink():
                raise ValueError('Installed evidence contains a symlink')
        dirs[:] = [name for name in dirs if name not in IGNORED_DIRECTORIES]
        for name in names:
            if name == 'metadata.json':
                continue
            path = Path(parent) / name
            if not path.is_file():
                raise ValueError('Installed evidence is not a regular file')
            files.append((path.relative_to(folder).as_posix().encode(), path))
    return files


def folder_hash(folder):
    """Sort ALL UTF-8 relative paths, not traversal order; normalize only text."""
    digest = hashlib.sha256()
    for name, path in sorted(evidence_files(folder)):
        content = path.read_bytes()
        if b'\0' not in content:
            content = content.replace(b'\r\n', b'\n')
        digest.update(name + b'\0' + str(len(content)).encode() + b'\0')
        digest.update(content)
    return digest.hexdigest()


def installed_entrypoint(project, name):
    folder = project / '.agents/skills' / name
    path = folder / 'SKILL.md'
    if folder.is_symlink() or path.is_symlink():
        raise ValueError(ENTRYPOINT_ERROR)
    if not path.is_file() or not path.resolve().is_relative_to(project.resolve()):
        raise ValueError(ENTRYPOINT_ERROR)
    if not 1 <= path.stat().st_size <= MAX_SKILL:
        raise ValueError(ENTRYPOINT_ERROR)
    return path


def installed_skills(project, entries):
    found = {}
    for name, entry in entries.items():
        path = installed_entrypoint(project, name)
        if folder_hash(path.parent) != entry['computedHash']:
            raise ValueError('Installed skill folder differs from its immutable lock hash')
        found[name] = path
    return found
