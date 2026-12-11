"""Read-only release diaries: date-based episodes, bounded HTTP and disk cache.

The synchronous service is deliberately independent of the update installer.
Its Qt controller runs all network work in one shared, bounded daemon queue.
"""
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from urllib.parse import quote, urlsplit
import weakref

import requests
from PySide6.QtCore import QObject, Signal
import github_repository as repository

CACHE_TTL = 6 * 60 * 60
RETRY_DELAY = 60
INDEX_API = f'https://api.github.com/repositories/{repository.REPOSITORY_ID}/releases?per_page=100'
MAX_INDEX_BYTES = 16 * 1024 * 1024
MAX_BODY_BYTES = 512 * 1024
MAX_CACHE_BYTES = 24 * 1024 * 1024
EMPTY_DIARY = '喵？这一卷的日记好像被水打湿看不清了……总之主人还是先更新吧！'


@dataclass(frozen=True)
class StoryRelease:
    tag: str
    name: str
    body: str
    published_at: str
    url: str
    prerelease: bool = False
    timestamp: float = 0.0
    payload: dict = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class StoryCatalog:
    releases: tuple
    available: tuple
    current_tag: str
    known_anchor: bool
    offline: bool = False
    stale: bool = False

    @property
    def behind_count(self):
        return len(self.releases) if self.known_anchor else None

    @property
    def latest(self):
        return self.available[-1] if self.available else None


@dataclass(frozen=True)
class StoryPage:
    tag: str
    body: str
    offline: bool = False
    source: str = 'release'
    stale: bool = False


def _tag_key(tag):
    text = str(tag).strip().lower()
    if text.startswith('windows-'):
        text = text[8:]
    return text.removeprefix('v')


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            return None
        return stamp.astimezone(timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _release(payload):
    if not isinstance(payload, dict) or payload.get('draft') is not False:
        return None
    tag = payload.get('tag_name')
    if (not isinstance(tag, str) or not tag or len(tag) > 128
            or tag.lower().startswith('android-')
            or any(ord(c) <= 32 or ord(c) == 127 or c in '/\\' for c in tag)):
        return None
    page = repository.release_page(payload.get('html_url'))
    stamp = _timestamp(payload.get('published_at'))
    if page is None or page[1] != tag or stamp is None:
        return None
    if not isinstance(payload.get('prerelease'), bool):
        return None
    body = payload.get('body') or ''
    if not isinstance(body, str) or len(body.encode('utf-8')) > MAX_BODY_BYTES:
        return None
    name = payload.get('name')
    name = name.strip()[:180] if isinstance(name, str) else tag
    return StoryRelease(tag, name or tag, body.strip(), payload['published_at'],
        page[0], payload['prerelease'], stamp, payload)


def _safe_index_url(value):
    try:
        parts = urlsplit(value)
        if parts.scheme != 'https' or parts.netloc != 'api.github.com' or parts.fragment:
            return False
        if parts.query != 'per_page=100':
            return False
        allowed = {f'/repositories/{repository.REPOSITORY_ID}/releases'}
        allowed.update(f'/repos/{repository.OWNER}/{slug}/releases'
            for slug in ('XphOS', 'Pawchive-Downloader', 'xphos', 'pawchive-downloader'))
        return parts.path in allowed and not any(ord(c) <= 32 or ord(c) == 127 for c in value)
    except (ValueError, TypeError):
        return False


def _safe_readme_url(value, tag):
    try:
        parts = urlsplit(value)
        if parts.scheme != 'https' or parts.query or parts.fragment:
            return False
        encoded = quote(tag, safe='')
        allowed = set()
        for slug in ('XphOS', 'Pawchive-Downloader', 'xphos', 'pawchive-downloader'):
            allowed.add(('cdn.jsdelivr.net', f'/gh/{repository.OWNER}/{slug}@{encoded}/README.md'))
            allowed.add(('raw.githubusercontent.com', f'/{repository.OWNER}/{slug}/{encoded}/README.md'))
        return (parts.netloc, parts.path) in allowed and not any(ord(c) <= 32 or ord(c) == 127 for c in value)
    except (ValueError, TypeError):
        return False


class StoryUnavailable(OSError):
    pass


class ReleaseStoryService:
    """Cache-first data service; call refresh/load only from background work."""
    def __init__(self, cache_dir, *, http_get=None, clock=None):
        self.cache_dir = Path(cache_dir)
        self.cache_path = self.cache_dir / 'release-story-v1.json'
        self.http_get = http_get or requests.get
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._index_gate = threading.Lock()
        self._body_gate = threading.Lock()
        self._index = None
        self._index_at = 0.0
        self._index_offline = False
        self._retry_at = 0.0
        self._pages = {}
        self._page_retry = {}
        self._seeds = {}
        self._workers = None
        self._read_cache()

    def _read_cache(self):
        try:
            if self.cache_path.stat().st_size > MAX_CACHE_BYTES:
                return
            raw = json.loads(self.cache_path.read_text(encoding='utf-8'))
            if not isinstance(raw, dict) or raw.get('schema') != 1:
                return
            values = raw.get('releases')
            when = raw.get('fetched_at')
            if isinstance(values, list) and len(values) <= 100 and isinstance(when, (int, float)):
                self._index = self._validated(values)
                self._index_at = max(0.0, min(float(when), self.clock()))
            pages = raw.get('pages')
            if isinstance(pages, dict):
                for tag, entry in list(pages.items())[:128]:
                    if (isinstance(tag, str) and isinstance(entry, dict)
                            and isinstance(entry.get('body'), str)
                            and len(entry['body'].encode('utf-8')) <= MAX_BODY_BYTES
                            and isinstance(entry.get('at'), (int, float))):
                        self._pages[tag] = {'body': entry['body'], 'at': min(float(entry['at']), self.clock())}
        except (OSError, ValueError, TypeError, OverflowError, RecursionError):
            # A missing/corrupt cache never turns the update dialog into an error screen.
            return

    @staticmethod
    def _validated(values):
        seen = set()
        result = []
        for value in values[:100]:
            release = _release(value)
            if release is not None and release.tag not in seen:
                seen.add(release.tag)
                result.append(release)
        return tuple(sorted(result, key=lambda item: (item.timestamp, item.tag)))

    def _write_cache(self):
        # Persist only public release data, never login/activation/user settings.
        with self._lock:
            pages = sorted(self._pages.items(), key=lambda item: item[1]['at'], reverse=True)[:128]
            document = dict(schema=1, fetched_at=self._index_at,
                releases=[item.payload for item in self._index] if self._index is not None else None,
                pages=dict(pages))
            encoded = json.dumps(document, ensure_ascii=False).encode('utf-8')
            while len(encoded) > MAX_CACHE_BYTES and document['pages']:
                document['pages'].pop(next(reversed(document['pages'])))
                encoded = json.dumps(document, ensure_ascii=False).encode('utf-8')
            if len(encoded) > MAX_CACHE_BYTES:
                return
            temporary = None
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=self.cache_dir, prefix='.release-story-', delete=False) as stream:
                    temporary = Path(stream.name)
                    stream.write(encoded)
                os.replace(temporary, self.cache_path)
            except OSError:
                # The in-memory cache still prevents request bursts if disk is read-only.
                pass
            finally:
                if temporary is not None:
                    try: temporary.unlink(missing_ok=True)
                    except OSError: pass

    def seed_latest(self, latest):
        """Reuse the already-known latest body without inventing a publication date."""
        tag = latest.get('tag_name') if isinstance(latest, dict) else getattr(latest, 'tag', None)
        body = latest.get('body') if isinstance(latest, dict) else getattr(latest, 'body', None)
        placeholder = '此版本暂无详细更新说明，请前往 GitHub 发布页面查看更新内容和下载文件。'
        if isinstance(tag, str) and isinstance(body, str) and body.strip() and body.strip() != placeholder:
            with self._lock:
                self._seeds[tag] = body[:MAX_BODY_BYTES]
                while len(self._seeds) > 8:
                    self._seeds.pop(next(iter(self._seeds)))

    def cached_catalog(self, current_tag, include_prerelease=False):
        with self._lock:
            if self._index is None:
                return None
            available = tuple(item for item in self._index if include_prerelease or not item.prerelease)
            # Find the exact installed release, allowing only the historical platform prefix.
            anchor = next((item for item in self._index if item.tag == current_tag), None)
            if anchor is None:
                anchor = next((item for item in self._index if _tag_key(item.tag) == _tag_key(current_tag)), None)
            newer = tuple(item for item in available if item.timestamp > anchor.timestamp) if anchor else ()
            return StoryCatalog(newer, available, str(current_tag), anchor is not None,
                self._index_offline, self.clock() - self._index_at >= CACHE_TTL)

    def _read(self, url, *, limit, allowed, interrupted=lambda: False, json_body=False):
        deadline = time.monotonic() + 20
        response = None
        seen = set()
        try:
            for _ in range(4):
                if interrupted() or time.monotonic() > deadline:
                    raise StoryUnavailable('cancelled')
                if url in seen or not allowed(url):
                    raise StoryUnavailable('untrusted release source')
                seen.add(url)
                response = self.http_get(url, timeout=5, stream=True, allow_redirects=False,
                    headers={'Accept': 'application/vnd.github+json' if json_body else 'text/plain',
                        'User-Agent': 'XphOS (release-diary)', 'Accept-Encoding': 'identity'})
                if response.status_code not in (301, 302, 303, 307, 308):
                    break
                target = repository.redirect_target(url, response.headers.get('Location', ''))
                response.close(); response = None
                url = target
            else:
                raise StoryUnavailable('too many release redirects')
            if response.status_code != 200:
                raise StoryUnavailable('release source unavailable')
            content_type = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            if json_body and content_type not in ('application/json', 'application/vnd.github+json'):
                raise StoryUnavailable('release source is not JSON')
            if content_type in ('text/html', 'application/xhtml+xml'):
                raise StoryUnavailable('release source returned a web page')
            length = response.headers.get('Content-Length')
            if length is not None and not 0 <= int(length) <= limit:
                raise StoryUnavailable('release source too large')
            chunks = []; received = 0
            for chunk in response.iter_content(chunk_size=8192):
                if interrupted() or time.monotonic() > deadline:
                    raise StoryUnavailable('cancelled or timed out')
                if not chunk:
                    continue
                received += len(chunk)
                if received > limit:
                    raise StoryUnavailable('release source too large')
                chunks.append(chunk)
            return b''.join(chunks).decode('utf-8-sig')
        finally:
            if response is not None:
                response.close()

    def refresh_catalog(self, current_tag, include_prerelease=False, *, interrupted=lambda: False):
        # Sharing this gate across dialog instances coalesces simultaneous refreshes.
        with self._index_gate:
            catalog = self.cached_catalog(current_tag, include_prerelease)
            with self._lock:
                if self.clock() < self._retry_at or (catalog is not None and not catalog.stale):
                    return catalog
            try:
                body = self._read(INDEX_API, limit=MAX_INDEX_BYTES,
                    allowed=_safe_index_url, interrupted=interrupted, json_body=True)
                raw = json.loads(body)
                if not isinstance(raw, list) or len(raw) > 100:
                    raise StoryUnavailable('invalid release list')
                validated = self._validated(raw)
                with self._lock:
                    self._index = validated
                    self._index_at = self.clock()
                    self._index_offline = False
                    self._retry_at = 0.0
                self._write_cache()
            except (requests.RequestException, OSError, ValueError, TypeError, OverflowError, RecursionError):
                if interrupted():
                    return self.cached_catalog(current_tag, include_prerelease)
                with self._lock:
                    self._index_offline = True
                    self._retry_at = self.clock() + RETRY_DELAY
                return self.cached_catalog(current_tag, include_prerelease)
            return self.cached_catalog(current_tag, include_prerelease)

    def cached_page(self, release):
        if release.body.strip():
            return StoryPage(release.tag, release.body, source='release')
        with self._lock:
            if self._seeds.get(release.tag):
                return StoryPage(release.tag, self._seeds[release.tag], source='release')
            entry = self._pages.get(release.tag)
            if entry:
                return StoryPage(release.tag, entry['body'], source='cache',
                    stale=self.clock() - entry['at'] >= CACHE_TTL)
        return None

    def load_page(self, release, *, interrupted=lambda: False):
        with self._body_gate:
            cached = self.cached_page(release)
            if cached is not None and not cached.stale:
                return cached
            page_url = repository.release_page(release.url) if isinstance(release, StoryRelease) else None
            if page_url is None or page_url[1] != release.tag:
                return StoryPage(getattr(release, 'tag', ''), EMPTY_DIARY, True, 'fallback')
            if self.clock() < self._page_retry.get(release.tag, 0):
                return (StoryPage(release.tag, cached.body, True, 'cache', True) if cached else
                    StoryPage(release.tag, EMPTY_DIARY, True, 'fallback'))
            encoded = quote(release.tag, safe='')
            urls = (f'https://cdn.jsdelivr.net/gh/{repository.OWNER}/XphOS@{encoded}/README.md',
                f'https://raw.githubusercontent.com/{repository.OWNER}/XphOS/{encoded}/README.md')
            for url in urls:
                if interrupted():
                    break
                try:
                    body = self._read(url, limit=MAX_BODY_BYTES,
                        allowed=lambda value: _safe_readme_url(value, release.tag), interrupted=interrupted)
                    if not body.strip():
                        continue
                    with self._lock:
                        self._pages[release.tag] = {'body': body, 'at': self.clock()}
                        self._page_retry.pop(release.tag, None)
                    self._write_cache()
                    return StoryPage(release.tag, body, source='readme')
                except (requests.RequestException, OSError, ValueError, TypeError, OverflowError):
                    continue
            if not interrupted():
                self._page_retry[release.tag] = self.clock() + RETRY_DELAY
            if cached is not None:
                return StoryPage(release.tag, cached.body, True, 'cache', True)
            return StoryPage(release.tag, EMPTY_DIARY, True, 'fallback')

    def workers(self):
        with self._lock:
            if self._workers is None:
                self._workers = _DaemonQueue()
            return self._workers


class _Ticket:
    def __init__(self):
        self.cancelled = threading.Event()

    def cancel(self):
        self.cancelled.set()


class _DaemonQueue:
    """One network worker, at most catalog + current + next queued jobs."""
    def __init__(self):
        self._condition = threading.Condition()
        self._pending = OrderedDict()
        self._active = {}
        threading.Thread(target=self._run, name='XphOS-release-diary', daemon=True).start()

    def submit(self, key, job, callback, *, priority=False):
        ticket = _Ticket()
        with self._condition:
            existing = self._active.get(key) or self._pending.get(key)
            if existing is not None:
                existing[1].append((ticket, callback))
                if priority and key in self._pending:
                    self._pending.move_to_end(key, last=False)
            else:
                # New navigation replaces obsolete queued prefetch, never the active fetch.
                while len(self._pending) >= 3:
                    disposable = next((name for name in reversed(self._pending) if name != 'catalog'), None)
                    if disposable is None:
                        break
                    _, callbacks = self._pending.pop(disposable)
                    for old, _ in callbacks: old.cancel()
                self._pending[key] = (job, [(ticket, callback)])
                if priority:
                    self._pending.move_to_end(key, last=False)
            self._condition.notify()
        return ticket

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: bool(self._pending))
                key, task = self._pending.popitem(last=False)
                self._active[key] = task
            interrupted = lambda: all(ticket.cancelled.is_set() for ticket, _ in task[1])
            try:
                result = None if interrupted() else task[0](interrupted)
            except Exception:
                result = None
            with self._condition:
                callbacks = tuple(task[1])
                self._active.pop(key, None)
            for ticket, callback in callbacks:
                if not ticket.cancelled.is_set():
                    try: callback(result)
                    except (RuntimeError, ReferenceError): pass


_SERVICES = {}
_SERVICES_LOCK = threading.Lock()


def get_story_service(cache_dir):
    key = str(Path(cache_dir).resolve())
    with _SERVICES_LOCK:
        service = _SERVICES.get(key)
        if service is None:
            service = ReleaseStoryService(cache_dir)
            _SERVICES[key] = service
        return service


class ReleaseStoryController(QObject):
    catalogReady = Signal(object)
    pageReady = Signal(str, object)
    failed = Signal(str)

    def __init__(self, cache_dir=None, parent=None, *, service=None):
        super().__init__(parent)
        if service is None:
            if cache_dir is None:
                cache_dir = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / 'PawchiveDownloader' / 'update-cache'
            service = get_story_service(cache_dir)
        self.service = service
        self._closed = False
        self._tickets = []
        self._page_tickets = []
        self.destroyed.connect(self.close)

    def request_catalog(self, current_tag, include_prerelease=False, latest=None):
        if self._closed:
            return
        if latest is not None:
            self.service.seed_latest(latest)
        cached = self.service.cached_catalog(current_tag, include_prerelease)
        if cached is not None:
            self.catalogReady.emit(cached)
            if not cached.stale:
                return
        weak = weakref.ref(self)
        def deliver(_result):
            controller = weak()
            if controller is None or controller._closed:
                return
            catalog = controller.service.cached_catalog(current_tag, include_prerelease)
            if catalog is not None:
                controller.catalogReady.emit(catalog)
            else:
                controller.failed.emit('暂时够不到版本日记，请稍后再试。')
        ticket = self.service.workers().submit('catalog',
            lambda interrupted: self.service.refresh_catalog(current_tag, include_prerelease, interrupted=interrupted), deliver)
        self._tickets.append(ticket)

    def request_page(self, release, next_release=None):
        if self._closed:
            return
        for ticket in self._page_tickets:
            ticket.cancel()
        self._page_tickets.clear()
        weak = weakref.ref(self)
        def request(item, priority):
            cached = self.service.cached_page(item)
            if cached is not None and priority:
                self.pageReady.emit(item.tag, cached)
            if cached is not None and not cached.stale:
                return
            def deliver(page):
                controller = weak()
                if controller is not None and not controller._closed and page is not None:
                    controller.pageReady.emit(item.tag, page)
            ticket = self.service.workers().submit('page:' + item.tag,
                lambda interrupted: self.service.load_page(item, interrupted=interrupted), deliver, priority=priority)
            self._page_tickets.append(ticket)
        request(release, True)
        if next_release is not None and next_release.tag != release.tag:
            request(next_release, False)

    def close(self, *_):
        self._closed = True
        for ticket in self._tickets + self._page_tickets:
            ticket.cancel()
        self._tickets.clear(); self._page_tickets.clear()
