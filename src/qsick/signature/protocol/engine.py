"""Async QR-login engine for QSICK's pure-protocol signature mode.

``QrLoginEngine`` is the integration surface:

* ``start()`` schedules login work and returns immediately;
* ``stop()`` cancels the work and closes the QQ connection cleanly;
* ``snapshot()`` / ``status`` is a synchronous, JSON-friendly view containing
  ``running``, ``phase``, QR URL/token/image, account fields and error state;
* ``on_state(snapshot)`` fires whenever that view changes;
* ``on_event(event)`` receives lifecycle meta events and canonical QSICK
  message envelopes (``{"qsick_cmd": "message.group"|"message.private"|
  "message.sent", "payload": ...}``); non-message pushes also fire
  ``signature_push``.

After login, the engine keeps the QQ session alive with ``Heartbeat.Alive``
and ``StatusService.SsoHeartBeat``.  A network drop keeps the verified login
state in an offline phase while the saved session is retried until the network
returns.  A ticket rejection first tries the persisted A1 through the PC
NTLogin key-exchange/easy-login path; only a missing/dead A1, or a kick, ends
the logged-in state.  An invalid session then clears the stored credentials and
either falls back to QR (once) or reports an error.  The same online connection
is used by ``MessageLayer`` for MsgPush decoding and ``MessageSvc.PbSendMsg``
sends.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import dataclasses
import inspect
import logging
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..defaults import (
    DEFAULT_BEACON_APPKEY,
    DEFAULT_BEACON_INTERVAL,
    DEFAULT_SSOHEARTBEAT_INTERVAL,
    LEGACY_BEACON_INTERVAL,
    normalize_beacon_appkey,
)
from ..sign_policy import (
    DEFAULT_SIGN_POLICY,
    SIGN_POLICIES,
    normalize_sign_policy,
)
from . import sso
from . import oidb
from .capabilities import service_methods
from .clock import ProtocolClock
from .directory import Directory
from .forward import MessageForwarder
from .forward_send import FORWARD_OPS, ForwardSender
from .history import MessageHistory
from .media_download import SignatureMediaDownloader
from .ocr import image_ocr
from .qun_notice import delete_group_notice, upload_group_notice_image
from .errors import (
    A1RefreshError,
    LoginRejected,
    MessageSendError,
    OnlineRejected,
    ProtocolError,
    SessionError,
    SignerError,
    SignerUnavailable,
    TransportError,
    UnusualDeviceRequired,
    WtLoginError,
)
from .session import (
    KNOWN_UINS_FILENAME,
    KnownUinStore,
    SessionCredentials,
    SessionData,
    SessionStore,
)
from .device_info import host_platform, report_o3_device_info
from .messaging import MSG_PUSH_COMMAND, PUSH_PARAMS_COMMAND, MessageLayer
from .qzone import QzoneCredentials
from .signer import DEFAULT_QQ_VERSION, DEFAULT_QUA, DEFAULT_SIGN_SERVER, SignerClient
from .signer import normalize_platform, normalize_protocol
from .sso import AppProfile, SsoResponse
from .transport import QqSsoClient, TransportClosed
from .ui_realism import UiRealismLayer
from .wtlogin import SERVER_PUBLIC_KEY, LoginCredentials, QrStateInfo

logger = logging.getLogger(__name__)
SEC_TOKEN_COMMAND = "trpc.o3.ecdh_access.EcdhAccess.SsoEstablishShareKey"


def _split_config_items(value: Any) -> tuple[str, ...]:
    """Split newline/comma-separated advanced options into trimmed values."""

    if value is None:
        return ()
    if isinstance(value, str):
        chunks = value.replace("\r", "\n").replace(",", "\n").splitlines()
        return tuple(chunk.strip() for chunk in chunks if chunk.strip())
    if isinstance(value, (bytes, bytearray)):
        return _split_config_items(bytes(value).decode("utf-8", "replace"))
    try:
        return tuple(str(item).strip() for item in value if str(item).strip())
    except TypeError:
        return (str(value).strip(),) if str(value).strip() else ()


def _parse_ports(value: Any) -> tuple[int, ...]:
    candidates: list[int] = []
    for item in _split_config_items(value):
        try:
            port = int(item)
        except (TypeError, ValueError) as exc:
            raise ValueError("QQ port candidates must be integers") from exc
        if not 1 <= port <= 65535:
            raise ValueError(f"invalid QQ port: {port}")
        if port not in candidates:
            candidates.append(port)
    return tuple(candidates)


def _heartbeat_metrics() -> dict[str, Any]:
    return {
        "attempts": 0,
        "successes": 0,
        "failures": 0,
        "last_rtt_ms": None,
        "last_attempt_at": None,
        "last_success_at": None,
        "last_error": "",
        "last_origin": "",
    }


@dataclasses.dataclass(slots=True)
class EngineConfig:
    platform: str = "linux"
    protocol: str = "lagrange_v2"
    qskey: str = ""
    server_url: str = DEFAULT_SIGN_SERVER
    qq_version: str = ""
    qua: str = ""
    proxy: str = ""
    auto_login: bool = True
    sign_mode: str = "auto"  # auto | required | off
    sign_policy: str = DEFAULT_SIGN_POLICY  # whitelist | maximum
    sign_ssoheartbeat: bool = False
    enable_signer: bool = True
    enable_sec_token: bool = True
    #: Ask QSICK-sign periodically whether the wrapper wants a fresh SecToken.
    #: The wrapper returns its cached token when it is still valid and emits a
    #: new O3 request only when it wants one.  0 disables the periodic check.
    sec_token_refresh_interval: float = 300.0
    #: A transient signer restart/rejection (offline, 409, 5xx) is retried with
    #: bounded exponential backoff instead of waiting a full refresh interval.
    sec_token_retry_initial: float = 5.0
    sec_token_retry_max: float = 120.0
    host: str = "msfwifi.3g.qq.com"
    port: int = 8080
    #: Ordered candidates.  Empty means the legacy port alone when it is
    #: explicitly overridden, otherwise the official 8080/80 pair.
    ports: tuple[int, ...] = ()
    msf_handshake: bool = True
    msf_handshake_timeout: float = 3.0
    connect_timeout: float = 10.0
    request_timeout: float = 30.0
    qr_poll_interval: float = 2.0
    qr_timeout: float = 300.0
    qr_ttl: float = 120.0
    alive_interval: float = 10.0
    startup_heartbeat: bool = True
    startup_heartbeat_timeout: float = 5.0
    #: Empty-channel trigger: defer the next alive heartbeat while traffic is
    #: flowing, but never beyond two alive intervals.
    alive_idle_reset: bool = True
    heartbeat_interval: float = DEFAULT_SSOHEARTBEAT_INTERVAL
    #: Follow the server's SsoHeartbeat response interval (field 3) when set.
    heartbeat_follow_server: bool = True
    #: Fast retries after a network-level loss, then one every offline interval.
    reconnect_attempts: int = 3
    reconnect_delay: float = 2.0
    offline_retry_interval: float = 15.0
    device_name: str = ""
    guid: bytes | None = None
    server_public_key: bytes | None = None
    # ---- UI layers: 5.1/5.3 on; 5.2 incomplete/no-value and off; 5.4 opt-in ----
    ui_beacon: bool = True
    ui_beacon_host: str = "otheve.beacon.qq.com"
    ui_beacon_interval: float = DEFAULT_BEACON_INTERVAL
    ui_beacon_transports: str = "h2,h3"
    ui_beacon_path: str = "/analytics/v2_upload"
    ui_beacon_appkey: str = DEFAULT_BEACON_APPKEY
    #: INCOMPLETE, NO PRACTICAL VALUE (5.2 RDT/CDN).  Without a server-issued
    #: resource URL this only opens an idle TLS connection; it is disabled by
    #: default and retained for research/compatibility only.
    ui_rdt: bool = False
    #: Captured RDT/CDN edge used only by the incomplete 5.2 TLS probe.
    #: RDT is an HTTPS resource CDN, not a private framed transport; a bare
    #: label cannot issue a valid resource request.  Override with the complete
    #: service-assigned hostname when QQ returns a different one.
    ui_rdt_host: str = "4ff30be4836fd42ffff991e02d08fb8a.rdt.tfogc.com"
    ui_rdt_keepalive: float = 60.0
    ui_ntp: bool = True
    ui_ntp_server: str = "106.55.184.199"
    ui_emoji: bool = False
    ui_emoji_source: str = ""
    ui_emoji_urls: tuple[str, ...] = ()
    ui_emoji_cache_dir: str = ""
    ui_emoji_min_bytes: int = 1048576
    ui_network_timeout: float = 10.0

    @classmethod
    def from_source(cls, source: Any = None) -> "EngineConfig":
        """Accept an EngineConfig, QSICK's SignatureConfig, or a mapping."""

        if source is None:
            return cls()
        if isinstance(source, EngineConfig):
            return source
        if isinstance(source, Mapping):
            raw = source
            advanced = raw.get("advanced") or {}
            if not isinstance(advanced, Mapping):
                advanced = {}
            platform = normalize_platform(raw.get("platform", "linux"))
            protocol = normalize_protocol(raw.get("protocol", "lagrange_v2"))
            qskey = str(
                raw.get("qskey", raw.get("authorizekey", raw.get("key", ""))) or ""
            ).strip()
            server_url = str(
                raw.get("server_url", raw.get("base_url", "")) or DEFAULT_SIGN_SERVER
            ).strip()
            qq_version = str(raw.get("qq_version") or advanced.get("qq_version") or "").strip()
            qua = str(raw.get("qua") or advanced.get("qua") or "").strip()
            proxy = str(raw.get("proxy") or advanced.get("proxy") or "").strip()
            kwargs: dict[str, Any] = {
                "platform": platform,
                "protocol": protocol,
                "qskey": qskey,
                "server_url": server_url,
                "qq_version": qq_version,
                "qua": qua,
                "proxy": proxy,
                "auto_login": bool(raw.get("auto_login", True)),
            }
            optional_fields = (
                "sign_mode",
                "sign_policy",
                "sign_ssoheartbeat",
                "enable_signer",
                "enable_sec_token",
                "sec_token_refresh_interval",
                "host",
                "port",
                "ports",
                "connect_timeout",
                "request_timeout",
                "qr_poll_interval",
                "qr_timeout",
                "qr_ttl",
                "alive_interval",
                "alive_idle_reset",
                "heartbeat_interval",
                "heartbeat_follow_server",
                "reconnect_attempts",
                "reconnect_delay",
                "offline_retry_interval",
                "device_name",
                "startup_heartbeat",
                "startup_heartbeat_timeout",
                "ui_beacon",
                "ui_beacon_host",
                "ui_beacon_interval",
                "ui_beacon_transports",
                "ui_beacon_path",
                "ui_beacon_appkey",
                "ui_rdt",
                "ui_rdt_host",
                "ui_rdt_keepalive",
                "ui_ntp",
                "ui_ntp_server",
                "ui_emoji",
                "ui_emoji_source",
                "ui_emoji_cache_dir",
                "ui_emoji_min_bytes",
                "ui_network_timeout",
                "msf_handshake",
                "msf_handshake_timeout",
            )
            if "msf_ports" in raw:
                kwargs["ports"] = raw["msf_ports"]
            elif "msf_ports" in advanced:
                kwargs["ports"] = advanced["msf_ports"]
            if "ui_emoji_urls" in raw:
                kwargs["ui_emoji_urls"] = _split_config_items(raw["ui_emoji_urls"])
            elif "ui_emoji_urls" in advanced:
                kwargs["ui_emoji_urls"] = _split_config_items(
                    advanced["ui_emoji_urls"]
                )
            for name in optional_fields:
                if name in raw:
                    kwargs[name] = raw[name]
                elif name in advanced:
                    kwargs[name] = advanced[name]
            if "ssoheartbeat_interval" in raw:
                kwargs["heartbeat_interval"] = raw["ssoheartbeat_interval"]
            elif "ssoheartbeat_interval" in advanced:
                kwargs["heartbeat_interval"] = advanced["ssoheartbeat_interval"]
            if "ssoheartbeat_follow_server" in raw:
                kwargs["heartbeat_follow_server"] = raw[
                    "ssoheartbeat_follow_server"
                ]
            elif "ssoheartbeat_follow_server" in advanced:
                kwargs["heartbeat_follow_server"] = advanced[
                    "ssoheartbeat_follow_server"
                ]
            if (
                "ssoheartbeat_interval" not in raw
                and "ssoheartbeat_interval" not in advanced
                and float(
                    kwargs.get("ui_beacon_interval", DEFAULT_BEACON_INTERVAL)
                )
                == LEGACY_BEACON_INTERVAL
            ):
                kwargs["ui_beacon_interval"] = DEFAULT_BEACON_INTERVAL
            guid = raw.get("guid")
            if isinstance(guid, str) and guid.strip():
                try:
                    kwargs["guid"] = bytes.fromhex(guid.strip())
                except ValueError:
                    kwargs["guid"] = None
            elif isinstance(guid, (bytes, bytearray)):
                kwargs["guid"] = bytes(guid)
            server_key = raw.get("server_public_key")
            if isinstance(server_key, str) and server_key.strip():
                kwargs["server_public_key"] = bytes.fromhex(server_key.strip())
            elif isinstance(server_key, (bytes, bytearray)):
                kwargs["server_public_key"] = bytes(server_key)
            return cls(**kwargs).normalized()

        # SignatureConfig-like object (duck typed to avoid a hard dependency on
        # the manager-owned configuration module).
        platform = normalize_platform(getattr(source, "platform", "linux"))
        protocol = normalize_protocol(getattr(source, "protocol", "lagrange_v2"))
        qq_version = ""
        qua = ""
        proxy = ""
        advanced = getattr(source, "advanced", None)

        def advanced_value(name: str, default: Any) -> Any:
            if advanced is None:
                return default
            return getattr(advanced, name, default)

        if advanced is not None:
            getter = getattr(advanced, "effective_qq_version", None)
            try:
                qq_version = getter(platform) if callable(getter) else getattr(advanced, "qq_version", "")
            except Exception:  # noqa: BLE001 - optional UI field
                qq_version = getattr(advanced, "qq_version", "")
            getter = getattr(advanced, "effective_qua", None)
            try:
                qua = getter(platform) if callable(getter) else getattr(advanced, "qua", "")
            except Exception:  # noqa: BLE001
                qua = getattr(advanced, "qua", "")
            proxy = getattr(advanced, "proxy", "") or ""
        qskey = str(
            getattr(source, "authorizekey", getattr(source, "qskey", "")) or ""
        ).strip()
        server_url = ""
        try:
            server_url = source.sign_server_base()
        except Exception:  # noqa: BLE001
            server_url = getattr(source, "server_url", "") or ""
        return cls(
            platform=platform,
            protocol=protocol,
            qskey=qskey,
            server_url=str(server_url or DEFAULT_SIGN_SERVER).rstrip("/"),
            qq_version=str(qq_version or ""),
            qua=str(qua or ""),
            proxy=str(proxy or ""),
            auto_login=bool(getattr(source, "auto_login", True)),
            sign_policy=advanced_value("sign_policy", DEFAULT_SIGN_POLICY),
            sign_ssoheartbeat=bool(
                advanced_value("sign_ssoheartbeat", False)
            ),
            heartbeat_interval=advanced_value(
                "ssoheartbeat_interval", DEFAULT_SSOHEARTBEAT_INTERVAL
            ),
            heartbeat_follow_server=bool(
                advanced_value("ssoheartbeat_follow_server", True)
            ),
            enable_sec_token=bool(getattr(source, "enable_sec_token", True)),
            sec_token_refresh_interval=float(
                getattr(source, "sec_token_refresh_interval", 300.0)
            ),
            startup_heartbeat=bool(advanced_value("startup_heartbeat", True)),
            msf_handshake=bool(advanced_value("msf_handshake", True)),
            msf_handshake_timeout=advanced_value("msf_handshake_timeout", 3.0),
            ports=advanced_value("msf_ports", "8080,80"),
            ui_beacon=bool(advanced_value("ui_beacon", True)),
            ui_beacon_host=advanced_value(
                "ui_beacon_host", "otheve.beacon.qq.com"
            ),
            ui_beacon_interval=advanced_value(
                "ui_beacon_interval", DEFAULT_BEACON_INTERVAL
            ),
            ui_beacon_transports=advanced_value("ui_beacon_transports", "h2,h3"),
            ui_beacon_path=advanced_value(
                "ui_beacon_path", "/analytics/v2_upload"
            ),
            ui_beacon_appkey=normalize_beacon_appkey(
                advanced_value("ui_beacon_appkey", DEFAULT_BEACON_APPKEY)
            ),
            ui_rdt=bool(advanced_value("ui_rdt", False)),
            ui_rdt_host=advanced_value("ui_rdt_host", ""),
            ui_rdt_keepalive=advanced_value("ui_rdt_keepalive", 60.0),
            ui_ntp=bool(advanced_value("ui_ntp", False)),
            ui_ntp_server=advanced_value("ui_ntp_server", "106.55.184.199"),
            ui_emoji=bool(advanced_value("ui_emoji", False)),
            ui_emoji_source=advanced_value("ui_emoji_source", ""),
            ui_emoji_urls=_split_config_items(
                advanced_value("ui_emoji_urls", ())
            ),
            ui_emoji_cache_dir=advanced_value("ui_emoji_cache_dir", ""),
            ui_emoji_min_bytes=advanced_value("ui_emoji_min_bytes", 1048576),
            ui_network_timeout=advanced_value("ui_network_timeout", 10.0),
        ).normalized()

    def normalized(self) -> "EngineConfig":
        platform = normalize_platform(self.platform)
        if platform not in ("linux", "windows"):
            raise ValueError(f"unsupported platform: {self.platform!r}")
        protocol = normalize_protocol(self.protocol)
        if protocol not in ("lagrange_v1", "lagrange_v2", "onebot"):
            raise ValueError(f"unsupported signing protocol: {self.protocol!r}")
        sign_mode = str(self.sign_mode or "auto").strip().lower()
        if sign_mode not in ("auto", "required", "off"):
            raise ValueError(f"unsupported sign mode: {self.sign_mode!r}")
        sign_policy = normalize_sign_policy(self.sign_policy)
        if sign_policy not in SIGN_POLICIES:
            raise ValueError(f"unsupported sign policy: {self.sign_policy!r}")
        qq_version = (self.qq_version or "").strip() or DEFAULT_QQ_VERSION[platform]
        qua = (self.qua or "").strip() or DEFAULT_QUA[platform]
        server_url = (self.server_url or DEFAULT_SIGN_SERVER).strip()
        if not self.guid or len(self.guid) != 16:
            self.guid = None
        self.platform = platform
        self.protocol = protocol
        self.sign_mode = sign_mode
        self.sign_policy = sign_policy
        self.sign_ssoheartbeat = bool(self.sign_ssoheartbeat)
        self.qq_version = qq_version
        self.qua = qua
        self.server_url = server_url
        self.auto_login = bool(self.auto_login)
        self.enable_signer = bool(self.enable_signer)
        self.enable_sec_token = bool(self.enable_sec_token)
        self.sec_token_refresh_interval = max(
            0.0, float(self.sec_token_refresh_interval)
        )
        self.sec_token_retry_initial = max(
            0.01, float(self.sec_token_retry_initial)
        )
        self.sec_token_retry_max = max(
            self.sec_token_retry_initial, float(self.sec_token_retry_max)
        )
        port = int(self.port)
        if not 0 <= port <= 65535:
            raise ValueError(f"invalid QQ port: {self.port!r}")
        parsed_ports = _parse_ports(self.ports)
        if not parsed_ports:
            parsed_ports = (port, 80) if port == 8080 else (port,)
        self.ports = parsed_ports
        self.port = port
        self.msf_handshake = bool(self.msf_handshake)
        self.msf_handshake_timeout = max(0.05, float(self.msf_handshake_timeout))
        self.connect_timeout = max(0.05, float(self.connect_timeout))
        self.request_timeout = max(0.05, float(self.request_timeout))
        self.qr_poll_interval = max(0.01, float(self.qr_poll_interval))
        self.qr_timeout = max(1.0, float(self.qr_timeout))
        self.qr_ttl = max(1.0, float(self.qr_ttl))
        self.alive_interval = max(0.1, float(self.alive_interval))
        self.startup_heartbeat = bool(self.startup_heartbeat)
        self.startup_heartbeat_timeout = max(
            0.05, float(self.startup_heartbeat_timeout)
        )
        self.alive_idle_reset = bool(self.alive_idle_reset)
        self.heartbeat_interval = max(1.0, float(self.heartbeat_interval))
        self.heartbeat_follow_server = bool(self.heartbeat_follow_server)
        self.reconnect_attempts = max(0, int(self.reconnect_attempts))
        self.reconnect_delay = max(0.0, float(self.reconnect_delay))
        self.offline_retry_interval = max(0.0, float(self.offline_retry_interval))
        self.ui_beacon = bool(self.ui_beacon)
        self.ui_beacon_host = str(self.ui_beacon_host or "").strip()
        if self.ui_beacon and not self.ui_beacon_host:
            raise ValueError("ui_beacon requires ui_beacon_host")
        self.ui_beacon_interval = max(1.0, float(self.ui_beacon_interval))
        transports = {
            part.strip().lower()
            for part in str(self.ui_beacon_transports).split(",")
            if part.strip()
        }
        if not transports or not transports <= {"h2", "h3"}:
            raise ValueError("ui_beacon_transports must be a subset of h2,h3")
        self.ui_beacon_transports = ",".join(sorted(transports))
        path = str(self.ui_beacon_path or "/analytics/v2_upload").strip()
        self.ui_beacon_path = path if path.startswith("/") else "/" + path
        self.ui_beacon_appkey = normalize_beacon_appkey(self.ui_beacon_appkey)
        self.ui_rdt = bool(self.ui_rdt)
        self.ui_rdt_host = str(self.ui_rdt_host or "").strip()
        if self.ui_rdt and not self.ui_rdt_host:
            raise ValueError("ui_rdt requires ui_rdt_host")
        self.ui_rdt_keepalive = max(1.0, float(self.ui_rdt_keepalive))
        self.ui_ntp = bool(self.ui_ntp)
        self.ui_ntp_server = str(self.ui_ntp_server or "").strip()
        if self.ui_ntp and not self.ui_ntp_server:
            raise ValueError("ui_ntp requires ui_ntp_server")
        self.ui_emoji = bool(self.ui_emoji)
        self.ui_emoji_source = str(self.ui_emoji_source or "").strip()
        self.ui_emoji_urls = tuple(
            item for item in _split_config_items(self.ui_emoji_urls) if item
        )
        self.ui_emoji_cache_dir = str(self.ui_emoji_cache_dir or "").strip()
        self.ui_emoji_min_bytes = max(0, int(self.ui_emoji_min_bytes))
        self.ui_network_timeout = max(0.05, float(self.ui_network_timeout))
        return self


class _QrEnded(Exception):
    """Internal: a QR state change ended the login attempt."""


class _Kicked(Exception):
    def __init__(self, title: str, info: str) -> None:
        super().__init__(f"{title}: {info}")
        self.title = title
        self.info = info


class _InvalidSession(Exception):
    pass


class _ConnectionLost(Exception):
    pass


_QR_CLEARED = {
    "qr_url": None,
    "qr_data": None,
    "qr_token": None,
    "qr_string": None,
    "qr_image_png_b64": None,
    "qr_created_at": None,
    "qr_expires_at": None,
}

_QR_REFRESHABLE_PHASES = ("qr_ready", "scanned", "qr_expired")


class QrLoginEngine:
    """Non-blocking QR login, session persistence and online keepalive."""

    def __init__(
        self,
        config: Any = None,
        session_path: str | Path | None = None,
        on_state: Callable[[dict[str, Any]], Any] | None = None,
        on_event: Callable[[dict[str, Any]], Any] | None = None,
        *,
        signer: SignerClient | None = None,
        known_uins_path: str | Path | None = None,
    ) -> None:
        if session_path is None:
            raise ValueError("session_path is required")
        self.config = EngineConfig.from_source(config).normalized()
        self.profile = AppProfile.for_platform(
            self.config.platform,
            self.config.qq_version or None,
            self.config.qua or None,
        )
        self.session_path = Path(session_path)
        self.store = SessionStore(self.session_path)
        self.known_uins_path = (
            Path(known_uins_path)
            if known_uins_path is not None
            else self.session_path.with_name(KNOWN_UINS_FILENAME)
        )
        self.known_uins = KnownUinStore(self.known_uins_path)
        self._on_state = on_state
        self._on_event = on_event
        self._provided_signer = signer
        self._active_signer: SignerClient | None = None
        self._sec_token_retryable = False
        self._sec_token_last_error = ""

        guid = self.config.guid
        if not guid or len(guid) != 16:
            guid = secrets.token_bytes(16)
        self._identity_guid = guid
        self._identity_device_name = (
            self.config.device_name.strip() or f"QSICK-{secrets.token_hex(3).upper()}"
        )

        self._lock = threading.RLock()
        self._observability: dict[str, Any] = {
            "transport": {
                "host": self.config.host,
                "configured_ports": list(self.config.ports),
                "msf_handshake": self.config.msf_handshake,
                "connect_mode": "not-connected",
                "endpoint": "",
                "fallback_reason": "",
                "connect_attempts": 0,
                "msf_attempts": 0,
                "msf_successes": 0,
                "msf_fallbacks": 0,
                "last_handshake_error": "",
            },
            "heartbeats": {
                "alive": _heartbeat_metrics(),
                "status": _heartbeat_metrics(),
            },
            "reconnects": {
                "count": 0,
                "attempts": 0,
                "successes": 0,
                "failures": 0,
                "last_at": None,
                "last_reason": "",
                "last_error": "",
            },
            "ui_realism": {
                "beacon": {
                    "attempts": 0,
                    "successes": 0,
                    "failures": 0,
                    "last_at": None,
                    "last_error": "",
                },
                "rdt": {
                    "connects": 0,
                    "disconnects": 0,
                    "failures": 0,
                    "connected": False,
                    "last_at": None,
                    "last_error": "",
                    "host": self.config.ui_rdt_host,
                },
                "ntp": {
                    "queries": 0,
                    "successes": 0,
                    "failures": 0,
                    "last_rtt_ms": None,
                    "last_offset_ms": None,
                    "applied_offset_ms": None,
                    "clock_synced": False,
                    "last_at": None,
                    "last_error": "",
                },
                "emoji": {
                    "scans": 0,
                    "copied": 0,
                    "downloaded": 0,
                    "deduplicated": 0,
                    "skipped": 0,
                    "bytes": 0,
                    "last_at": None,
                    "last_error": "",
                    "completed": False,
                },
            },
        }
        self._state: dict[str, Any] = {
            "running": False,
            "phase": "idle",
            "stage": None,
            "logged_in": False,
            "online": False,
            "uin": 0,
            "uid": "",
            "nickname": None,
            "error": None,
            "error_code": None,
            "qr_url": None,
            "qr_data": None,
            "qr_token": None,
            "qr_string": None,
            "qr_image_png_b64": None,
            "qr_created_at": None,
            "qr_expires_at": None,
            "qr_ttl": self.config.qr_ttl,
            "auto_login": self.config.auto_login,
            "platform": self.config.platform,
            "protocol": self.config.protocol,
            "qq_version": self.profile.qq_version,
            "started_at": None,
            "updated_at": int(time.time()),
            "starts": 0,
            "observability": copy.deepcopy(self._observability),
        }
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._run_owner: asyncio.Task[Any] | None = None
        self._generation = 0
        self._stop_requested = False
        self._qr_refresh_event: asyncio.Event | None = None
        self._client: QqSsoClient | None = None
        self._session_data: SessionData | None = None
        self._callback_tasks: set[asyncio.Task[Any]] = set()
        self._incoming: asyncio.Queue[SsoResponse] = asyncio.Queue()
        self._closed_for_good = False
        self._ui_realism: Any = None
        self._clock = ProtocolClock()
        self._messages = MessageLayer(
            self.profile, self._emit_message_event, clock=self._clock
        )
        self._directory = Directory(
            self.profile,
            uid_lookup=self._messages.uid_by_uin.get,
            clock=self._clock,
        )
        self._messages.uid_resolver = self._directory.resolve_uid
        self._history = MessageHistory(self._messages, self._directory)
        self._forward = MessageForwarder(self._messages)
        self._forward_sender = ForwardSender(self._messages)
        self._media_downloader = SignatureMediaDownloader(
            self._messages, self._directory
        )
        self._qzone = QzoneCredentials(clock=self._clock)
        self._ui_realism = UiRealismLayer(
            self.config,
            self.session_path.parent / "ui-emoji-cache",
            self._record_ui,
            clock=self._clock,
        )

    # ------------------------------------------------------------------ state
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def observability(self) -> dict[str, Any]:
        """Return a detached copy of the heartbeat/transport diagnostics."""

        with self._lock:
            return copy.deepcopy(self._observability)

    def _publish_observability(self) -> None:
        with self._lock:
            snapshot = copy.deepcopy(self._observability)
        # Child tasks (UI layers) and the engine's own online tasks may update
        # metrics.  State changes stay serialized by _update_state's lock.
        self._update_state({"observability": snapshot})

    def _record_transport(self, client: QqSsoClient) -> None:
        transport = client.transport
        with self._lock:
            self._observability["transport"] = {
                "host": self.config.host,
                "configured_ports": list(self.config.ports),
                "msf_handshake": self.config.msf_handshake,
                "connect_mode": transport.connect_mode,
                "endpoint": transport.endpoint,
                "fallback_reason": transport.fallback_reason,
                "connect_attempts": transport.connect_attempts,
                "msf_attempts": transport.msf_attempts,
                "msf_successes": transport.msf_successes,
                "msf_fallbacks": transport.msf_fallbacks,
                "last_handshake_error": transport.last_handshake_error,
            }
        self._publish_observability()

    def _record_heartbeat(
        self,
        kind: str,
        *,
        ok: bool,
        rtt_ms: float,
        origin: str,
        error: str = "",
    ) -> None:
        now = int(time.time())
        with self._lock:
            entry = self._observability["heartbeats"][kind]
            entry["attempts"] += 1
            entry["last_rtt_ms"] = round(rtt_ms, 3)
            entry["last_attempt_at"] = now
            entry["last_origin"] = origin
            if ok:
                entry["successes"] += 1
                entry["last_success_at"] = now
                entry["last_error"] = ""
            else:
                entry["failures"] += 1
                entry["last_error"] = error[:240] or "heartbeat failed"
        self._publish_observability()

    async def _observed_heartbeat(
        self,
        kind: str,
        origin: str,
        call: Callable[[], Any],
        *,
        timeout: float | None = None,
    ) -> SsoResponse:
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            pending = call()
            response = (
                await asyncio.wait_for(pending, timeout)
                if timeout is not None
                else await pending
            )
        except Exception as exc:  # noqa: BLE001 - recorded then propagated
            self._record_heartbeat(
                kind,
                ok=False,
                rtt_ms=(loop.time() - started) * 1000.0,
                origin=origin,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise
        ok = response.ret_code == 0
        self._record_heartbeat(
            kind,
            ok=ok,
            rtt_ms=(loop.time() - started) * 1000.0,
            origin=origin,
            error="" if ok else f"ret_code={response.ret_code} {response.extra}".strip(),
        )
        return response

    def _record_reconnect(
        self, kind: str, *, reason: str = "", error: str = ""
    ) -> None:
        now = int(time.time())
        with self._lock:
            entry = self._observability["reconnects"]
            if kind == "lost":
                entry["count"] += 1
                entry["last_reason"] = reason[:240]
                entry["last_at"] = now
            elif kind == "attempt":
                entry["attempts"] += 1
            elif kind == "success":
                entry["successes"] += 1
            elif kind == "failure":
                entry["failures"] += 1
                entry["last_error"] = error[:240]
        self._publish_observability()

    def _record_ui(self, layer: str, **changes: Any) -> None:
        """Merge one opt-in UI-layer metric update and publish it."""

        with self._lock:
            entry = self._observability["ui_realism"][layer]
            for key, value in changes.items():
                if (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and key in entry
                    and isinstance(entry.get(key), (int, float))
                    and not isinstance(entry.get(key), bool)
                ):
                    entry[key] = entry.get(key, 0) + value
                else:
                    entry[key] = value
            entry["last_at"] = int(time.time())
        self._publish_observability()

    @property
    def status(self) -> dict[str, Any]:
        return self.snapshot()

    @property
    def state(self) -> dict[str, Any]:
        return self.snapshot()

    @property
    def running(self) -> bool:
        return bool(self._state.get("running"))

    @property
    def logged_in(self) -> bool:
        return bool(self._state.get("logged_in"))

    @property
    def phase(self) -> str:
        return str(self._state.get("phase") or "idle")

    @property
    def uin(self) -> int:
        return int(self._state.get("uin") or 0)

    @property
    def nickname(self) -> str | None:
        return self._state.get("nickname")

    @property
    def qr_url(self) -> str | None:
        return self._state.get("qr_url")

    @property
    def qr_data(self) -> str | None:
        return self._state.get("qr_data")

    @property
    def qr_token(self) -> str | None:
        return self._state.get("qr_token")

    @property
    def qr_png(self) -> bytes | None:
        encoded = self._state.get("qr_image_png_b64")
        if not encoded:
            return None
        try:
            return base64.b64decode(encoded)
        except (ValueError, TypeError):
            return None

    @property
    def account(self) -> dict[str, Any]:
        snapshot = self.snapshot()
        return {
            "uin": snapshot.get("uin") or 0,
            "uid": snapshot.get("uid") or "",
            "nickname": snapshot.get("nickname"),
            "logged_in": bool(snapshot.get("logged_in")),
        }

    @property
    def client(self) -> QqSsoClient | None:
        """Current online client, for a later message/event layer."""

        return self._client

    @property
    def messages(self) -> MessageLayer:
        """Message layer cache/parser (sent+received IDs, UIN->UID map)."""

        return self._messages

    @property
    def message_cache(self) -> dict[int, Any]:
        """Snapshot of the message cache keyed by message_id."""

        return dict(self._messages.records)

    @property
    def message_ids(self) -> list[int]:
        """IDs of cached received and self-sent messages (oldest first)."""

        return self._messages.ids

    @property
    def incoming(self) -> asyncio.Queue[SsoResponse]:
        """Raw non-login, non-message server pushes for future consumers."""

        return self._incoming

    def _guard(self) -> bool:
        """Only the task owning this run may mutate run state."""

        try:
            current = asyncio.current_task()
        except RuntimeError:
            return False
        return current is not None and current is self._run_owner

    def _set_state(self, **changes: Any) -> dict[str, Any]:
        if not self._guard():
            return self.snapshot()
        # Keep the derived flag coherent everywhere.  Offline mode is the one
        # deliberate case where logged_in stays true while online is false.
        if "logged_in" in changes and "online" not in changes:
            changes["online"] = bool(changes["logged_in"])
        return self._update_state(changes)

    def _update_state(self, changes: Mapping[str, Any]) -> dict[str, Any]:
        with self._lock:
            old_phase = self._state.get("phase")
            changed = False
            for key, value in changes.items():
                if key not in self._state or self._state[key] != value:
                    self._state[key] = value
                    changed = True
            if changed:
                self._state["updated_at"] = int(time.time())
            snapshot = dict(self._state)
            phase_changed = snapshot.get("phase") != old_phase
        if changed:
            self._dispatch(self._on_state, snapshot)
            if phase_changed:
                self._dispatch(self._on_event, self._make_event(snapshot))
        return snapshot

    def _make_event(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        phase = str(snapshot.get("phase") or "idle")
        uin = int(snapshot.get("uin") or 0)
        base: dict[str, Any] = {
            "time": int(time.time()),
            "self_id": uin,
            "post_type": "meta_event",
        }
        if phase == "online":
            base.update(meta_event_type="lifecycle", sub_type="connect")
        elif phase == "offline":
            base.update(meta_event_type="lifecycle", sub_type="disconnect")
        else:
            base.update(meta_event_type="signature_login", sub_type=phase)
        base["login"] = snapshot
        return base

    def _push_event(self, response: SsoResponse) -> dict[str, Any]:
        return {
            "post_type": "meta_event",
            "meta_event_type": "signature_push",
            "time": int(time.time()),
            "self_id": int(self._state.get("uin") or 0),
            "command": response.command,
            "sequence": response.sequence,
            "ret_code": response.ret_code,
            "payload_b64": base64.b64encode(response.payload).decode("ascii"),
        }

    def _dispatch(self, callback: Callable[..., Any] | None, payload: dict[str, Any]) -> None:
        if callback is None:
            return
        loop = self._loop
        try:
            current_loop: asyncio.AbstractEventLoop | None = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        if loop is not None and loop.is_running() and current_loop is not loop:
            try:
                loop.call_soon_threadsafe(self._invoke, callback, payload)
                return
            except RuntimeError:
                pass
        self._invoke(callback, payload)

    def _invoke(self, callback: Callable[..., Any], payload: dict[str, Any]) -> None:
        try:
            result = callback(payload)
        except Exception:  # noqa: BLE001 - user callback must not break login
            logger.exception("signature login callback failed")
            return
        if inspect.isawaitable(result):
            loop = self._loop
            if loop is None or not loop.is_running():
                return

            async def runner() -> None:
                try:
                    await result
                except Exception:  # noqa: BLE001
                    logger.exception("async signature login callback failed")

            task = loop.create_task(runner())
            self._callback_tasks.add(task)
            task.add_done_callback(self._callback_tasks.discard)

    # ------------------------------------------------------------- lifecycle
    def start(self) -> bool:
        """Schedule login work without blocking; returns False if already active."""

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError as exc:
            raise RuntimeError(
                "QrLoginEngine.start() must be called from a running asyncio event loop"
            ) from exc
        with self._lock:
            if (
                self._task is not None
                and not self._task.done()
                and not self._stop_requested
            ):
                return False
            old_task = self._task
            self._generation += 1
            generation = self._generation
            self._loop = loop
            self._stop_requested = False
            self._qr_refresh_event = None
            now = int(time.time())
            self._state.update(
                {
                    "running": True,
                    "phase": "starting",
                    "stage": "starting",
                    "logged_in": False,
                    "online": False,
                    "uin": 0,
                    "uid": "",
                    "nickname": None,
                    "error": None,
                    "error_code": None,
                    "started_at": now,
                    "updated_at": now,
                    "starts": int(self._state.get("starts") or 0) + 1,
                    "qr_created_at": None,
                    "qr_expires_at": None,
                    "qr_ttl": self.config.qr_ttl,
                }
            )
            self._state.update(_QR_CLEARED)
            snapshot = dict(self._state)
            task = loop.create_task(
                self._run_wrapper(generation, old_task),
                name=f"qsick-signature-login-{generation}",
            )
            self._task = task
            self._run_owner = task
        self._dispatch(self._on_state, snapshot)
        self._dispatch(self._on_event, self._make_event(snapshot))
        return True

    def stop(self) -> None:
        """Synchronously cancel login/keepalive and mark the engine offline."""

        with self._lock:
            task = self._task
            loop = self._loop
            if task is None or task.done():
                self._stop_requested = True
                return
            self._stop_requested = True
            self._generation += 1
            self._run_owner = None
            self._qr_refresh_event = None
            self._state.update(
                {
                    "running": False,
                    "phase": "offline",
                    "stage": "offline",
                    "logged_in": False,
                    "online": False,
                    "error": None,
                    "error_code": "stopped",
                    "updated_at": int(time.time()),
                }
            )
            self._state.update(_QR_CLEARED)
            snapshot = dict(self._state)
        self._dispatch(self._on_state, snapshot)
        self._dispatch(self._on_event, self._make_event(snapshot))
        if task is not None and not task.done():
            if loop is not None and loop.is_running():
                try:
                    current_loop = asyncio.get_running_loop()
                except RuntimeError:
                    current_loop = None
                if current_loop is loop:
                    task.cancel()
                else:
                    loop.call_soon_threadsafe(task.cancel)
            else:
                task.cancel()

    def cancel(self) -> None:
        """Alias for :meth:`stop` (cancels the current login attempt)."""

        self.stop()

    async def wait_done(self, timeout: float | None = None) -> None:
        task = self._task
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout)
        except asyncio.CancelledError:
            # stop() cancels the run task; awaiting that cancelled task raises
            # CancelledError.  That is a successful, requested completion.
            if task.cancelled():
                return
            raise
        except asyncio.TimeoutError as exc:
            raise TimeoutError("login engine did not stop in time") from exc

    def refresh_qr(self) -> bool:
        """Ask the active QR wait loop to fetch a fresh QR code.

        The login task stays alive and the signature instance keeps running;
        this is the recoverable path for an expired (or manually refreshed)
        QR code.  Returns False when the engine is not waiting on a QR code.
        """

        with self._lock:
            if not self._state.get("running"):
                return False
            phase = str(self._state.get("phase") or "")
            event = self._qr_refresh_event
        if event is None or phase not in _QR_REFRESHABLE_PHASES:
            return False
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None
        loop = self._loop
        if loop is not None and loop.is_running() and current_loop is not loop:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                return False
        else:
            event.set()
        return True

    async def aclose(self, timeout: float | None = 10.0) -> None:
        self.stop()
        try:
            await self.wait_done(timeout)
        except TimeoutError:
            logger.warning("signature login engine did not finish cleanup in time")

    async def wait_for(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        *,
        timeout: float | None = None,
        interval: float = 0.02,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout if timeout is not None else None
        while True:
            snapshot = self.snapshot()
            if predicate(snapshot):
                return snapshot
            if deadline is not None and loop.time() >= deadline:
                raise TimeoutError(
                    f"timed out waiting for login state (phase={snapshot.get('phase')!r})"
                )
            await asyncio.sleep(interval)

    async def wait_phase(self, *phases: str, timeout: float | None = None) -> dict[str, Any]:
        wanted = set(phases)
        return await self.wait_for(lambda snap: snap.get("phase") in wanted, timeout=timeout)

    async def wait_online(self, timeout: float | None = None) -> dict[str, Any]:
        return await self.wait_for(
            lambda snap: bool(snap.get("logged_in")) and snap.get("phase") == "online",
            timeout=timeout,
        )

    # --------------------------------------------------------------- messages
    def _emit_message_event(self, event: dict[str, Any]) -> None:
        self._dispatch(self._on_event, event)

    async def send(self, op: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """QSICK send bridge for message sending and directory reads."""

        if op == "sign.number":
            signer = self._active_signer
            if signer is None:
                raise MessageSendError("signature account has no signer")
            number = str((params or {}).get("number") or "").strip()
            if not number or not number.isascii() or not number.isdigit():
                raise MessageSendError("sign.number requires ASCII digits")
            result = await signer.sign_number(number)
            return {
                "number": number,
                "sign": result.sign.hex().upper(),
                "extra": result.extra.hex().upper(),
                "token": result.token.hex().upper(),
                "platform": result.platform,
                "version": result.version,
            }
        if op == "service.methods":
            return service_methods(params or {})
        if op == "login.info":
            if not self.logged_in:
                raise MessageSendError("signature account is not logged in")
            uin = int(self._state.get("uin") or 0)
            if uin <= 0:
                raise MessageSendError("signature account identity is not available")
            return {
                "uin": uin,
                "nickname": str(self._state.get("nickname") or ""),
                "uid": str(self._state.get("uid") or ""),
            }
        if op == "message.get":
            data = params or {}
            raw_id = data.get("message_id", data.get("id"))
            try:
                message_id = int(raw_id) if raw_id not in (None, "") else 0
            except (TypeError, ValueError) as exc:
                raise MessageSendError("message.get message_id must be an integer") from exc
            if message_id <= 0:
                raise MessageSendError("message.get requires a positive message_id")
            record = self._messages.get(message_id)
            if record is None:
                raise MessageSendError(
                    f"message {message_id} is not in the signature message cache"
                )
            return record.payload()
        if op == "fetch_ptt_text":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            return await self._messages.fetch_ptt_text(client, params or {})
        if op == "oidb.call":
            return await self._oidb_call(params or {})
        if op == "qzone.credentials":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            uin = int(self._state.get("uin") or 0)
            if uin <= 0:
                raise MessageSendError("signature account identity is not available")
            return await self._qzone.fetch(client, uin)
        if op in ("history.group", "history.private"):
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            return await self._history.send(client, op, params or {})
        if op in ("forward.get", "forward.get.by_resid"):
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            return await self._forward.send(client, op, params or {})
        if op == "online.clients":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            snapshot = self._messages.online_devices
            if snapshot is None:
                raise MessageSendError(
                    "online-device snapshot has not been observed in this session"
                )
            labels = {
                "computer": "电脑",
                "pad": "Pad",
                "phone": "手机",
                "unknown": "未知设备",
            }
            return {
                "clients": [
                    {
                        "app_id": device["app_id"],
                        "device_name": device["device_name"],
                        "device_kind": labels.get(device["device_kind"], "未知设备"),
                    }
                    for device in snapshot
                ],
            }
        if op == "message.recall":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            return await self._messages.recall(client, params or {})
        if op == "message.read":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            return await self._messages.read(client, params or {})
        if op in (
            "set_essence_msg",
            "group.essence.set",
            "delete_essence_msg",
            "group.essence.remove",
        ):
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            return await self._messages.group_essence(
                client,
                params or {},
                remove=op in ("delete_essence_msg", "group.essence.remove"),
            )
        if op == "message.emoji_like":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            payload = dict(params or {})
            self._fill_reaction_anchor(payload)
            return await self._directory.send(client, op, payload)
        if op == "message.reactions":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            payload = dict(params or {})
            self._fill_reaction_anchor(payload)
            return await self._directory.send(client, op, payload)
        if op == "media.download":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            return await self._media_downloader.download(client, params or {})
        if op == "ocr_image":
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            payload = params if isinstance(params, Mapping) else {}
            raw_image = payload.get("image")
            if not isinstance(raw_image, str) or not raw_image.strip():
                if payload.get("image_path"):
                    raise MessageSendError(
                        "ocr_image requires image; local image_path OCR is "
                        "not supported by the signature transport"
                    )
                raise MessageSendError("ocr_image requires image")
            image_url = await self._media_downloader.resolve_image_url(
                client, raw_image
            )
            return await image_ocr(client, image_url)
        if op in ("_upload_group_notice_image", "_del_group_notice"):
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            uin = int(self._state.get("uin") or 0)
            if uin <= 0:
                raise MessageSendError(
                    "signature account identity is not available"
                )
            if op == "_upload_group_notice_image":
                return await upload_group_notice_image(
                    client, self._qzone, uin, params or {}
                )
            return await delete_group_notice(
                client, self._qzone, uin, params or {}
            )
        if op not in ("message.send", "upload_private_file") and op not in FORWARD_OPS:
            client = self._client
            if client is None or not client.connected or not self.logged_in:
                raise MessageSendError("signature account is not online")
            return await self._directory.send(client, op, params or {})
        client = self._client
        if client is None or not client.connected or not self.logged_in:
            raise MessageSendError("signature account is not online")
        snapshot = self.snapshot()
        self._messages.bind_identity(
            int(snapshot.get("uin") or 0),
            str(snapshot.get("uid") or client.uid or ""),
            str(snapshot.get("nickname") or ""),
        )
        if op == "upload_private_file":
            return await self._messages.upload_private_file(client, params or {})
        if op in FORWARD_OPS:
            return await self._forward_sender.send(client, op, params or {})
        return await self._messages.send(client, params or {})

    def _fill_reaction_anchor(self, params: dict[str, Any]) -> None:
        """Use the signature message cache for group reaction anchors when given."""

        try:
            message_id = int(params.get("message_id") or 0)
        except (TypeError, ValueError):
            return
        record = self._messages.get(message_id)
        if record is None:
            return
        if record.chat_type == "group":
            params["group_id"] = int(record.chat_id)
            params.pop("user_id", None)
            if params.get("message_seq") in (None, "", 0, "0"):
                sequence = int(record.seq or record.server_sequence or 0)
                if sequence:
                    params["message_seq"] = str(sequence)
        else:
            params["user_id"] = int(record.chat_id)
            params.pop("group_id", None)

    async def _oidb_call(self, params: Mapping[str, Any]) -> dict[str, Any]:
        try:
            command = int(params.get("command") or 0)
            service = int(params.get("sub_command") or 0)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("oidb.call command and sub_command must be integers") from exc
        if command <= 0 or service < 0:
            raise MessageSendError("oidb.call requires a positive command")
        style = str(params.get("style") or "plain").strip().lower()
        if style not in ("plain", "trpc", "lower"):
            raise MessageSendError("oidb.call style must be plain, trpc or lower")
        reserved_value = params.get("reserved")
        try:
            reserved = 1 if reserved_value is None else int(reserved_value)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("oidb.call reserved must be 0 or 1") from exc
        if reserved not in (0, 1):
            raise MessageSendError("oidb.call reserved must be 0 or 1")
        try:
            body = bytes.fromhex(str(params.get("body_hex") or ""))
        except ValueError as exc:
            raise MessageSendError("oidb.call body_hex must be hexadecimal") from exc
        timeout: float | None = None
        try:
            timeout_ms = int(params.get("timeout_ms") or 0)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("oidb.call timeout_ms must be an integer") from exc
        if timeout_ms > 0:
            timeout = timeout_ms / 1000.0
        client = self._client
        if client is None or not client.connected or not self.logged_in:
            raise MessageSendError("signature account is not online")
        return await oidb.send_raw(
            client,
            command,
            service,
            body,
            reserved=reserved,
            style=style,
            timeout=timeout,
        )

    # ------------------------------------------------------------- task runner
    async def _run_wrapper(
        self, generation: int, old_task: asyncio.Task[Any] | None
    ) -> None:
        if old_task is not None and not old_task.done():
            try:
                await old_task
            except BaseException:  # noqa: BLE001 - old run is already cancelled
                pass
        if generation != self._generation or self._stop_requested:
            return
        current = asyncio.current_task()
        with self._lock:
            if generation != self._generation:
                return
            self._run_owner = current
        await self._run(generation)

    async def _run(self, generation: int) -> None:
        client: QqSsoClient | None = None
        signer: SignerClient | None = None
        owned_signer: SignerClient | None = None
        try:
            if self._provided_signer is not None:
                signer = self._provided_signer
            elif self.config.enable_signer and self.config.sign_mode != "off":
                if not self.config.qskey:
                    if self.config.sign_mode == "required":
                        raise SignerError("signing is required but no qskey is configured")
                    signer = None
                else:
                    signer = SignerClient(
                        qskey=self.config.qskey,
                        server_url=self.config.server_url,
                        protocol=self.config.protocol,
                        platform=self.config.platform,
                        qq_version=self.profile.qq_version,
                        qua=self.profile.qua,
                        proxy=self.config.proxy or None,
                    )
                    owned_signer = signer
            else:
                signer = None
            self._active_signer = signer
            if self.config.sign_mode == "required" and signer is None:
                raise SignerError("signing is required but no signer is available")

            mode = "auto" if self.config.auto_login else "qr"
            qr_attempts = 0
            while True:
                client = None
                try:
                    if mode == "auto":
                        session = await self._load_usable_session()
                        if session is None:
                            mode = "qr"
                            continue
                        self._session_data = session
                        self._identity_guid = session.guid
                        self._identity_device_name = session.device_name
                        self._set_state(
                            phase="auto_login",
                            stage="auto_login",
                            uin=session.uin,
                            uid=session.uid,
                            nickname=session.nickname,
                            logged_in=False,
                            error=None,
                            error_code=None,
                        )
                        client = await self._open_client(session)
                        self._client = client
                        try:
                            await self._register_with_refresh(client, session)
                        except LoginRejected as exc:
                            logger.info("stored QQ session was rejected: %s", exc)
                            await self._discard_session()
                            await self._close_client(client)
                            client = None
                            self._client = None
                            mode = "qr"
                            continue
                        await self._mark_online(client, session.nickname)
                        await self._try_acquire_sec_token(client)
                    else:
                        qr_attempts += 1
                        client = await self._open_client(None)
                        self._client = client
                        try:
                            credentials = await self._qr_login(client)
                        except _QrEnded:
                            return
                        await self._mark_online(client, credentials.nickname)
                        await self._try_acquire_sec_token(client)

                    outcome = await self._online_loop(client)
                    if outcome == "relogin":
                        await self._discard_session()
                        if qr_attempts == 0:
                            mode = "qr"
                            continue
                        self._fail(
                            "session_invalid",
                            "QQ rejected the session after QR login; refusing to loop",
                        )
                        return
                    if outcome == "kicked":
                        return
                    return
                finally:
                    await self._close_client(client)
                    current_client = self._client
                    if current_client is not None and current_client is not client:
                        await self._close_client(current_client)
                        self._client = None
                    if self._client is client:
                        self._client = None
        except asyncio.CancelledError:
            if self._guard() and not self._stop_requested:
                self._update_state(
                    {
                        "phase": "offline",
                        "stage": "offline",
                        "running": False,
                        "logged_in": False,
                        "online": False,
                        "error_code": "cancelled",
                        "error": "login engine task was cancelled",
                    }
                )
            raise
        except _QrEnded:
            return
        except LoginRejected as exc:
            await self._discard_session()
            self._fail("online_rejected", str(exc))
        except A1RefreshError as exc:
            self._fail("a1_refresh_failed", str(exc))
        except UnusualDeviceRequired as exc:
            self._fail("a1_refresh_failed", str(exc))
        except WtLoginError as exc:
            await self._discard_session()
            self._fail("login_failed", str(exc))
        except SignerError as exc:
            self._fail("signer_error", str(exc))
        except TransportError as exc:
            self._fail("transport_error", str(exc))
        except ProtocolError as exc:
            self._fail("protocol_error", str(exc))
        except SessionError as exc:
            self._fail("session_error", str(exc))
        except Exception as exc:  # noqa: BLE001 - never leave a silent crashed task
            logger.exception("signature login engine failed")
            self._fail("internal_error", f"{type(exc).__name__}: {exc}")
        finally:
            if self._client is not None:
                await self._close_client(self._client)
                self._client = None
            if self._active_signer is signer:
                self._active_signer = None
            if owned_signer is not None:
                try:
                    await owned_signer.aclose()
                except Exception:  # noqa: BLE001
                    logger.exception("closing signing client failed")
            if self._guard():
                self._update_state({"running": False})
            with self._lock:
                if generation == self._generation:
                    self._run_owner = None
                    self._task = None

    # --------------------------------------------------------------- helpers
    async def _open_client(
        self,
        session: SessionData | None,
        *,
        sec_token: bytes = b"",
    ) -> QqSsoClient:
        if session is not None:
            guid = session.guid if len(session.guid) == 16 else self._identity_guid
            device_name = session.device_name or self._identity_device_name
            uid = session.uid
            uin = session.uin
            a2 = session.credentials.a2
            d2 = session.credentials.d2
            d2_key = session.credentials.d2_key
        else:
            guid = self._identity_guid
            device_name = self._identity_device_name
            uid = ""
            uin = 0
            a2 = b""
            d2 = b""
            d2_key = b""
        client = QqSsoClient(
            self.profile,
            signer=self._active_signer,
            clock=self._clock,
            sign_mode=self.config.sign_mode,
            sign_policy=self.config.sign_policy,
            sign_ssoheartbeat=self.config.sign_ssoheartbeat,
            host=self.config.host,
            port=self.config.port,
            ports=self.config.ports,
            msf_handshake=self.config.msf_handshake,
            msf_handshake_timeout=self.config.msf_handshake_timeout,
            guid=guid,
            device_name=device_name,
            uid=uid,
            uin=uin,
            a2=a2,
            d2=d2,
            d2_key=d2_key,
            sec_token=sec_token,
            connect_timeout=self.config.connect_timeout,
            request_timeout=self.config.request_timeout,
            server_public_key=self.config.server_public_key or SERVER_PUBLIC_KEY,
        )
        try:
            await client.connect()
        except Exception:
            self._record_transport(client)
            raise
        self._record_transport(client)
        await self._startup_heartbeat(client)
        return client

    async def _startup_heartbeat(self, client: QqSsoClient) -> None:
        """Best-effort Heartbeat.Alive immediately after connecting.

        Official QQ sends its first heartbeat before the QR login completes.
        A rejected or slow startup heartbeat is diagnostic only: the existing
        login path remains authoritative and still reports real transport
        failures.
        """

        if not self.config.startup_heartbeat:
            return
        try:
            await self._observed_heartbeat(
                "alive",
                "startup",
                client.heartbeat_alive,
                timeout=self.config.startup_heartbeat_timeout,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - pre-login probe is optional
            logger.warning("startup Heartbeat.Alive failed: %s", exc)

    async def _close_client(self, client: QqSsoClient | None) -> None:
        if client is None:
            return
        try:
            await client.close("engine closed")
        except Exception:  # noqa: BLE001
            logger.debug("closing QQ connection failed", exc_info=True)

    async def _load_usable_session(self) -> SessionData | None:
        try:
            session = await asyncio.to_thread(self.store.load)
        except SessionError as exc:
            logger.warning("clearing unreadable signature session: %s", exc)
            await self._discard_session()
            return None
        if session is None:
            return None
        if session.platform.lower() != self.profile.platform:
            logger.warning(
                "clearing signature session for platform %s (configured %s)",
                session.platform,
                self.profile.platform,
            )
            await self._discard_session()
            return None
        if not (session.credentials.has_online or session.credentials.has_a1):
            logger.warning("clearing signature session without A2/D2/D2-key or A1")
            await self._discard_session()
            return None
        if len(session.guid) != 16:
            logger.warning("clearing signature session with invalid guid")
            await self._discard_session()
            return None
        if not session.device_name:
            session.device_name = self._identity_device_name
        return session

    async def _discard_session(self) -> None:
        self._session_data = None
        if self._client is not None:
            self._client.clear_credentials()
        try:
            await asyncio.to_thread(self.store.clear)
        except SessionError as exc:
            logger.warning("could not remove signature session: %s", exc)

    #: Register/InfoSync rejections that specifically mean the online tickets
    #: are dead.  Only these justify spending the long-lived A1 on a refresh.
    _TICKET_REFRESH_CODES = frozenset({
        140022014,  # expired ticket
        140022015,  # kicked ticket
        140022016,  # illegal ticket
    })

    def _can_refresh_with_a1(
        self, error: LoginRejected, session: SessionData
    ) -> bool:
        return (
            session.credentials.has_a1
            and error.code in self._TICKET_REFRESH_CODES
        )

    async def _refresh_with_a1(
        self, client: QqSsoClient, session: SessionData
    ) -> None:
        """Replace the online tickets in *session* from its A1.

        The new session is persisted before the caller retries registration so
        a crash cannot leave the engine holding a refreshed ticket that was
        never written to disk.
        """

        if not session.credentials.has_a1:
            raise LoginRejected("A1 is not available for ticket refresh")
        result = await client.refresh_a1(session.credentials.a1)
        credentials = session.credentials
        if result.a1:
            credentials.a1 = result.a1
        credentials.a2 = result.a2
        credentials.d2 = result.d2
        credentials.d2_key = result.d2_key
        if result.no_pic_sig:
            credentials.no_pic_sig = result.no_pic_sig
        self._session_data = session
        await asyncio.to_thread(self.store.save, session)
        logger.info("signature online tickets refreshed from A1")

    async def _refresh_tickets(
        self,
        client: QqSsoClient,
        session: SessionData,
    ) -> None:
        try:
            await self._refresh_with_a1(client, session)
        except UnusualDeviceRequired as challenge:
            await self._complete_unusual_device(client, session, challenge)

    async def _register_with_refresh(
        self, client: QqSsoClient, session: SessionData
    ) -> None:
        """Register online, using A1 exactly once when tickets need repair."""

        refreshed = False
        if not session.credentials.has_online:
            await self._refresh_tickets(client, session)
            refreshed = True
        try:
            await self._register_online(client)
        except LoginRejected as exc:
            signer_error = getattr(client, "last_signer_error", None)
            if signer_error is not None:
                raise signer_error from exc
            if refreshed or not self._can_refresh_with_a1(exc, session):
                raise
            logger.info("stored online ticket rejected; refreshing from A1: %s", exc)
            await self._refresh_tickets(client, session)
            try:
                await self._register_online(client)
            except LoginRejected as second:
                signer_error = getattr(client, "last_signer_error", None)
                if signer_error is not None:
                    raise signer_error from second
                raise

    async def _register_online(self, client: QqSsoClient) -> None:
        uin = int(getattr(client, "uin", 0) or 0)
        is_first = True
        if uin > 0:
            try:
                is_first = not await asyncio.to_thread(
                    self.known_uins.contains, uin
                )
            except SessionError as exc:
                # Unknown history must not be misreported as a first online
                # registration.  Keep the login usable; history stays unchanged
                # until the storage error is repaired.
                is_first = False
                logger.warning(
                    "cannot read signature UIN history; "
                    "not claiming first online registration: %s",
                    exc,
                )
        info_error = ""
        try:
            info = await client.info_sync(is_first=is_first)
        except TransportError:
            raise
        if info.ret_code == 0:
            message = sso.parse_info_sync_message(info.payload)
            if message == "register success":
                await self._remember_registered_uin(uin)
                return
            info_error = message or "empty InfoSync response"
        else:
            info_error = info.extra or f"retCode {info.ret_code}"

        register = await client.register_online(is_first=is_first)
        if register.ret_code != 0:
            raise OnlineRejected(
                f"online registration rejected ({register.extra or register.ret_code}); "
                f"InfoSync: {info_error}",
                code=register.ret_code,
            )
        message = sso.parse_register_message(register.payload)
        if message == "register success":
            await self._remember_registered_uin(uin)
            return
        raise OnlineRejected(
            f"online registration failed: {message or 'empty Register response'}; "
            f"InfoSync: {info_error}",
            code=register.ret_code,
        )

    async def _remember_registered_uin(self, uin: int) -> None:
        if uin <= 0:
            return
        try:
            changed = await asyncio.to_thread(
                self.known_uins.remember, uin
            )
        except SessionError as exc:
            logger.warning(
                "cannot save registered signature UIN history: %s", exc
            )
            return
        if changed:
            logger.info("recorded UIN in signature first-register history")

    async def _try_acquire_sec_token(self, client: QqSsoClient) -> bool:
        """Best-effort O3 token exchange through QSICK-sign.

        Older or third-party signing servers do not expose the token-broker
        endpoints; that is not a login failure.  The token is kept only in the
        live client and is refreshed on the next login/auto-login.
        """

        self._sec_token_retryable = False
        self._sec_token_last_error = ""
        if (
            not self.config.enable_sec_token
            or self.config.enable_signer is False
            or self.config.sign_mode == "off"
            or self.profile.platform != "linux"
        ):
            return False
        signer = self._active_signer
        if signer is None:
            return False
        starter = getattr(signer, "start_sec_token", None)
        finisher = getattr(signer, "finish_sec_token", None)
        if not callable(starter) or not callable(finisher):
            return False
        try:
            o3_device_info = report_o3_device_info(client.guid)
        except Exception as exc:  # noqa: BLE001 - host collection is best effort
            logger.warning("O3 host device-info collection failed: %s", exc)
            o3_device_info = {"platform": host_platform(), "entries": []}
        try:
            challenge = await starter(
                uin=client.uin,
                guid=client.guid.hex(),
                qua=self.profile.qua,
                platform=self.profile.platform,
                o3_device_info=o3_device_info,
            )
        except SignerUnavailable as exc:
            logger.debug("sec-token exchange unavailable: %s", exc)
            self._sec_token_retryable = True
            self._sec_token_last_error = str(exc)
            return False
        except SignerError as exc:
            self._sec_token_retryable = self._signer_error_retryable(exc)
            self._sec_token_last_error = str(exc)
            if exc.status in (404, 405, 501):
                logger.debug("signing server does not expose sec-token exchange: %s", exc)
            else:
                logger.warning("sec-token exchange start failed: %s", exc)
            return False
        except Exception as exc:  # noqa: BLE001 - optional feature
            logger.warning("sec-token exchange start failed: %s", exc)
            self._sec_token_retryable = True
            self._sec_token_last_error = f"{type(exc).__name__}: {exc}"
            return False
        if challenge.token:
            client.update_credentials(sec_token=challenge.token)
            logger.debug(
                "signature SecToken reused from signer cache (%d bytes)",
                len(challenge.token),
            )
            self._sec_token_retryable = False
            self._sec_token_last_error = ""
            return True
        if challenge.command != SEC_TOKEN_COMMAND:
            logger.warning(
                "signing server returned an unexpected sec-token command: %s",
                challenge.command,
            )
            self._sec_token_last_error = (
                f"unexpected sec-token command {challenge.command}"
            )
            return False
        try:
            response = await client.call(
                challenge.command,
                challenge.body,
                request_type="d2",
                encrypt_type="d2",
                sign=True,
                timeout=max(5.0, min(self.config.request_timeout, 15.0)),
            )
        except Exception as exc:  # noqa: BLE001 - token is best-effort
            logger.warning("sec-token O3 request failed: %s", exc)
            self._sec_token_retryable = True
            self._sec_token_last_error = f"{type(exc).__name__}: {exc}"
            return False
        if response.ret_code != 0:
            logger.warning(
                "sec-token O3 request rejected: retCode %s", response.ret_code
            )
            self._sec_token_retryable = True
            self._sec_token_last_error = f"O3 retCode {response.ret_code}"
            return False
        if not response.payload:
            logger.warning("sec-token O3 response was empty")
            self._sec_token_retryable = True
            self._sec_token_last_error = "empty O3 response"
            return False
        try:
            token = await finisher(challenge.id, response.payload, uin=client.uin)
        except SignerError as exc:
            logger.warning("sec-token exchange finish failed: %s", exc)
            self._sec_token_retryable = self._signer_error_retryable(exc)
            self._sec_token_last_error = str(exc)
            return False
        except Exception as exc:  # noqa: BLE001 - optional feature
            logger.warning("sec-token exchange finish failed: %s", exc)
            self._sec_token_retryable = True
            self._sec_token_last_error = f"{type(exc).__name__}: {exc}"
            return False
        if not token:
            logger.warning("sec-token exchange returned an empty token")
            self._sec_token_retryable = True
            self._sec_token_last_error = "empty SecToken"
            return False
        client.update_credentials(sec_token=token)
        logger.info("signature SecToken acquired (%d bytes)", len(token))
        self._sec_token_retryable = False
        self._sec_token_last_error = ""
        return True

    @staticmethod
    def _signer_error_retryable(error: SignerError) -> bool:
        if isinstance(error, SignerUnavailable):
            return True
        status = error.status
        if status in (408, 409, 425, 429):
            return True
        return status is not None and status >= 500

    def _sec_token_refresh_enabled(self) -> bool:
        return bool(
            self.config.enable_sec_token
            and self.config.enable_signer is not False
            and self.config.sign_mode != "off"
            and self.profile.platform == "linux"
            and self.config.sec_token_refresh_interval > 0
        )

    async def _token_refresh_loop(self, client: QqSsoClient) -> None:
        """Periodically let the wrapper decide whether its token needs renewal."""

        interval = self.config.sec_token_refresh_interval
        backoff = max(
            0.01,
            min(self.config.sec_token_retry_initial, interval),
        )
        retry_cap = max(backoff, min(self.config.sec_token_retry_max, interval))
        # Login/reconnect performs one immediate acquisition before starting
        # this loop.  Honour its transient failure through the same short
        # backoff instead of waiting a full refresh interval first.
        next_delay = (
            max(0.01, min(backoff, retry_cap))
            if self._sec_token_retryable
            else interval
        )
        while True:
            await asyncio.sleep(next_delay)
            ok = await self._try_acquire_sec_token(client)
            if ok:
                backoff = max(
                    0.01,
                    min(self.config.sec_token_retry_initial, interval),
                )
                next_delay = interval
                continue
            if self._sec_token_retryable:
                next_delay = max(0.01, min(backoff, retry_cap))
                logger.info(
                    "sec-token refresh will retry in %.2fs", next_delay
                )
                backoff = min(retry_cap, max(backoff * 2.0, 0.02))
            else:
                next_delay = interval
                backoff = max(
                    0.01,
                    min(self.config.sec_token_retry_initial, interval),
                )

    async def _mark_online(self, client: QqSsoClient, nickname: str | None) -> None:
        session = self._session_data
        if session is not None:
            if nickname:
                session.nickname = nickname
            await asyncio.to_thread(self.store.save, session)
            uin, uid = session.uin, session.uid
            nickname = session.nickname
        else:
            uin, uid = client.uin, client.uid
        self._set_state(
            phase="online",
            stage="online",
            running=True,
            logged_in=True,
            online=True,
            error=None,
            error_code=None,
            uin=uin,
            uid=uid,
            nickname=nickname,
            **_QR_CLEARED,
        )
        self._messages.bind_identity(int(uin or 0), str(uid or ""), str(nickname or ""))
        self._directory.clear()
        self._qzone.clear()

    # ------------------------------------------------------------------ QR
    async def _wait_for_qr_confirmation(
        self,
        client: QqSsoClient,
        *,
        unusual_sig: bytes | None = None,
        require_login_material: bool = True,
    ) -> QrStateInfo:
        loop = asyncio.get_running_loop()
        while True:
            info = await client.fetch_qr(unusual_sig=unusual_sig)
            now = time.time()
            expires_at = now + self.config.qr_ttl
            token_hex = info.token.hex()
            refresh_event = asyncio.Event()
            with self._lock:
                self._qr_refresh_event = refresh_event
            self._set_state(
                phase="qr_ready",
                stage="waiting_scan",
                logged_in=False,
                error=None,
                error_code=None,
                uin=0,
                uid="",
                nickname=None,
                qr_url=info.url,
                qr_data=info.url,
                qr_token=token_hex,
                qr_string=info.qr_string,
                qr_image_png_b64=(
                    base64.b64encode(info.image_png).decode("ascii") if info.image_png else None
                ),
                qr_created_at=int(now),
                qr_expires_at=int(expires_at),
                qr_ttl=self.config.qr_ttl,
            )
            deadline = loop.time() + self.config.qr_timeout
            confirmed: QrStateInfo | None = None
            refreshed = False
            while confirmed is None:
                if loop.time() >= deadline:
                    self._mark_qr_expired("qr_timeout")
                    await refresh_event.wait()
                    refreshed = True
                    break
                wait = min(self.config.qr_poll_interval, max(0.0, deadline - loop.time()))
                try:
                    # Wait for the poll interval, but wake immediately when the
                    # WebUI asks for a fresh code (including when the current
                    # code has already expired).
                    await asyncio.wait_for(refresh_event.wait(), timeout=max(0.0, wait))
                except asyncio.TimeoutError:
                    pass
                else:
                    refreshed = True
                    break
                state = await client.query_qr(info.token)
                if state.state in ("waiting_scan", "unknown"):
                    continue
                if state.state == "waiting_confirm":
                    if self._state.get("phase") != "scanned":
                        self._set_state(
                            phase="scanned",
                            stage="waiting_confirm",
                            error=None,
                            error_code=None,
                        )
                    continue
                if state.state == "confirmed":
                    confirmed = state
                    break
                if state.state == "expired":
                    self._mark_qr_expired("qr_expired")
                    await refresh_event.wait()
                    refreshed = True
                    break
                if state.state == "cancelled":
                    self._end_qr("cancelled", "qr_cancelled", "QR login was cancelled on the phone")
                    raise _QrEnded()
                if state.state == "invalid":
                    self._end_qr("error", "qr_invalid", "QQ rejected the QR code")
                    raise _QrEnded()
                # Unknown numeric states are treated as transient.
            if refreshed:
                continue
            break

        with self._lock:
            self._qr_refresh_event = None
        if confirmed is None:
            raise WtLoginError("QR login ended without confirmation", stage="qr_confirm")
        if not confirmed.uin:
            raise WtLoginError("QR confirmation did not include a UIN", stage="qr_confirm")
        if require_login_material and not (
            confirmed.temp_password and confirmed.tgtgt_key
        ):
            raise WtLoginError("QR confirmation did not include login material", stage="qr_confirm")
        uin = confirmed.uin
        self._set_state(
            phase="confirmed",
            stage="authenticating",
            uin=uin,
            uid="",
            nickname=None,
            logged_in=False,
            error=None,
            error_code=None,
            **_QR_CLEARED,
        )
        return confirmed

    async def _qr_login(self, client: QqSsoClient) -> LoginCredentials:
        confirmed = await self._wait_for_qr_confirmation(client)
        uin = confirmed.uin
        try:
            credentials = await client.login_tgtgt(
                uin=uin,
                temp_password=confirmed.temp_password,
                tgtgt_key=confirmed.tgtgt_key,
                no_pic_sig=confirmed.no_pic_sig,
            )
        except LoginRejected:
            raise
        session = SessionData(
            platform=self.profile.platform,
            qq_version=self.profile.qq_version,
            qua=self.profile.qua,
            uin=credentials.uin or uin,
            uid=credentials.uid,
            nickname=credentials.nickname,
            guid=client.guid,
            device_name=client.device_name,
            credentials=SessionCredentials(
                a2=credentials.a2,
                d2=credentials.d2,
                d2_key=credentials.d2_key,
                a1=credentials.a1 or confirmed.temp_password,
                tgtgt_key=credentials.tgtgt_key,
                no_pic_sig=credentials.no_pic_sig or confirmed.no_pic_sig,
            ),
        )
        await asyncio.to_thread(self.store.save, session)
        self._session_data = session
        self._identity_guid = session.guid
        self._identity_device_name = session.device_name
        self._set_state(
            uin=session.uin,
            uid=session.uid,
            nickname=session.nickname,
            stage="registering",
            logged_in=False,
        )
        await self._register_online(client)
        return credentials

    async def _complete_unusual_device(
        self,
        client: QqSsoClient,
        session: SessionData,
        challenge: UnusualDeviceRequired,
    ) -> None:
        """Complete the server-required QR device confirmation for A1 renewal."""

        logger.info("A1 renewal requires unusual-device QR confirmation")
        confirmed = await self._wait_for_qr_confirmation(
            client,
            unusual_sig=challenge.unusual_sig,
            require_login_material=False,
        )
        if int(confirmed.uin) != int(session.uin):
            self._end_qr(
                "error",
                "qr_account_mismatch",
                "QR confirmation account does not match the session being renewed",
            )
            raise _QrEnded()
        result = await client.complete_unusual_easy_login(expected_uin=session.uin)
        credentials = session.credentials
        if result.a1:
            credentials.a1 = result.a1
        credentials.a2 = result.a2
        credentials.d2 = result.d2
        credentials.d2_key = result.d2_key
        if result.no_pic_sig:
            credentials.no_pic_sig = result.no_pic_sig
        self._session_data = session
        await asyncio.to_thread(self.store.save, session)
        self._set_state(
            phase="confirmed",
            stage="registering",
            uin=session.uin,
            uid=session.uid,
            nickname=session.nickname,
            logged_in=False,
            online=False,
            error=None,
            error_code=None,
            **_QR_CLEARED,
        )
        logger.info("signature unusual-device tickets refreshed from A1")

    def _mark_qr_expired(self, code: str) -> None:
        logger.info("signature QR expired; waiting for refresh (%s)", code)
        self._set_state(
            phase="qr_expired",
            stage="qr_expired",
            running=True,
            logged_in=False,
            error=None,
            error_code=None,
            uin=0,
            uid="",
            nickname=None,
            **_QR_CLEARED,
        )

    def _end_qr(self, phase: str, code: str, message: str) -> None:
        with self._lock:
            self._qr_refresh_event = None
        self._set_state(
            phase=phase,
            stage=phase,
            running=False,
            logged_in=False,
            error=message,
            error_code=code,
            **_QR_CLEARED,
        )

    def _fail(self, code: str, message: str) -> None:
        with self._lock:
            self._qr_refresh_event = None
        self._set_state(
            phase="error",
            stage="error",
            running=False,
            logged_in=False,
            error=message,
            error_code=code,
            **_QR_CLEARED,
        )

    # -------------------------------------------------------------- online
    async def _online_loop(self, client: QqSsoClient) -> str:
        current = client
        while True:
            keepalive = asyncio.create_task(self._keepalive(current))
            monitor = asyncio.create_task(self._monitor(current))
            ui_task: asyncio.Task[Any] | None = None
            if self._ui_realism.enabled:
                ui_task = asyncio.create_task(
                    self._ui_realism.run(
                        str(current.uin or self._state.get("uin") or 0),
                        device_id=self._identity_guid.hex(),
                    ),
                    name="qsick-ui-realism",
                )
            tasks = [keepalive, monitor]
            if self._sec_token_refresh_enabled():
                tasks.append(
                    asyncio.create_task(self._token_refresh_loop(current))
                )
            try:
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in pending:
                    task.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                outcome: BaseException | None = None
                priority = {"kicked": 0, "invalid": 1, "lost": 2}
                choice = 99
                for task in done:
                    if task.cancelled():
                        continue
                    exc = task.exception()
                    if exc is None:
                        candidate: BaseException = _ConnectionLost("online background task ended")
                        key = "lost"
                    elif isinstance(exc, _Kicked):
                        candidate = exc
                        key = "kicked"
                    elif isinstance(exc, _InvalidSession):
                        candidate = exc
                        key = "invalid"
                    elif isinstance(exc, (_ConnectionLost, TransportError)):
                        candidate = (
                            exc
                            if isinstance(exc, _ConnectionLost)
                            else _ConnectionLost(str(exc))
                        )
                        key = "lost"
                    else:
                        raise exc
                    if priority[key] < choice:
                        choice = priority[key]
                        outcome = candidate
                if outcome is None:
                    outcome = _ConnectionLost("online loop ended unexpectedly")
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if ui_task is not None and not ui_task.done():
                    ui_task.cancel()
                if ui_task is not None:
                    await asyncio.gather(ui_task, return_exceptions=True)

            if isinstance(outcome, _Kicked):
                reason = ": ".join(part for part in (outcome.title, outcome.info) if part) or "kicked"
                self._set_state(
                    phase="offline",
                    stage="kicked",
                    running=False,
                    logged_in=False,
                    online=False,
                    error=reason,
                    error_code="kicked",
                    **_QR_CLEARED,
                )
                await self._discard_session()
                return "kicked"
            if isinstance(outcome, _InvalidSession):
                session = self._session_data
                if session is not None and session.credentials.has_a1:
                    try:
                        await self._register_with_refresh(current, session)
                    except LoginRejected as exc:
                        logger.info(
                            "heartbeat rejected and A1 refresh could not restore the session: %s",
                            exc,
                        )
                    except A1RefreshError as exc:
                        self._fail("a1_refresh_failed", str(exc))
                        return "error"
                    except SignerError as exc:
                        self._fail("signer_error", str(exc))
                        return "error"
                    else:
                        logger.info("heartbeat session restored from A1")
                        await self._mark_online(
                            current,
                            self._session_data.nickname
                            if self._session_data is not None
                            else None,
                        )
                        await self._try_acquire_sec_token(current)
                        continue
                self._set_state(
                    phase="offline",
                    stage="offline",
                    running=False,
                    logged_in=False,
                    online=False,
                    error=str(outcome),
                    error_code="session_invalid",
                    **_QR_CLEARED,
                )
                await self._discard_session()
                return "relogin"

            # Network-level loss: keep the verified login state and retry until
            # the network returns.  The instance is "logged in, offline"; only a
            # rejected session or a kick can leave this state.
            reason = str(outcome) or "connection lost"
            self._set_state(
                phase="offline",
                stage="reconnecting",
                running=True,
                logged_in=True,
                online=False,
                error=None,
                error_code="connection_lost",
                **_QR_CLEARED,
            )
            logger.warning(
                "signature connection lost; staying logged in offline: %s", reason
            )
            self._record_reconnect("lost", reason=reason)
            # The old socket is unusable, and leaving it on the engine would
            # make online-only calls look as if they still had a client.
            self._client = None
            await self._close_client(current)
            attempt = 0
            while True:
                attempt += 1
                self._record_reconnect("attempt")
                if attempt <= self.config.reconnect_attempts:
                    delay = self.config.reconnect_delay * attempt
                else:
                    delay = self.config.offline_retry_interval
                await asyncio.sleep(delay)
                new_client: QqSsoClient | None = None
                try:
                    retained_token = getattr(current, "sec_token", b"")
                    open_kwargs = {"sec_token": retained_token} if retained_token else {}
                    new_client = await self._open_client(self._session_data, **open_kwargs)
                    session = self._session_data
                    if session is None:
                        raise LoginRejected("signature session disappeared while reconnecting")
                    await self._register_with_refresh(new_client, session)
                except (TransportError, SignerUnavailable) as exc:
                    logger.warning(
                        "signature reconnect attempt %s failed while offline: %s",
                        attempt,
                        exc,
                    )
                    self._record_reconnect("failure", error=str(exc))
                    await self._close_client(new_client)
                    new_client = None
                    continue
                except LoginRejected:
                    self._record_reconnect("failure", error="stored session rejected")
                    await self._close_client(new_client)
                    new_client = None
                    self._set_state(
                        phase="offline",
                        stage="offline",
                        running=False,
                        logged_in=False,
                        online=False,
                        error="stored session was rejected while reconnecting",
                        error_code="session_invalid",
                    )
                    await self._discard_session()
                    return "relogin"
                except asyncio.CancelledError:
                    await self._close_client(new_client)
                    raise
                except Exception:
                    await self._close_client(new_client)
                    raise
                current = new_client
                self._client = current
                new_client = None
                await self._mark_online(
                    current, self._session_data.nickname if self._session_data else None
                )
                if self._sec_token_refresh_enabled():
                    await self._try_acquire_sec_token(current)
                logger.info(
                    "signature connection restored after %s reconnect attempt(s)", attempt
                )
                self._record_reconnect("success")
                break

    async def _keepalive(self, client: QqSsoClient) -> None:
        loop = asyncio.get_running_loop()
        alive_interval = self.config.alive_interval
        status_interval = self.config.heartbeat_interval
        last_alive = loop.time()
        next_status = loop.time() + status_interval
        while True:
            now = loop.time()
            if self.config.alive_idle_reset:
                # Like official QQ, channel activity postpones an idle
                # Heartbeat.Alive.  A hard two-interval cap keeps the online
                # session alive under a continuous stream of messages.
                activity_due = (
                    max(last_alive, client.transport.last_activity) + alive_interval
                )
                due_alive = min(
                    activity_due,
                    last_alive + alive_interval * 2.0,
                )
            else:
                due_alive = last_alive + alive_interval
            wait = min(due_alive, next_status) - now
            if wait > 0:
                await asyncio.sleep(wait)
            now = loop.time()
            if now >= due_alive:
                response = await self._observed_heartbeat(
                    "alive",
                    "idle",
                    client.heartbeat_alive,
                )
                if response.ret_code != 0:
                    raise _InvalidSession(
                        f"Heartbeat.Alive rejected: {response.extra or response.ret_code}"
                    )
                last_alive = loop.time()
            now = loop.time()
            if now >= next_status:
                response = await self._observed_heartbeat(
                    "status",
                    "scheduled",
                    client.heartbeat_status,
                )
                if response.ret_code != 0:
                    raise _InvalidSession(
                        f"SsoHeartBeat rejected: {response.extra or response.ret_code}"
                    )
                if self.config.heartbeat_follow_server:
                    interval = sso.parse_heartbeat_interval(response.payload)
                    if interval and interval > 0:
                        status_interval = max(15.0, float(interval))
                next_status = loop.time() + status_interval

    async def _monitor(self, client: QqSsoClient) -> None:
        while True:
            event = await client.events.get()
            if isinstance(event, TransportClosed):
                raise _ConnectionLost(event.error or event.reason)
            if not isinstance(event, SsoResponse):
                continue
            if event.command == "trpc.qq_new_tech.status_svc.StatusService.KickNT":
                details = sso.parse_kick(event.payload)
                raise _Kicked(str(details.get("title") or ""), str(details.get("info") or ""))
            if event.command == PUSH_PARAMS_COMMAND:
                if self._messages.handle_push_params(event.payload):
                    continue
            if event.command == MSG_PUSH_COMMAND:
                if self._messages.handle_push(event):
                    continue
            self._incoming.put_nowait(event)
            self._dispatch(self._on_event, self._push_event(event))


__all__ = ["EngineConfig", "QrLoginEngine"]
