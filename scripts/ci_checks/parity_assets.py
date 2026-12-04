"""Credential-free, bounded public GitHub asset downloads."""
import hashlib
import re
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request
from .parity_common import MAX_BYTES


class PublishedAssetError(ValueError):
    """A public-asset failure with a fixed, safe-to-log diagnostic."""


APPROVED_HOSTS = frozenset({'api.github.com', 'github.com',
                            'release-assets.githubusercontent.com',
                            'objects.githubusercontent.com'})
REDIRECT_ERROR = 'Public release asset redirected outside approved GitHub HTTPS hosts'


def validate_redirect(new_url):
    target = urlsplit(new_url)
    if target.scheme != 'https':
        raise PublishedAssetError(REDIRECT_ERROR)
    if target.username is not None or target.password is not None:
        raise PublishedAssetError(REDIRECT_ERROR)
    if target.hostname not in APPROVED_HOSTS:
        raise PublishedAssetError(REDIRECT_ERROR)
    # Exact authority also rejects explicit ports (including :0 and empty :),
    # malformed ports, and credentials with empty user/password components.
    if target.netloc != target.hostname:
        raise PublishedAssetError(REDIRECT_ERROR)


class PublicAssetRedirects(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        new_url = kwargs.get('newurl', args[-1] if args else '')
        validate_redirect(new_url)
        return super().redirect_request(*args, **kwargs)


def asset_request(repository, asset_id):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}', repository):
        raise PublishedAssetError('Invalid public repository or numeric published asset ID')
    if not re.fullmatch(r'[1-9]\d{0,19}', asset_id, flags=re.ASCII):
        raise PublishedAssetError('Invalid public repository or numeric published asset ID')
    return Request(f'https://api.github.com/repos/{repository}/releases/assets/{asset_id}',
                   headers={'Accept': 'application/octet-stream',
                            'X-GitHub-Api-Version': '2022-11-28',
                            'User-Agent': 'agent-platform-release-reproducibility'})


def download_public_asset(repository, asset_id):
    request = asset_request(repository, asset_id)
    digest, size, started = hashlib.sha256(), 0, time.monotonic()
    # No Authorization header; API failures and unexpected responses fail closed.
    with build_opener(PublicAssetRedirects()).open(request, timeout=15) as source:
        if source.headers.get_content_type() != 'application/octet-stream':
            raise PublishedAssetError('Public release asset API did not return archive bytes')
        while block := source.read(1024 * 1024):
            size += len(block)
            if size > MAX_BYTES or time.monotonic() - started > 45:
                raise PublishedAssetError('Public release asset exceeded download bounds')
            digest.update(block)
    return digest.hexdigest()
