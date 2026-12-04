#!/usr/bin/env python3
"""Dry-build release archives and compare bounded receipts, without publishing."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_checks.parity_assets import PublishedAssetError, download_public_asset
from ci_checks.parity_common import require_hex
from ci_checks.parity_release import artifact_name, build, receipt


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
    parser.add_argument('command', choices=['resolve', 'build', 'compare'])
    parser.add_argument('--commit', required=True)
    parser.add_argument('--tag', default='', help='Optional safe version tag, e.g. v0.4.0, for the official archive basename')
    args = parser.parse_args()
    require_hex(args.commit, 40)
    artifact_name(args.tag)
    if args.command == 'resolve':
        print(json.dumps({'source_commit': args.commit, 'release_tag': args.tag}, sort_keys=True))
        if output := os.environ.get('GITHUB_OUTPUT'):
            with open(output, 'a', encoding='utf-8') as destination:
                destination.write(f'source_commit={args.commit}\nrelease_tag={args.tag}\n')
        return
    if args.command == 'compare':
        result = compare(args.commit)
    else:
        result = build(args.commit, args.tag)
    emit(result, args.command == 'compare')


if __name__ == '__main__':
    try:
        main()
    except PublishedAssetError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    except (ValueError, OSError):
        # Do not let source-controlled filenames, tool stderr, or dispatch text
        # become workflow commands or Markdown. Diagnostics are deliberately fixed.
        if os.environ.get('PUBLISHED_ASSET_ID', ''):
            print('Release reproducibility check failed: public asset unavailable, invalid response, '
                  'or independently reviewed source-lock mismatch.', file=sys.stderr)
        else:
            print('Release reproducibility check failed: build, receipt, or reviewed lock mismatch.', file=sys.stderr)
        sys.exit(1)
