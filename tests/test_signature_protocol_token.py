"""SecToken decoding and per-session cache/injection tests."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from qsick.signature.protocol.errors import ProtocolError, SignerError
from qsick.signature.protocol.proto import pb_bytes, pb_fields, pb_first, pb_varint
from qsick.signature.protocol.signer import SignResult
from qsick.signature.protocol.sso import AppProfile, decode_request, decode_reserved
from qsick.signature.protocol.token import (
    parse_sec_token,
    parse_sec_token_message,
    parse_sec_token_response,
)
from qsick.signature.protocol.transport import QqSsoClient


TOKEN = b"TestToken123"
NEW_TOKEN = b"NewToken4567"


def _inner(token: bytes = TOKEN, timestamp: int = 1_700_000_000) -> bytes:
    return pb_bytes(1, token) + pb_varint(2, timestamp)


def _response_body(token: bytes = TOKEN) -> bytes:
    return (
        pb_bytes(1, b"a" * 64)
        + pb_varint(2, 1)
        + pb_varint(3, 2)
        + pb_bytes(4, _inner(token))
        + pb_bytes(5, b"flags")
    )


class _SequenceSigner:
    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.calls: list[str] = []

    async def sign(self, command: str, sequence: int, payload: bytes, **kwargs: object) -> object:
        self.calls.append(command)
        return self.results.pop(0)


def _call_and_decode(client: QqSsoClient, command: str, **kwargs: object) -> dict[str, object]:
    frames: list[bytes] = []

    async def request(frame: bytes, sequence: int, timeout: float | None = None) -> object:
        frames.append(frame)
        return SimpleNamespace(ret_code=0, extra="", payload=b"")

    client.transport = SimpleNamespace(request=request)  # type: ignore[assignment]
    asyncio.run(
        client.call(
            command,
            b"\x00",
            encrypt_type="empty",
            **kwargs,
        )
    )
    assert len(frames) == 1
    return decode_reserved(decode_request(frames[0]).reserved)


def test_parse_inner_and_response_sec_token() -> None:
    inner = _inner()
    assert pb_first(pb_fields(inner), 1) is not None
    decoded = parse_sec_token_message(inner)
    assert decoded.token == TOKEN
    assert decoded.timestamp == 1_700_000_000

    body = _response_body()
    assert pb_first(pb_fields(body), 4) is not None
    assert parse_sec_token_response(body) == decoded
    assert parse_sec_token(body) == decoded
    assert parse_sec_token(inner) == decoded


def test_parse_sec_token_without_timestamp() -> None:
    decoded = parse_sec_token_message(pb_bytes(1, TOKEN))
    assert decoded.token == TOKEN
    assert decoded.timestamp == 0


def test_sec_token_repr_redacts_token() -> None:
    decoded = parse_sec_token_message(_inner())
    rendered = repr(decoded)
    assert TOKEN.hex() not in rendered
    assert "TestToken123" not in rendered
    assert "1700000000" in rendered


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"\xff",
        pb_bytes(1, b""),
        pb_bytes(1, b"x" * 65),
        pb_varint(1, 7),
        pb_bytes(2, b"not-a-token-field"),
    ],
)
def test_parse_inner_rejects_malformed_token(payload: bytes) -> None:
    with pytest.raises(ProtocolError):
        parse_sec_token_message(payload)


def test_parse_response_requires_field_four() -> None:
    with pytest.raises(ProtocolError, match="no token message"):
        parse_sec_token_response(pb_bytes(1, _inner()))
    with pytest.raises(ProtocolError, match="not length-delimited"):
        parse_sec_token_response(pb_varint(4, 1))


def test_parse_outer_envelope_is_not_mistaken_for_raw_token() -> None:
    outer = pb_bytes(1, b"x" * 148) + pb_varint(2, 0)
    with pytest.raises(ProtocolError, match="longer than"):
        parse_sec_token(outer)


def test_client_ignores_signer_cached_tokens_for_new_session() -> None:
    signer = _SequenceSigner(
        SignResult(sign=b"s1", token=TOKEN, extra=b"e1"),
        SignResult(sign=b"s2", token=b"", extra=b"e2"),
        SignResult(sign=b"s3", token=NEW_TOKEN, extra=b"e3"),
    )
    client = QqSsoClient(AppProfile.for_platform("linux"), signer=signer)

    first = _call_and_decode(
        client, "trpc.o3.ecdh_access.EcdhAccess.SsoEstablishShareKey"
    )
    assert first["sec_sign"] == b"s1"
    assert first["sec_token"] == b""
    assert first["sec_extra"] == b"e1"
    assert client.has_sec_token is False
    assert client.sec_token == b""

    # Only the explicit broker may seed a live client.  Signer echoes must not
    # replace that token either.
    client.update_credentials(sec_token=NEW_TOKEN)
    second = _call_and_decode(client, "OidbSvcTrpcTcp.0xfe1_2")
    assert second["sec_sign"] == b"s2"
    assert second["sec_token"] == NEW_TOKEN
    assert second["sec_extra"] == b"e2"

    third = _call_and_decode(client, "OidbSvcTrpcTcp.0xfe1_2")
    assert third["sec_sign"] == b"s3"
    assert third["sec_token"] == NEW_TOKEN
    assert third["sec_extra"] == b"e3"
    assert client.sec_token == NEW_TOKEN
    assert len(signer.calls) == 3


def test_client_does_not_inject_signer_cached_token_into_login_request() -> None:
    signer = _SequenceSigner(
        SignResult(sign=b"s1", token=TOKEN, extra=b"e1"),
    )
    client = QqSsoClient(AppProfile.for_platform("linux"), signer=signer)

    reserved = _call_and_decode(client, "wtlogin.login")

    assert reserved["sec_sign"] == b"s1"
    assert reserved["sec_token"] == b""
    assert reserved["sec_extra"] == b"e1"
    assert client.has_sec_token is False


def test_client_preloaded_token_and_update_credentials() -> None:
    signer = _SequenceSigner(
        SignResult(sign=b"s1", token=b"", extra=b""),
        SignResult(sign=b"s2", token=b"", extra=b""),
    )
    client = QqSsoClient(
        AppProfile.for_platform("linux"),
        signer=signer,
        sec_token=TOKEN,
    )
    first = _call_and_decode(client, "OidbSvcTrpcTcp.0xfe1_2")
    assert first["sec_token"] == TOKEN

    client.update_credentials(sec_token=NEW_TOKEN)
    second = _call_and_decode(client, "OidbSvcTrpcTcp.0xfe1_2")
    assert second["sec_token"] == NEW_TOKEN


def test_client_clear_credentials_drops_cached_token() -> None:
    signer = _SequenceSigner(
        SignResult(sign=b"s1", token=b"", extra=b"e1"),
        SignResult(sign=b"s2", token=b"", extra=b"e2"),
    )
    client = QqSsoClient(AppProfile.for_platform("linux"), signer=signer)
    client.update_credentials(sec_token=TOKEN)
    assert _call_and_decode(client, "OidbSvcTrpcTcp.0xfe1_2")["sec_token"] == TOKEN

    client.clear_credentials()
    assert client.has_sec_token is False
    reserved = _call_and_decode(client, "OidbSvcTrpcTcp.0xfe1_2")
    assert reserved["sec_sign"] == b"s2"
    assert reserved["sec_token"] == b""
    assert reserved["sec_extra"] == b"e2"


def test_client_does_not_inject_token_when_signing_is_disabled() -> None:
    signer = _SequenceSigner(SignResult(sign=b"s1", token=TOKEN, extra=b"e1"))
    client = QqSsoClient(
        AppProfile.for_platform("linux"),
        signer=signer,
        sign_mode="off",
        sec_token=TOKEN,
    )
    reserved = _call_and_decode(client, "OidbSvcTrpcTcp.0xfe1_2")
    assert "sec_sign" not in reserved
    assert "sec_token" not in reserved
    assert signer.calls == []


def test_client_rejects_non_bytes_signer_token_in_required_mode() -> None:
    signer = _SequenceSigner(
        {"sign": b"s1", "token": "not-bytes", "extra": b""}
    )
    client = QqSsoClient(
        AppProfile.for_platform("linux"),
        signer=signer,
        sign_mode="required",
    )
    with pytest.raises(SignerError, match="non-bytes"):
        _call_and_decode(client, "OidbSvcTrpcTcp.0xfe1_2")
