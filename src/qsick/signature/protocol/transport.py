"""Async QQ TCP transport and the SSO client used by the login engine.

The transport owns one TCP connection to ``msfwifi.3g.qq.com:8080`` (override
for tests), frames commands with a 4-byte length, matches replies by SSO
sequence, and queues unsolicited server packets (kick, future message pushes)
for later layers.  :class:`QqSsoClient` adds signing, request/response encoding
and the handful of login/online service calls.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import socket
import time
from collections import OrderedDict
from typing import Any

from ..sign_policy import (
    DEFAULT_SIGN_POLICY,
    HEARTBEAT_ALIVE_COMMAND,
    SIGN_POLICIES,
    normalize_sign_policy,
    should_sign_command,
)
from . import sso
from .clock import ProtocolClock
from .errors import (
    A1RefreshError,
    LoginRejected,
    ProtocolError,
    SignerError,
    SignerUnavailable,
    TransportError,
    UnusualDeviceRequired,
    WtLoginError,
)
from .ntlogin import (
    EASY_LOGIN_COMMAND,
    EASY_LOGIN_UNUSUAL_COMMAND,
    KEY_EXCHANGE_COMMAND,
    EasyLoginResult,
    build_easy_login_request,
    build_key_exchange_request,
    build_unusual_easy_login_request,
    parse_easy_login_response,
    parse_key_exchange_response,
)
from .signer import SignerClient
from .sso import AppProfile, SsoResponse
from .wtlogin import (
    SERVER_PUBLIC_KEY,
    LoginCredentials,
    QrCodeInfo,
    QrStateInfo,
    WtLoginCodec,
)

logger = logging.getLogger(__name__)

MAX_FRAME = 64 * 1024 * 1024

#: First frame sent by the official QQ client to msfwifi (21 bytes total).
#: The first four bytes are the inclusive big-endian frame length.
MSF_HANDSHAKE_FRAME = bytes.fromhex(
    "000000150133523900000000044d53460500000000"
)
#: Fixed 17-byte prefix of the 25-byte server MSF handshake reply.  The final
#: four bytes vary between connections and are deliberately not pinned.
MSF_HANDSHAKE_REPLY_PREFIX = bytes.fromhex(
    "0133523900000000044d53460500000000"
)
MSF_HANDSHAKE_REPLY_LENGTH = 25

#: Easy-login errors that prove the stored A1 (or device identity) can no
#: longer be used and therefore justify a fresh QR login.
_A1_CLEAR_CODES = frozenset({
    140022010,  # new device
    140022011,  # unusual device: QR/device confirmation required
    140022014,  # expired ticket
    140022015,  # kicked ticket
    140022016,  # illegal ticket
})


@dataclasses.dataclass(slots=True)
class TransportClosed:
    """Queue item telling the engine that the socket ended."""

    reason: str
    error: str | None = None


@dataclasses.dataclass(slots=True)
class _PendingUnusualLogin:
    """NTLogin state retained between an unusual response and QR confirmation."""

    a1: bytes
    session: Any
    unusual_sig: bytes
    qr_sig: str = ""


class QqTransport:
    """One framed TCP connection to QQ's SSO endpoint."""

    def __init__(
        self,
        host: str = "msfwifi.3g.qq.com",
        port: int = 8080,
        *,
        ports: tuple[int, ...] | list[int] | None = None,
        msf_handshake: bool = True,
        msf_handshake_timeout: float = 3.0,
        connect_timeout: float = 10.0,
        request_timeout: float = 30.0,
    ) -> None:
        self.host = host
        self.port = port
        self.ports = tuple(int(item) for item in (ports or (port,)))
        self.msf_handshake = bool(msf_handshake)
        self.msf_handshake_timeout = max(0.05, float(msf_handshake_timeout))
        self.connect_timeout = connect_timeout
        self.request_timeout = request_timeout
        self.d2_key = b""
        self.events: asyncio.Queue[Any] = asyncio.Queue()
        self._pending: dict[int, asyncio.Future[SsoResponse]] = {}
        self._recent_push_sequences: "OrderedDict[int, None]" = OrderedDict()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._read_task: asyncio.Task[None] | None = None
        self._connect_lock = asyncio.Lock()
        self._terminated = True
        self._intentional_close = False
        self._last_activity = time.monotonic()
        # Observability for the most recent connect() as well as process-wide
        # totals.  These never contain packet/user payloads.
        self.connect_mode = "not-connected"
        self.endpoint = ""
        self.fallback_reason = ""
        self.connect_attempts = 0
        self.msf_attempts = 0
        self.msf_successes = 0
        self.msf_fallbacks = 0
        self.last_handshake_error = ""
        self.closed_event = asyncio.Event()
        self.closed_event.set()

    # ------------------------------------------------------------------ state
    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._terminated and not self._writer.is_closing()

    @property
    def last_activity(self) -> float:
        """Monotonic time of the last read or write on this transport."""

        return self._last_activity

    @property
    def idle_seconds(self) -> float:
        return max(0.0, time.monotonic() - self._last_activity)

    def _touch_activity(self) -> None:
        self._last_activity = time.monotonic()

    async def _open_stream(self, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, port),
            self.connect_timeout,
        )
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        return reader, writer

    @staticmethod
    async def _close_stream(
        writer: asyncio.StreamWriter | None,
    ) -> None:
        if writer is None:
            return
        try:
            writer.close()
            await writer.wait_closed()
        except (OSError, RuntimeError):
            pass

    async def _perform_msf_handshake(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Send the captured official pre-handshake and validate its reply."""

        try:
            async with asyncio.timeout(self.msf_handshake_timeout):
                writer.write(MSF_HANDSHAKE_FRAME)
                await writer.drain()
                self._touch_activity()
                header = await reader.readexactly(4)
                length = int.from_bytes(header, "big")
                if length != MSF_HANDSHAKE_REPLY_LENGTH:
                    raise TransportError(
                        f"MSF handshake reply has length {length}, "
                        f"expected {MSF_HANDSHAKE_REPLY_LENGTH}"
                    )
                payload = await reader.readexactly(length - 4)
                self._touch_activity()
                if not payload.startswith(MSF_HANDSHAKE_REPLY_PREFIX):
                    raise TransportError(
                        "MSF handshake reply does not contain the expected MSF preamble"
                    )
        except TransportError:
            raise
        except asyncio.TimeoutError as exc:
            raise TransportError("MSF handshake timed out") from exc
        except (asyncio.IncompleteReadError, OSError, RuntimeError) as exc:
            raise TransportError(f"MSF handshake failed: {exc}") from exc

    async def connect(self) -> None:
        async with self._connect_lock:
            if self.connected:
                return
            if self._read_task is not None and not self._read_task.done():
                self._intentional_close = True
                self._read_task.cancel()
                await asyncio.gather(self._read_task, return_exceptions=True)
            self._pending.clear()
            self._recent_push_sequences.clear()
            self._intentional_close = False
            self._terminated = False
            self.connect_mode = "not-connected"
            self.endpoint = ""
            self.fallback_reason = ""
            self.connect_attempts = 0
            errors: list[str] = []
            reason = ""
            for port in self.ports:
                self.connect_attempts += 1
                try:
                    reader, writer = await self._open_stream(port)
                except (OSError, asyncio.TimeoutError) as error:
                    errors.append(f"{self.host}:{port}: {error}")
                    continue
                mode = "direct"
                if self.msf_handshake:
                    self.msf_attempts += 1
                    try:
                        await self._perform_msf_handshake(reader, writer)
                    except (TransportError, asyncio.CancelledError) as error:
                        if isinstance(error, asyncio.CancelledError):
                            await self._close_stream(writer)
                            raise
                        reason = str(error)
                        self.last_handshake_error = reason
                        self.msf_fallbacks += 1
                        logger.warning(
                            "MSF handshake failed for %s:%s (%s); falling back to direct SSO",
                            self.host,
                            port,
                            reason,
                        )
                        await self._close_stream(writer)
                        # One direct retry on the same endpoint preserves the
                        # known-good SSO path without masking the handshake
                        # failure.  Endpoint fallback still applies afterwards.
                        try:
                            self.connect_attempts += 1
                            reader, writer = await self._open_stream(port)
                            mode = "direct-fallback"
                        except (OSError, asyncio.TimeoutError) as direct_error:
                            errors.append(
                                f"{self.host}:{port} (direct fallback): {direct_error}"
                            )
                            continue
                    else:
                        self.msf_successes += 1
                        mode = "msf"
                self.fallback_reason = reason if mode == "direct-fallback" else ""
                self.connect_mode = mode
                self.endpoint = f"{self.host}:{port}"
                self._last_activity = time.monotonic()
                self._reader = reader
                self._writer = writer
                self.closed_event.clear()
                self._read_task = asyncio.create_task(
                    self._read_loop(), name="qsick-signature-reader"
                )
                return
            self._terminated = True
            self.closed_event.set()
            detail = "; ".join(errors) or "no endpoint candidates"
            raise TransportError(
                f"cannot connect to {self.host} on ports "
                f"{', '.join(str(item) for item in self.ports)}: {detail}"
            )

    async def close(self, reason: str = "closed") -> None:
        """Close intentionally; no closed-event error is queued."""

        self._intentional_close = True
        await self._shutdown(reason, publish=False)

    async def _shutdown(self, reason: str, *, publish: bool, error: str | None = None) -> None:
        if self._terminated:
            return
        self._terminated = True
        self.closed_event.set()
        writer, self._writer = self._writer, None
        self._reader = None
        task, self._read_task = self._read_task, None
        current = asyncio.current_task()
        if task is not None and task is not current and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except (OSError, RuntimeError):
                pass
        failure = TransportError(error or f"QQ connection lost: {reason}")
        for sequence, future in list(self._pending.items()):
            self._pending.pop(sequence, None)
            if not future.done():
                future.set_exception(failure)
        if publish:
            self.events.put_nowait(TransportClosed(reason=reason, error=error))

    # --------------------------------------------------------------- receiving
    async def _read_loop(self) -> None:
        reason = "connection closed"
        error: str | None = None
        try:
            assert self._reader is not None
            while True:
                header = await self._reader.readexactly(4)
                self._touch_activity()
                length = int.from_bytes(header, "big")
                if length < 8 or length > MAX_FRAME:
                    raise TransportError(f"invalid QQ frame length: {length}")
                if self._terminated and self._intentional_close:
                    return
                payload = await self._reader.readexactly(length - 4)
                self._touch_activity()
                try:
                    response = sso.decode_response(payload, d2_key=self.d2_key)
                except Exception as decode_error:  # noqa: BLE001
                    raise TransportError(f"cannot decode QQ SSO frame: {decode_error}") from decode_error
                future = self._pending.pop(response.sequence, None)
                if future is not None and not future.done():
                    future.set_result(response)
                else:
                    self._enqueue_push(response)
        except asyncio.CancelledError:
            raise
        except asyncio.IncompleteReadError as exc:
            error = f"connection closed by QQ after {len(exc.partial)} trailing bytes"
        except TransportError as exc:
            error = str(exc)
        except OSError as exc:
            error = f"socket error: {exc}"
        except Exception as exc:  # noqa: BLE001 - reader failures must not vanish
            error = f"reader failed: {exc}"
        finally:
            await self._shutdown(reason, publish=not self._intentional_close, error=error)

    # ---------------------------------------------------------------- sending
    def _is_duplicate_push(self, sequence: int) -> bool:
        if sequence in self._recent_push_sequences:
            return True
        self._recent_push_sequences[sequence] = None
        if len(self._recent_push_sequences) > 2048:
            self._recent_push_sequences.popitem(last=False)
        return False

    def _enqueue_push(self, response: Any) -> None:
        if self._is_duplicate_push(int(response.sequence)):
            return
        self.events.put_nowait(response)

    async def request(
        self,
        frame_bytes: bytes,
        sequence: int,
        *,
        timeout: float | None = None,
    ) -> SsoResponse:
        if not self.connected or self._writer is None:
            raise TransportError("not connected to QQ")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[SsoResponse] = loop.create_future()
        if sequence in self._pending:
            raise TransportError(f"duplicate SSO sequence: {sequence}")
        self._pending[sequence] = future
        try:
            self._writer.write(frame_bytes)
            await self._writer.drain()
            self._touch_activity()
        except (OSError, RuntimeError) as exc:
            self._pending.pop(sequence, None)
            raise TransportError(f"cannot send QQ frame: {exc}") from exc
        try:
            return await asyncio.wait_for(future, timeout or self.request_timeout)
        except asyncio.TimeoutError as exc:
            raise TransportError(f"timed out waiting for SSO sequence {sequence}") from exc
        finally:
            self._pending.pop(sequence, None)

    async def next_event(self) -> Any:
        return await self.events.get()


class QqSsoClient:
    """Login-oriented SSO client backed by :class:`QqTransport`."""

    NEVER_SIGN = frozenset({HEARTBEAT_ALIVE_COMMAND})

    def __init__(
        self,
        profile: AppProfile,
        *,
        signer: SignerClient | None = None,
        sign_mode: str = "auto",
        sign_policy: str = DEFAULT_SIGN_POLICY,
        sign_ssoheartbeat: bool = False,
        host: str = "msfwifi.3g.qq.com",
        port: int = 8080,
        ports: tuple[int, ...] | list[int] | None = None,
        msf_handshake: bool = True,
        msf_handshake_timeout: float = 3.0,
        guid: bytes = b"",
        device_name: str = "",
        uid: str = "",
        uin: int = 0,
        a2: bytes = b"",
        d2: bytes = b"",
        d2_key: bytes = b"",
        sec_token: bytes = b"",
        connect_timeout: float = 10.0,
        request_timeout: float = 30.0,
        codec: WtLoginCodec | None = None,
        server_public_key: bytes = SERVER_PUBLIC_KEY,
        clock: ProtocolClock | None = None,
    ) -> None:
        self.profile = profile
        self.signer = signer
        self.sign_mode = sign_mode
        if sign_mode not in ("auto", "required", "off"):
            raise ValueError(f"unknown sign mode: {sign_mode!r}")
        sign_policy = normalize_sign_policy(sign_policy)
        if sign_policy not in SIGN_POLICIES:
            raise ValueError(f"unknown sign policy: {sign_policy!r}")
        self.sign_policy = sign_policy
        self.sign_ssoheartbeat = bool(sign_ssoheartbeat)
        self.guid = guid
        self.device_name = device_name
        self.uid = uid
        self.uin = int(uin)
        self.a2 = a2
        self.d2 = d2
        self.d2_key = d2_key
        self.clock = clock or ProtocolClock()
        # Memory-only session value.  It is never persisted in session.json;
        # the engine carries it across a network reconnect of the same login.
        self.sec_token = bytes(sec_token)
        self.codec = codec or WtLoginCodec(profile, server_public_key=server_public_key)
        self.transport = QqTransport(
            host,
            port,
            ports=ports,
            msf_handshake=msf_handshake,
            msf_handshake_timeout=msf_handshake_timeout,
            connect_timeout=connect_timeout,
            request_timeout=request_timeout,
        )
        self.transport.d2_key = d2_key
        self._sequence = sso.next_sequence()
        self.last_signer_error: SignerError | None = None
        # Server-issued NTLogin head field 5 cookie.  It is used only by the
        # exceptional-device continuation and is never persisted.
        self.nt_login_cookie: str = ""
        self._unusual_login: _PendingUnusualLogin | None = None

    # ---------------------------------------------------------------- state
    @property
    def connected(self) -> bool:
        return self.transport.connected

    @property
    def events(self) -> asyncio.Queue[Any]:
        return self.transport.events

    @property
    def has_sec_token(self) -> bool:
        """Whether a non-empty security token is available for SSO packets."""

        return bool(self.sec_token)

    @property
    def unusual_device_pending(self) -> bool:
        return self._unusual_login is not None

    def update_credentials(
        self,
        *,
        uin: int | None = None,
        uid: str | None = None,
        a2: bytes | None = None,
        d2: bytes | None = None,
        d2_key: bytes | None = None,
        sec_token: bytes | None = None,
    ) -> None:
        if uin is not None:
            self.uin = int(uin)
        if uid is not None:
            self.uid = uid
        if a2 is not None:
            self.a2 = a2
        if d2 is not None:
            self.d2 = d2
        if d2_key is not None:
            self.d2_key = d2_key
            self.transport.d2_key = d2_key
        if sec_token is not None:
            self.sec_token = bytes(sec_token)

    def clear_credentials(self) -> None:
        self.a2 = b""
        self.d2 = b""
        self.d2_key = b""
        self.sec_token = b""
        self.uid = ""
        self.nt_login_cookie = ""
        self._unusual_login = None
        self.transport.d2_key = b""

    async def connect(self) -> None:
        await self.transport.connect()

    async def close(self, reason: str = "closed") -> None:
        await self.transport.close(reason)

    def _next_sequence(self) -> int:
        self._sequence += 1
        if self._sequence > 9_900_000:
            self._sequence = 5_000_001
        return self._sequence

    # -------------------------------------------------------------- signing
    async def _get_sec_info(
        self,
        command: str,
        sequence: int,
        payload: bytes,
        *,
        sign_requested: bool = True,
    ) -> object | None:
        self.last_signer_error = None
        if self.signer is None or self.sign_mode == "off":
            return None
        # ``required`` historically forced signing outside the per-command
        # policy.  Keep that behaviour while making the operator-facing policy
        # authoritative for the normal ``auto`` mode.
        effective_policy = (
            "maximum" if self.sign_mode == "required" else self.sign_policy
        )
        if not should_sign_command(
            command,
            effective_policy,
            sign_ssoheartbeat=self.sign_ssoheartbeat,
            sign_requested=sign_requested,
        ):
            return None
        try:
            result = await self.signer.sign(
                command,
                sequence,
                payload,
                uin=self.uin,
                guid=self.guid.hex(),
                qua=self.profile.qua,
                platform=self.profile.platform,
            )
            return self._merge_sec_token(result)
        except SignerUnavailable as error:
            self.last_signer_error = error
            if self.sign_mode == "required":
                raise
            return None
        except SignerError as error:
            self.last_signer_error = error
            if self.sign_mode == "required":
                raise
            return None

    @staticmethod
    def _signature_field(result: object, *names: str) -> bytes:
        for name in names:
            if isinstance(result, dict):
                if name not in result:
                    continue
                value = result[name]
            else:
                value = getattr(result, name, None)
            if value is None:
                continue
            if not isinstance(value, (bytes, bytearray, memoryview)):
                raise SignerError(f"signing server returned non-bytes in {name!r}")
            return bytes(value)
        return b""

    def _merge_sec_token(self, result: object | None) -> dict[str, bytes] | None:
        """Use only the SecToken held by this client session.

        ``/sign/sec-sign`` may echo the signer process's cached token.  That
        cache is shared across logins and is not tied to this client's
        authentication, so a token left over from an earlier session must not
        seed a fresh QR or A1 login.  Fresh tokens enter the client through
        the explicit SecToken broker (``update_credentials``); the signer's
        echoed token is still type-checked below but is not adopted.
        """

        if result is None:
            return None
        sign = self._signature_field(result, "sign", "sec_sign")
        token = self._signature_field(result, "token", "sec_token")
        extra = self._signature_field(result, "extra", "sec_extra")
        if self.sec_token:
            token = self.sec_token
        else:
            token = b""
        return {"sec_sign": sign, "sec_token": token, "sec_extra": extra}

    # -------------------------------------------------------------- service
    async def call(
        self,
        command: str,
        payload: bytes,
        *,
        request_type: str = "d2",
        encrypt_type: str = "d2",
        timeout: float | None = None,
        sign: bool = True,
        msg_type: int | None = None,
        nt_core_version: int | None = None,
    ) -> SsoResponse:
        sequence = self._next_sequence()
        sec_info = await self._get_sec_info(
            command, sequence, payload, sign_requested=sign
        )
        reserved_msg_type = (
            self.profile.reserved_msg_type if msg_type is None else msg_type
        )
        core_version = (
            self.profile.nt_core_version
            if nt_core_version is None
            else nt_core_version
        )
        frame_bytes = sso.build_sso_request(
            self.profile,
            command,
            payload,
            sequence=sequence,
            uin=self.uin,
            guid=self.guid,
            a2=self.a2,
            d2=self.d2,
            d2_key=self.d2_key,
            uid=self.uid,
            request_type=request_type,
            encrypt_type=encrypt_type,
            sec_info=sec_info,
            msg_type=reserved_msg_type,
            nt_core_version=core_version,
        )
        return await self.transport.request(frame_bytes, sequence, timeout=timeout)

    @staticmethod
    def _raise_retcode(response: SsoResponse, stage: str) -> None:
        if response.ret_code != 0:
            detail = response.extra or f"SSO retCode {response.ret_code}"
            raise WtLoginError(
                f"{stage} rejected: {detail}",
                code=response.ret_code,
                stage=stage,
            )

    # --------------------------------------------------------------- QR flow
    async def fetch_qr(self, *, unusual_sig: bytes | None = None) -> QrCodeInfo:
        packet = self.codec.build_trans_emp_fetch(
            self.guid,
            self.device_name,
            unusual_sig=unusual_sig,
            timestamp=self.clock.now_int(),
        )
        response = await self.call("wtlogin.trans_emp", packet, encrypt_type="empty")
        self._raise_retcode(response, "qr_fetch")
        return self.codec.parse_qr_fetch(response.payload)

    async def query_qr(self, token: bytes) -> QrStateInfo:
        packet = self.codec.build_trans_emp_query(
            token, timestamp=self.clock.now_int()
        )
        response = await self.call("wtlogin.trans_emp", packet, encrypt_type="empty")
        self._raise_retcode(response, "qr_poll")
        return self.codec.parse_qr_state(response.payload)

    async def login_tgtgt(
        self,
        *,
        uin: int,
        temp_password: bytes,
        tgtgt_key: bytes,
        no_pic_sig: bytes,
    ) -> LoginCredentials:
        keep_uin = self.uin
        self.uin = int(uin)
        try:
            packet = self.codec.build_login_tgtgt(
                uin=uin,
                guid=self.guid,
                device_name=self.device_name,
                a1=temp_password,
                tgtgt_key=tgtgt_key,
                no_pic_sig=no_pic_sig,
            )
            response = await self.call("wtlogin.login", packet, encrypt_type="empty")
            self._raise_retcode(response, "login")
            credentials = self.codec.parse_login(response.payload, tgtgt_key=tgtgt_key)
        except Exception:
            self.uin = keep_uin
            raise
        self.update_credentials(
            uin=credentials.uin or uin,
            uid=credentials.uid,
            a2=credentials.a2,
            d2=credentials.d2,
            d2_key=credentials.d2_key,
        )
        return credentials

    async def refresh_a1(self, a1: bytes) -> EasyLoginResult:
        """Exchange an A1 ticket for fresh A2/D2 tickets via PC easy-login."""

        if not a1:
            raise LoginRejected("A1 is required to refresh the online tickets")
        if not self.uin or len(self.guid) != 16 or not self.device_name:
            raise LoginRejected("device identity is incomplete for A1 refresh")
        # A renewal starts a fresh NTLogin chain. State from an older
        # unusual-device attempt must not leak into it.
        self.nt_login_cookie = ""
        self._unusual_login = None
        request, private_key = build_key_exchange_request(
            self.uin, self.guid, timestamp=self.clock.now_int()
        )
        response = await self.call(
            KEY_EXCHANGE_COMMAND,
            request,
            request_type="d2",
            encrypt_type="empty",
        )
        if response.ret_code != 0:
            if self.last_signer_error is not None:
                raise self.last_signer_error
            raise WtLoginError(
                f"key exchange rejected: {response.extra or response.ret_code}",
                code=response.ret_code,
                stage="a1_key_exchange",
            )
        session = parse_key_exchange_response(response.payload, private_key)
        easy_request = build_easy_login_request(
            self.profile,
            self.uin,
            self.guid,
            self.device_name,
            a1,
            session,
            cookie=self.nt_login_cookie,
        )
        response = await self.call(
            EASY_LOGIN_COMMAND,
            easy_request,
            request_type="d2",
            encrypt_type="empty",
        )
        if response.ret_code != 0:
            if self.last_signer_error is not None:
                raise self.last_signer_error
            raise WtLoginError(
                f"easy-login rejected: {response.extra or response.ret_code}",
                code=response.ret_code,
                stage="a1_easy_login",
            )
        try:
            result = parse_easy_login_response(response.payload, session)
        except UnusualDeviceRequired as error:
            if self.last_signer_error is not None:
                raise self.last_signer_error from error
            self.nt_login_cookie = error.cookie or self.nt_login_cookie
            self._unusual_login = _PendingUnusualLogin(
                a1=a1,
                session=session,
                unusual_sig=error.unusual_sig,
                qr_sig=error.qr_sig,
            )
            raise
        except WtLoginError as error:
            # An unsigned fallback can make a valid A1 look like an invalid
            # ticket.  Never let that path clear the stored session.
            if self.last_signer_error is not None:
                raise self.last_signer_error from error
            code = error.code or 0
            if code in _A1_CLEAR_CODES:
                raise LoginRejected(str(error), code=code) from error
            raise A1RefreshError(
                str(error),
                code=code,
                title=error.title,
            ) from error
        self.nt_login_cookie = result.cookie or self.nt_login_cookie
        self._unusual_login = None
        self.update_credentials(
            a2=result.a2,
            d2=result.d2,
            d2_key=result.d2_key,
        )
        return result

    async def complete_unusual_easy_login(
        self, *, expected_uin: int | None = None
    ) -> EasyLoginResult:
        """Finish A1 renewal after the unusual-device QR was confirmed.

        The original A1 and KeyExchange session from the failed easy-login are
        held in memory.  The server cookie returned with the unusual response
        is sent in NTLogin head field 5 of the dedicated
        ``SsoNTLoginEasyLoginUnusualDevice`` request.
        """

        pending = self._unusual_login
        if pending is None:
            raise ProtocolError("no unusual-device A1 renewal is pending")
        if expected_uin is not None and int(expected_uin) != int(self.uin):
            raise LoginRejected("QR confirmation account does not match the A1 session")
        request = build_unusual_easy_login_request(
            self.profile,
            self.uin,
            self.guid,
            self.device_name,
            pending.a1,
            pending.session,
            cookie=self.nt_login_cookie,
        )
        response = await self.call(
            EASY_LOGIN_UNUSUAL_COMMAND,
            request,
            request_type="d2",
            encrypt_type="empty",
        )
        if response.ret_code != 0:
            if self.last_signer_error is not None:
                raise self.last_signer_error
            raise WtLoginError(
                f"unusual-device easy-login rejected: "
                f"{response.extra or response.ret_code}",
                code=response.ret_code,
                stage="unusual_easy_login",
            )
        try:
            result = parse_easy_login_response(response.payload, pending.session)
        except UnusualDeviceRequired as error:
            if self.last_signer_error is not None:
                raise self.last_signer_error from error
            self.nt_login_cookie = error.cookie or self.nt_login_cookie
            self._unusual_login = _PendingUnusualLogin(
                a1=pending.a1,
                session=pending.session,
                unusual_sig=error.unusual_sig,
                qr_sig=error.qr_sig,
            )
            raise
        except WtLoginError as error:
            if self.last_signer_error is not None:
                raise self.last_signer_error from error
            code = error.code or 0
            if code in _A1_CLEAR_CODES:
                self._unusual_login = None
                raise LoginRejected(str(error), code=code) from error
            raise A1RefreshError(
                str(error),
                code=code,
                title=error.title,
            ) from error
        self.nt_login_cookie = result.cookie or self.nt_login_cookie
        self._unusual_login = None
        self.update_credentials(
            a2=result.a2,
            d2=result.d2,
            d2_key=result.d2_key,
        )
        return result

    # ------------------------------------------------------------- online
    async def info_sync(self, *, is_first: bool = True) -> SsoResponse:
        payload = sso.build_info_sync(
            self.profile, self.guid, self.device_name, is_first=is_first
        )
        return await self.call(
            "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync",
            payload,
            encrypt_type="d2",
        )

    async def register_online(self, *, is_first: bool = True) -> SsoResponse:
        payload = sso.build_register(
            self.profile, self.guid, self.device_name, is_first=is_first
        )
        return await self.call(
            "trpc.qq_new_tech.status_svc.StatusService.Register",
            payload,
            encrypt_type="d2",
        )

    async def heartbeat_status(self) -> SsoResponse:
        return await self.call(
            "trpc.qq_new_tech.status_svc.StatusService.SsoHeartBeat",
            sso.build_heartbeat(),
            encrypt_type="d2",
        )

    async def heartbeat_alive(self) -> SsoResponse:
        return await self.call(
            "Heartbeat.Alive",
            b"\x00\x00\x00\x04",
            request_type="simple",
            encrypt_type="none",
            timeout=10.0,
            sign=False,
        )

    async def unregister(self) -> SsoResponse:
        payload = sso.build_unregister(self.profile, self.device_name)
        return await self.call(
            "trpc.qq_new_tech.status_svc.StatusService.UnRegister",
            payload,
            encrypt_type="d2",
        )


def make_guid() -> bytes:
    return os.urandom(16)


__all__ = [
    "MAX_FRAME",
    "QqSsoClient",
    "QqTransport",
    "TransportClosed",
    "make_guid",
]
