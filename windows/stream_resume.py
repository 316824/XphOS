"""Validation shared by resumable original-file downloads."""
from dataclasses import dataclass
import re
import time

import requests


class InvalidRange(ValueError):
    """Restart at zero before using this response or any old partial."""


@dataclass(frozen=True)
class ResponseRange:
    offset: int
    total: int
    segment_size: int | None
    etag: str
    last_modified: str
    range_safe: bool


def headers_for_range(offset, checkpoint):
    headers = {'Accept-Encoding': 'identity'}
    if offset:
        headers['Range'] = f'bytes={offset}-'
        validator = checkpoint.get('etag') or checkpoint.get('last_modified')
        if validator:
            headers['If-Range'] = validator
    return headers


def response_range(response, offset, checkpoint, *, max_size=None):
    """Check HTTP framing and saved representation before allowing append."""
    headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
    if response.status_code == 416:
        raise InvalidRange('The saved range is no longer satisfiable.')
    response.raise_for_status()
    encoding = headers.get('content-encoding', 'identity').lower()
    range_safe = encoding in ('', 'identity')
    try:
        length = int(headers['content-length']) if 'content-length' in headers else None
    except ValueError as error:
        raise InvalidRange('Invalid Content-Length.') from error
    if length is not None and (length < 0 or (max_size is not None and length > max_size)):
        raise InvalidRange('Invalid or excessive response length.')
    etag = headers.get('etag', '')
    if etag.startswith('W/'):
        etag = ''
    last_modified = headers.get('last-modified', '')
    if response.status_code == 200:
        # The server ignored Range or returned a different representation.
        # Use the new body from byte zero, never append it.
        return ResponseRange(0, (length or 0) if range_safe else 0,
                             length if range_safe else None, etag, last_modified, range_safe)
    if response.status_code != 206 or not range_safe or not offset:
        raise InvalidRange('Unexpected or encoded partial response.')
    match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', headers.get('content-range', ''))
    if match is None:
        raise InvalidRange('Malformed Content-Range.')
    start, end, total = map(int, match.groups())
    if start != offset or not start <= end < total or (max_size is not None and total > max_size):
        raise InvalidRange('Content-Range does not match the saved offset.')
    segment_size = end - start + 1
    if length is not None and length != segment_size:
        raise InvalidRange('Content-Length does not match Content-Range.')
    saved_total = checkpoint.get('expected_size')
    if isinstance(saved_total, int) and saved_total > 0 and saved_total != total:
        raise InvalidRange('The remote resource length changed.')
    previous_etag = checkpoint.get('etag')
    previous_modified = checkpoint.get('last_modified')
    if ((previous_etag and previous_etag != etag)
            or (not previous_etag and previous_modified and previous_modified != last_modified)):
        raise InvalidRange('The remote resource validator changed.')
    return ResponseRange(offset, total, segment_size, etag, last_modified, True)


def transfer_checkpoint(checkpoint, framing):
    checkpoint.update(etag=framing.etag, last_modified=framing.last_modified,
                      expected_size=framing.total, range_safe=framing.range_safe)


def clear_partial(part, checkpoint):
    part.unlink(missing_ok=True)
    for key in ('etag', 'last_modified', 'expected_size', 'range_safe'):
        checkpoint.pop(key, None)


def partial_offset(part, checkpoint):
    if checkpoint.get('range_safe') is False:
        clear_partial(part, checkpoint)
    return part.stat().st_size if part.exists() else 0


def enforce_chunk_size(framing, received, chunk_size, max_size=None):
    after = received + chunk_size
    if ((framing.segment_size is not None and after - framing.offset > framing.segment_size)
            or (max_size is not None and after > max_size)):
        raise InvalidRange('The server sent bytes outside the response bounds.')
    return after


def ensure_complete(framing, received):
    if not received or (framing.total and received != framing.total):
        raise requests.exceptions.ChunkedEncodingError('The original-file response was truncated.')
    if framing.segment_size is not None and received - framing.offset != framing.segment_size:
        raise requests.exceptions.ChunkedEncodingError('The response segment was truncated.')


class ByteProgress:
    """Emit stream updates after both 256 KiB and 80 ms, plus a final value."""
    def __init__(self, received=0):
        self.received = received
        self.when = time.monotonic()

    def ready(self, received):
        now = time.monotonic()
        if received - self.received < 256 * 1024 or now - self.when < 0.08:
            return False
        self.received = received
        self.when = now
        return True
