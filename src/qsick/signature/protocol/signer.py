"""HTTP client for the QSICK signing server.

The signer only produces ``sign/token/extra`` values for QQ SSO packets; it
does not perform login.  The three selectable flavours mirror the deployment's
paths:

* v1 — ``{root}`` with ``{cmd, seq, src}``;
* v2 — ``{root}/sign/sec-sign`` with
  ``{uin, command, seq, body, guid, qua, platform}``;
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
class SecTokenChallenge:
    """One server-side O3 exchange awaiting the QQ response."""

    id: str
    command: str
    body: bytes
    token: bytes = b""

    @property
    def cached(self) -> bool:
        """The server already had a valid wrapper token; no O3 packet is needed."""

        return bool(self.token)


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
    accepts either the configured names (v1/v2/onebot) or the labels shown in
    the WebUI.  ``base_url`` may already end in ``/milky`` or ``/onebot``;
    that root is then reused for whichever flavour is selected.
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
        self._client_generation = 0
        self._client_lock = asyncio.Lock()
        self._client = client or self._new_http_client()
        self._v1_url, self._v2_url = self._endpoints()
        self._number_url = self._v1_url.rstrip("/") + "/sign/number"
        token_root = self._v1_url.rstrip("/")
        self._token_request_url = token_root + "/sign/sec-token/request"
        self._token_response_url = token_root + "/sign/sec-token/response"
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

    def _new_http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self.timeout,
            proxy=self.proxy,
            headers={"User-Agent": "QSICK-signature-protocol/1.0"},
        )

    async def _replace_http_client(self, observed_generation: int) -> None:
        """Drop a dead pooled connection after a transport-level failure.

        QSICK keeps one signing client for the life of a signature instance.  If
        the signing server restarts, its keep-alive pool can stay wedged and every
        request fails with "all connection attempts failed" while a newly created
        client works.  Rebuild the owned client on the first failure; other
        in-flight requests see the generation change and retry on the replacement.
        """
        if self._external_client or self._closed:
            return
        async with self._client_lock:
            if self._closed or self._client_generation != observed_generation:
                return
            previous = self._client
            self._client = self._new_http_client()
            self._client_generation += 1
        try:
            await previous.aclose()
        except Exception:  # noqa: BLE001 - a dead pool must not block recovery
            pass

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

    async def sign_number(self, number: str) -> SignResult:
        """Sign a decimal string through the pure number-signing endpoint.

        The server signs only the ASCII digits under its fixed pure context.  A
        wrapper-backed server rejects the endpoint rather than falling back to
        the native signer.
        """
        text = str(number).strip()
        if not text or not text.isascii() or not text.isdigit():
            raise SignerError("sign number requires ASCII digits")
        payload: dict[str, Any] = {"number": text}
        if self.qskey:
            payload["qskey"] = self.qskey
        return await self._post(self._number_url, payload, "v2", False)

    async def start_sec_token(
        self,
        *,
        uin: int,
        guid: str,
        qua: str | None = None,
        platform: str | None = None,
        o3_device_info: dict[str, Any] | None = None,
    ) -> SecTokenChallenge:
        """Ask QSICK-sign for an O3 request, or reuse a warm wrapper token.

        The wrapper only emits a new SsoEstablishShareKey request when its
        native token cache needs one.  When the cache is still warm the result
        carries ``token`` instead of an ``id``/``command``/``body`` challenge.
        """

        if self._closed:
            raise SignerError("signer client is closed")
        platform_name = normalize_platform(platform or self.platform)
        payload: dict[str, Any] = {
            "uin": int(uin),
            "guid": guid,
            "qua": qua or self.qua,
            "platform": "Windows" if platform_name == "windows" else "Linux",
        }
        if self.qskey:
            payload["qskey"] = self.qskey
        if o3_device_info is not None:
            payload["o3_device_info"] = o3_device_info
        value = await self._post_token_value(self._token_request_url, payload)
        token_hex = value.get("sec_token")
        cached = value.get("cached") is True
        if cached or (isinstance(token_hex, str) and token_hex.strip()):
            if not isinstance(token_hex, str):
                raise SignerError("signing server returned no cached SecToken")
            try:
                token = bytes.fromhex(token_hex.strip())
            except ValueError as error:
                raise SignerError(
                    "signing server returned invalid hex in cached SecToken"
                ) from error
            if not token:
                raise SignerError("signing server returned an empty cached SecToken")
            return SecTokenChallenge(id="", command="", body=b"", token=token)
        identifier = value.get("id")
        command = value.get("command")
        body_hex = value.get("body")
        if not isinstance(identifier, str) or not identifier:
            raise SignerError("signing server returned no sec-token exchange id")
        if not isinstance(command, str) or not command:
            raise SignerError("signing server returned no sec-token command")
        if not isinstance(body_hex, str):
            raise SignerError("signing server returned no sec-token request body")
        try:
            body = bytes.fromhex(body_hex.strip())
        except ValueError as error:
            raise SignerError("signing server returned invalid hex in sec-token request") from error
        if not body:
            raise SignerError("signing server returned an empty sec-token request")
        return SecTokenChallenge(id=identifier, command=command, body=body)

    async def finish_sec_token(
        self,
        exchange_id: str,
        response: bytes,
        *,
        uin: int = 0,
    ) -> bytes:
        """Deliver the raw QQ response and return the native cached SecToken."""

        if self._closed:
            raise SignerError("signer client is closed")
        if not exchange_id or not response:
            raise SignerError("sec-token exchange id and response are required")
        payload: dict[str, Any] = {
            "id": exchange_id,
            "uin": int(uin),
            "body": response.hex().upper(),
            "ret_code": 0,
        }
        if self.qskey:
            payload["qskey"] = self.qskey
        value = await self._post_token_value(self._token_response_url, payload)
        token_hex = value.get("sec_token")
        if not isinstance(token_hex, str):
            raise SignerError("signing server returned no cached SecToken")
        try:
            token = bytes.fromhex(token_hex.strip())
        except ValueError as error:
            raise SignerError("signing server returned invalid hex in SecToken") from error
        if not token:
            raise SignerError("signing server returned an empty SecToken")
        return token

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
            client = self._client
            generation = self._client_generation
            try:
                response = await client.post(url, json=payload, headers=self._headers())
            except httpx.HTTPError as error:
                if attempt + 1 < self.max_attempts:
                    await self._replace_http_client(generation)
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

    async def _post_token_value(
        self,
        url: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """POST a stateful token-exchange step without retrying it.

        Retrying start/finish can create a second native exchange or resubmit a
        one-time response, so these endpoints deliberately get one attempt.
        """

        client = self._client
        generation = self._client_generation
        try:
            response = await client.post(url, json=payload, headers=self._headers())
        except httpx.HTTPError as error:
            await self._replace_http_client(generation)
            raise SignerUnavailable(f"signing server unreachable: {error}") from error
        try:
            data = response.json()
        except ValueError as error:
            raise SignerError(
                f"signing server returned a non-JSON response (HTTP {response.status_code})",
                status=response.status_code,
            ) from error
        if not isinstance(data, dict):
            raise SignerError(
                "signing server returned a non-object JSON response",
                status=response.status_code,
            )
        message = str(data.get("message") or data.get("msg") or data.get("error") or "").strip()
        retcode = data.get("retcode", data.get("code"))
        status = response.status_code
        if status == 401:
            raise SignerError(message or "qskey was rejected", status=status, retcode=retcode if isinstance(retcode, int) else None)
        if status == 503:
            raise SignerUnavailable(
                message or "signing server/platform is offline",
                status=status,
                retcode=retcode if isinstance(retcode, int) else None,
            )
        if status >= 400:
            raise SignerError(
                message or f"signing server returned HTTP {status}",
                status=status,
                retcode=retcode if isinstance(retcode, int) else None,
            )
        failed = data.get("status") == "failed" or data.get("success") is False
        if not failed and isinstance(retcode, int) and retcode not in (0, 200):
            failed = True
        value = data.get("value")
        if not failed and not isinstance(value, dict):
            failed = True
        if failed:
            detail = message or "signing server rejected the request"
            if status == 200 and isinstance(retcode, int):
                detail = f"{detail} (retcode {retcode})"
            raise SignerError(
                detail,
                status=status,
                retcode=retcode if isinstance(retcode, int) else None,
            )
        assert isinstance(value, dict)
        return value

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
    "SecTokenChallenge",
    "SignerClient",
    "normalize_platform",
    "normalize_protocol",
]
