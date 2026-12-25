"""HTTP client for the QSICK signing server (Lagrange v1/v2 and OneBot roots).

The signer only produces ``sign/token/extra`` values for QQ SSO packets; it
does not perform login.  The three selectable flavours mirror the deployment's
paths:

* ``lagrange_v1`` — ``{root}`` with ``{cmd, seq, src}`` (``Lagrangev1``);
* ``lagrange_v2`` — ``{root}/sign/sec-sign`` with
  ``{uin, command, seq, body, guid, qua, platform}`` (``Lagrangev2``);
* ``onebot``      — OneBot root, preferring v2 and falling back to v1.

Every request carries the qskey in both ``Authorization: Bearer`` and the JSON
body so either of the server's accepted transports works.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from .errors import SignerError, SignerUnavailable

DEFAULT_SIGN_SERVER = "https://sickcc.online:18080"
DEFAULT_QQ_VERSION = {
    "linux": "3.2.36-55723",
    "windows": "9.9.33-52230",
}
DEFAULT_QUA = {
    "linux": "V1_LNX_NQ_3.2.36_55723_GW_B",
    "windows": "V1_WIN_NQ_9.9.33_52230_GW_B",
}
_RETRYABLE_SIGNER_STATUSES = frozenset({408, 429, 500, 502, 503, 504})

_PROTOCOL_ALIASES = {
    "lagrangev1": "lagrange_v1",
    "lagrange_v1": "lagrange_v1",
    "v1": "lagrange_v1",
    "lagrangev2": "lagrange_v2",
    "lagrange_v2": "lagrange_v2",
    "v2": "lagrange_v2",
    "onebot": "onebot",
}
_PLATFORM_ALIASES = {
    "linux": "linux",
    "lnx": "linux",
    "windows": "windows",
    "win": "windows",
}


def normalize_protocol(value: Any) -> str:
    text = str(value or "lagrange_v2").strip().lower()
    return _PROTOCOL_ALIASES.get(text, text)


def normalize_platform(value: Any) -> str:
    text = str(value or "linux").strip().lower()
    return _PLATFORM_ALIASES.get(text, text)


@dataclasses.dataclass(slots=True)
class SignResult:
    """Decoded signing answer.  Empty byte strings mean "field was empty"."""

    sign: bytes
    token: bytes = b""
    extra: bytes = b""
    platform: str = ""
    version: str = ""
    flavor: str = ""
    onebot_fallback: bool = False

    @property
    def empty(self) -> bool:
        return not (self.sign or self.token or self.extra)

    def as_secure_info(self) -> dict[str, bytes]:
        return {"sec_sign": self.sign, "sec_token": self.token, "sec_extra": self.extra}


@dataclasses.dataclass(slots=True)
class SignRequest:
    command: str
    seq: int
    body: bytes
    uin: int = 0
    guid: str = ""
    qua: str = ""
    platform: str = "linux"
    protocol: str = "lagrange_v2"


class SignerClient:
    """Async signing-server client.

    Parameters mirror QSICK's persisted signature configuration.  ``protocol``
    accepts either the internal names (``lagrange_v1`` / ``lagrange_v2`` /
    ``onebot``) or the labels shown in the WebUI (``Lagrangev1`` /
    ``Lagrangev2`` / ``onebot``).  ``base_url`` may already end in ``/milky`` or
    ``/onebot``; that root is then reused for whichever flavour is selected.
    """

    def __init__(
        self,
        qskey: str = "",
        base_url: str | None = None,
        *,
        server_url: str | None = None,
        authorizekey: str | None = None,
        protocol: str = "lagrange_v2",
        platform: str = "linux",
        qq_version: str | None = None,
        qua: str | None = None,
        proxy: str | None = None,
        timeout: float = 15.0,
        max_attempts: int = 3,
        retry_backoff: float = 0.25,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.qskey = (authorizekey if authorizekey is not None else qskey or "").strip().lower()
        self.base_url = (server_url if server_url is not None else base_url) or DEFAULT_SIGN_SERVER
        self.protocol = normalize_protocol(protocol)
        if self.protocol not in ("lagrange_v1", "lagrange_v2", "onebot"):
            raise ValueError(f"unsupported signing protocol: {protocol!r}")
        self.platform = normalize_platform(platform)
        if self.platform not in ("linux", "windows"):
            raise ValueError(f"unsupported signing platform: {platform!r}")
        self.qq_version = (qq_version or "").strip() or DEFAULT_QQ_VERSION[self.platform]
        self.qua = (qua or "").strip() or DEFAULT_QUA[self.platform]
        self.proxy = (proxy or "").strip() or None
        self.timeout = timeout
        self.max_attempts = max(1, int(max_attempts))
        self.retry_backoff = max(0.0, float(retry_backoff))
        self._external_client = client is not None
        self._client = client or httpx.AsyncClient(
            timeout=timeout,
            proxy=self.proxy,
            headers={"User-Agent": "QSICK-signature-protocol/1.0"},
        )
        self._v1_url, self._v2_url = self._endpoints()
        self._closed = False

    # ------------------------------------------------------------------ config
    @classmethod
    def from_signature_config(cls, config: Any) -> "SignerClient":
        """Build from QSICK's ``SignatureConfig``-shaped object."""

        platform = normalize_platform(getattr(config, "platform", "linux"))
        protocol = normalize_protocol(getattr(config, "protocol", "lagrange_v2"))
        advanced = getattr(config, "advanced", None)
        qq_version = ""
        qua = ""
        proxy = ""
        if advanced is not None:
            getter = getattr(advanced, "effective_qq_version", None)
            try:
                qq_version = getter(platform) if callable(getter) else getattr(advanced, "qq_version", "")
            except Exception:  # noqa: BLE001 - a malformed optional field must not break startup
                qq_version = getattr(advanced, "qq_version", "")
            getter = getattr(advanced, "effective_qua", None)
            try:
                qua = getter(platform) if callable(getter) else getattr(advanced, "qua", "")
            except Exception:  # noqa: BLE001
                qua = getattr(advanced, "qua", "")
            proxy = getattr(advanced, "proxy", "") or ""
        server_url = ""
        try:
            server_url = config.sign_server_base()
        except Exception:  # noqa: BLE001
            server_url = getattr(config, "server_url", "") or getattr(config, "base_url", "") or ""
        return cls(
            authorizekey=str(getattr(config, "authorizekey", "") or ""),
            server_url=str(server_url or DEFAULT_SIGN_SERVER),
            protocol=protocol,
            platform=platform,
            qq_version=str(qq_version or ""),
            qua=str(qua or ""),
            proxy=str(proxy),
        )

    def _endpoints(self) -> tuple[str, str]:
        parts = urlsplit(self.base_url)
        path = parts.path.rstrip("/")
        hinted = ""
        if path.endswith("/milky"):
            hinted = "/milky"
            path = path[: -len("/milky")]
        elif path.endswith("/onebot"):
            hinted = "/onebot"
            path = path[: -len("/onebot")]
        root = hinted or ("/onebot" if self.protocol == "onebot" else "/milky")
        base_path = path + root
        prefix = urlunsplit((parts.scheme, parts.netloc, base_path, "", ""))
        return prefix, prefix + "/sign/sec-sign"

    @property
    def endpoints(self) -> dict[str, str]:
        return {"v1": self._v1_url, "v2": self._v2_url}

    # ------------------------------------------------------------------ public
    async def sign(
        self,
        command: str,
        seq: int,
        body: bytes,
        *,
        uin: int = 0,
        guid: str = "",
        qua: str | None = None,
        platform: str | None = None,
        protocol: str | None = None,
    ) -> SignResult:
        """Sign one SSO packet.  Raises ``SignerError`` on any failure."""

        request = SignRequest(
            command=command,
            seq=seq,
            body=body,
            uin=uin,
            guid=guid,
            qua=qua or self.qua,
            platform=normalize_platform(platform or self.platform),
            protocol=normalize_protocol(protocol or self.protocol),
        )
        return await self._sign(request)

    async def sign_optional(self, *args: Any, **kwargs: Any) -> SignResult | None:
        """Like :meth:`sign` but returns ``None`` when the signer refuses."""

        try:
            return await self.sign(*args, **kwargs)
        except SignerError:
            return None

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        if not self._external_client:
            await self._client.aclose()

    async def __aenter__(self) -> "SignerClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    # --------------------------------------------------------------- internals
    async def _sign(self, request: SignRequest) -> SignResult:
        if self._closed:
            raise SignerError("signer client is closed")
        if request.protocol == "lagrange_v1":
            return await self._request_v1(request, fallback=False)
        if request.protocol == "onebot":
            try:
                return await self._request_v2(request, fallback=True)
            except SignerError as error:
                if not self._should_fallback(error):
                    raise
                return await self._request_v1(request, fallback=True)
        return await self._request_v2(request, fallback=False)

    @staticmethod
    def _should_fallback(error: SignerError) -> bool:
        if isinstance(error, SignerUnavailable):
            return False
        return error.status in (None, 400, 404, 405, 422) and error.status != 401

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.qskey:
            headers["Authorization"] = f"Bearer {self.qskey}"
            headers["X-QSKey"] = self.qskey
        return headers

    def _v1_payload(self, request: SignRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "cmd": request.command,
            "seq": int(request.seq),
            "src": request.body.hex().upper(),
            "platform": "Windows" if request.platform == "windows" else "Linux",
        }
        if self.qskey:
            payload["qskey"] = self.qskey
        return payload

    def _v2_payload(self, request: SignRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "uin": int(request.uin),
            "command": request.command,
            "seq": int(request.seq),
            "body": request.body.hex().upper(),
            "guid": request.guid,
            "qua": request.qua,
            # The server infers Linux from a LNX QUA, but Windows must be
            # selected explicitly.  Sending it for both keeps behaviour stable.
            "platform": "Windows" if request.platform == "windows" else "Linux",
        }
        if self.qskey:
            payload["qskey"] = self.qskey
        return payload

    async def _request_v1(self, request: SignRequest, *, fallback: bool) -> SignResult:
        return await self._post(self._v1_url, self._v1_payload(request), "v1", fallback)

    async def _request_v2(self, request: SignRequest, *, fallback: bool) -> SignResult:
        return await self._post(self._v2_url, self._v2_payload(request), "v2", fallback)

    async def _post(
        self, url: str, payload: dict[str, Any], flavor: str, onebot_fallback: bool
    ) -> SignResult:
        attempt = 0
        while True:
            try:
                response = await self._client.post(
                    url, json=payload, headers=self._headers()
                )
            except httpx.HTTPError as error:
                if attempt + 1 < self.max_attempts:
                    await asyncio.sleep(self.retry_backoff * (2**attempt))
                    attempt += 1
                    continue
                raise SignerUnavailable(
                    f"signing server unreachable: {error}"
                ) from error
            if (
                response.status_code in _RETRYABLE_SIGNER_STATUSES
                and attempt + 1 < self.max_attempts
            ):
                await asyncio.sleep(self.retry_backoff * (2**attempt))
                attempt += 1
                continue
            break
        try:
            data = response.json()
        except ValueError as error:
            raise SignerError(
                f"signing server returned a non-JSON response (HTTP {response.status_code})",
                status=response.status_code,
            ) from error
        if not isinstance(data, dict):
            raise SignerError("signing server returned a non-object JSON response", status=response.status_code)
        message = str(data.get("message") or data.get("msg") or data.get("error") or "").strip()
        retcode = data.get("retcode", data.get("code"))
        status = response.status_code
        if status == 401:
            raise SignerError(message or "qskey was rejected", status=status, retcode=retcode)
        if status == 503:
            raise SignerUnavailable(message or "signing server/platform is offline", status=status, retcode=retcode)
        if status >= 400:
            raise SignerError(message or f"signing server returned HTTP {status}", status=status, retcode=retcode)
        failed = data.get("status") == "failed" or data.get("success") is False
        if not failed:
            if isinstance(retcode, int) and retcode not in (0, 200):
                failed = True
        value = data.get("value")
        if not failed and (not isinstance(value, dict)):
            failed = True
        if failed:
            detail = message or "signing server rejected the request"
            if status == 200 and isinstance(retcode, int):
                detail = f"{detail} (retcode {retcode})"
            raise SignerError(detail, status=status, retcode=retcode if isinstance(retcode, int) else None)
        return self._parse_value(data, value, flavor, onebot_fallback)

    @staticmethod
    def _decode(value: dict[str, Any], *names: str) -> bytes:
        for name in names:
            raw = value.get(name)
            if isinstance(raw, str) and raw.strip():
                try:
                    return bytes.fromhex(raw.strip())
                except ValueError as error:
                    raise SignerError(f"signing server returned invalid hex in {name!r}") from error
        return b""

    def _parse_value(
        self, data: dict[str, Any], value: dict[str, Any], flavor: str, onebot_fallback: bool
    ) -> SignResult:
        if flavor == "v2":
            sign = self._decode(value, "sec_sign", "sign")
            token = self._decode(value, "sec_token", "token")
            extra = self._decode(value, "sec_extra", "extra")
        else:
            sign = self._decode(value, "sign", "sec_sign")
            token = self._decode(value, "token", "sec_token")
            extra = self._decode(value, "extra", "sec_extra")
        if not (sign or token or extra):
            raise SignerError("signing server returned an empty signature")
        if not sign:
            raise SignerError("signing server returned no sign field")
        return SignResult(
            sign=sign,
            token=token,
            extra=extra,
            platform=str(data.get("platform") or ""),
            version=str(data.get("version") or ""),
            flavor=flavor,
            onebot_fallback=onebot_fallback,
        )


__all__ = [
    "DEFAULT_QQ_VERSION",
    "DEFAULT_QUA",
    "DEFAULT_SIGN_SERVER",
    "SignRequest",
    "SignResult",
    "SignerClient",
    "normalize_platform",
    "normalize_protocol",
]
