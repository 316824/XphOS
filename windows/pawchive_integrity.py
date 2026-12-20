"""Read bounded post metadata and verify a downloaded file against its source."""
import hashlib
import json
import re
from urllib.parse import unquote, urlparse

import requests

from download_journal import original_url


MAX_METADATA_BYTES = 8 * 1024 * 1024
POST_PATH = re.compile(r'/[a-z]+/user/[^/?#\s]+/post/[^/?#\s]+/?')
CONTENT_PATH = re.compile(r'/data/([a-f0-9]{2})/([a-f0-9]{2,3})/([a-f0-9]{64})(?:\.[^/]+)?$', re.I)


class IntegrityMismatch(ValueError):
    pass


def post_metadata_url(post_url):
    parsed = urlparse(post_url)
    if (parsed.scheme != 'https' or parsed.netloc != 'pawchive.pw'
            or not POST_PATH.fullmatch(parsed.path) or parsed.query or parsed.fragment):
        raise ValueError('Invalid Pawchive post metadata URL.')
    return 'https://pawchive.pw/api/v1' + parsed.path.rstrip('/')


def asset_path(value):
    if not isinstance(value, str):
        return ''
    if value.startswith('https://'):
        if not original_url(value):
            return ''
        value = urlparse(value).path
    elif value.startswith('/') and not value.startswith('//'):
        if not value.startswith('/data/'):
            value = '/data' + value
    else:
        return ''
    # Match the exact original path, never the query filename.
    path = unquote(value)
    if (not path.startswith('/data/') or '\\' in path
            or any(part in ('', '.', '..') for part in path[1:].split('/'))):
        return ''
    return path


def digest_field(value, digits):
    return value.lower() if isinstance(value, str) and re.fullmatch(r'[a-fA-F0-9]{'+str(digits)+'}', value) else ''


def source_digests(payload, post_url):
    """Return explicit per-file MD5, or an expected SHA-256 content address."""
    if not isinstance(payload, dict):
        raise ValueError('Invalid Pawchive post metadata.')
    post = payload.get('post', payload)
    if not isinstance(post, dict):
        raise ValueError('Invalid Pawchive post metadata.')
    parts = urlparse(post_url).path.strip('/').split('/')
    for field, expected in (('service', parts[0]), ('user', parts[2]), ('id', parts[4])):
        if field in post and str(post[field]) != unquote(expected):
            raise ValueError('Pawchive metadata refers to a different post.')
    attachments = post.get('attachments', [])
    if not isinstance(attachments, list):
        raise ValueError('Invalid Pawchive attachment metadata.')
    result = {}
    for item in [post.get('file'), *attachments]:
        if not isinstance(item, dict):
            continue
        path = asset_path(item.get('path'))
        if not path:
            continue
        md5 = digest_field(item.get('md5'), 32)
        sha256 = digest_field(item.get('sha256'), 64)
        match = CONTENT_PATH.fullmatch(path)
        if not sha256 and match and match.group(3).lower().startswith((match.group(1)+match.group(2)).lower()):
            sha256 = match.group(3).lower()
        expected = ('md5', md5) if md5 else ('sha256', sha256) if sha256 else None
        if expected:
            prior = result.get(path)
            if prior and prior != expected:
                if prior[0] == expected[0]:
                    raise ValueError('Conflicting Pawchive file checksums.')
                if prior[0] == 'md5':
                    continue
            result[path] = expected
    return result


def fetch_post_checksums(session, post_url, interrupted):
    """Fetch metadata only, with size, timeout, origin and post-identity bounds."""
    url = post_metadata_url(post_url)
    try:
        with session.get(url, headers={'Accept': 'application/json'}, timeout=(8, 15),
                         stream=True, allow_redirects=False) as response:
            if response.status_code != 200:
                return {}, 'metadata-unavailable'
            data = bytearray()
            for chunk in response.iter_content(65536):
                interrupted()
                data.extend(chunk)
                if len(data) > MAX_METADATA_BYTES:
                    raise ValueError('Pawchive post metadata is too large.')
            return source_digests(json.loads(data), post_url), 'checksum-not-provided'
    except (requests.RequestException, ValueError, OSError):
        interrupted()
        return {}, 'metadata-unavailable'


def expected_digest(record):
    md5 = digest_field(record.get('expected_md5'), 32)
    sha256 = digest_field(record.get('expected_sha256'), 64)
    return ('md5', md5) if md5 else ('sha256', sha256) if sha256 else None


def verify_file(path, expected, interrupted):
    """Hash completed bytes, including any resumed prefix, in one bounded pass."""
    sha256 = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False) if expected and expected[0] == 'md5' else None
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            interrupted()
            sha256.update(chunk)
            if md5 is not None:
                md5.update(chunk)
    digest = sha256.hexdigest()
    if expected:
        algorithm, value = expected
        actual = md5.hexdigest() if md5 is not None else digest
        if actual != value:
            raise IntegrityMismatch(f'Source {algorithm.upper()} checksum mismatch.')
    return digest
