"""Six-thread downloader used by Linux AppImage and Windows archives."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from qsick import parallel_download


def _serve(payload: bytes):
    seen: list[str] = []
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib API
            header = self.headers.get("Range", "")
            with lock:
                seen.append(header)
            if header == "bytes=0-0":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(payload)}")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(payload[:1])
                return
            if header.startswith("bytes="):
                start, end = header[6:].split("-", 1)
                start_i, end_i = int(start), int(end)
                chunk = payload[start_i:end_i + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start_i}-{end_i}/{len(payload)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            return

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler), seen


def test_download_uses_six_range_requests(tmp_path, monkeypatch):
    payload = bytes(index % 251 for index in range(2 * 1024 * 1024))
    server, seen = _serve(payload)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        target = tmp_path / "client.bin"
        parallel_download.download(
            f"http://127.0.0.1:{server.server_port}/client.bin", target,
            threads=6, expected_size=len(payload))
        assert target.read_bytes() == payload
        # One probe plus six segments.
        assert len(seen) == 7, seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_proxy_v4_only_rewrites_github():
    assert parallel_download.proxy_v4("https://github.com/a/b") == (
        parallel_download.PROXY_V4 + "https://github.com/a/b")
    assert parallel_download.proxy_v4("https://example.com/a") == "https://example.com/a"


def test_stalled_segment_falls_back_and_does_not_hang(tmp_path, monkeypatch):
    """One silent Range worker must not keep the whole download waiting forever."""
    import time

    payload = bytes(index % 251 for index in range(4 * 1024 * 1024))
    release = threading.Event()

    class StallingHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib API
            header = self.headers.get("Range", "")
            if header == "bytes=0-0":
                self.send_response(206)
                self.send_header("Content-Range", f"bytes 0-0/{len(payload)}")
                self.send_header("Content-Length", "1")
                self.end_headers()
                self.wfile.write(payload[:1])
                return
            if header == "bytes=0-" or not header:
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            start, end = header[6:].split("-", 1)
            if int(start) == 0:
                # Leave this connection silent until the test releases it. The
                # observer must time out and use the single-stream fallback.
                release.wait(5)
                return
            start_i, end_i = int(start), int(end)
            chunk = payload[start_i:end_i + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start_i}-{end_i}/{len(payload)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.end_headers()
            self.wfile.write(chunk)

        def log_message(self, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), StallingHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(parallel_download, "SEGMENT_JOIN_TIMEOUT", 0.5)
    monkeypatch.setattr(parallel_download, "TIMEOUT", 0.5)
    try:
        target = tmp_path / "client.bin"
        started = time.monotonic()
        parallel_download.download(
            f"http://127.0.0.1:{server.server_port}/client.bin", target,
            threads=6, expected_size=len(payload))
        assert time.monotonic() - started < 5
        assert target.read_bytes() == payload
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
