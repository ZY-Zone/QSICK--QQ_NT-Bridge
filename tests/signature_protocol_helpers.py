"""Test helpers for the pure-protocol signature package.

Contains an independent classic QQ-TEA encryptor (for cross-checking the
production crypto) plus a synthetic QQ SSO server.  The fake server speaks the
same wire format as QQ so the engine's QR/login/keepalive state machine and
session persistence can be exercised without any live account or QQ client.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import os
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from qsick.signature.protocol import ntlogin
from qsick.signature.protocol import tlv as tlvcodec
from qsick.signature.protocol.crypto import (
    Secp192K1,
    ecdh_shared_key,
    md5,
    tea_encrypt,
)
from qsick.signature.protocol.proto import (
    ByteReader,
    ByteWriter,
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.sso import AppProfile, decode_request
from qsick.signature.protocol.transport import (
    MSF_HANDSHAKE_FRAME,
    MSF_HANDSHAKE_REPLY_LENGTH,
    MSF_HANDSHAKE_REPLY_PREFIX,
)
from qsick.signature.protocol.wtlogin import (  # noqa: F401 - re-exported for tests
    WTLOGIN_VERSION,
    parse_code2d_body,
)

MASK32 = 0xFFFFFFFF
DELTA = 0x9E3779B9


def _aes_gcm_encrypt(data: bytes, key: bytes) -> bytes:
    iv = os.urandom(12)
    return iv + AESGCM(key).encrypt(iv, data, None)


def _aes_gcm_decrypt(data: bytes, key: bytes) -> bytes:
    if len(data) < 28:
        raise InvalidTag("short AES-GCM payload")
    iv = data[:12]
    try:
        return AESGCM(key).decrypt(iv, data[12:-16] + data[-16:], None)
    except InvalidTag as error:
        raise RuntimeError("AES-GCM authentication failed") from error


def classic_qq_tea_encrypt(data: bytes, key: bytes) -> bytes:
    """The classic QQ TEA encryptor (CBC-like layer over 16-round TEA).

    Written independently of the production Lagrange-style padding so a
    classic ciphertext can be fed to ``tea_decrypt`` and vice versa.
    """

    a, b, c, d = (int.from_bytes(key[i : i + 4], "big") for i in (0, 4, 8, 12))

    def encipher(block: bytes) -> bytes:
        v0 = int.from_bytes(block[0:4], "big")
        v1 = int.from_bytes(block[4:8], "big")
        total = 0
        for _ in range(16):
            total = (total + DELTA) & MASK32
            v0 = (
                v0
                + (
                    ((((v1 << 4) & MASK32) + a) & MASK32)
                    ^ ((v1 + total) & MASK32)
                    ^ (((v1 >> 5) + b) & MASK32)
                )
            ) & MASK32
            v1 = (
                v1
                + (
                    ((((v0 << 4) & MASK32) + c) & MASK32)
                    ^ ((v0 + total) & MASK32)
                    ^ (((v0 >> 5) + d) & MASK32)
                )
            ) & MASK32
        return v0.to_bytes(4, "big") + v1.to_bytes(4, "big")

    length = len(data)
    pos = (length + 10) % 8
    if pos:
        pos = 8 - pos
    out = bytearray(pos + length + 10)
    plain = bytearray(8)
    pre_plain = bytearray(8)
    pre_crypt = 0
    crypt = 0
    header = True

    counter = 0

    def rand_byte() -> int:
        nonlocal counter
        counter = (counter * 73 + 41) & 0xFF
        return counter

    def encrypt_block() -> None:
        nonlocal pre_plain, pre_crypt, crypt, header, pos
        if header:
            for i in range(8):
                plain[i] ^= pre_plain[i]
        else:
            for i in range(8):
                plain[i] ^= out[pre_crypt + i]
        block = encipher(bytes(plain))
        for i in range(8):
            out[crypt + i] = block[i] ^ pre_plain[i]
        pre_plain = bytearray(plain)
        pre_crypt = crypt
        crypt += 8
        pos = 0
        header = False

    plain[0] = (rand_byte() & 0xF8) | pos
    for i in range(1, pos + 1):
        plain[i] = rand_byte()
    pos += 1
    padding = 1
    while padding <= 2:
        if pos < 8:
            plain[pos] = rand_byte()
            pos += 1
            padding += 1
        if pos == 8:
            encrypt_block()
    for byte in data:
        if pos < 8:
            plain[pos] = byte
            pos += 1
        if pos == 8:
            encrypt_block()
    padding = 1
    while padding <= 7:
        if pos < 8:
            plain[pos] = 0
            pos += 1
            padding += 1
        if pos == 8:
            encrypt_block()
    return bytes(out)


def classic_qq_tea_encrypt_lagrange_compatible(data: bytes, key: bytes) -> bytes:
    """Alias kept explicit: the function above uses the classic layout."""

    return classic_qq_tea_encrypt(data, key)


# ---------------------------------------------------------------------------
# Fake QQ SSO server
# ---------------------------------------------------------------------------


@dataclasses.dataclass(slots=True)
class FakeCredentials:
    a1: bytes = b"fake-a1-temp-password"
    a2: bytes = b"fake-a2-ticket-0123456789abcdef"
    d2: bytes = b"fake-d2-ticket-0123456789abcdef"
    d2_key: bytes = bytes.fromhex("00112233445566778899aabbccddeeff")
    tgtgt_key: bytes = bytes.fromhex("ffeeddccbbaa99887766554433221100")
    no_pic_sig: bytes = b"fake-no-pic-sig"
    uid: str = "u_fake_signature_uid"
    nickname: str = "Fake Nickname"


class FakeQqServer:
    """Minimal QQ SSO server for QR login, online registration and heartbeats."""

    def __init__(
        self,
        *,
        poll_states: list[int] | None = None,
        reject_auto_online: bool = False,
        login_error: bool = False,
        credentials: FakeCredentials | None = None,
        qr_url: str = "https://example.invalid/qr/QSICK-TEST",
        qr_token: bytes = b"\x01\x02\x03\x04\x05\x06",
        qr_png: bytes = b"\x89PNG\r\n\x1a\nfake",
        uin: int = 3141592653,
        forward_res_id: str = "fake-forward-res-id",
        msf_handshake_mode: str = "accept",
    ) -> None:
        self.secret = 0x123456789ABCDEF0123456789ABCDEF
        self.public_key = Secp192K1(self.secret).pack_public(compressed=False)
        self.poll_states = list(poll_states if poll_states is not None else [48, 53, 0])
        self.reject_auto_online = reject_auto_online
        self.login_error = login_error
        self.credentials = credentials or FakeCredentials()
        self.qr_url = qr_url
        self.qr_token = qr_token
        self.qr_png = qr_png
        self.qr_fetches = 0
        self.uin = uin
        self.d2_key = b""
        self.login_completed = False
        self.requests: list[dict[str, Any]] = []
        self.connections = 0
        self.saw_qr_login = False
        self.send_time = 1700000000
        self.send_sequence = 4242
        self.forward_res_id = forward_res_id
        self.msf_handshake_mode = msf_handshake_mode
        self.msf_handshakes = 0
        self.a1_refresh_error = 0
        self.a1_unusual_device = False
        self.a1_unusual_sig = b"synthetic-unusual-device-sig"
        self.a1_unusual_qr_sig = "synthetic-unusual-device-qr"
        self.a1_unusual_cookie = "synthetic-ntlogin-cookie"
        self.a1_refresh_title = "A1 refresh refused"
        self.a1_refresh_content = "fake easy-login failure"
        self.a1_refreshed = False
        self.heartbeat_rejections = 0
        self.a1_requests: list[dict[str, Any]] = []
        self.qr_fetch_unusual_sigs: list[bytes] = []
        self._a1_unusual_pending = False
        # Raw response payload for the SsoEstablishShareKey token-broker command.
        # The default empty payload is enough for tests that do not exercise the
        # O3 exchange; token tests install a synthetic response here.
        self.sec_token_response = b""
        self._a1_session_key = b""
        self._a1_session_ticket = b""
        self._writer: asyncio.StreamWriter | None = None
        self._push_sequence = 100_000
        self._server: asyncio.AbstractServer | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.port = 0

    async def start(self) -> "FakeQqServer":
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        # Cancel and close active connections before waiting for the listening
        # socket.  Python 3.13's Server.wait_closed() waits for active client
        # handlers, so the old ordering deadlocks whenever a test stops the
        # fake server while the engine still holds its TCP connection.
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._writer is not None and not self._writer.is_closing():
            self._writer.close()
            with contextlib.suppress(Exception):
                await self._writer.wait_closed()
            self._writer = None
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> "FakeQqServer":
        return await self.start()

    async def __aexit__(self, *exc: Any) -> None:
        await self.stop()

    def commands(self) -> list[str]:
        return [entry["command"] for entry in self.requests]

    # ------------------------------------------------------------- connection
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writer = writer
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        shared_key: bytes | None = None
        try:
            while True:
                try:
                    header = await reader.readexactly(4)
                except (asyncio.IncompleteReadError, ConnectionError):
                    break
                length = int.from_bytes(header, "big")
                if length < 8:
                    break
                payload = await reader.readexactly(length - 4)
                frame = header + payload
                if frame == MSF_HANDSHAKE_FRAME:
                    self.msf_handshakes += 1
                    if self.msf_handshake_mode == "accept":
                        writer.write(
                            MSF_HANDSHAKE_REPLY_LENGTH.to_bytes(4, "big")
                            + MSF_HANDSHAKE_REPLY_PREFIX
                            + b"\x70\x15\x2f\xd4"
                        )
                        await writer.drain()
                        continue
                    if self.msf_handshake_mode == "reject":
                        writer.write(b"\x00\x00\x00\x09not-msf!!")
                        await writer.drain()
                        continue
                try:
                    request = decode_request(frame, d2_key=self.d2_key)
                except Exception:
                    break
                command = request.command
                self.requests.append(
                    {
                        "command": command,
                        "protocol": request.protocol,
                        "auth_flag": request.auth_flag,
                        "uin": request.uin_value,
                        "sequence": request.sequence,
                        "payload": request.payload,
                        "reserved": request.reserved,
                    }
                )
                response_payload = b""
                ret_code = 0
                extra = ""
                if command == "wtlogin.trans_emp":
                    shared_key, sub_command, body = self._decode_wtlogin_encrypted(
                        request.payload, shared_key
                    )
                    if sub_command == 0x31:
                        self._record_qr_fetch_unusual_sig(body)
                        response_payload = self._qr_fetch_response(shared_key)
                    elif sub_command == 0x12:
                        response_payload, ret_code, extra = self._qr_query_response(
                            shared_key, body
                        )
                    else:
                        ret_code = 1
                        extra = f"unsupported trans_emp sub-command {sub_command}"
                elif command == "wtlogin.login":
                    assert shared_key is not None
                    response_payload = self._login_response(shared_key)
                elif command == ntlogin.KEY_EXCHANGE_COMMAND:
                    response_payload, ret_code, extra = self._key_exchange_response(
                        request.payload
                    )
                elif command == ntlogin.EASY_LOGIN_COMMAND:
                    response_payload, ret_code, extra = self._easy_login_response(
                        request.payload
                    )
                elif command == ntlogin.EASY_LOGIN_UNUSUAL_COMMAND:
                    response_payload, ret_code, extra = self._easy_login_response(
                        request.payload,
                        kind="unusual_easy_login",
                        require_unusual_cookie=True,
                    )
                elif command == "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync":
                    if self._reject_online():
                        ret_code = 140022014
                        extra = "invalid or expired ticket"
                    else:
                        response_payload = pb_message(
                            7, pb_string(2, "register success")
                        )
                elif command == "trpc.qq_new_tech.status_svc.StatusService.Register":
                    if self._reject_online():
                        ret_code = 140022014
                        extra = "invalid or expired ticket"
                    else:
                        response_payload = pb_string(2, "register success")
                elif command == "trpc.qq_new_tech.status_svc.StatusService.SsoHeartBeat":
                    if self.heartbeat_rejections:
                        self.heartbeat_rejections -= 1
                        ret_code = 140022014
                        extra = "invalid or expired session"
                    else:
                        response_payload = pb_varint(3, 270)
                elif command == "trpc.qq_new_tech.status_svc.StatusService.UnRegister":
                    response_payload = pb_string(2, "unregister success")
                elif command == "Heartbeat.Alive":
                    response_payload = b""
                elif (
                    command
                    == "trpc.o3.ecdh_access.EcdhAccess.SsoEstablishShareKey"
                ):
                    response_payload = self.sec_token_response
                elif command == "MessageSvc.PbSendMsg":
                    request_fields = pb_fields(request.payload)
                    client_sequence = 0
                    field = pb_first(request_fields, 4)
                    if field is not None:
                        client_sequence = field.as_int()
                    response_payload = (
                        pb_varint(1, 0)
                        + pb_varint(3, self.send_time)
                        + pb_varint(11, self.send_sequence)
                        + pb_varint(14, client_sequence)
                    )
                elif (
                    command
                    == "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg"
                ):
                    response_payload = pb_message(
                        2, pb_string(3, self.forward_res_id)
                    )
                else:
                    ret_code = 0
                writer.write(
                    self._sso_response(
                        request.sequence,
                        command,
                        response_payload,
                        ret_code=ret_code,
                        extra=extra,
                        uin=request.uin_value,
                    )
                )
                await writer.drain()
        except (asyncio.CancelledError, ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()
            if self._writer is writer:
                self._writer = None
            if task is not None:
                self._tasks.discard(task)

    async def push(self, command: str, payload: bytes, *, ret_code: int = 0, extra: str = "") -> None:
        """Inject an unsolicited SSO push (e.g. a message or kick) into the session."""

        writer = self._writer
        if writer is None or writer.is_closing():
            raise RuntimeError("fake QQ server has no active connection")
        sequence = self._push_sequence
        self._push_sequence += 1
        writer.write(
            self._sso_response(
                sequence,
                command,
                payload,
                ret_code=ret_code,
                extra=extra,
                uin=self.uin,
            )
        )
        await writer.drain()

    # -------------------------------------------------------------- protocol
    def _reject_online(self) -> bool:
        return bool(
            self.reject_auto_online
            and not (self.login_completed or self.a1_refreshed)
        )

    def _key_exchange_response(
        self, payload: bytes
    ) -> tuple[bytes, int, str]:
        fields = pb_fields(payload)
        public_field = pb_first(fields, 1)
        type_field = pb_first(fields, 2)
        secret_field = pb_first(fields, 3)
        timestamp_field = pb_first(fields, 4)
        verify_field = pb_first(fields, 5)
        if (
            public_field is None
            or type_field is None
            or secret_field is None
            or timestamp_field is None
            or verify_field is None
        ):
            return b"", 1, "key exchange request is incomplete"
        if type_field.as_int() != 1:
            return b"", 1, "key exchange type is not 1"
        public_key = public_field.as_bytes()
        secret = secret_field.as_bytes()
        timestamp = timestamp_field.as_int()
        verify_plain = (
            public_key
            + (1).to_bytes(4, "big")
            + secret
            + (0).to_bytes(4, "big")
            + timestamp.to_bytes(4, "big")
        )
        try:
            verify = _aes_gcm_decrypt(
                verify_field.as_bytes(), ntlogin.KEY_EXCHANGE_VERIFY_KEY
            )
        except RuntimeError:
            return b"", 1, "key exchange verify hash cannot be decrypted"
        if verify != hashlib.sha256(verify_plain).digest():
            return b"", 1, "key exchange verify hash mismatch"

        server_private = ec.generate_private_key(ec.SECP256R1())
        server_public = server_private.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        try:
            client_public = ec.EllipticCurvePublicKey.from_encoded_point(
                ec.SECP256R1(), public_key
            )
        except ValueError:
            return b"", 1, "key exchange public key is invalid"
        shared = server_private.exchange(ec.ECDH(), client_public)
        self._a1_session_key = os.urandom(32)
        self._a1_session_ticket = os.urandom(24)
        inner = (
            pb_bytes(1, self._a1_session_key)
            + pb_bytes(2, self._a1_session_ticket)
            + pb_varint(3, 3600)
        )
        secret_response = _aes_gcm_encrypt(inner, shared)
        self.a1_requests.append({
            "kind": "key_exchange",
            "public_key": public_key,
            "timestamp": timestamp,
        })
        return (
            pb_bytes(1, secret_response) + pb_bytes(3, server_public),
            0,
            "",
        )

    def _easy_login_response(
        self,
        payload: bytes,
        *,
        kind: str = "easy_login",
        require_unusual_cookie: bool = False,
    ) -> tuple[bytes, int, str]:
        fields = pb_fields(payload)
        ticket_field = pb_first(fields, 1)
        buffer_field = pb_first(fields, 3)
        if ticket_field is None or buffer_field is None:
            return b"", 1, "easy-login request is incomplete"
        if (
            not self._a1_session_key
            or not self._a1_session_ticket
            or ticket_field.as_bytes() != self._a1_session_ticket
        ):
            return b"", 1, "easy-login session ticket is unknown"
        try:
            common_bytes = _aes_gcm_decrypt(
                buffer_field.as_bytes(), self._a1_session_key
            )
        except RuntimeError:
            return b"", 1, "easy-login buffer cannot be decrypted"
        common = pb_fields(common_bytes)
        head_field = pb_first(common, 1)
        body_field = pb_first(common, 2)
        if head_field is None or body_field is None:
            return b"", 1, "easy-login common body is incomplete"

        head = pb_fields(head_field.as_bytes())
        user_field = pb_first(head, 1)
        client_field = pb_first(head, 2)
        app_field = pb_first(head, 3)
        cookie_field = pb_first(head, 5)
        cookie = ""
        if cookie_field is not None:
            cookie_message = pb_fields(cookie_field.as_bytes())
            cookie_text = pb_first(cookie_message, 1)
            if cookie_text is not None:
                cookie = cookie_text.as_text()
        account = ""
        guid = b""
        device_name = ""
        app_version = ""
        if user_field is not None:
            account_field = pb_first(pb_fields(user_field.as_bytes()), 1)
            if account_field is not None:
                account = account_field.as_text()
        if client_field is not None:
            client = pb_fields(client_field.as_bytes())
            name_field = pb_first(client, 2)
            guid_field = pb_first(client, 4)
            if name_field is not None:
                device_name = name_field.as_text()
            if guid_field is not None:
                guid = guid_field.as_bytes()
        if app_field is not None:
            version_field = pb_first(pb_fields(app_field.as_bytes()), 1)
            if version_field is not None:
                app_version = version_field.as_text()
        req_body = pb_fields(body_field.as_bytes())
        a1_field = pb_first(req_body, 1)
        a1 = a1_field.as_bytes() if a1_field is not None else b""
        self.a1_requests.append({
            "kind": kind,
            "account": account,
            "guid": guid,
            "device_name": device_name,
            "app_version": app_version,
            "a1": a1,
            "cookie": cookie,
        })

        cookie_error = (
            require_unusual_cookie
            and bool(self.a1_unusual_cookie)
            and cookie != self.a1_unusual_cookie
        )
        pending_error = require_unusual_cookie and not self._a1_unusual_pending
        if self.a1_refresh_error:
            error_info = (
                pb_varint(1, int(self.a1_refresh_error))
                + pb_string(2, self.a1_refresh_title)
                + pb_string(3, self.a1_refresh_content)
            )
            head_out = pb_message(4, error_info)
            body_out = b""
        elif cookie_error or pending_error:
            error_info = pb_varint(1, 140022002) + pb_string(3, "unexpected NTLogin state")
            head_out = pb_message(4, error_info)
            body_out = b""
        elif kind == "easy_login" and self.a1_unusual_device and not self.a1_refreshed:
            error_info = (
                pb_varint(1, 140022011)
                + pb_string(2, "Unusual device")
                + pb_string(3, "Confirm this login on your phone")
            )
            head_out = (
                pb_message(4, error_info)
                + pb_message(5, pb_string(1, self.a1_unusual_cookie))
            )
            body_out = pb_message(
                3,
                pb_bytes(2, self.a1_unusual_sig)
                + pb_string(3, self.a1_unusual_qr_sig),
            )
            self._a1_unusual_pending = True
        else:
            tickets = (
                pb_bytes(3, self.credentials.a1)
                + pb_bytes(4, self.credentials.a2)
                + pb_bytes(5, self.credentials.d2)
                + pb_bytes(6, self.credentials.d2_key)
                + pb_bytes(13, self.credentials.no_pic_sig)
            )
            head_out = b""
            body_out = pb_message(1, tickets)
            self.a1_refreshed = True
            self._a1_unusual_pending = False
            self.d2_key = self.credentials.d2_key

        common_out = pb_message(1, head_out) + pb_bytes(2, body_out)
        buffer_out = _aes_gcm_encrypt(common_out, self._a1_session_key)
        return (
            pb_bytes(1, self._a1_session_ticket)
            + pb_bytes(3, buffer_out)
            + pb_varint(4, 1),
            0,
            "",
        )

    def _decode_wtlogin_encrypted(
        self, payload: bytes, shared_key: bytes | None
    ) -> tuple[bytes, int, bytes]:
        from qsick.signature.protocol.crypto import tea_decrypt

        assert payload[0] == 2
        # Request header (reference layout): byte 2; u16 length; u16 version;
        # u16 command; u16 sequence; u32 uin; byte 3; byte 0x87; i32 0;
        # byte 2; u16 0; u16 app version; i32 0; then the encrypt head.
        # The ephemeral public key starts at offset 50.
        pub_len = int.from_bytes(payload[48:50], "big")
        client_pub = payload[50 : 50 + pub_len]
        cipher = payload[50 + pub_len : -1]
        key = ecdh_shared_key(self.secret, client_pub)
        decrypted = tea_decrypt(cipher, key)
        # code2d wrapper: [byte][u16 request length][u32 app][u32 role][u16][u8][request]
        request_len = int.from_bytes(decrypted[1:3], "big")
        request = decrypted[14 : 14 + request_len]
        sub_command = int.from_bytes(request[7:9], "big")
        body = request[47:-1]
        return key, sub_command, body

    def _code2d_payload(self, sub_command: int, body: bytes, *, uin: int = 0) -> bytes:
        inner = (
            ByteWriter()
            .u8(2)
            .u16(43 + len(body))
            .u16(sub_command)
            .zeros(21)
            .u8(3)
            .u16(0)
            .u16(50)
            .u32(0)
            .u64(uin)
            .raw(body)
            .build()
        )
        return ByteWriter().u32(len(inner)).u8(0).raw(inner).build()

    def _wtlogin_response(
        self,
        shared_key: bytes,
        command: int,
        payload: bytes,
        *,
        uin: int = 0,
        encrypt_type: int = 0,
        state: int = 0,
    ) -> bytes:
        body = (
            ByteWriter()
            .u16(8001)
            .u16(command)
            .u16(0)
            .u32(uin)
            .u8(3)
            .u8(encrypt_type)
            .u8(state)
            .raw(tea_encrypt(payload, shared_key))
            .u8(3)
            .build()
        )
        return ByteWriter().u8(2).u16(len(body) + 3).raw(body).build()

    def _record_qr_fetch_unusual_sig(self, body: bytes) -> None:
        reader = ByteReader(body)
        try:
            reader.u16()
            reader.u32()
            reader.u64()
            reader.u8()
            reader.u16()
            tlvs = tlvcodec.read(reader)
        except Exception:
            return
        unusual_sig = tlvs.get(0x11)
        if unusual_sig:
            self.qr_fetch_unusual_sigs.append(unusual_sig)

    def _qr_fetch_response(self, shared_key: bytes) -> bytes:
        self.qr_fetches += 1
        qr_tlv = (
            pb_message(1, pb_string(1, "Linux") + pb_string(2, "QSICK-TEST"))
            + pb_string(2, self.qr_url)
            + pb_string(3, self.qr_token.decode("ascii", "replace"))
        )
        tlvs = tlvcodec.pack([(0xD1, qr_tlv), (0x17, self.qr_png)])
        body = (
            ByteWriter()
            .u16(0)
            .u32(1600001615)
            .u8(0)
            .prefixed(self.qr_token, size=2, include_prefix=False)
            .raw(tlvs)
            .build()
        )
        code2d = self._code2d_payload(0x31, body)
        return self._wtlogin_response(shared_key, 0x812, code2d, uin=0)

    def _qr_query_response(
        self, shared_key: bytes, body: bytes
    ) -> tuple[bytes, int, str]:
        if self.poll_states:
            state = self.poll_states.pop(0)
        else:
            state = 17
        body_writer = ByteWriter()
        body_writer.u16(0)
        body_writer.u32(1600001615)
        body_writer.u8(state)
        if state == 0:
            tlvs = tlvcodec.pack(
                [
                    (0x1E, self.credentials.tgtgt_key),
                    (0x18, self.credentials.a1),
                    (0x19, self.credentials.no_pic_sig),
                ]
            )
            body_writer.u64(self.uin)
            body_writer.u32(0)
            body_writer.raw(tlvs)
        code2d = self._code2d_payload(0x12, body_writer.build(), uin=self.uin if state == 0 else 0)
        return (
            self._wtlogin_response(shared_key, 0x812, code2d, uin=0),
            0,
            "",
        )

    def _login_response(self, shared_key: bytes) -> bytes:
        if self.login_error:
            error_tlv = (
                ByteWriter()
                .u32(140022013)
                .string("Login denied", size=2, include_prefix=False)
                .string("fake login error from synthetic QQ server", size=2, include_prefix=False)
                .build()
            )
            payload = ByteWriter().u16(0x09).u8(1).raw(tlvcodec.pack([(0x146, error_tlv)])).build()
            return self._wtlogin_response(shared_key, 0x810, payload, uin=self.uin)
        self.login_completed = True
        self.saw_qr_login = True
        self.d2_key = self.credentials.d2_key
        nickname = self.credentials.nickname.encode("utf-8")
        nickname_tlv = (
            ByteWriter()
            .u16(0)
            .u8(0)
            .u8(0)
            .u8(len(nickname))
            .raw(nickname)
            .build()
        )
        uid_pb = pb_message(9, pb_message(11, pb_string(1, self.credentials.uid)))
        inner_tlvs = tlvcodec.pack(
            [
                (0x106, self.credentials.a1),
                (0x10A, self.credentials.a2),
                (0x143, self.credentials.d2),
                (0x305, self.credentials.d2_key),
                (0x543, uid_pb),
                (0x11A, nickname_tlv),
            ]
        )
        wrapped = tea_encrypt(inner_tlvs, self.credentials.tgtgt_key)
        payload = (
            ByteWriter()
            .u16(0x09)
            .u8(0)
            .raw(tlvcodec.pack([(0x119, wrapped)]))
            .build()
        )
        return self._wtlogin_response(shared_key, 0x810, payload, uin=self.uin)

    def _sso_response(
        self,
        sequence: int,
        command: str,
        payload: bytes,
        *,
        ret_code: int = 0,
        extra: str = "",
        uin: int = 0,
    ) -> bytes:
        from qsick.signature.protocol.sso import frame

        head = (
            ByteWriter()
            .u32(sequence)
            .u32(ret_code & 0xFFFFFFFF)
            .string(extra, size=4, include_prefix=True)
            .string(command, size=4, include_prefix=True)
            .prefixed(b"", size=4, include_prefix=True)
            .u32(0)
            .prefixed(b"", size=4, include_prefix=True)
            .build()
        )
        inner = (
            ByteWriter()
            .prefixed(head, size=4, include_prefix=True)
            .prefixed(payload, size=4, include_prefix=True)
            .build()
        )
        cipher = tea_encrypt(inner, b"\x00" * 16)
        outer = (
            ByteWriter()
            .u32(12)
            .u8(2)  # empty seed key
            .u8(0)
            .string(str(uin or 0), size=4, include_prefix=True)
            .raw(cipher)
            .build()
        )
        return frame(outer)


def profile_for(platform: str = "linux") -> AppProfile:
    return AppProfile.for_platform(platform)


def decode_server_request(frame: bytes, d2_key: bytes = b"") -> Any:
    return decode_request(frame, d2_key=d2_key)


__all__ = [
    "FakeCredentials",
    "FakeQqServer",
    "classic_qq_tea_encrypt",
    "classic_qq_tea_encrypt_lagrange_compatible",
    "profile_for",
]
