"""Qzone/channel web credentials for the signature transport.

Earlier QQNT builds exposed pskey through the TipOff native service.  The
underlying HTTP tickets are also available over OIDB:

* ``0x102a_0`` takes a list of domains and returns per-domain pskey entries;
* ``0x102a_1`` returns the client key/key index used by ptlogin2.

The shape matches the headless ``qzone.credentials`` result so the existing
Qzone, guild and group-web actions can consume either transport.
"""

from __future__ import annotations

import time
from typing import Any

from . import oidb
from .clock import ProtocolClock
from .errors import MessageSendError
from .proto import pb_fields, pb_string

QZONE_DOMAINS = (
    "qzone.qq.com",
    "qun.qq.com",
    "h5.qzone.qq.com",
    "user.qzone.qq.com",
    "pd.qq.com",
)

_PSKEY_COMMAND = (0x102A, 0)
_CLIENT_KEY_COMMAND = (0x102A, 1)


def _gtk(pskey: str) -> int:
    """QQ web g_tk (hash33) from a pskey."""

    value = 5381
    for character in pskey:
        value += (value << 5) + ord(character)
    return value & 0x7FFFFFFF


def _parse_pskeys(body: bytes) -> dict[str, tuple[str, int]]:
    """Decode the domain-pskey entries returned by ``0x102a_0``.

    The response field is declared as a map in some references, but current
    servers encode each entry as a message with domain, pskey and expiration.
    """

    result: dict[str, tuple[str, int]] = {}
    for raw in oidb.all_bytes(pb_fields(body), 1):
        entry = pb_fields(raw)
        domain = oidb.field_text(entry, 1)
        pskey = oidb.field_text(entry, 2)
        expiration = oidb.field_int(entry, 3)
        if domain and pskey:
            result[domain] = (pskey, expiration)
    return result


def _parse_client_key(body: bytes) -> tuple[str, int, int]:
    fields = pb_fields(body)
    key = oidb.field_text(fields, 3)
    key_index = oidb.field_int(fields, 2, 19)
    expiration = oidb.field_int(fields, 4)
    return key, key_index, expiration


class QzoneCredentials:
    """Fetch and briefly cache web tickets for one signed-in account."""

    def __init__(
        self,
        *,
        ttl: float = 60.0,
        clock: ProtocolClock | None = None,
    ) -> None:
        self._ttl = max(0.0, float(ttl))
        self.clock = clock or ProtocolClock()
        self._cache: tuple[float, dict[str, Any]] | None = None

    def clear(self) -> None:
        self._cache = None

    def _cached(self) -> dict[str, Any] | None:
        if self._cache is None or self._ttl <= 0:
            return None
        expires_at, value = self._cache
        if time.monotonic() < expires_at:
            return dict(value)
        return None

    async def fetch(self, client: Any, uin: int) -> dict[str, Any]:
        cached = self._cached()
        if cached is not None:
            cached["uin"] = str(int(uin or 0))
            return cached

        request = b"".join(pb_string(1, domain) for domain in QZONE_DOMAINS)
        response = await oidb.call(
            client, *_PSKEY_COMMAND, request, reserved=0,
        )
        entries = _parse_pskeys(response)
        qzone = entries.get("qzone.qq.com")
        if qzone is None:
            raise MessageSendError(
                "QQ returned no qzone.qq.com pskey for this session",
            )
        pskey, pskey_expiration = qzone
        pskey_map = {domain: value[0] for domain, value in entries.items()}

        # A client-key failure must not discard the pskey that every Qzone
        # action depends on.
        client_key = ""
        key_index = 19
        client_key_expire = 0
        try:
            key_response = await oidb.call(
                client, *_CLIENT_KEY_COMMAND, b"", reserved=0,
            )
            client_key, key_index, client_key_expire = _parse_client_key(key_response)
        except MessageSendError:
            pass

        now = self.clock.now_int()
        ttl = self._ttl
        if pskey_expiration > now:
            ttl = min(ttl, max(1.0, float(pskey_expiration - now)))
        result = {
            "uin": str(int(uin or 0)),
            "pskey": pskey,
            "pd_qq_com": pskey_map.get("pd.qq.com", ""),
            "g_tk": _gtk(pskey),
            "client_key": client_key,
            "key_index": key_index,
            "client_key_expire": client_key_expire,
            "available": {domain: len(value) for domain, value in pskey_map.items()},
        }
        if ttl > 0:
            self._cache = (time.monotonic() + ttl, dict(result))
        else:
            self._cache = None
        return result


__all__ = ["QzoneCredentials", "QZONE_DOMAINS", "_gtk"]
