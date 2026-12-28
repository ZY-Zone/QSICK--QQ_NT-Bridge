"""Unit coverage for the PC NTLogin key-exchange / easy-login packets."""

from __future__ import annotations

import hashlib

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from qsick.signature.protocol import ntlogin
from qsick.signature.protocol.errors import UnusualDeviceRequired
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.sso import AppProfile


def _decrypt(data: bytes, key: bytes) -> bytes:
    return AESGCM(key).decrypt(data[:12], data[12:], None)


def test_key_exchange_request_encrypts_uin_and_guid(monkeypatch) -> None:
    server_private = ec.generate_private_key(ec.SECP256R1())
    server_public = server_private.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    monkeypatch.setattr(ntlogin, "KEY_EXCHANGE_SERVER_PUBLIC_KEY", server_public)
    guid = bytes(range(16))
    timestamp = 1_700_000_000
    request, private_key = ntlogin.build_key_exchange_request(
        123456789, guid, timestamp=timestamp
    )
    fields = pb_fields(request)
    public = pb_first(fields, 1).as_bytes()
    secret = pb_first(fields, 3).as_bytes()
    verify_hash = pb_first(fields, 5).as_bytes()
    assert pb_first(fields, 2).as_int() == 1
    assert pb_first(fields, 4).as_int() == timestamp

    client_public = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), public
    )
    shared = server_private.exchange(ec.ECDH(), client_public)
    secret_fields = pb_fields(_decrypt(secret, shared))
    assert pb_first(secret_fields, 1).as_text() == "123456789"
    assert pb_first(secret_fields, 2).as_bytes() == guid
    assert private_key.public_key().public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    ) == public

    verify_plain = (
        public
        + (1).to_bytes(4, "big")
        + secret
        + (0).to_bytes(4, "big")
        + timestamp.to_bytes(4, "big")
    )
    assert _decrypt(verify_hash, ntlogin.KEY_EXCHANGE_VERIFY_KEY) == (
        hashlib.sha256(verify_plain).digest()
    )


def test_easy_login_request_carries_the_pc_client_identity() -> None:
    profile = AppProfile.for_platform("windows")
    session = ntlogin.KeyExchangeSession(
        session_key=bytes(range(32)),
        session_ticket=b"fake-session-ticket",
        expiration=3600,
    )
    guid = bytes(range(16))
    request = ntlogin.build_easy_login_request(
        profile,
        123456789,
        guid,
        "QSICK-TEST",
        b"fake-a1",
        session,
    )
    forward = pb_fields(request)
    assert pb_first(forward, 1).as_bytes() == session.session_ticket
    assert pb_first(forward, 4).as_int() == 1
    common = pb_fields(_decrypt(pb_first(forward, 3).as_bytes(), session.session_key))
    head = pb_fields(pb_first(common, 1).as_bytes())
    user = pb_fields(pb_first(head, 1).as_bytes())
    client = pb_fields(pb_first(head, 2).as_bytes())
    app = pb_fields(pb_first(head, 3).as_bytes())
    sdk = pb_fields(pb_first(head, 7).as_bytes())
    body = pb_fields(pb_first(common, 2).as_bytes())
    assert pb_first(user, 1).as_text() == "123456789"
    assert pb_first(client, 1).as_text() == "Windows"
    assert pb_first(client, 2).as_text() == "QSICK-TEST"
    assert pb_first(client, 3).as_int() == 4
    assert pb_first(client, 4).as_bytes() == guid
    assert pb_first(app, 1).as_text() == "Windows_NT"
    assert pb_first(app, 2).as_int() == profile.app_id
    assert pb_first(app, 3).as_text() == profile.package_name
    assert pb_first(app, 5).as_text() == profile.qua
    assert pb_first(sdk, 1).as_int() == 1
    assert pb_first(body, 1).as_bytes() == b"fake-a1"


def test_easy_login_request_carries_nt_login_cookie() -> None:
    profile = AppProfile.for_platform("linux")
    session = ntlogin.KeyExchangeSession(
        session_key=bytes(range(32)),
        session_ticket=b"fake-session-ticket",
    )
    request = ntlogin.build_easy_login_request(
        profile,
        123456789,
        bytes(range(16)),
        "QSICK-TEST",
        b"fake-a1",
        session,
        cookie="saved-device-cookie",
    )
    forward = pb_fields(request)
    common = pb_fields(
        _decrypt(pb_first(forward, 3).as_bytes(), session.session_key)
    )
    head = pb_fields(pb_first(common, 1).as_bytes())
    cookie = pb_fields(pb_first(head, 5).as_bytes())
    assert pb_first(cookie, 1).as_text() == "saved-device-cookie"


def test_unusual_easy_login_request_uses_same_a1_and_cookie() -> None:
    profile = AppProfile.for_platform("linux")
    session = ntlogin.KeyExchangeSession(
        session_key=bytes(range(32)),
        session_ticket=b"fake-session-ticket",
    )
    request = ntlogin.build_unusual_easy_login_request(
        profile,
        123456789,
        bytes(range(16)),
        "QSICK-TEST",
        b"fake-a1",
        session,
        cookie="saved-device-cookie",
    )
    forward = pb_fields(request)
    assert pb_first(forward, 1).as_bytes() == session.session_ticket
    assert pb_first(forward, 4).as_int() == 1
    common = pb_fields(
        _decrypt(pb_first(forward, 3).as_bytes(), session.session_key)
    )
    head = pb_fields(pb_first(common, 1).as_bytes())
    cookie = pb_fields(pb_first(head, 5).as_bytes())
    body = pb_fields(pb_first(common, 2).as_bytes())
    assert pb_first(cookie, 1).as_text() == "saved-device-cookie"
    assert pb_first(body, 1).as_bytes() == b"fake-a1"


def test_parse_easy_login_returns_nt_login_cookie() -> None:
    key = bytes(range(32))
    session = ntlogin.KeyExchangeSession(
        session_key=key,
        session_ticket=b"fake-session-ticket",
    )
    tickets = (
        pb_bytes(3, b"fresh-a1")
        + pb_bytes(4, b"fresh-a2")
        + pb_bytes(5, b"fresh-d2")
        + pb_bytes(6, bytes(range(16)))
        + pb_bytes(13, b"no-pic")
    )
    head = pb_message(5, pb_string(1, "next-device-cookie"))
    common = pb_message(1, head) + pb_bytes(2, pb_message(1, tickets))
    response = (
        pb_bytes(1, session.session_ticket)
        + pb_bytes(3, ntlogin._aes_gcm_encrypt(common, key))
        + pb_varint(4, 1)
    )
    result = ntlogin.parse_easy_login_response(response, session)
    assert result.a2 == b"fresh-a2"
    assert result.cookie == "next-device-cookie"


def test_parse_easy_login_raises_unusual_device_challenge() -> None:
    key = bytes(range(32))
    session = ntlogin.KeyExchangeSession(
        session_key=key,
        session_ticket=b"fake-session-ticket",
    )
    error_info = (
        pb_varint(1, ntlogin.UNUSUAL_DEVICE_CODE)
        + pb_string(2, "Unusual device")
        + pb_string(3, "Confirm this login on your phone")
    )
    head = (
        pb_message(4, error_info)
        + pb_message(5, pb_string(1, "server-device-cookie"))
    )
    sec_protect = pb_bytes(2, b"unusual-device-sig") + pb_string(3, "qr-device-sig")
    common = pb_message(1, head) + pb_bytes(2, pb_message(3, sec_protect))
    response = (
        pb_bytes(1, session.session_ticket)
        + pb_bytes(3, ntlogin._aes_gcm_encrypt(common, key))
        + pb_varint(4, 1)
    )
    with pytest.raises(UnusualDeviceRequired) as info:
        ntlogin.parse_easy_login_response(response, session)
    assert info.value.code == 140022011
    assert info.value.title == "Unusual device"
    assert info.value.unusual_sig == b"unusual-device-sig"
    assert info.value.qr_sig == "qr-device-sig"
    assert info.value.cookie == "server-device-cookie"
