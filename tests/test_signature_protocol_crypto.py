"""Crypto, framing and TLV tests for the pure-protocol signature package."""

from __future__ import annotations

import asyncio
import dataclasses
import struct
from types import SimpleNamespace

import pytest

from qsick.signature.protocol import tlv as tlvcodec
from qsick.signature.protocol.crypto import (
    SECP192K1,
    Secp192K1,
    ecdh_shared_key,
    md5,
    pack_public_key,
    tea_decrypt,
    tea_encrypt,
    unpack_public_key,
)
from qsick.signature.protocol.errors import ProtocolError
from qsick.signature.protocol.proto import (
    ByteReader,
    ByteWriter,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.sso import (
    AppProfile,
    build_heartbeat,
    build_info_sync,
    build_register,
    build_sso_request,
    decode_request,
    decode_response,
    decode_reserved,
    frame,
    parse_info_sync_message,
    parse_kick,
    parse_register_message,
)
from qsick.signature.protocol.wtlogin import WtLoginCodec
from qsick.signature.protocol.transport import QqSsoClient

from signature_protocol_helpers import classic_qq_tea_encrypt


@pytest.mark.parametrize("length", list(range(0, 41)) + [63, 64, 65, 255, 256])
def test_tea_cross_implementation(length: int) -> None:
    data = bytes((i * 37 + length) & 0xFF for i in range(length))
    key = bytes((i * 11 + 3) & 0xFF for i in range(16))
    # Our decryptor must accept the independent classic QQ TEA encryptor.
    classic = classic_qq_tea_encrypt(data, key)
    assert tea_decrypt(classic, key) == data
    assert len(classic) % 8 == 0
    # Our own encryptor must round-trip and emit an 8-byte aligned frame.
    cipher = tea_encrypt(data, key)
    assert len(cipher) % 8 == 0
    assert tea_decrypt(cipher, key) == data


def test_tea_empty_key_and_bad_padding() -> None:
    data = b""
    cipher = tea_encrypt(data, b"\x00" * 16)
    assert len(cipher) == 16
    assert tea_decrypt(cipher, b"\x00" * 16) == data
    with pytest.raises(ProtocolError):
        tea_decrypt(b"short", b"\x00" * 16)


def test_ecdh_matches_known_scalar_and_encodings() -> None:
    bob_secret = 0x123456789ABCDEF0123456789ABCDEF
    bob = Secp192K1(bob_secret)
    alice = Secp192K1()
    bob_public = bob.pack_public(compressed=True)
    assert bob_public[0] in (0x02, 0x03)
    assert pack_public_key(unpack_public_key(bob_public), compressed=False)[0] == 0x04
    alice_key = alice.shared_secret(bob_public, hashed=True)
    server_key = ecdh_shared_key(bob_secret, alice.pack_public(compressed=True))
    assert alice_key == server_key
    # The unhashed x coordinate must be the fixed-width x of the same point.
    x_only = alice.shared_secret(bob_public, hashed=False)
    assert len(x_only) == 24
    assert alice_key == md5(x_only)
    with pytest.raises(ProtocolError):
        unpack_public_key(b"\x02" + b"\x00" * 24)


def test_tlv_roundtrip_and_errors() -> None:
    data = tlvcodec.pack([(0x01, b"a"), (0x10A, b"\x00\x01"), (0x521, b"basicim")])
    decoded = tlvcodec.unpack(data)
    assert decoded == {0x01: b"a", 0x10A: b"\x00\x01", 0x521: b"basicim"}
    with pytest.raises(ProtocolError):
        tlvcodec.unpack(b"\x00\x01\x00\x02\x00\x05\x01")


def test_byte_helpers_big_endian() -> None:
    writer = ByteWriter()
    writer.u8(7).u16(0x1234).u32(0x89ABCDEF).u64(0x0102030405060708)
    writer.prefixed(b"abc", size=2, include_prefix=True)
    writer.string("def", size=4, include_prefix=False)
    raw = writer.build()
    reader = ByteReader(raw)
    assert reader.u8() == 7
    assert reader.u16() == 0x1234
    assert reader.u32() == 0x89ABCDEF
    assert reader.u64() == 0x0102030405060708
    assert reader.prefixed(size=2, include_prefix=True) == b"abc"
    assert reader.prefixed_string(size=4, include_prefix=False) == "def"
    assert reader.remaining == 0
    with pytest.raises(ProtocolError):
        reader.u8()


def test_protobuf_helpers_and_field_parsing() -> None:
    payload = (
        pb_varint(1, 735)
        + pb_string(3, "hello")
        + pb_message(7, pb_string(2, "register success"))
    )
    fields = pb_fields(payload)
    assert pb_first(fields, 1).as_int() == 735
    assert pb_first(fields, 3).as_text() == "hello"
    assert parse_register_message(pb_first(fields, 7).as_bytes()) == "register success"
    assert parse_info_sync_message(payload) == "register success"
    # Unknown wire fields are skipped rather than rejected.
    assert pb_fields(pb_varint(9, 42) + pb_bytes_stub(10))[9][0].as_int() == 42


def pb_bytes_stub(number: int):
    # A length-delimited field, keeping the test independent of the helper name.
    return bytes([(number << 3) | 2, 2, 0xAA, 0xBB])


def _profile() -> AppProfile:
    return AppProfile.for_platform("linux")


def _build_request_payload() -> bytes:
    profile = _profile()
    guid = bytes(range(16))
    request = build_sso_request(
        profile,
        "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync",
        b"\x08\xDF\x05",
        sequence=1234567,
        uin=123456789,
        guid=guid,
        a2=b"A2",
        d2=b"D2",
        d2_key=b"K" * 16,
        uid="u_test",
        request_type="d2",
        encrypt_type="d2",
        sec_info={"sec_sign": b"sig", "sec_token": b"tok", "sec_extra": b"ext"},
    )
    return request


def test_sso_request_roundtrip_with_d2_and_sec_info() -> None:
    guid = bytes(range(16))
    request = _build_request_payload()
    # Full TCP frame length prefix counts itself.
    assert struct.unpack(">I", request[:4])[0] == len(request)
    decoded = decode_request(request, d2_key=b"K" * 16)
    assert decoded.protocol == 12
    assert decoded.sequence == 1234567
    assert decoded.command == "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync"
    assert decoded.uin_value == 123456789
    assert decoded.a2 == b"A2"
    assert decoded.d2 == b"D2"
    assert decoded.guid == guid.hex()
    assert decoded.payload == b"\x08\xDF\x05"
    reserved = decode_reserved(decoded.reserved)
    assert reserved["uid"] == "u_test"
    assert reserved["sec_sign"] == b"sig"
    assert reserved["sec_token"] == b"tok"
    assert reserved["sec_extra"] == b"ext"
    assert reserved["trace"].startswith("01-") and reserved["trace"].endswith("-01")


def test_sso_simple_protocol13_request() -> None:
    profile = _profile()
    request = build_sso_request(
        profile,
        "Heartbeat.Alive",
        b"\x00\x00\x00\x04",
        sequence=777,
        uin=0,
        guid=bytes(16),
        request_type="simple",
        encrypt_type="none",
    )
    decoded = decode_request(request)
    assert decoded.protocol == 13
    assert decoded.sequence == 777
    assert decoded.command == "Heartbeat.Alive"
    assert decoded.payload == b"\x00\x00\x00\x04"


def _fake_response(
    sequence: int,
    command: str,
    payload: bytes,
    *,
    ret_code: int = 0,
    extra: str = "",
    uin: str = "123456789",
    auth: int = 2,
    d2_key: bytes = b"",
) -> bytes:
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
    inner = ByteWriter().prefixed(head, include_prefix=True).prefixed(payload, include_prefix=True).build()
    if auth == 2:
        cipher = tea_encrypt(inner, b"\x00" * 16)
    elif auth == 1:
        cipher = tea_encrypt(inner, d2_key)
    else:
        cipher = inner
    outer = (
        ByteWriter()
        .u32(12)
        .u8(auth)
        .u8(0)
        .string(uin, size=4, include_prefix=True)
        .raw(cipher)
        .build()
    )
    return frame(outer)


@pytest.mark.parametrize("auth", [0, 1, 2])
def test_sso_response_decode(auth: int) -> None:
    key = b"K" * 16
    response = _fake_response(
        42,
        "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync",
        b"\x3a\x06\x12\x04pass",
        ret_code=0,
        auth=auth,
        d2_key=key,
    )
    body = response[4:]  # transport strips the TCP length prefix
    decoded = decode_response(body, d2_key=key)
    assert decoded.protocol == 12
    assert decoded.auth_flag == auth
    assert decoded.sequence == 42
    assert decoded.ret_code == 0
    assert decoded.command == "trpc.msg.register_proxy.RegisterProxy.SsoInfoSync"
    assert decoded.payload == b"\x3a\x06\x12\x04pass"
    assert decoded.ok


def test_online_payloads_parse() -> None:
    profile = _profile()
    guid = bytes(range(16))
    info = build_info_sync(profile, guid, "QSICK-TEST", req_random=99)
    fields = pb_fields(info)
    assert pb_first(fields, 1).as_int() == 735
    assert pb_first(fields, 2).as_int() == 99
    register = pb_first(fields, 9).as_bytes()
    assert register  # RegisterInfo exists
    assert pb_first(pb_fields(register), 3).as_text() == profile.qq_version
    assert pb_first(pb_fields(register), 4).as_int() == 1

    later_info = build_info_sync(
        profile, guid, "QSICK-TEST", req_random=100, is_first=False
    )
    later_register = pb_first(pb_fields(later_info), 9).as_bytes()
    assert pb_first(pb_fields(later_register), 4).as_int() == 0

    register_payload = build_register(profile, guid, "QSICK-TEST")
    assert pb_first(pb_fields(register_payload), 1).as_text() == guid.hex().upper()
    assert pb_first(pb_fields(register_payload), 4).as_int() == 1
    later_register_payload = build_register(
        profile, guid, "QSICK-TEST", is_first=False
    )
    assert pb_first(pb_fields(later_register_payload), 4).as_int() == 0
    assert parse_info_sync_message(pb_message(7, pb_string(2, "register success"))) == "register success"
    assert parse_info_sync_message(b"") == ""
    assert build_heartbeat() == b"\x08\x01"
    kick = parse_kick(pb_varint(1, 5) + pb_string(3, "info") + pb_string(4, "title"))
    assert kick == {"uin": 5, "title": "title", "info": "info"}


def test_wtlogin_request_header_matches_reference_layout() -> None:
    """Lock the request header down to the reference field widths/offsets.

    A one-byte/width mistake here makes QQ silently stop replying, which is
    far harder to diagnose than a parser failure, so keep explicit offsets.
    """

    profile = _profile()
    codec = WtLoginCodec(profile)
    packet = codec.build_packet(0x812, b"hello", uin=123456)
    assert packet[0] == 2
    assert int.from_bytes(packet[1:3], "big") == len(packet)
    assert int.from_bytes(packet[3:5], "big") == 8001
    assert int.from_bytes(packet[5:7], "big") == 0x812
    assert int.from_bytes(packet[7:9], "big") == 0
    assert int.from_bytes(packet[9:13], "big") == 123456
    assert packet[13] == 3
    assert packet[14] == 0x87  # EM_ECDH_ST
    assert packet[15:19] == b"\x00\x00\x00\x00"  # i32 unknown constant
    assert packet[19] == 2
    assert packet[20:22] == b"\x00\x00"
    assert int.from_bytes(packet[22:24], "big") == profile.app_client_version
    assert packet[24:28] == b"\x00\x00\x00\x00"  # i32 retry time
    assert packet[28:30] == b"\x01\x01"
    assert int.from_bytes(packet[46:48], "big") == 0x102
    public_length = int.from_bytes(packet[48:50], "big")
    assert public_length == 25
    assert packet[50] in (0x02, 0x03)
    assert len(packet) >= 50 + public_length + 16 + 1
    assert packet[-1] == 3
    cipher = packet[50 + public_length : -1]
    assert len(cipher) % 8 == 0


def test_login_tgtgt_tlv100_uses_reference_field_widths() -> None:
    """The SSO version inside TLV 0x100 is an int32, not one byte.

    QQ accepts the QR request but rejects the subsequent wtlogin.login with
    error code 9 when this field is shortened, so pin the exact layout.
    """

    from qsick.signature.protocol.wtlogin import _build_login_tlvs

    profile = _profile()
    tlvs = tlvcodec.unpack(_build_login_tlvs(
        profile,
        uin=123456,
        guid=bytes(range(16)),
        device_name="QSICK-TEST",
        a1=bytes(range(16)),
        tgtgt_key=bytes(range(16, 32)),
        no_pic_sig=b"sig",
    ))
    assert tlvs[0x100] == (
        ByteWriter()
        .u16(0)  # db buf ver
        .u32(5)  # sso ver (int32)
        .u32(profile.app_id)
        .u32(profile.sub_app_id)
        .u32(profile.app_client_version)
        .u32(profile.main_sig_map)
        .build()
    )
    assert tlvs[0x106] == bytes(range(16))
    assert 0x144 in tlvs and 0x116 in tlvs and 0x521 in tlvs


def test_sso_request_includes_msg_type_reserved_field() -> None:
    request = build_sso_request(
        _profile(),
        "wtlogin.trans_emp",
        b"\x00",
        sequence=5_000_001,
        guid=bytes(16),
        request_type="d2",
        encrypt_type="empty",
        msg_type=32,
    )
    decoded = decode_request(request)
    reserved = decode_reserved(decoded.reserved)
    assert reserved["msg_type"] == 32


def _client_reserved(profile, **kwargs):
    client = QqSsoClient(profile, sign_mode="off")
    frames: list[bytes] = []

    async def request(frame: bytes, sequence: int, timeout=None):
        frames.append(frame)
        return SimpleNamespace(ret_code=0, extra="", payload=b"")

    client.transport = SimpleNamespace(request=request)
    asyncio.run(
        client.call(
            "OidbSvcTrpcTcp.0xfe1_2",
            b"\x00",
            encrypt_type="empty",
            sign=False,
            **kwargs,
        )
    )
    return decode_reserved(decode_request(frames[0]).reserved)


@pytest.mark.parametrize("platform", ["linux", "windows"])
def test_pc_profiles_omit_android_reserved_fields(platform: str) -> None:
    reserved = _client_reserved(AppProfile.for_platform(platform))
    assert "msg_type" not in reserved
    assert "nt_core_version" not in reserved


def test_android_profile_uses_reserved_msg_type_and_core_version() -> None:
    profile = dataclasses.replace(
        AppProfile.for_platform("linux"), platform="android"
    )
    reserved = _client_reserved(profile)
    assert reserved["msg_type"] == 32
    assert reserved["nt_core_version"] == 100
    overridden = _client_reserved(profile, msg_type=0, nt_core_version=7)
    assert overridden["msg_type"] == 0
    assert overridden["nt_core_version"] == 7


def test_sso_client_defaults_to_d2_encryption() -> None:
    profile = AppProfile.for_platform("linux")
    client = QqSsoClient(
        profile,
        sign_mode="off",
        d2=b"D" * 16,
        d2_key=b"K" * 16,
    )
    frames: list[bytes] = []

    async def request(frame: bytes, sequence: int, timeout=None):
        frames.append(frame)
        return SimpleNamespace(ret_code=0, extra="", payload=b"")

    client.transport = SimpleNamespace(request=request)
    asyncio.run(
        client.call(
            "OidbSvcTrpcTcp.0xfe1_2",
            b"\x08\x01",
            sign=False,
        )
    )
    decoded = decode_request(frames[0], d2_key=b"K" * 16)
    assert decoded.auth_flag == 1
    assert decoded.command == "OidbSvcTrpcTcp.0xfe1_2"
    assert decoded.payload == b"\x08\x01"


def _decrypt_code2d_request(packet: bytes, server_secret: int) -> tuple[int, bytes]:
    """Decrypt a client WTLogin request the way the synthetic QQ server does."""

    assert packet[0] == 2
    assert int.from_bytes(packet[1:3], "big") == len(packet)
    public_length = int.from_bytes(packet[48:50], "big")
    client_public = packet[50 : 50 + public_length]
    shared_key = ecdh_shared_key(server_secret, client_public)
    cipher = packet[50 + public_length : -1]
    wrapper = tea_decrypt(cipher, shared_key)
    assert wrapper[0] == 0
    request_length = int.from_bytes(wrapper[1:3], "big")
    request = wrapper[14 : 14 + request_length]
    sub_command = int.from_bytes(request[7:9], "big")
    body = request[47:-1]
    return sub_command, body


def test_trans_emp_fetch_and_query_bodies_have_no_tgt_length_field() -> None:
    """Regression: an extra u16 TGT length made QQ silently stop replying."""

    profile = _profile()
    server_secret = 0x222222222222222222222222222222
    server = Secp192K1(server_secret)
    codec = WtLoginCodec(
        profile,
        server_public_key=server.pack_public(compressed=False),
    )
    guid = bytes(range(16))
    sub_command, body = _decrypt_code2d_request(
        codec.build_trans_emp_fetch(guid, "QSICK-TEST"), server_secret
    )
    assert sub_command == 0x31
    # u16 dummy, u32 appId, u64 uin, raw empty TGT (no prefix), u8 status,
    # u16 empty TLV prefix, then the counted TLV pack (7 entries, no 0x11).
    assert body[:2] == b"\x00\x00"
    assert int.from_bytes(body[2:6], "big") == profile.app_id
    assert body[6:14] == b"\x00" * 8
    assert body[14] == 0
    assert body[15:17] == b"\x00\x00"
    assert int.from_bytes(body[17:19], "big") == 7
    tlvs = tlvcodec.unpack(body[17:])
    assert set(tlvs) == {0x16, 0x1B, 0x1D, 0x33, 0x35, 0x66, 0xD1}
    assert len(body) == 17 + len(tlvcodec.pack(list(tlvs.items())))

    token = b"\x01\x02\x03\x04\x05\x06"
    sub_command, query = _decrypt_code2d_request(
        codec.build_trans_emp_query(token), server_secret
    )
    assert sub_command == 0x12
    expected = (
        ByteWriter()
        .u16(0)
        .u32(profile.app_id)
        .prefixed(token, size=2, include_prefix=False)
        .u64(0)
        .u8(0)  # raw empty TGT, intentionally *not* u16-prefixed
        .u16(0)  # empty TLV
        .u16(0)  # TLV count
        .build()
    )
    assert query == expected
