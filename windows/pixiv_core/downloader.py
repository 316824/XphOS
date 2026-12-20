from __future__ import annotations

import hashlib
import os
import re
import time
import json
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import requests
from http_sessions import create_session
from stream_resume import (ByteProgress, InvalidRange, clear_partial, enforce_chunk_size,
                           ensure_complete, headers_for_range, partial_offset, response_range,
                           transfer_checkpoint)

from .config import DEFAULT_USER_AGENT
from .models import DownloadOptions, DownloadResult, Illustration


INVALID_COMPONENT = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
ORIGINAL_HOSTS = {"i.pximg.net", "s.pximg.net"}
MAX_IMAGE_BYTES = 512 * 1024 * 1024
NUMBERED_IMAGE_RE = re.compile(r"^(\d+)(\.(?:jpe?g|png|gif|webp))$", re.I)
MANIFEST_NAME = ".pixiv-download-index.json"


def safe_component(value: str, fallback: str = "untitled", limit: int = 160) -> str:
    value = INVALID_COMPONENT.sub("_", str(value or "")).strip(" .")
    if not value:
        value = fallback
    if value.upper() in RESERVED_NAMES:
        value = "_" + value
    return value[:limit].rstrip(" .") or fallback


def validate_original_url(value: str) -> str:
    parsed = urlparse(str(value or ""))
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in ORIGINAL_HOSTS:
        raise ValueError("只允许 Pixiv 图片域名的 HTTPS 原图链接。")
    if not parsed.path.startswith("/img-original/"):
        raise ValueError("下载目标必须是 Pixiv 原图路径。")
    return parsed.geturl()


def filename_from_url(url: str, index: int) -> str:
    name = Path(urlparse(url).path).name or f"image_{index:02d}.jpg"
    return safe_component(name, f"image_{index:02d}.jpg", 220)


def preview_fallback_url(url: str) -> str:
    """Build Pixiv's master-preview URL for an unavailable original image."""
    parsed = urlparse(url)
    marker = "/img-original/img/"
    if marker not in parsed.path:
        return ""
    relative = parsed.path.split(marker, 1)[1]
    if not relative:
        return ""
    stem, suffix = Path(relative).stem, Path(relative).suffix
    if not stem or not suffix:
        return ""
    if not stem.endswith("_master1200"):
        stem = f"{stem}_master1200"
    path = f"/img-master/img/{Path(relative).parent / (stem + suffix)}".replace("\\", "/")
    return parsed._replace(path=path, params="", query="", fragment="").geturl()


def _load_manifest(root: Path) -> tuple[dict[str, dict[str, object]], bool]:
    path = root / MANIFEST_NAME
    if not path.is_file():
        return {}, False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        values = payload.get("files") if isinstance(payload, dict) else None
        if not isinstance(values, dict):
            return {}, True
        return {str(url): dict(value) for url, value in values.items()
                if isinstance(value, dict) and value.get("name")}, True
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {}, True


def _save_manifest(root: Path, files: dict[str, dict[str, object]]) -> None:
    path = root / MANIFEST_NAME
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps({"version": 1, "files": files},
                                    ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    temporary.replace(path)


def _partial_paths(target, candidate):
    from download_journal import inside
    target = target.resolve()
    token = hashlib.sha256((target.name + '\0' + candidate).encode()).hexdigest()[:24]
    part = inside(target.parent, target.parent / f'.pixiv-standalone-{token}.part')
    sidecar = inside(target.parent, part.with_suffix('.resume.json'))
    return part, sidecar


def _read_checkpoint(part, sidecar):
    try:
        if sidecar.stat().st_size > 8192:
            raise ValueError('Invalid partial checkpoint size.')
        saved = json.loads(sidecar.read_text(encoding='utf-8'))
        if not isinstance(saved, dict):
            raise ValueError('Invalid partial checkpoint.')
        return saved
    except (OSError, ValueError):
        part.unlink(missing_ok=True)
        return {}


def _write_checkpoint(sidecar, checkpoint):
    from download_journal import inside
    temporary = inside(sidecar.parent, sidecar.with_suffix('.tmp'))
    with temporary.open('w', encoding='utf-8') as stream:
        json.dump(checkpoint, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(sidecar)


def compact_numbered_files(folder: str | Path, start_number: int = 1) -> int:
    """Close gaps in plain numbered image files while preserving their order."""
    root = Path(folder)
    if not root.is_dir():
        return 0
    files = []
    manifest, has_manifest = _load_manifest(root)
    by_name = {str(value.get("name")): (url, value) for url, value in manifest.items()}
    for candidate in root.iterdir():
        if not candidate.is_file() or candidate.name.endswith(".part"):
            continue
        match = NUMBERED_IMAGE_RE.fullmatch(candidate.name)
        if match:
            files.append((int(match.group(1)), match.group(2).lower(), candidate))
    files.sort(key=lambda item: (
        int(by_name.get(item[2].name, ("", {}))[1].get("order", item[0]))
        if isinstance(by_name.get(item[2].name, ("", {}))[1].get("order", item[0]), int)
        else item[0],
        str(item[2]).casefold()))
    if not files:
        return 0
    staged = []
    try:
        for _number, extension, source in files:
            temporary = source.with_name(f".pixiv-renumber-{time.time_ns()}-{len(staged)}{extension}")
            source.replace(temporary)
            staged.append((source, temporary, extension))
        for index, (_source, temporary, extension) in enumerate(staged, start=max(1, int(start_number))):
            destination = root / f"{index}{extension}"
            temporary.replace(destination)
        if has_manifest:
            for index, (_source, _temporary, extension) in enumerate(staged, start=max(1, int(start_number))):
                old_name = _source.name
                entry = by_name.get(old_name)
                if entry:
                    entry[1]["name"] = f"{index}{extension}"
            _save_manifest(root, manifest)
    except OSError:
        for source, temporary, _extension in reversed(staged):
            if temporary.exists():
                try:
                    temporary.replace(source)
                except OSError:
                    pass
        raise
    return len(staged)


class PixivDownloader:
    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        delay: float = 0.35,
        retries: int = 3,
        retry_backoff: float = 0.8,
        stream_timeout: tuple[float, float] = (15, 45),
    ):
        self.session = session or create_session(user_agent=DEFAULT_USER_AGENT,
                                                  timeout=stream_timeout, adapter_retries=0)
        self.session.headers.setdefault("User-Agent", DEFAULT_USER_AGENT)
        self.session.headers.setdefault("Referer", "https://www.pixiv.net/")
        self.delay = max(0.0, float(delay))
        self.retries = max(0, min(int(retries), 8))
        self.retry_backoff = max(0.0, min(float(retry_backoff), 30.0))
        self.stream_timeout = (max(1.0, float(stream_timeout[0])),
                               max(5.0, float(stream_timeout[1])))

    @staticmethod
    def _retryable(error: BaseException) -> bool:
        """Return whether a failed image request is safe to retry.

        Pixiv's image host occasionally closes an idle TLS connection or
        times out while streaming a large original.  HTTP 4xx responses are
        generally authentication/permission errors and should be reported
        immediately; transient connection failures and 429/5xx responses can
        be retried.
        """
        if isinstance(error, (
            requests.Timeout, requests.ConnectionError, requests.exceptions.SSLError,
            requests.exceptions.ChunkedEncodingError,
            requests.exceptions.ContentDecodingError,
        )):
            return True
        if isinstance(error, requests.RequestException) and "incomplete" in str(error).lower():
            return True
        if isinstance(error, requests.HTTPError):
            response = getattr(error, "response", None)
            status = getattr(response, "status_code", 0) or 0
            return status == 429 or status >= 500
        return False

    def download_illustration(
        self,
        illustration: Illustration,
        options: DownloadOptions,
        *,
        sequence: int | None = None,
        stop_event=None,
        progress_callback: Callable[[int, int, str], None] | None = None,
    ) -> DownloadResult:
        result = DownloadResult(illustration.artwork_id, illustration.title)
        urls = tuple(validate_original_url(url) for url in illustration.original_urls)
        folder = options.output_dir
        if options.separate_folders:
            folder = folder / safe_component(illustration.title, illustration.artwork_id)
        folder.mkdir(parents=True, exist_ok=True)
        manifest, has_manifest = _load_manifest(folder) if options.number_files else ({}, False)
        legacy_untracked = bool(options.number_files and not has_manifest and any(
            NUMBERED_IMAGE_RE.fullmatch(item.name) for item in folder.iterdir() if item.is_file()
        ))
        for index, url in enumerate(urls, 1):
            if stop_event is not None and stop_event.is_set():
                result.errors.append("用户已停止下载")
                break
            name = filename_from_url(url, index)
            if options.number_files:
                entry = manifest.get(url)
                if entry:
                    try:
                        number = int(entry.get("order", options.start_number + index - 1))
                    except (TypeError, ValueError):
                        number = options.start_number + index - 1
                    name = safe_component(str(entry.get("name") or ""), "")
                else:
                    number = (options.start_number + index - 1) if sequence is None else sequence + index - 1
                    name = ""
                suffix = Path(urlparse(url).path).suffix.lower() or ".jpg"
                if not name:
                    name = f"{number}{suffix}"
                elif not name.lower().endswith(suffix):
                    name = f"{number}{suffix}"
                used_names={str(value.get("name")) for key,value in manifest.items()
                            if key != url and isinstance(value,dict) and value.get("name")}
                if url not in manifest and name in used_names:
                    number=max([int(value.get("order",0)) for value in manifest.values()
                                if isinstance(value,dict) and str(value.get("order","")).isdigit()] or [number])+1
                    name=f"{number}{suffix}"
            target = folder / name
            # Keep resume compatibility with the earlier Pixiv UI, which
            # named files ``<artwork_id>_01.jpg`` instead of using the URL
            # basename.  Missing pages are then retried in place without
            # duplicating the already downloaded pages after an update.
            if not options.number_files and not target.exists():
                legacy = folder / f"{illustration.artwork_id}_{index:02d}{Path(urlparse(url).path).suffix.lower()}"
                if legacy.exists():
                    target = legacy
            elif options.number_files and not target.exists():
                # Normalize files created by the previous numbered layout
                # (``0001_<original-name>.jpg``) when resuming in place.
                suffix = Path(urlparse(url).path).suffix.lower() or ".jpg"
                legacy = [candidate for candidate in folder.glob(f"{number:04d}_*{suffix}")
                          if candidate.is_file()]
                if len(legacy) == 1:
                    try:
                        legacy[0].replace(target)
                    except OSError:
                        pass
            if progress_callback is not None:
                progress_callback(index - 1, len(urls), name)
            if target.exists() and not options.overwrite and not legacy_untracked:
                result.files.append(target)
                if options.number_files:
                    manifest[url]={"name":target.name,"order":number}
                    _save_manifest(folder,manifest)
                if progress_callback is not None:
                    progress_callback(index, len(urls), name)
                continue
            completed = False
            stopped = False
            last_error: BaseException | None = None
            candidates = [url]
            fallback = preview_fallback_url(url)
            if fallback and fallback != url:
                candidates.append(fallback)
            for candidate_index, candidate in enumerate(candidates):
                temporary, sidecar = _partial_paths(target, candidate)
                checkpoint = _read_checkpoint(temporary, sidecar)
                candidate_error: BaseException | None = None
                for attempt in range(self.retries + 1):
                    try:
                        offset = partial_offset(temporary, checkpoint)
                        if offset > MAX_IMAGE_BYTES:
                            raise InvalidRange('The saved image is too large.')
                        with self.session.get(
                            candidate,
                            headers={"Referer": illustration.artwork_url, **headers_for_range(offset, checkpoint)},
                            stream=True,
                            timeout=self.stream_timeout,
                            allow_redirects=False,
                        ) as response:
                            if 300 <= response.status_code < 400:
                                raise ValueError('Pixiv original redirected unexpectedly.')
                            framing = response_range(response, offset, checkpoint, max_size=MAX_IMAGE_BYTES)
                            content_type = next((str(v).lower() for k, v in response.headers.items()
                                                 if k.lower() == 'content-type'), '')
                            if "text/html" in content_type or "application/json" in content_type:
                                raise InvalidRange("远程响应不是图片文件")
                            if not framing.offset:
                                clear_partial(temporary, checkpoint)
                            transfer_checkpoint(checkpoint, framing)
                            _write_checkpoint(sidecar, checkpoint)
                            received = framing.offset
                            progress = ByteProgress(received)
                            if progress_callback is not None and received:
                                progress_callback(index - 1, len(urls), f"{name} · 已接收 {received / 1048576:.1f} MB")
                            with temporary.open("ab" if framing.offset else "wb") as stream:
                                for chunk in response.iter_content(256 * 1024):
                                    if stop_event is not None and stop_event.is_set():
                                        raise InterruptedError
                                    if chunk:
                                        received = enforce_chunk_size(framing, received, len(chunk), MAX_IMAGE_BYTES)
                                        stream.write(chunk)
                                        if progress_callback is not None and progress.ready(received):
                                            progress_callback(
                                                index - 1, len(urls),
                                                f"{name} · 已接收 {received / 1048576:.1f} MB",
                                            )
                            ensure_complete(framing, received)
                        if options.overwrite or legacy_untracked:
                            temporary.replace(target)
                        else:
                            from resumable_worker import move_exclusive
                            move_exclusive(temporary, target)
                        sidecar.unlink(missing_ok=True)
                        result.files.append(target)
                        if options.number_files:
                            manifest[url]={"name":target.name,"order":number}
                            _save_manifest(folder,manifest)
                        completed = True
                        break
                    except InterruptedError:
                        stopped = True
                        candidate_error = RuntimeError("用户已停止下载")
                        break
                    except (OSError, requests.RequestException, ValueError) as error:
                        if isinstance(error, InvalidRange):
                            clear_partial(temporary, checkpoint)
                            sidecar.unlink(missing_ok=True)
                        candidate_error = error
                        last_error = error
                        if (self._retryable(error) or isinstance(error, InvalidRange)) and attempt < self.retries:
                            if self.retry_backoff:
                                time.sleep(self.retry_backoff * (2**attempt))
                            continue
                        break
                if completed or stopped:
                    break
                status = getattr(getattr(candidate_error, "response", None), "status_code", None)
                if candidate_index + 1 >= len(candidates) or status != 404:
                    break
                clear_partial(temporary, checkpoint)
                sidecar.unlink(missing_ok=True)
            if stopped:
                result.errors.append("用户已停止下载")
            elif not completed:
                result.errors.append(f"{name}: {last_error or '远程图片下载失败'}")
            if progress_callback is not None:
                progress_callback(index, len(urls), name)
            if not completed and result.errors and result.errors[-1] == "用户已停止下载":
                break
            if self.delay:
                time.sleep(self.delay)
        return result

