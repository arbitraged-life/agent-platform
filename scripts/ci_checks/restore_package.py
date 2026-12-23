"""Integrity-pinned native package download and exact regular-binary extraction."""
import base64
import hashlib
import hmac
import platform
import shutil
import tarfile
from urllib.request import HTTPRedirectHandler, build_opener


VERSION = '0.173.0'
# Registry dist.integrity: no npm launcher or lifecycle scripts are executed.
# Source: https://registry.npmjs.org/@openai/codex/0.173.0-{platform}
NATIVE = {
    ('Linux', 'x86_64'): ('linux-x64', 'x86_64-unknown-linux-musl',
        '1iXZmfXdp3fWRIAeqrExaXVubw695SpJS/HEMM7dfwTVkUdbGK1fVLkQIFT68HNwOAUkHZpvjEDargiRzNfBAg=='),
    ('Darwin', 'x86_64'): ('darwin-x64', 'x86_64-apple-darwin',
        'P1FTVNIIQKrl5scKxTnpuUIrZUoCnIV9LdoL2I2vB83SUeebFATu/5M+BrZg8bnvR5IoXuu5KSv4kaDKUkgVXg=='),
    ('Darwin', 'arm64'): ('darwin-arm64', 'aarch64-apple-darwin',
        '9Xiqrm1bVDOBQUfJudKTVQZDVZeCtiDUuShI0donyHGffi6aGMZZsf/FnSkvLyg6sL5SoVCBXpQ4dKremESHPw=='),
}
MAX_ARCHIVE = 512 * 1024 * 1024


def extract_native(archive, integrity, member_name, target):
    with archive.open('rb') as stream:
        actual = base64.b64encode(hashlib.file_digest(stream, 'sha512').digest()).decode()
    if not hmac.compare_digest(actual, integrity):
        raise ValueError('Native npm archive integrity mismatch')
    with tarfile.open(archive, 'r:gz') as bundle:
        members = [member for member in bundle.getmembers() if member.name == member_name]
        if len(members) != 1 or not members[0].isfile():
            raise ValueError('Native package is missing its exact regular executable')
        if not 1 <= members[0].size <= MAX_ARCHIVE:
            raise ValueError('Native package is missing its exact regular executable')
        with bundle.extractfile(members[0]) as source, target.open('xb') as output:
            shutil.copyfileobj(source, output)
    target.chmod(0o700)


class NoNativeRedirect(HTTPRedirectHandler):
    def redirect_request(self, *request_args, **request_kwargs):
        raise ValueError('Unexpected native package redirect')


def download_native(root):
    specification = NATIVE.get((platform.system(), platform.machine()))
    if specification is None:
        raise ValueError('Unsupported standard hosted runner architecture')
    suffix, target, integrity = specification
    archive = root / 'native.tgz'
    url = f'https://registry.npmjs.org/@openai/codex/-/codex-{VERSION}-{suffix}.tgz'
    with build_opener(NoNativeRedirect()).open(url, timeout=60) as response, archive.open('xb') as output:
        size = 0
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_ARCHIVE:
                raise ValueError('Native package exceeds size bound')
            output.write(chunk)
    binary = root / 'codex'
    extract_native(archive, integrity, f'package/vendor/{target}/bin/codex', binary)
    archive.unlink()
    return binary
