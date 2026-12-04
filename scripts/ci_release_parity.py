#!/usr/bin/env python3
"""Dry-build release archives and compare bounded receipts, without publishing."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request


ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 64 * 1024 * 1024


class PublishedAssetError(ValueError):
    """A public-asset failure with a fixed, safe-to-log diagnostic."""


def require_hex(value, length):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{' + str(length) + '}', value):
        raise ValueError('Missing or malformed immutable digest')
    return value


def digest_file(path, limit):
    digest = hashlib.sha256()
    size = 0
    with path.open('rb') as source:
        while block := source.read(1024 * 1024):
            size += len(block)
            if size > limit:
                raise ValueError('Release output exceeds size limit')
            digest.update(block)
    return digest.hexdigest()


def artifact_name(tag):
    if tag and (len(tag) > 64 or not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?', tag)):
        raise ValueError('Release tag must be a safe version tag')
    return f'agent-platform-{tag}.tar' if tag else 'agent-platform.tar'


def inspect(directory, commit, tag=''):
    require_hex(commit, 40)
    bundle = directory / artifact_name(tag)
    lock_path = directory / 'agent-platform.lock.json'
    lock_digest = digest_file(lock_path, 4096)
    lock = json.loads(lock_path.read_text())
    archive_digest = digest_file(bundle, MAX_BYTES)
    if (lock.get('schema_version') != 1 or lock.get('commit') != commit
            or lock.get('artifact') != bundle.name or lock.get('sha256') != archive_digest):
        raise ValueError('Release archive or source lock identity mismatch')
    return {'commit': commit, 'archive_sha256': archive_digest,
            'source_lock_sha256': lock_digest}


def receipt(raw, commit):
    result = json.loads(raw)
    if not isinstance(result, dict) or set(result) != {'commit', 'archive_sha256', 'source_lock_sha256'}:
        raise ValueError('Missing or malformed release build receipt')
    if require_hex(result['commit'], 40) != commit:
        raise ValueError('Release builds used different commits')
    require_hex(result['archive_sha256'], 64)
    require_hex(result['source_lock_sha256'], 64)
    return result


class PublicAssetRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        target = urlsplit(new_url)
        if (target.scheme != 'https' or target.username or target.password or target.port
                or target.hostname not in {'api.github.com', 'github.com',
                                           'release-assets.githubusercontent.com',
                                           'objects.githubusercontent.com'}):
            raise PublishedAssetError('Public release asset redirected outside approved GitHub HTTPS hosts')
        return super().redirect_request(request, response, code, message, headers, new_url)


def download_public_asset(repository, asset_id):
    if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}', repository)
            or not re.fullmatch(r'[1-9][0-9]{0,19}', asset_id)):
        raise PublishedAssetError('Invalid public repository or numeric published asset ID')
    request = Request(f'https://api.github.com/repos/{repository}/releases/assets/{asset_id}',
                      headers={'Accept': 'application/octet-stream',
                               'X-GitHub-Api-Version': '2022-11-28',
                               'User-Agent': 'agent-platform-release-reproducibility'})
    digest, size, started = hashlib.sha256(), 0, time.monotonic()
    # No Authorization header: this lane only reads public assets. An unavailable
    # asset, API rate limit, unexpected JSON response, or redirect fails closed.
    with build_opener(PublicAssetRedirects()).open(request, timeout=15) as source:
        if source.headers.get_content_type() != 'application/octet-stream':
            raise PublishedAssetError('Public release asset API did not return archive bytes')
        while block := source.read(1024 * 1024):
            size += len(block)
            if size > MAX_BYTES or time.monotonic() - started > 45:
                raise PublishedAssetError('Public release asset exceeded download bounds')
            digest.update(block)
    return digest.hexdigest()


def compare(commit):
    require_hex(commit, 40)
    left = receipt(os.environ.get('LEFT_RESULT', ''), commit)
    right = receipt(os.environ.get('RIGHT_RESULT', ''), commit)
    if left != right:
        raise ValueError('Linux and macOS archive or source lock digests diverged')
    pin = os.environ.get('REVIEWED_LOCK_SHA256', '')
    if pin and require_hex(pin, 64) != left['source_lock_sha256']:
        raise ValueError('Build does not match independently reviewed published source lock')
    asset_id = os.environ.get('PUBLISHED_ASSET_ID', '')
    if asset_id:
        if not pin:
            raise PublishedAssetError('A published asset comparison requires an independently reviewed source-lock pin')
        downloaded = download_public_asset(os.environ.get('GITHUB_REPOSITORY', ''), asset_id)
        if downloaded != left['archive_sha256']:
            raise PublishedAssetError('Public published asset does not match the reviewed candidate archive')
    return left


def emit(result, comparison=False):
    # Only fixed keys and validated lowercase hex reach workflow output files.
    serialized = json.dumps(result, sort_keys=True, separators=(',', ':'))
    print(serialized)
    if output := os.environ.get('GITHUB_OUTPUT'):
        with open(output, 'a', encoding='utf-8') as destination:
            destination.write('result=' + serialized + '\n')
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(summary, 'a', encoding='utf-8') as destination:
            destination.write('## Release dry-build ' + ('comparison passed' if comparison else 'receipt') + '\n\n')
            for key, value in sorted(result.items()):
                destination.write(f'- {key}: `{value}`\n')
            destination.write('\nNo asset was uploaded, published, installed, or deployed.\n')
            if comparison:
                if os.environ.get('PUBLISHED_ASSET_ID', ''):
                    destination.write('Public GitHub asset bytes match the rebuilt archive under '
                                      'the independently reviewed source-lock pin.\n')
                else:
                    destination.write('No published asset was requested or downloaded.\n')
                destination.write('No adjacent checksum is used as an authority.\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['resolve', 'build', 'inspect', 'compare'])
    parser.add_argument('--commit', required=True)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--directory', type=Path)
    parser.add_argument('--tag', default='', help='Optional safe version tag, e.g. v0.4.0, for the official archive basename')
    args = parser.parse_args()
    require_hex(args.commit, 40)
    archive_name = artifact_name(args.tag)
    if args.command == 'resolve':
        print(json.dumps({'source_commit': args.commit, 'release_tag': args.tag}, sort_keys=True))
        if output := os.environ.get('GITHUB_OUTPUT'):
            with open(output, 'a', encoding='utf-8') as destination:
                destination.write(f'source_commit={args.commit}\nrelease_tag={args.tag}\n')
        return
    if args.command == 'compare':
        result = compare(args.commit)
    elif args.command == 'inspect':
        if args.directory is None:
            parser.error('inspect requires --directory')
        result = inspect(args.directory, args.commit, args.tag)
    else:
        # Execute only tooling from this trusted workflow checkout. Candidate
        # scripts are archived as data; the existing builder reads --root without
        # importing or executing anything from that separate clean checkout.
        with tempfile.TemporaryDirectory(prefix='release-dry-build-') as tmp:
            directory = Path(tmp)
            completed = subprocess.run(
                [sys.executable, '-I', str(ROOT / 'scripts/platform-release.py'),
                 'build', '--root', str(args.root), '--output', str(directory / archive_name)],
                capture_output=True, timeout=90, check=False)
            if completed.returncode:
                raise ValueError('Existing release dry-build failed; run platform-release.py build locally for diagnostics')
            (directory / 'agent-platform.lock.json').write_bytes(completed.stdout)
            result = inspect(directory, args.commit, args.tag)
    emit(result, args.command == 'compare')


if __name__ == '__main__':
    try:
        main()
    except PublishedAssetError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        # Do not let source-controlled filenames, tool stderr, or dispatch text
        # become workflow commands or Markdown. Diagnostics are deliberately fixed.
        if os.environ.get('PUBLISHED_ASSET_ID', ''):
            print('Release reproducibility check failed: public asset unavailable, invalid response, '
                  'or independently reviewed source-lock mismatch.', file=sys.stderr)
        else:
            print('Release reproducibility check failed: build, receipt, or reviewed lock mismatch.', file=sys.stderr)
        sys.exit(1)
