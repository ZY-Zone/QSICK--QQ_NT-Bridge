"""Configuration model for the single signature-protocol instance.

Only the instance settings live here.  Runtime/login state is deliberately
separate (and never serialized into this document) so that editing a config
does not accidentally persist a stale account or QR state.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

from ..config import ConfigError
from .defaults import (
    DEFAULT_BEACON_APPKEY,
    DEFAULT_BEACON_INTERVAL,
    DEFAULT_SSOHEARTBEAT_INTERVAL,
    LEGACY_BEACON_INTERVAL,
    normalize_beacon_appkey,
)
from .sign_policy import (
    DEFAULT_SIGN_POLICY,
    SIGN_POLICIES,
    normalize_sign_policy,
)

PLATFORMS = {
    "linux": "Linux",
    "windows": "Windows",
}

PROTOCOLS = {
    "lagrange_v1": "Lagrangev1",
    "lagrange_v2": "Lagrangev2",
    "onebot": "onebot",
}

#: The operating version used when the operator leaves the advanced field empty.
DEFAULT_QQ_VERSION = {
    "linux": "3.2.36-55723",
    "windows": "9.9.33-52230",
}

#: Default QUA derived from the version.  Windows clients may override this
#: through the advanced section; the signing server infers its platform from it
#: only when "platform" is absent, so we always send platform explicitly.
DEFAULT_QUA = {
    "linux": "V1_LNX_NQ_3.2.36_55723_GW_B",
    "windows": "V1_WIN_NQ_9.9.33_52230_GW_B",
}

#: A captured QQ RDT/CDN edge used only by the incomplete 5.2 TLS probe.
#: RDT hosts are service-assigned labels rather than a public wildcard, and the
#: endpoint is ordinary HTTPS (HTTP/1.1 after TLS 1.3, no ALPN).  A bare label
#: does not carry the server-issued resource path, so it cannot sustain a real
#: HTTP keep-alive session.  This layer has no practical value and defaults off.
DEFAULT_RDT_HOST = "4ff30be4836fd42ffff991e02d08fb8a.rdt.tfogc.com"

#: Empty means "use this server".  A non-empty value is a user-supplied base
#: URL, with or without a trailing /milky or /onebot root.
DEFAULT_SIGN_SERVER = "https://sickcc.online:18080"

_QKEY_RE = re.compile(r"^[0-9a-fA-F]{10}$")
_URL_RE = re.compile(r"^https?://[^\s/]+(?:/\S*)?$")


def default_qq_version(platform: str) -> str:
    return DEFAULT_QQ_VERSION[normalize_platform(platform)]


def default_qua(platform: str) -> str:
    return DEFAULT_QUA[normalize_platform(platform)]


def normalize_platform(value: Any) -> str:
    text = str(value or "linux").strip().lower()
    aliases = {"win": "windows", "windows": "windows", "linux": "linux", "lnx": "linux"}
    return aliases.get(text, text)


def normalize_protocol(value: Any) -> str:
    text = str(value or "lagrange_v2").strip().lower()
    aliases = {
        "lagrangev1": "lagrange_v1",
        "lagrange_v1": "lagrange_v1",
        "v1": "lagrange_v1",
        "lagrangev2": "lagrange_v2",
        "lagrange_v2": "lagrange_v2",
        "v2": "lagrange_v2",
        "onebot": "onebot",
    }
    return aliases.get(text, text)


@dataclass(slots=True)
class SignatureAdvanced:
    """Optional fields, shown under the create/edit dialog's advanced section."""

    qq_version: str = ""
    qua: str = ""
    proxy: str = ""
    display_name: str = ""
    #: "whitelist" signs the captured type2 effective set; "maximum" signs all
    #: ordinary commands except Heartbeat.Alive and SsoHeartbeat (whose
    #: independent switch below always wins).
    sign_policy: str = DEFAULT_SIGN_POLICY
    #: Sign StatusService.SsoHeartBeat even though it is outside the whitelist.
    sign_ssoheartbeat: bool = False
    #: Initial (or fixed) StatusService.SsoHeartBeat cadence in seconds.
    ssoheartbeat_interval: float = DEFAULT_SSOHEARTBEAT_INTERVAL
    #: Follow field 3 of the SsoHeartBeat response when present.
    ssoheartbeat_follow_server: bool = True
    #: Official QQ opens MSF with a fixed client handshake before SSO traffic.
    #: Keep automatic fallback to the legacy direct-SSO connection on failure.
    msf_handshake: bool = True
    msf_handshake_timeout: float = 3.0
    #: Ordered endpoint candidates for the MSF/SSO connection.
    msf_ports: str = "8080,80"
    #: Send Heartbeat.Alive immediately after each connection (pre-login too).
    startup_heartbeat: bool = True
    #: UI/client-shaped background traffic.  5.1 and 5.3 default on; 5.4 (the
    #: large first-login resource pull) remains opt-in and defaults off.
    ui_beacon: bool = True
    ui_beacon_host: str = "otheve.beacon.qq.com"
    ui_beacon_interval: float = DEFAULT_BEACON_INTERVAL
    ui_beacon_transports: str = "h2,h3"
    ui_beacon_path: str = "/analytics/v2_upload"
    ui_beacon_appkey: str = DEFAULT_BEACON_APPKEY
    #: 5.2 RDT/CDN is an incomplete, no-value experiment: without a server-issued
    #: resource URL it only opens an idle TLS connection that the HTTP server
    #: closes.  Disabled by default; kept only for research/compatibility.
    ui_rdt: bool = False
    ui_rdt_host: str = DEFAULT_RDT_HOST
    ui_rdt_keepalive: float = 60.0
    #: One NTP query per engine lifecycle.  The measured offset calibrates
    #: protocol-generated timestamps only; it never changes the OS clock.
    ui_ntp: bool = True
    ui_ntp_server: str = "106.55.184.199"
    ui_emoji: bool = False
    ui_emoji_source: str = ""
    ui_emoji_urls: str = ""
    ui_emoji_cache_dir: str = ""
    ui_emoji_min_bytes: int = 1048576
    ui_network_timeout: float = 10.0

    def effective_qq_version(self, platform: str) -> str:
        return self.qq_version.strip() or default_qq_version(platform)

    def effective_qua(self, platform: str) -> str:
        return self.qua.strip() or default_qua(platform)

    def to_dict(self) -> dict[str, Any]:
        return {
            "qq_version": self.qq_version,
            "qua": self.qua,
            "proxy": self.proxy,
            "display_name": self.display_name,
            "sign_policy": self.sign_policy,
            "sign_ssoheartbeat": self.sign_ssoheartbeat,
            "ssoheartbeat_interval": self.ssoheartbeat_interval,
            "ssoheartbeat_follow_server": self.ssoheartbeat_follow_server,
            "msf_handshake": self.msf_handshake,
            "msf_handshake_timeout": self.msf_handshake_timeout,
            "msf_ports": self.msf_ports,
            "startup_heartbeat": self.startup_heartbeat,
            "ui_beacon": self.ui_beacon,
            "ui_beacon_host": self.ui_beacon_host,
            "ui_beacon_interval": self.ui_beacon_interval,
            "ui_beacon_transports": self.ui_beacon_transports,
            "ui_beacon_path": self.ui_beacon_path,
            "ui_beacon_appkey": self.ui_beacon_appkey,
            "ui_rdt": self.ui_rdt,
            "ui_rdt_host": self.ui_rdt_host,
            "ui_rdt_keepalive": self.ui_rdt_keepalive,
            "ui_ntp": self.ui_ntp,
            "ui_ntp_server": self.ui_ntp_server,
            "ui_emoji": self.ui_emoji,
            "ui_emoji_source": self.ui_emoji_source,
            "ui_emoji_urls": self.ui_emoji_urls,
            "ui_emoji_cache_dir": self.ui_emoji_cache_dir,
            "ui_emoji_min_bytes": self.ui_emoji_min_bytes,
            "ui_network_timeout": self.ui_network_timeout,
        }

    @classmethod
    def from_mapping(cls, raw: Any) -> "SignatureAdvanced":
        if raw is None:
            return cls()
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, dict):
            raise ConfigError("advanced must be an object")
        known = set(cls.__dataclass_fields__)
        unknown = set(raw) - known
        if unknown:
            raise ConfigError(f"unknown keys in advanced: {', '.join(sorted(unknown))}")
        defaults = cls()

        def text(name: str) -> str:
            return str(raw.get(name) or "").strip()

        def boolean(name: str, default: bool) -> bool:
            value = raw.get(name, default)
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return bool(value)
            text_value = str(value).strip().lower()
            if text_value in {"1", "true", "yes", "on"}:
                return True
            if text_value in {"0", "false", "no", "off"}:
                return False
            raise ConfigError(f"advanced.{name} must be a boolean")

        def number(name: str, default: float) -> float:
            value = raw.get(name, default)
            if value in (None, ""):
                return default
            try:
                parsed = float(value)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"advanced.{name} must be a number") from exc
            if parsed <= 0:
                raise ConfigError(f"advanced.{name} must be greater than zero")
            return parsed

        def integer(name: str, default: int) -> int:
            value = raw.get(name, default)
            if value in (None, ""):
                return default
            try:
                parsed = int(value)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"advanced.{name} must be an integer") from exc
            if parsed < 0:
                raise ConfigError(f"advanced.{name} must not be negative")
            return parsed

        ports = text("msf_ports") or defaults.msf_ports
        port_values: list[int] = []
        for chunk in ports.split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            try:
                port = int(chunk)
            except ValueError as exc:
                raise ConfigError("advanced.msf_ports must be comma-separated ports") from exc
            if not 1 <= port <= 65535:
                raise ConfigError("advanced.msf_ports ports must be between 1 and 65535")
            if port not in port_values:
                port_values.append(port)
        if not port_values:
            raise ConfigError("advanced.msf_ports must contain at least one port")
        transports = text("ui_beacon_transports") or defaults.ui_beacon_transports
        modes = {item.strip().lower() for item in transports.split(",") if item.strip()}
        if not modes or not modes <= {"h2", "h3"}:
            raise ConfigError("advanced.ui_beacon_transports must be a subset of h2,h3")
        path = text("ui_beacon_path") or defaults.ui_beacon_path
        if not path.startswith("/"):
            path = "/" + path
        sign_policy = normalize_sign_policy(text("sign_policy") or defaults.sign_policy)
        if sign_policy not in SIGN_POLICIES:
            raise ConfigError(
                "advanced.sign_policy must be one of whitelist,maximum"
            )
        legacy_layout = "ssoheartbeat_interval" not in raw
        beacon_interval = number(
            "ui_beacon_interval", defaults.ui_beacon_interval
        )
        if legacy_layout and beacon_interval == LEGACY_BEACON_INTERVAL:
            beacon_interval = defaults.ui_beacon_interval
        result = cls(
            qq_version=text("qq_version"),
            qua=text("qua"),
            proxy=text("proxy"),
            display_name=text("display_name"),
            sign_policy=sign_policy,
            sign_ssoheartbeat=boolean(
                "sign_ssoheartbeat", defaults.sign_ssoheartbeat
            ),
            ssoheartbeat_interval=number(
                "ssoheartbeat_interval", defaults.ssoheartbeat_interval
            ),
            ssoheartbeat_follow_server=boolean(
                "ssoheartbeat_follow_server",
                defaults.ssoheartbeat_follow_server,
            ),
            msf_handshake=boolean("msf_handshake", defaults.msf_handshake),
            msf_handshake_timeout=number(
                "msf_handshake_timeout", defaults.msf_handshake_timeout
            ),
            msf_ports=",".join(str(port) for port in port_values),
            startup_heartbeat=boolean("startup_heartbeat", defaults.startup_heartbeat),
            ui_beacon=boolean("ui_beacon", defaults.ui_beacon),
            ui_beacon_host=text("ui_beacon_host") or defaults.ui_beacon_host,
            ui_beacon_interval=beacon_interval,
            ui_beacon_transports=",".join(sorted(modes)),
            ui_beacon_path=path,
            ui_beacon_appkey=normalize_beacon_appkey(text("ui_beacon_appkey")),
            ui_rdt=boolean("ui_rdt", defaults.ui_rdt),
            ui_rdt_host=text("ui_rdt_host") or defaults.ui_rdt_host,
            ui_rdt_keepalive=number("ui_rdt_keepalive", defaults.ui_rdt_keepalive),
            ui_ntp=boolean("ui_ntp", defaults.ui_ntp),
            ui_ntp_server=text("ui_ntp_server") or defaults.ui_ntp_server,
            ui_emoji=boolean("ui_emoji", defaults.ui_emoji),
            ui_emoji_source=text("ui_emoji_source"),
            ui_emoji_urls=text("ui_emoji_urls"),
            ui_emoji_cache_dir=text("ui_emoji_cache_dir"),
            ui_emoji_min_bytes=integer("ui_emoji_min_bytes", defaults.ui_emoji_min_bytes),
            ui_network_timeout=number("ui_network_timeout", defaults.ui_network_timeout),
        )
        result.validate()
        return result

    def validate(self) -> "SignatureAdvanced":
        sign_policy = normalize_sign_policy(self.sign_policy)
        if sign_policy not in SIGN_POLICIES:
            raise ConfigError(
                "advanced.sign_policy must be one of whitelist,maximum"
            )
        self.sign_policy = sign_policy
        self.sign_ssoheartbeat = bool(self.sign_ssoheartbeat)
        self.ssoheartbeat_follow_server = bool(
            self.ssoheartbeat_follow_server
        )
        self.ui_beacon_appkey = normalize_beacon_appkey(self.ui_beacon_appkey)
        if self.ui_beacon and not self.ui_beacon_host.strip():
            raise ConfigError("advanced.ui_beacon requires advanced.ui_beacon_host")
        if self.ui_rdt and not self.ui_rdt_host.strip():
            raise ConfigError(
                "advanced.ui_rdt requires advanced.ui_rdt_host"
            )
        if self.ui_ntp and not self.ui_ntp_server.strip():
            raise ConfigError(
                "advanced.ui_ntp requires advanced.ui_ntp_server"
            )
        for item in self.ui_emoji_urls.replace(",", "\n").splitlines():
            url = item.strip()
            if not url:
                continue
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ConfigError(
                    "advanced.ui_emoji_urls must contain http:// or https:// URLs"
                )
        return self


def default_advanced() -> SignatureAdvanced:
    return SignatureAdvanced()


@dataclass(slots=True)
class SignatureConfig:
    platform: str = "linux"
    protocol: str = "lagrange_v2"
    authorizekey: str = ""
    server_url: str = ""
    auto_login: bool = True
    status_command: bool = True
    advanced: SignatureAdvanced = field(default_factory=SignatureAdvanced)

    def normalized(self) -> "SignatureConfig":
        platform = normalize_platform(self.platform)
        protocol = normalize_protocol(self.protocol)
        if platform not in PLATFORMS:
            raise ConfigError(f"platform must be one of {', '.join(PLATFORMS)}")
        if protocol not in PROTOCOLS:
            raise ConfigError(f"protocol must be one of {', '.join(PROTOCOLS)}")
        key = str(self.authorizekey or "").strip().lower()
        if not _QKEY_RE.fullmatch(key):
            raise ConfigError("authorizekey must be a 10-character hexadecimal qskey")
        server_url = str(self.server_url or "").strip()
        if server_url:
            server_url = server_url.rstrip("/")
            if not _URL_RE.fullmatch(server_url):
                raise ConfigError("sign server must be an http:// or https:// URL")
        advanced = self.advanced or SignatureAdvanced()
        if isinstance(advanced, dict):
            advanced = SignatureAdvanced.from_mapping(advanced)
        if not isinstance(advanced, SignatureAdvanced):
            raise ConfigError("advanced must be an object")
        advanced.validate()
        return SignatureConfig(
            platform=platform,
            protocol=protocol,
            authorizekey=key,
            server_url=server_url,
            auto_login=bool(self.auto_login),
            status_command=bool(self.status_command),
            advanced=advanced,
        )

    def public_dict(self) -> dict[str, Any]:
        """The config as exposed to the WebUI.  Never serialize the qskey."""
        cfg = self.normalized()
        return {
            "platform": cfg.platform,
            "platform_label": PLATFORMS[cfg.platform],
            "protocol": cfg.protocol,
            "protocol_label": PROTOCOLS[cfg.protocol],
            "authorizekey_set": bool(cfg.authorizekey),
            "server_url": cfg.server_url,
            "effective_server_url": cfg.server_url or DEFAULT_SIGN_SERVER,
            "auto_login": cfg.auto_login,
            "status_command": cfg.status_command,
            "advanced": cfg.advanced.to_dict(),
            "effective_qq_version": cfg.advanced.effective_qq_version(cfg.platform),
            "effective_qua": cfg.advanced.effective_qua(cfg.platform),
        }

    def to_dict(self) -> dict[str, Any]:
        cfg = self.normalized()
        return {
            "platform": cfg.platform,
            "protocol": cfg.protocol,
            "authorizekey": cfg.authorizekey,
            "server_url": cfg.server_url,
            "auto_login": cfg.auto_login,
            "status_command": cfg.status_command,
            "advanced": cfg.advanced.to_dict(),
        }

    @classmethod
    def from_dict(cls, raw: Any, *, fallback_key: str = "") -> "SignatureConfig":
        if raw is None:
            raise ConfigError("signature instance config must be an object")
        if not isinstance(raw, dict):
            raise ConfigError("signature instance config must be an object")
        known = {
            "platform", "protocol", "authorizekey", "server_url", "auto_login",
            "status_command", "advanced", "id",
        }
        unknown = set(raw) - known
        if unknown:
            raise ConfigError(f"unknown keys in signature instance: {', '.join(sorted(unknown))}")
        raw_advanced = raw.get("advanced") or {}
        if raw_advanced is not None and not isinstance(raw_advanced, dict):
            raise ConfigError("advanced must be an object")
        key = str(raw.get("authorizekey") or "").strip()
        # An edit dialog leaves the key blank to mean "keep the stored key".
        if not key:
            key = fallback_key
        advanced = SignatureAdvanced.from_mapping(raw_advanced)
        return cls(
            platform=normalize_platform(raw.get("platform")),
            protocol=normalize_protocol(raw.get("protocol")),
            authorizekey=key,
            server_url=str(raw.get("server_url") or "").strip(),
            auto_login=bool(raw.get("auto_login", True)),
            status_command=bool(raw.get("status_command", True)),
            advanced=advanced,
        ).normalized()

    def sign_server_base(self) -> str:
        cfg = self.normalized()
        return cfg.server_url or DEFAULT_SIGN_SERVER
