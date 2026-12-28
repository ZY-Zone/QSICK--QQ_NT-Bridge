"""PC NTLogin key exchange and A1 easy-login packets.

This is the ``trpc.login.ecdh`` path used by QQ NT clients to turn a long-lived
A1 ticket into fresh A2/D2 tickets.  It is intentionally separate from the
WTLogin QR/TGTGT flow in :mod:`qsick.signature.protocol.wtlogin`: the two use
different cryptography and different packet envelopes.

The wire layout follows the ``KeyExchangeService`` and ``EasyLoginService``
messages.  Cryptography uses the standard P-256 ECDH shared secret and
AES-256-GCM with a ``12-byte nonce || ciphertext || 16-byte tag`` envelope.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import time
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import ProtocolError, UnusualDeviceRequired, WtLoginError
from .proto import pb_bytes, pb_fields, pb_first, pb_message, pb_string, pb_varint
from .sso import AppProfile

KEY_EXCHANGE_COMMAND = "trpc.login.ecdh.EcdhService.SsoKeyExchange"
EASY_LOGIN_COMMAND = "trpc.login.ecdh.EcdhService.SsoNTLoginEasyLogin"
EASY_LOGIN_UNUSUAL_COMMAND = (
    "trpc.login.ecdh.EcdhService.SsoNTLoginEasyLoginUnusualDevice"
)
UNUSUAL_DEVICE_CODE = 140022011

#: Static P-256 public key for the key-exchange request.
KEY_EXCHANGE_SERVER_PUBLIC_KEY = bytes.fromhex(
    "04"
    "9D1423332735980EDABE7E9EA451B339"
    "5B6F35250DB8FC56F25889F628CBAE3E"
    "8E73077914071EEEBC108F4E01700577"
    "92BB17AA303AF652313D17C1AC815E79"
)

#: Verify-hash AES key.
KEY_EXCHANGE_VERIFY_KEY = bytes.fromhex(
    "e2733bf403149913cbf80c7a95168bd4"
    "ca6935ee53cd39764beebe2e007e3aee"
)

_PLATFORM_ENUM = {
    "linux": 7,
    "windows": 4,
    "macos": 5,
    "android": 2,
}


@dataclasses.dataclass(slots=True)
class KeyExchangeSession:
    """Result of the ECDH key exchange, used only for one easy-login."""

    session_key: bytes
    session_ticket: bytes
    expiration: int = 0


@dataclasses.dataclass(slots=True)
class EasyLoginResult:
    """Fresh long-lived and online tickets returned by easy-login."""

    a1: bytes
    a2: bytes
    d2: bytes
    d2_key: bytes
    no_pic_sig: bytes = b""
    cookie: str = ""


def _aes_gcm_encrypt(data: bytes, key: bytes) -> bytes:
    if len(key) not in (16, 24, 32):
        raise ProtocolError(f"unsupported AES-GCM key length: {len(key)}")
    iv = os.urandom(12)
    return iv + AESGCM(key).encrypt(iv, data, None)


def _aes_gcm_decrypt(data: bytes, key: bytes) -> bytes:
    if len(key) not in (16, 24, 32):
        raise ProtocolError(f"unsupported AES-GCM key length: {len(key)}")
    if len(data) < 28:
        raise ProtocolError("AES-GCM payload is too short")
    iv = data[:12]
    cipher = data[12:-16]
    tag = data[-16:]
    try:
        return AESGCM(key).decrypt(iv, cipher + tag, None)
    except InvalidTag as error:
        raise ProtocolError("AES-GCM authentication failed") from error


def _exchange(private_key: ec.EllipticCurvePrivateKey, peer_public: bytes) -> bytes:
    try:
        peer = ec.EllipticCurvePublicKey.from_encoded_point(
            ec.SECP256R1(), peer_public
        )
    except ValueError as error:
        raise ProtocolError("invalid P-256 public key") from error
    return private_key.exchange(ec.ECDH(), peer)


def _public_key_bytes(private_key: ec.EllipticCurvePrivateKey) -> bytes:
    return private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )


def build_key_exchange_request(
    uin: int,
    guid: bytes,
    *,
    private_key: ec.EllipticCurvePrivateKey | None = None,
    timestamp: int | None = None,
) -> tuple[bytes, ec.EllipticCurvePrivateKey]:
    """Build ``SsoKeyExchange`` and return the key pair needed to parse the reply."""

    if private_key is None:
        private_key = ec.generate_private_key(ec.SECP256R1())
    public_key = _public_key_bytes(private_key)
    shared_key = _exchange(private_key, KEY_EXCHANGE_SERVER_PUBLIC_KEY)

    secret = _aes_gcm_encrypt(
        pb_string(1, str(int(uin))) + pb_bytes(2, guid),
        shared_key,
    )
    timestamp = int(time.time() if timestamp is None else timestamp)
    if timestamp < 0 or timestamp > 0xFFFFFFFF:
        raise ProtocolError("key-exchange timestamp is out of range")
    verify_plain = (
        public_key
        + (1).to_bytes(4, "big")
        + secret
        + (0).to_bytes(4, "big")
        + timestamp.to_bytes(4, "big")
    )
    verify_hash = _aes_gcm_encrypt(
        hashlib.sha256(verify_plain).digest(),
        KEY_EXCHANGE_VERIFY_KEY,
    )
    request = (
        pb_bytes(1, public_key)
        + pb_varint(2, 1)
        + pb_bytes(3, secret)
        + pb_varint(4, timestamp)
        + pb_bytes(5, verify_hash)
    )
    return request, private_key


def parse_key_exchange_response(
    payload: bytes,
    private_key: ec.EllipticCurvePrivateKey,
) -> KeyExchangeSession:
    fields = pb_fields(payload)
    secret_field = pb_first(fields, 1)
    public_field = pb_first(fields, 3)
    if secret_field is None or public_field is None:
        raise ProtocolError("key-exchange response is missing key material")
    shared_key = _exchange(private_key, public_field.as_bytes())
    inner = pb_fields(_aes_gcm_decrypt(secret_field.as_bytes(), shared_key))
    session_key_field = pb_first(inner, 1)
    session_ticket_field = pb_first(inner, 2)
    if session_key_field is None or session_ticket_field is None:
        raise ProtocolError("key-exchange response has no session ticket/key")
    expiration_field = pb_first(inner, 3)
    return KeyExchangeSession(
        session_key=session_key_field.as_bytes(),
        session_ticket=session_ticket_field.as_bytes(),
        expiration=expiration_field.as_int() if expiration_field is not None else 0,
    )


def _build_head(
    profile: AppProfile,
    uin: int,
    guid: bytes,
    device_name: str,
    *,
    cookie: str = "",
) -> bytes:
    user_info = pb_string(1, str(int(uin)))
    client_info = (
        pb_string(1, profile.os)
        + pb_string(2, device_name)
        + pb_varint(3, _PLATFORM_ENUM.get(profile.platform, 0))
        + pb_bytes(4, guid)
    )
    app_info = (
        pb_string(1, profile.kernel)
        + pb_varint(2, int(profile.app_id))
        + pb_string(3, profile.package_name)
        + pb_string(5, profile.qua)
    )
    sdk_info = pb_varint(1, 1)
    head = (
        pb_message(1, user_info)
        + pb_message(2, client_info)
        + pb_message(3, app_info)
        + pb_message(7, sdk_info)
    )
    if cookie:
        head += pb_message(5, pb_string(1, cookie))
    return head


def _build_easy_login_forward(
    profile: AppProfile,
    uin: int,
    guid: bytes,
    device_name: str,
    a1: bytes,
    session: KeyExchangeSession,
    cookie: str = "",
) -> bytes:
    if not a1:
        raise ProtocolError("A1 is required for easy-login")
    if not session.session_key or not session.session_ticket:
        raise ProtocolError("key-exchange session is incomplete")
    head = _build_head(profile, uin, guid, device_name, cookie=cookie)
    common = pb_message(1, head) + pb_bytes(2, pb_bytes(1, a1))
    buffer = _aes_gcm_encrypt(common, session.session_key)
    return (
        pb_bytes(1, session.session_ticket)
        + pb_bytes(3, buffer)
        + pb_varint(4, 1)
    )


def build_easy_login_request(
    profile: AppProfile,
    uin: int,
    guid: bytes,
    device_name: str,
    a1: bytes,
    session: KeyExchangeSession,
    *,
    cookie: str = "",
) -> bytes:
    return _build_easy_login_forward(
        profile, uin, guid, device_name, a1, session, cookie=cookie
    )


def build_unusual_easy_login_request(
    profile: AppProfile,
    uin: int,
    guid: bytes,
    device_name: str,
    a1: bytes,
    session: KeyExchangeSession,
    *,
    cookie: str = "",
) -> bytes:
    """Build the payload for ``SsoNTLoginEasyLoginUnusualDevice``.

    Acidify sends the same A1 field and NTLogin head (including the saved
    server cookie) for the special command; only the SSO command name differs.
    """

    return _build_easy_login_forward(
        profile, uin, guid, device_name, a1, session, cookie=cookie
    )


def _parse_cookie(head: Any) -> str:
    cookie_field = pb_first(head, 5)
    if cookie_field is None:
        return ""
    cookie_fields = pb_fields(cookie_field.as_bytes())
    content = pb_first(cookie_fields, 1)
    return content.as_text() if content is not None else ""


def _parse_sec_protect(body: Any) -> tuple[bytes, str]:
    protect_field = pb_first(body, 3)
    if protect_field is None:
        return b"", ""
    protect = pb_fields(protect_field.as_bytes())
    check_sig = pb_first(protect, 2)
    qr_sig = pb_first(protect, 3)
    return (
        check_sig.as_bytes() if check_sig is not None else b"",
        qr_sig.as_text() if qr_sig is not None else "",
    )


def parse_easy_login_response(
    payload: bytes,
    session: KeyExchangeSession,
) -> EasyLoginResult:
    fields = pb_fields(payload)
    buffer_field = pb_first(fields, 3)
    if buffer_field is None:
        raise ProtocolError("easy-login response has no encrypted body")
    common = pb_fields(_aes_gcm_decrypt(buffer_field.as_bytes(), session.session_key))
    head_field = pb_first(common, 1)
    body_field = pb_first(common, 2)
    if head_field is None or body_field is None:
        raise ProtocolError("easy-login response is missing head or body")

    error_code = 0
    title = ""
    content = ""
    head = pb_fields(head_field.as_bytes())
    cookie = _parse_cookie(head)
    error_field = pb_first(head, 4)
    if error_field is not None:
        error = pb_fields(error_field.as_bytes())
        code_field = pb_first(error, 1)
        if code_field is not None:
            error_code = code_field.as_int()
        title_field = pb_first(error, 2)
        content_field = pb_first(error, 3)
        if title_field is not None:
            title = title_field.as_text()
        if content_field is not None:
            content = content_field.as_text()
    body = pb_fields(body_field.as_bytes())
    unusual_sig, unusual_qr_sig = _parse_sec_protect(body)
    if error_code:
        message = content or title or f"easy-login failed with code {error_code}"
        if error_code == UNUSUAL_DEVICE_CODE and unusual_sig:
            raise UnusualDeviceRequired(
                message,
                code=error_code,
                title=title,
                unusual_sig=unusual_sig,
                qr_sig=unusual_qr_sig,
                cookie=cookie,
            )
        raise WtLoginError(
            message,
            code=error_code,
            title=title,
            stage="easy_login",
        )

    tickets_field = pb_first(body, 1)
    if tickets_field is None:
        raise ProtocolError("easy-login response has no tickets")
    tickets = pb_fields(tickets_field.as_bytes())

    def ticket(number: int) -> bytes:
        field = pb_first(tickets, number)
        return field.as_bytes() if field is not None else b""

    a2 = ticket(4)
    d2 = ticket(5)
    d2_key = ticket(6)
    if not a2 or not d2 or len(d2_key) != 16:
        raise ProtocolError("easy-login returned incomplete online tickets")
    return EasyLoginResult(
        a1=ticket(3),
        a2=a2,
        d2=d2,
        d2_key=d2_key,
        no_pic_sig=ticket(13),
        cookie=cookie,
    )


__all__ = [
    "EASY_LOGIN_COMMAND",
    "EASY_LOGIN_UNUSUAL_COMMAND",
    "EasyLoginResult",
    "KEY_EXCHANGE_COMMAND",
    "KEY_EXCHANGE_SERVER_PUBLIC_KEY",
    "KEY_EXCHANGE_VERIFY_KEY",
    "KeyExchangeSession",
    "build_easy_login_request",
    "build_unusual_easy_login_request",
    "build_key_exchange_request",
    "parse_easy_login_response",
    "parse_key_exchange_response",
]
