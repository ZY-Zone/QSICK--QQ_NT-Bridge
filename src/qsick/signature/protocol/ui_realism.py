"""Opt-in QQ UI/client-shaped network layers (5.1–5.4).

The signature protocol only needs the MSF connection.  These helpers reproduce
the separable, externally observable behaviours that the official desktop
client adds after/around login:

* 5.1 beacon uploads over TLS/HTTP2 and QUIC/HTTP3;
* 5.2 a TLS 1.3 reachability probe to an RDT/CDN edge (incomplete, no practical
  value, and disabled by default);
* 5.3 one NTP query after online, whose offset calibrates the protocol clock;
* 5.4 first-login emoji resource preload/download with content deduplication.

5.1 and 5.3 are enabled by default in :class:`EngineConfig`.  Layer 5.2 is an
incomplete, no-value experiment: it cannot issue a real HTTP resource request,
so it is disabled by default and retained only for research/compatibility.
Layer 5.4 is opt-in and defaults off because of its bandwidth/disk impact.
RDT endpoints are HTTPS content-delivery nodes behind service-assigned labels,
not a separate framed transport.  A captured node is therefore only a probe
target; the complete hostname can be overridden by the operator.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import hmac
import json
import logging
import os
import secrets
import shutil
import ssl
import struct
import time
import urllib.parse
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import httpx

from .clock import ProtocolClock

logger = logging.getLogger(__name__)

NTP_EPOCH_DELTA = 2_208_988_800
MANIFEST_VERSION = 1
_MANIFEST_NAME = "manifest.json"
_DOWNLOAD_CHUNK = 256 * 1024

_BEACON_PAGE_URL = (
    "app://./renderer/index.html?"
    "webcontentsid%3D2%26processGroupNS%3DcreateBlankWindow1#/main/message"
)
_BEACON_PAGE_QUERY = "?webcontentsid%3D2%26processGroupNS%3DcreateBlankWindow1"
_BEACON_SDK_VERSION = "4.7.0-web"
_BEACON_H5_SDK_VERSION = "4.5.4"
_BEACON_WEB_CORE_VERSION = "537.36"
_BEACON_CHROME_VERSION = "144.0.7559.60"
_BEACON_ELECTRON_VERSION = "40.0.0"
_BEACON_APP_ID = "537410844"
_BEACON_DISPLAY = "2560*1600*1"
_BEACON_RESOLUTION = "2560"


def _new_beacon_session_id() -> str:
    """Return a fresh 16-digit browser-session id."""

    return f"{secrets.randbelow(10**16):016d}"


def _beacon_user_agent(platform: str, qq_version: str) -> str:
    system = (
        "Windows NT 10.0; Win64; x64"
        if str(platform).strip().lower() == "windows"
        else "X11; Linux x86_64"
    )
    return (
        f"Mozilla/5.0 ({system}) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"QQ/{qq_version} Chrome/{_BEACON_CHROME_VERSION} "
        f"Electron/{_BEACON_ELECTRON_VERSION} Safari/537.36 "
        f"QqAppId/{_BEACON_APP_ID}"
    )


# ---------------------------------------------------------------------------
# 5.1 beacon: TLS/HTTP2 and QUIC/HTTP3
# ---------------------------------------------------------------------------


@dataclasses.dataclass(slots=True)
class BeaconSession:
    """Per-engine Beacon identity and monotonic heartbeat event state."""

    start_ms: int = dataclasses.field(
        default_factory=lambda: int(time.time() * 1000)
    )
    session_id: str = dataclasses.field(default_factory=_new_beacon_session_id)
    device_id: str = dataclasses.field(
        default_factory=lambda: secrets.token_hex(16)
    )
    uin: str = ""
    event_id: int = 2
    heartbeat_count: int = 1

    def payload(self, config: Any) -> dict[str, Any]:
        return _beacon_payload(
            config.ui_beacon_appkey,
            config.qq_version,
            uin=self.uin,
            device_id=self.device_id,
            platform=getattr(config, "platform", "linux"),
            session_id=self.session_id,
            session_start_ms=self.start_ms,
            event_id=self.event_id,
            heartbeat_count=self.heartbeat_count,
        )

    def advance(self) -> None:
        self.event_id += 1
        self.heartbeat_count += 1


def _beacon_payload(
    appkey: str,
    qq_version: str,
    *,
    uin: str = "",
    device_id: str = "",
    platform: str = "linux",
    session_id: str = "",
    session_start_ms: int | None = None,
    event_id: int = 2,
    heartbeat_count: int = 1,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Build the QQ Web-SDK heartbeat body recovered from live traffic.

    The fields and values mirror the captured ``ev_bas_ntpc_heartbeat`` upload:
    the top-level envelope, the 12 common SDK keys and the 43-key event map.
    The running account UIN, engine-GUID-derived device id and a per-session id
    are part of the real SDK shape.  Tokens, signatures, passwords and message
    content are never included.
    """

    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    session_start = now if session_start_ms is None else int(session_start_ms)
    session = str(session_id or "").strip() or _new_beacon_session_id()
    device = str(device_id or "").strip() or secrets.token_hex(16)
    account = str(uin or "").strip()
    if account == "0":
        account = ""
    version = str(qq_version or "").strip()
    platform_name = str(platform or "linux").strip().lower()
    hardware_os = "windows" if platform_name == "windows" else "linux"
    scenes_version = version.split("-", 1)[0]
    event_text = str(int(event_id))
    page_state = json.dumps(
        {
            "cur_pg": {
                "ref_pg": {"pgid": "vr_page_none"},
                "ref_ele": {},
                "pgid": "pg_mainpage_pc",
                "panel_style": 1,
                "main_panel_mode": 0,
            },
            "heartbeat_increment_cnt": int(heartbeat_count),
        },
        separators=(",", ":"),
    )
    common = {
        "A2": device,
        "A8": "",
        "A12": "en-US",
        "A17": _BEACON_DISPLAY,
        "A23": "",
        "A50": "",
        "A76": f"{appkey}_{session_start}",
        "A101": _beacon_user_agent(platform_name, version),
        "A102": _BEACON_PAGE_URL,
        "A104": "",
        "A119": _BEACON_PAGE_QUERY,
        "A153": "",
    }
    heartbeat = {
        "platform": "pc",
        "hardware_os": hardware_os,
        "os_version": "",
        "target_sdk": "0",
        "resolution": _BEACON_RESOLUTION,
        "dpi": "96",
        "brand": "",
        "mf": "",
        "model": "",
        "web_core_type": "webkit",
        "web_core_version": _BEACON_WEB_CORE_VERSION,
        "web_channel": "",
        "network_type": "4g",
        "dt_sdkversion_h5": _BEACON_H5_SDK_VERSION,
        "dt_omgid": "",
        "dt_sessionid_h5": session,
        "ptag": "pcqq",
        "app_version": version,
        "web_version": "",
        "scenes_plat": "qq",
        "scenes_version": scenes_version,
        "dt_qq_h5": account,
        "dt_qqopenid_h5": "",
        "dt_wxopenid_h5": "",
        "dt_wbopenid_h5": "",
        "dt_mainlogin_h5": "",
        "dt_qq": "",
        "dt_qqopenid": "",
        "dt_wxopenid": "",
        "dt_wbopenid": "",
        "dt_mainlogin": "",
        "url": _BEACON_PAGE_URL,
        "ref_url": "",
        "dt_pgid": "pg_mainpage_pc",
        "dt_ref_pgid": "vr_page_none",
        "dt_pgstp": "1",
        "dt_eventid_h5": event_text,
        "dt_uid": "",
        "udf_kv": page_state,
        "A99": "N",
        "A100": event_text,
        "A72": _BEACON_SDK_VERSION,
        "A88": str(session_start),
    }
    return {
        "appVersion": "",
        "sdkId": "js",
        "sdkVersion": _BEACON_SDK_VERSION,
        "mainAppKey": appkey,
        "platformId": 3,
        "common": common,
        "events": [
            {
                "eventCode": "ev_bas_ntpc_heartbeat",
                "eventTime": str(now),
                "mapValue": heartbeat,
            }
        ],
    }


async def beacon_h2(
    host: str,
    path: str,
    appkey: str,
    body: dict[str, Any],
    *,
    timeout: float,
    qq_version: str = "",
    user_agent: str = "",
) -> dict[str, Any]:
    """POST one beacon over TLS with HTTP/2 required."""

    url = httpx.URL(
        f"https://{host}{path}",
        params={"appkey": appkey},
    )
    timeout_config = httpx.Timeout(timeout)
    async with httpx.AsyncClient(
        http2=True,
        timeout=timeout_config,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        response = await client.post(
            url,
            json=body,
            headers={
                "content-type": "application/json;charset=utf-8",
                "user-agent": (
                    user_agent
                    or (f"QQ/{qq_version}" if qq_version else "QQ")
                ),
            },
        )
    if response.http_version != "HTTP/2":
        raise RuntimeError(
            f"beacon TLS negotiated {response.http_version or 'unknown'} instead of HTTP/2"
        )
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f"beacon HTTP/2 returned {response.status_code}")
    return {
        "transport": "h2",
        "status": response.status_code,
        "http_version": response.http_version,
    }


async def beacon_h3(
    host: str,
    path: str,
    appkey: str,
    body: dict[str, Any],
    *,
    timeout: float,
    qq_version: str = "",
    user_agent: str = "",
    port: int = 443,
) -> dict[str, Any]:
    """POST one beacon over a real QUIC v1 + HTTP/3 connection."""

    # Keep optional/heavy HTTP/3 imports out of normal signature-mode startup.
    import certifi
    from aioquic.asyncio import connect as quic_connect
    from aioquic.asyncio.protocol import QuicConnectionProtocol
    from aioquic.h3.connection import H3_ALPN, H3Connection
    from aioquic.h3.events import DataReceived, HeadersReceived
    from aioquic.quic.configuration import QuicConfiguration

    query = urllib.parse.urlencode({"appkey": appkey})
    request_path = path + ("&" if "?" in path else "?") + query
    payload = json.dumps(body, separators=(",", ":")).encode("utf-8")

    class _BeaconProtocol(QuicConnectionProtocol):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._http = H3Connection(self._quic)
            self._requests: dict[int, dict[str, Any]] = {}

        async def post(self, authority: str, target: str) -> dict[str, Any]:
            stream_id = self._quic.get_next_available_stream_id()
            ready = asyncio.Event()
            state: dict[str, Any] = {
                "status": None,
                "event": ready,
                "ended": False,
            }
            self._requests[stream_id] = state
            headers = [
                (b":method", b"POST"),
                (b":scheme", b"https"),
                (b":authority", authority.encode("ascii")),
                (b":path", target.encode("ascii")),
                (b"content-type", b"application/json;charset=utf-8"),
                (
                    b"user-agent",
                    (
                        user_agent
                        or (f"QQ/{qq_version}" if qq_version else "QQ")
                    ).encode("ascii"),
                ),
            ]
            self._http.send_headers(stream_id, headers, end_stream=False)
            self._http.send_data(stream_id, payload, end_stream=True)
            self.transmit()
            await ready.wait()
            return state

        def quic_event_received(self, event: Any) -> None:
            super().quic_event_received(event)
            for http_event in self._http.handle_event(event):
                if isinstance(http_event, HeadersReceived):
                    state = self._requests.get(http_event.stream_id)
                    if state is not None:
                        for name, value in http_event.headers:
                            if name == b":status":
                                state["status"] = int(value)
                        if http_event.stream_ended:
                            state["ended"] = True
                            state["event"].set()
                elif isinstance(http_event, DataReceived):
                    state = self._requests.get(http_event.stream_id)
                    if state is not None and http_event.stream_ended:
                        state["ended"] = True
                        state["event"].set()

    configuration = QuicConfiguration(
        is_client=True,
        alpn_protocols=H3_ALPN,
        server_name=host,
        verify_mode=ssl.CERT_REQUIRED,
        idle_timeout=max(2.0, timeout),
    )
    configuration.load_verify_locations(cafile=certifi.where())
    try:
        async with asyncio.timeout(timeout):
            async with quic_connect(
                host,
                port,
                configuration=configuration,
                create_protocol=_BeaconProtocol,
            ) as protocol:
                result = await protocol.post(host, request_path)
    except TimeoutError as exc:
        raise RuntimeError("beacon HTTP/3 timed out") from exc
    status = result.get("status")
    if status is None:
        raise RuntimeError("beacon HTTP/3 returned no :status header")
    if not 200 <= int(status) < 300:
        raise RuntimeError(f"beacon HTTP/3 returned {status}")
    return {
        "transport": "h3",
        "status": int(status),
        "http_version": "HTTP/3",
    }


async def beacon_probe(
    config: Any,
    *,
    session: BeaconSession | None = None,
) -> list[dict[str, Any]]:
    """Run all configured beacon transports once and return per-result info."""

    active = session if session is not None else BeaconSession()
    body = active.payload(config)
    active.advance()
    user_agent = str(body.get("common", {}).get("A101") or "")
    hosts = [mode.strip() for mode in config.ui_beacon_transports.split(",") if mode.strip()]
    tasks = []
    for mode in hosts:
        if mode == "h2":
            tasks.append(
                beacon_h2(
                    config.ui_beacon_host,
                    config.ui_beacon_path,
                    config.ui_beacon_appkey,
                    body,
                    timeout=config.ui_network_timeout,
                    qq_version=config.qq_version,
                    user_agent=user_agent,
                )
            )
        elif mode == "h3":
            tasks.append(
                beacon_h3(
                    config.ui_beacon_host,
                    config.ui_beacon_path,
                    config.ui_beacon_appkey,
                    body,
                    timeout=config.ui_network_timeout,
                    qq_version=config.qq_version,
                    user_agent=user_agent,
                )
            )
    values = await asyncio.gather(*tasks, return_exceptions=True)
    results: list[dict[str, Any]] = []
    for mode, value in zip(hosts, values):
        if isinstance(value, BaseException):
            if isinstance(value, asyncio.CancelledError):
                raise value
            results.append({"transport": mode, "ok": False, "error": str(value)})
        else:
            results.append({"ok": True, **value})
    return results


# ---------------------------------------------------------------------------
# 5.2 experimental/incomplete RDT/CDN TLS probe (no practical value; default off)
# ---------------------------------------------------------------------------


def _rdt_ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    # The official RDT flows in all three captures offered no ALPN.
    return context


async def rdt_probe_once(
    host: str,
    *,
    port: int = 49156,
    timeout: float = 10.0,
    keepalive: float = 60.0,
    on_connected: Callable[[], None] | None = None,
    on_disconnected: Callable[[], None] | None = None,
) -> str:
    """Open a TLS 1.3 connection to a captured RDT/CDN node and drain it.

    RDT hosts are HTTP/1.1 content-delivery endpoints behind server-assigned
    labels, not a private framed transport.  A bare host label has no signed
    resource URL, so a real HTTP request cannot be issued here; the server
    closes the idle TLS connection.  This helper therefore measures TLS
    reachability and peer lifetime only.  It does not fabricate a long-lived
    RDT session, send guessed private frames, or keep a half-open socket.
    This layer is an incomplete experiment of no practical value and is
    disabled by default; it remains only for research and compatibility.
    """

    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(
            host,
            port,
            ssl=_rdt_ssl_context(),
            server_hostname=host,
        ),
        timeout,
    )
    try:
        ssl_object = writer.get_extra_info("ssl_object")
        version = ssl_object.version() if ssl_object is not None else ""
        if version != "TLSv1.3":
            raise RuntimeError(f"RDT negotiated {version or 'no TLS'} instead of TLSv1.3")
        if on_connected is not None:
            on_connected()
        while True:
            try:
                data = await asyncio.wait_for(reader.read(65536), keepalive)
            except TimeoutError:
                # The session is intentionally idle.  Loop to remain responsive
                # to cancellation and to peer EOF.
                continue
            if not data:
                return "peer closed"
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()
        if on_disconnected is not None:
            on_disconnected()


def _ntp_metrics(
    t1: float, t2: float, t3: float, t4: float
) -> tuple[float, float]:
    """Return ``(rtt_ms, offset_ms)`` for one NTP exchange.

    The offset is server time minus local time, so it can be added to the
    local protocol clock.
    """

    rtt_ms = ((t4 - t1) - (t3 - t2)) * 1000.0
    # t2/t3 are server timestamps, t1/t4 are local timestamps.  Positive means
    # the server is ahead of this host.
    offset_ms = ((t2 - t1) + (t3 - t4)) * 500.0
    return round(max(0.0, rtt_ms), 3), round(offset_ms, 3)


async def ntp_query(
    server: str,
    *,
    port: int = 123,
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Send one RFC-style NTP client request and validate the reply."""

    loop = asyncio.get_running_loop()
    incoming: asyncio.Queue[bytes] = asyncio.Queue()

    class _Protocol(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: Any) -> None:
            incoming.put_nowait(data)

        def error_received(self, exc: Exception) -> None:
            incoming.put_nowait(exc)  # type: ignore[arg-type]

    transport, _ = await loop.create_datagram_endpoint(
        _Protocol, remote_addr=(server, port)
    )
    try:
        t1 = time.time()
        seconds = int(t1) + NTP_EPOCH_DELTA
        fraction = int((t1 - int(t1)) * (1 << 32)) & 0xFFFFFFFF
        transmit = struct.pack("!II", seconds, fraction)
        packet = bytearray(48)
        packet[0] = 0x1B  # LI=0, VN=3, Mode=3 (client)
        packet[40:48] = transmit
        transport.sendto(bytes(packet))
        response = await asyncio.wait_for(incoming.get(), timeout)
        t4 = time.time()
    finally:
        transport.close()
    if isinstance(response, Exception):
        raise RuntimeError(f"NTP socket error: {response}")
    if len(response) < 48 or not isinstance(response, (bytes, bytearray)):
        raise RuntimeError("NTP response is shorter than 48 bytes")
    response = bytes(response)
    mode = response[0] & 0x07
    stratum = response[1]
    if mode not in (4, 5):
        raise RuntimeError(f"NTP response has unexpected mode {mode}")
    if stratum == 0 or stratum >= 16:
        raise RuntimeError(f"NTP server is unsynchronised (stratum {stratum})")
    if response[24:32] != transmit:
        raise RuntimeError("NTP originate timestamp does not match the request")
    server_receive_sec, server_receive_frac = struct.unpack("!II", response[32:40])
    server_transmit_sec, server_transmit_frac = struct.unpack("!II", response[40:48])
    t2 = server_receive_sec - NTP_EPOCH_DELTA + server_receive_frac / (1 << 32)
    t3 = server_transmit_sec - NTP_EPOCH_DELTA + server_transmit_frac / (1 << 32)
    rtt_ms, offset_ms = _ntp_metrics(t1, t2, t3, t4)
    return {
        "rtt_ms": rtt_ms,
        "offset_ms": offset_ms,
        "stratum": stratum,
    }


# ---------------------------------------------------------------------------
# 5.4 emoji preload/download with persistent content deduplication
# ---------------------------------------------------------------------------


def _extension(name: str) -> str:
    suffix = Path(urllib.parse.urlsplit(name).path).suffix.lower()
    if suffix and len(suffix) <= 12 and suffix[1:].isalnum():
        return suffix
    return ".bin"


def _empty_manifest() -> dict[str, Any]:
    return {
        "version": MANIFEST_VERSION,
        "uin_salt": secrets.token_hex(16),
        "entries": {},
        "local_sources": {},
        "urls": {},
        "completed": [],
    }


def _load_manifest(path: Path) -> tuple[dict[str, Any], str]:
    if not path.exists():
        return _empty_manifest(), ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or raw.get("version") != MANIFEST_VERSION:
            raise ValueError("unsupported manifest version")
        if not isinstance(raw.get("entries"), dict):
            raise ValueError("manifest entries are not an object")
        if not isinstance(raw.get("local_sources"), dict):
            raise ValueError("manifest local_sources are not an object")
        if not isinstance(raw.get("urls"), dict):
            raise ValueError("manifest urls are not an object")
        if not isinstance(raw.get("completed"), list):
            raise ValueError("manifest completed is not a list")
        if not isinstance(raw.get("uin_salt"), str) or not raw["uin_salt"]:
            raw["uin_salt"] = secrets.token_hex(16)
        return raw, ""
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        backup = path.with_name(f"manifest.corrupt-{int(time.time())}.json")
        with contextlib.suppress(OSError):
            path.replace(backup)
        return _empty_manifest(), f"manifest unreadable ({exc}); started a new index"


def _save_manifest(path: Path, manifest: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".manifest-{os.getpid()}-{secrets.token_hex(4)}.tmp")
    temp.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, path)


def _manifest_uin_marker(manifest: dict[str, Any], uin: str) -> str:
    return hmac.new(
        str(manifest["uin_salt"]).encode("ascii"),
        uin.encode("ascii", "replace"),
        hashlib.sha256,
    ).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(_DOWNLOAD_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _object_path(cache_dir: Path, sha: str, extension: str) -> Path:
    return cache_dir / "objects" / sha[:2] / f"{sha}{extension}"


def _ensure_object(
    cache_dir: Path,
    manifest: dict[str, Any],
    sha: str,
    source_path: Path | None = None,
    extension: str | None = None,
) -> Path:
    entry = manifest["entries"].get(sha)
    if entry is not None:
        existing = cache_dir / entry["path"]
        if existing.is_file() and existing.stat().st_size == int(entry["size"]):
            return existing
    if source_path is None:
        raise FileNotFoundError(f"deduplicated object {sha} is missing from cache")
    chosen_extension = str((entry or {}).get("extension") or extension or source_path.suffix.lower())
    destination = _object_path(cache_dir, sha, chosen_extension or ".bin")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f".{sha}-{secrets.token_hex(4)}.tmp")
    try:
        with source_path.open("rb") as source, temp.open("wb") as target:
            shutil.copyfileobj(source, target, length=_DOWNLOAD_CHUNK)
        os.replace(temp, destination)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()
    if entry is not None:
        entry["path"] = str(destination.relative_to(cache_dir))
        entry["size"] = destination.stat().st_size
        entry["extension"] = chosen_extension
    return destination


def _local_import(
    source: Path,
    cache_dir: Path,
    manifest: dict[str, Any],
    manifest_path: Path,
    *,
    min_bytes: int,
) -> dict[str, Any]:
    report = {
        "scans": 1,
        "copied": 0,
        "downloaded": 0,
        "deduplicated": 0,
        "skipped": 0,
        "bytes": 0,
        "errors": [],
    }
    if not source.exists():
        report["errors"].append(f"emoji source does not exist: {source}")
        return report
    candidates: Iterable[Path]
    if source.is_file():
        candidates = (source,)
    else:
        candidates = (item for item in source.rglob("*") if item.is_file())
    for path in candidates:
        try:
            resolved = path.resolve()
            stat = resolved.stat()
            if not resolved.is_file() or stat.st_size < min_bytes:
                report["skipped"] += 1
                continue
            key = str(resolved)
            prior = manifest["local_sources"].get(key)
            if (
                isinstance(prior, dict)
                and prior.get("size") == stat.st_size
                and prior.get("mtime_ns") == stat.st_mtime_ns
                and (cache_dir / manifest["entries"].get(prior.get("sha256"), {}).get("path", "__missing__")).is_file()
            ):
                report["skipped"] += 1
                continue
            sha = _sha256_file(resolved)
            extension = _extension(resolved.name)
            existed = sha in manifest["entries"]
            if existed:
                _ensure_object(cache_dir, manifest, sha, resolved, extension)
                report["deduplicated"] += 1
            else:
                destination = _ensure_object(cache_dir, manifest, sha, resolved, extension)
                manifest["entries"][sha] = {
                    "sha256": sha,
                    "size": destination.stat().st_size,
                    "extension": extension,
                    "path": str(destination.relative_to(cache_dir)),
                    "name": resolved.name,
                    "first_seen": int(time.time()),
                    "sources": [{"kind": "local", "path": key}],
                }
                report["copied"] += 1
                report["bytes"] += destination.stat().st_size
            manifest["local_sources"][key] = {
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": sha,
            }
            _save_manifest(manifest_path, manifest)
        except OSError as exc:
            report["errors"].append(f"{path}: {exc}")
            continue
    return report


def _merge_report(total: dict[str, Any], part: dict[str, Any]) -> None:
    for key in ("scans", "copied", "downloaded", "deduplicated", "skipped", "bytes"):
        total[key] += int(part.get(key) or 0)
    for error in part.get("errors", []):
        if error and error not in total["errors"]:
            total["errors"].append(error)


async def _download_emoji_url(
    url: str,
    cache_dir: Path,
    manifest: dict[str, Any],
    manifest_path: Path,
    *,
    timeout: float,
) -> tuple[dict[str, Any], str]:
    report = {
        "scans": 0,
        "copied": 0,
        "downloaded": 0,
        "deduplicated": 0,
        "skipped": 0,
        "bytes": 0,
        "errors": [],
    }
    if url in manifest["urls"]:
        sha = str(manifest["urls"][url])
        entry = manifest["entries"].get(sha)
        if entry is not None and (cache_dir / entry["path"]).is_file():
            report["skipped"] += 1
            return report, sha
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        report["errors"].append("emoji URL must be http:// or https://")
        return report, ""
    downloads = cache_dir / "downloads"
    downloads.mkdir(parents=True, exist_ok=True)
    temp = downloads / f".{secrets.token_hex(8)}.part"
    digest = hashlib.sha256()
    size = 0
    try:
        timeout_config = httpx.Timeout(timeout)
        async with httpx.AsyncClient(
            timeout=timeout_config,
            follow_redirects=True,
            trust_env=False,
        ) as client:
            async with client.stream("GET", url) as response:
                if not 200 <= response.status_code < 300:
                    raise RuntimeError(f"emoji URL returned {response.status_code}")
                with temp.open("wb") as handle:
                    async for chunk in response.aiter_bytes(_DOWNLOAD_CHUNK):
                        handle.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
        report["downloaded"] += 1
        sha = digest.hexdigest()
        extension = _extension(parsed.path)
        existed = sha in manifest["entries"]
        if existed:
            _ensure_object(cache_dir, manifest, sha, temp, extension)
            report["deduplicated"] += 1
        else:
            destination = _ensure_object(cache_dir, manifest, sha, temp, extension)
            manifest["entries"][sha] = {
                "sha256": sha,
                "size": destination.stat().st_size,
                "extension": extension,
                "path": str(destination.relative_to(cache_dir)),
                "name": Path(parsed.path).name or sha,
                "first_seen": int(time.time()),
                "sources": [{"kind": "url", "url": url}],
            }
            report["copied"] += 1
            report["bytes"] += destination.stat().st_size
        manifest["urls"][url] = sha
        _save_manifest(manifest_path, manifest)
        return report, sha
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - one failed fetch must not abort login
        report["errors"].append(f"{url}: {exc}")
        return report, ""
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()


async def run_emoji_warmup(
    *,
    uin: str,
    source: str,
    urls: Iterable[str],
    cache_dir: str,
    min_bytes: int,
    timeout: float,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Prepare first-login emoji resources once per UIN with deduplication."""

    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    manifest_path = cache / _MANIFEST_NAME
    manifest, warning = _load_manifest(manifest_path)
    total: dict[str, Any] = {
        "scans": 0,
        "copied": 0,
        "downloaded": 0,
        "deduplicated": 0,
        "skipped": 0,
        "bytes": 0,
        "errors": [],
    }
    if warning:
        total["errors"].append(warning)
    marker = _manifest_uin_marker(manifest, uin)
    if marker in manifest["completed"]:
        total["skipped"] += 1
        total["completed"] = True
        total["already_completed"] = True
        return total

    source_list = [item.strip() for item in source.splitlines() if item.strip()]
    url_list = [item.strip() for item in urls if item.strip()]
    if not source_list and not url_list:
        entries = manifest["entries"]
        missing = [
            sha
            for sha, entry in entries.items()
            if not (cache / str(entry.get("path", ""))).is_file()
        ]
        if entries and not missing:
            # A cache prepared offline is a valid preload source: no network or
            # original QQ directory is needed on the actual first login.
            total["skipped"] += len(entries)
            marker = _manifest_uin_marker(manifest, uin)
            if marker not in manifest["completed"]:
                manifest["completed"].append(marker)
                _save_manifest(manifest_path, manifest)
            total["completed"] = True
            total["preloaded"] = True
            return total
        if entries and missing:
            total["errors"].append(
                f"preloaded emoji cache is missing {len(missing)} object(s)"
            )
        else:
            total["errors"].append(
                "ui_emoji has no source directory, URLs or preloaded cache"
            )
        total["completed"] = False
        return total
    for item in source_list:
        part = await asyncio.to_thread(
            _local_import,
            Path(item),
            cache,
            manifest,
            manifest_path,
            min_bytes=min_bytes,
        )
        _merge_report(total, part)
        if on_progress is not None:
            on_progress(total)
    for url in url_list:
        part, _sha = await _download_emoji_url(
            url,
            cache,
            manifest,
            manifest_path,
            timeout=timeout,
        )
        _merge_report(total, part)
        if on_progress is not None:
            on_progress(total)
    if not total["errors"]:
        marker = _manifest_uin_marker(manifest, uin)
        if marker not in manifest["completed"]:
            manifest["completed"].append(marker)
            _save_manifest(manifest_path, manifest)
        total["completed"] = True
    else:
        total["completed"] = False
    return total


# ---------------------------------------------------------------------------
# Login-scoped supervisor
# ---------------------------------------------------------------------------


class UiRealismLayer:
    """Supervises only the UI-shaped layers that the operator enabled."""

    def __init__(
        self,
        config: Any,
        default_cache_dir: str | Path,
        record: Callable[..., None],
        *,
        clock: ProtocolClock | None = None,
    ) -> None:
        self.config = config
        self.record = record
        self.clock = clock or ProtocolClock()
        self.cache_dir = Path(config.ui_emoji_cache_dir or default_cache_dir)
        self._ntp_done = False
        self._emoji_attempted: set[str] = set()
        self._beacon_session: BeaconSession | None = None

    @property
    def enabled(self) -> bool:
        return bool(
            self.config.ui_beacon
            or self.config.ui_rdt
            or self.config.ui_ntp
            or self.config.ui_emoji
        )

    async def run(self, uin: str, *, device_id: str = "") -> None:
        tasks: list[asyncio.Task[Any]] = []
        if self.config.ui_beacon:
            if self._beacon_session is None:
                self._beacon_session = BeaconSession()
            account = str(uin or "").strip()
            self._beacon_session.uin = "" if account == "0" else account
            if device_id:
                self._beacon_session.device_id = str(device_id).strip()
            tasks.append(
                asyncio.create_task(self._beacon_loop(), name="qsick-ui-beacon")
            )
        if self.config.ui_rdt:
            tasks.append(
                asyncio.create_task(self._rdt_loop(), name="qsick-ui-rdt")
            )
        if self.config.ui_ntp:
            tasks.append(asyncio.create_task(self._ntp_once(), name="qsick-ui-ntp"))
        if self.config.ui_emoji:
            tasks.append(
                asyncio.create_task(
                    self._emoji_once(uin), name="qsick-ui-emoji"
                )
            )
        if not tasks:
            return
        try:
            await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _beacon_loop(self) -> None:
        while True:
            try:
                if self._beacon_session is None:
                    self._beacon_session = BeaconSession()
                results = await beacon_probe(
                    self.config, session=self._beacon_session
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.record(
                    "beacon",
                    attempts=1,
                    failures=1,
                    last_error=f"{type(exc).__name__}: {exc}",
                )
            else:
                failures = [item for item in results if not item.get("ok")]
                self.record(
                    "beacon",
                    attempts=len(results),
                    successes=len(results) - len(failures),
                    failures=len(failures),
                    last_error="; ".join(
                        f"{item.get('transport')}: {item.get('error')}"
                        for item in failures
                    ),
                )
            await asyncio.sleep(self.config.ui_beacon_interval)

    async def _rdt_loop(self) -> None:
        while True:
            try:
                reason = await rdt_probe_once(
                    self.config.ui_rdt_host,
                    timeout=self.config.ui_network_timeout,
                    keepalive=self.config.ui_rdt_keepalive,
                    on_connected=lambda: self.record(
                        "rdt", connects=1, connected=True
                    ),
                    on_disconnected=lambda: self.record(
                        "rdt", disconnects=1, connected=False
                    ),
                )
                self.record("rdt", last_error=reason if reason else "")
            except asyncio.CancelledError:
                self.record("rdt", connected=False)
                raise
            except Exception as exc:  # noqa: BLE001
                self.record(
                    "rdt",
                    failures=1,
                    connected=False,
                    last_error=f"{type(exc).__name__}: {exc}",
                )
            # Incomplete, no-value experiment: a server-side idle close is
            # expected for a host-only probe.  Re-probe while the UI layer is
            # active, but do not turn this into a fabricated half-open socket
            # or a private keepalive frame.
            await asyncio.sleep(min(self.config.ui_rdt_keepalive, 30.0))

    async def _ntp_once(self) -> None:
        if self._ntp_done:
            return
        self._ntp_done = True
        try:
            result = await ntp_query(
                self.config.ui_ntp_server,
                timeout=min(5.0, self.config.ui_network_timeout),
            )
            offset_ms = float(result["offset_ms"])
            try:
                applied_offset_ms = self.clock.apply_ntp_offset_ms(offset_ms)
            except ValueError as exc:
                current_offset_ms = (
                    self.clock.offset_ms if self.clock.synchronized else None
                )
                self.record(
                    "ntp",
                    queries=1,
                    successes=1,
                    last_rtt_ms=float(result["rtt_ms"]),
                    last_offset_ms=offset_ms,
                    applied_offset_ms=current_offset_ms,
                    clock_synced=self.clock.synchronized,
                    last_error=f"clock calibration rejected: {exc}",
                )
                return
            self.record(
                "ntp",
                queries=1,
                successes=1,
                last_rtt_ms=float(result["rtt_ms"]),
                last_offset_ms=offset_ms,
                applied_offset_ms=applied_offset_ms,
                clock_synced=True,
                last_error="",
            )
        except asyncio.CancelledError:
            self._ntp_done = False
            raise
        except Exception as exc:  # noqa: BLE001
            self.record(
                "ntp",
                queries=1,
                failures=1,
                last_error=f"{type(exc).__name__}: {exc}",
            )

    async def _emoji_once(self, uin: str) -> None:
        if uin in self._emoji_attempted:
            return
        self._emoji_attempted.add(uin)
        try:
            report = await run_emoji_warmup(
                uin=uin,
                source=self.config.ui_emoji_source,
                urls=self.config.ui_emoji_urls,
                cache_dir=str(self.cache_dir),
                min_bytes=self.config.ui_emoji_min_bytes,
                timeout=self.config.ui_network_timeout,
            )
            self.record(
                "emoji",
                scans=int(report.get("scans", 0)),
                copied=int(report.get("copied", 0)),
                downloaded=int(report.get("downloaded", 0)),
                deduplicated=int(report.get("deduplicated", 0)),
                skipped=int(report.get("skipped", 0)),
                bytes=int(report.get("bytes", 0)),
                completed=bool(report.get("completed")),
                last_error="; ".join(report.get("errors", []))[:240],
            )
        except asyncio.CancelledError:
            self._emoji_attempted.discard(uin)
            raise
        except Exception as exc:  # noqa: BLE001
            self.record(
                "emoji", completed=False, last_error=f"{type(exc).__name__}: {exc}"
            )


__all__ = [
    "BeaconSession",
    "UiRealismLayer",
    "beacon_h2",
    "beacon_h3",
    "beacon_probe",
    "ntp_query",
    "rdt_probe_once",
    "run_emoji_warmup",
]
