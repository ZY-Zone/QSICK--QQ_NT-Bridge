"""Configuration model for the single signature-protocol instance.

Only the instance settings live here.  Runtime/login state is deliberately
separate (and never serialized into this document) so that editing a config
does not accidentally persist a stale account or QR state.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..config import ConfigError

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

    def effective_qq_version(self, platform: str) -> str:
        return self.qq_version.strip() or default_qq_version(platform)

    def effective_qua(self, platform: str) -> str:
        return self.qua.strip() or default_qua(platform)

    def to_dict(self) -> dict[str, str]:
        return {
            "qq_version": self.qq_version,
            "qua": self.qua,
            "proxy": self.proxy,
            "display_name": self.display_name,
        }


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
            adv_known = {"qq_version", "qua", "proxy", "display_name"}
            adv_unknown = set(advanced) - adv_known
            if adv_unknown:
                raise ConfigError(f"unknown keys in advanced: {', '.join(sorted(adv_unknown))}")
            advanced = SignatureAdvanced(
                qq_version=str(advanced.get("qq_version") or "").strip(),
                qua=str(advanced.get("qua") or "").strip(),
                proxy=str(advanced.get("proxy") or "").strip(),
                display_name=str(advanced.get("display_name") or "").strip(),
            )
        if not isinstance(advanced, SignatureAdvanced):
            raise ConfigError("advanced must be an object")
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
        adv_known = {"qq_version", "qua", "proxy", "display_name"}
        adv_unknown = set(raw_advanced or {}) - adv_known
        if adv_unknown:
            raise ConfigError(f"unknown keys in advanced: {', '.join(sorted(adv_unknown))}")
        key = str(raw.get("authorizekey") or "").strip()
        # An edit dialog leaves the key blank to mean "keep the stored key".
        if not key:
            key = fallback_key
        advanced = SignatureAdvanced(
            qq_version=str((raw_advanced or {}).get("qq_version") or "").strip(),
            qua=str((raw_advanced or {}).get("qua") or "").strip(),
            proxy=str((raw_advanced or {}).get("proxy") or "").strip(),
            display_name=str((raw_advanced or {}).get("display_name") or "").strip(),
        )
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
