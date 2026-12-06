"""Small six-thread HTTP downloader for large QQ client archives.

gh-proxy throttles a single connection heavily; six range requests to the same
asset are what keeps a 260 MB AppImage practical. Every segment writes at its own
offset, so no reassembly copy is needed. Servers that ignore Range fall back to a
single resumable stream.
"""
from __future__ import annotations

import hashlib
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

PROXY_V4 = "https://v4.gh-proxy.org/"
THREADS = 6
CHUNK = 256 * 1024
TIMEOUT = 20.0
SEGMENT_ATTEMPTS = 6
MIN_SEGMENT_BYTES = 1024 * 1024
#: v4.gh-proxy accepts about four simultaneous range connections; a fifth and
#: sixth connection sit in the proxy without sending a byte. Keep six workers
#: (the requested shape) but gate their actual requests.
MAX_PARALLEL_REQUESTS = 4
#: A worker that has completed its bytes but is still retrying must not keep the
#: whole startup blocked forever. After this deadline the part is discarded and
#: the single-stream path takes over.
SEGMENT_JOIN_TIMEOUT = 60.0


class DownloadError(RuntimeError):
    pass


def proxy_v4(url: str) -> str:
    """Prefix a GitHub asset through the hard-coded v4 gh-proxy."""
    text = str(url or "").strip()
    if not text.startswith("https://github.com/"):
        return text
    return PROXY_V4 + text


def _size_from_range(url: str) -> int | None:
    request = urllib.request.Request(url, headers={"Range": "bytes=0-0",
                                                    "User-Agent": "QSICK"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            if response.status != 206:
                return None
            value = response.headers.get("Content-Range", "")
            total = value.rsplit("/", 1)[-1]
            return int(total) if total.isdigit() else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _write_part(url: str, part: Path, offset: int, end: int,
                lock: threading.Lock, report, stop: threading.Event,
                gate: threading.Semaphore) -> None:
    cursor = offset
    for attempt in range(SEGMENT_ATTEMPTS):
        try:
            if stop.is_set():
                raise DownloadError("segment stopped")
            request = urllib.request.Request(url, headers={
                "Range": f"bytes={cursor}-{end}", "User-Agent": "QSICK"})
            with gate:
                response_context = urllib.request.urlopen(request, timeout=TIMEOUT)
                with response_context as response:
                    if response.status != 206:
                        raise DownloadError(f"server ignored Range: HTTP {response.status}")
                    with lock:
                        handle = part.open("r+b")
                    try:
                        while cursor <= end:
                            if stop.is_set():
                                raise DownloadError("segment stopped")
                            block = response.read(min(CHUNK, end - cursor + 1))
                            if not block:
                                break
                            with lock:
                                handle.seek(cursor)
                                handle.write(block)
                            cursor += len(block)
                            if report is not None:
                                report(len(block))
                    finally:
                        handle.close()
                    if cursor <= end:
                        raise DownloadError("segment ended early")
                    return
        except Exception as exc:  # noqa: BLE001 - retry from the last written byte
            if stop.is_set():
                raise DownloadError("segment stopped") from exc
            if attempt + 1 >= SEGMENT_ATTEMPTS:
                raise DownloadError(str(exc)) from exc
            time.sleep(0.4 * (attempt + 1))


def _download_segmented(url: str, part: Path, total: int, threads: int, report) -> None:
    part.unlink(missing_ok=True)
    with part.open("wb") as handle:
        handle.truncate(total)
    lock = threading.Lock()
    stop = threading.Event()
    gate = threading.Semaphore(MAX_PARALLEL_REQUESTS)
    errors: list[BaseException] = []
    written = 0

    def report_bytes(n: int) -> None:
        nonlocal written
        with lock:
            written += n
        if report is not None:
            report(n)

    def run(index: int) -> None:
        start = total * index // threads
        end = total * (index + 1) // threads - 1
        if end < start:
            return
        try:
            _write_part(url, part, start, end, lock, report_bytes, stop, gate)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    workers = [threading.Thread(target=run, args=(index,), daemon=True)
               for index in range(threads)]
    for worker in workers:
        worker.start()
    deadline = time.monotonic() + SEGMENT_JOIN_TIMEOUT
    # Do not wait for a worker that has already delivered its bytes but is still
    # retrying a different range. The byte counter is the completion signal.
    while written < total and not errors and time.monotonic() < deadline:
        time.sleep(0.05)
    if written >= total:
        stop.set()
        grace = time.monotonic() + 2.0
        for worker in workers:
            worker.join(timeout=max(0.0, grace - time.monotonic()))
        return
    stop.set()
    part.unlink(missing_ok=True)
    if errors:
        raise DownloadError(str(errors[0]))
    raise DownloadError("segment workers stalled")


def _download_single(url: str, part: Path, report) -> None:
    resume = part.stat().st_size if part.is_file() else 0
    headers = {"User-Agent": "QSICK"}
    if resume:
        headers["Range"] = f"bytes={resume}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        mode = "ab" if resume and response.status == 206 else "wb"
        with part.open(mode) as handle:
            if mode == "wb":
                resume = 0
            while True:
                block = response.read(CHUNK)
                if not block:
                    break
                handle.write(block)
                if report is not None:
                    report(len(block))


def download(url: str, target: Path, *, threads: int = THREADS,
             expected_size: int | None = None,
             expected_sha256: str | None = None,
             report=None, proxy: str | None = None) -> Path:
    """Download ``url`` to ``target``, preferring six range requests.

    ``proxy='v4'`` applies :data:`PROXY_V4` for GitHub assets. A partial
    ``.part`` is retained for a later retry if the transfer fails; it is renamed
    only after size and optional SHA-256 validation.
    """
    source = proxy_v4(url) if proxy == "v4" else str(url)
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    total = _size_from_range(source)
    if expected_size:
        total = expected_size
    if total is not None and total >= MIN_SEGMENT_BYTES and threads > 1:
        try:
            _download_segmented(source, part, total, max(1, int(threads)), report)
        except DownloadError:
            part.unlink(missing_ok=True)
            _download_single(source, part, report)
    else:
        _download_single(source, part, report)

    size = part.stat().st_size if part.is_file() else 0
    if expected_size and size != expected_size:
        raise DownloadError(
            f"download incomplete: got {size} bytes, expected {expected_size}")
    if expected_sha256:
        digest = hashlib.sha256()
        with part.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        actual = digest.hexdigest()
        if actual.lower() != expected_sha256.lower():
            part.unlink(missing_ok=True)
            raise DownloadError("download sha256 mismatch")
    part.replace(target)
    return target
