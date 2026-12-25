"""Offline tests for the signature transport's qzone.credentials op."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from qsick.signature.protocol import oidb
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.qzone import QzoneCredentials, QZONE_DOMAINS, _gtk


def _oidb_reply(command: int, service: int, body: bytes, *, result: int = 0,
                message: str = "") -> bytes:
    return (
        pb_varint(1, command)
        + pb_varint(2, service)
        + pb_varint(3, result)
        + pb_bytes(4, body)
        + pb_string(5, message)
        + pb_varint(12, 0)
    )


def _pskey_reply(entries: dict[str, str], *, expire: int = 1900000000) -> bytes:
    body = b"".join(
        pb_message(
            1,
            pb_string(1, domain)
            + pb_string(2, pskey)
            + pb_varint(3, expire),
        )
        for domain, pskey in entries.items()
    )
    return _oidb_reply(0x102A, 0, body)


def _client_key_reply(key: str = "ab" * 48, index: int = 19,
                      expire: int = 1800) -> bytes:
    body = pb_varint(2, index) + pb_string(3, key) + pb_varint(4, expire)
    return _oidb_reply(0x102A, 1, body)


class FakeClient:
    def __init__(self, *responses: bytes) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, bytes]] = []

    async def call(self, command: str, payload: bytes, *, encrypt_type: str = "d2",
                   timeout: float | None = None) -> Any:
        self.calls.append((command, payload))
        return SimpleNamespace(ret_code=0, extra="", payload=self.responses.pop(0))


async def test_qzone_credentials_fetches_pskey_and_client_key() -> None:
    pskey = "qzone-pskey-1234567890"
    client = FakeClient(
        _pskey_reply({
            "qzone.qq.com": pskey,
            "pd.qq.com": "pd-pskey",
        }),
        _client_key_reply(key="deadbeef" * 12),
    )
    credentials = QzoneCredentials()
    result = await credentials.fetch(client, 10001)
    assert result["uin"] == "10001"
    assert result["pskey"] == pskey
    assert result["pd_qq_com"] == "pd-pskey"
    assert result["g_tk"] == _gtk(pskey)
    assert result["client_key"] == "deadbeef" * 12
    assert result["key_index"] == 19
    assert result["client_key_expire"] == 1800
    assert result["available"] == {
        "qzone.qq.com": len(pskey),
        "pd.qq.com": len("pd-pskey"),
    }
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x102a_0"
    assert client.calls[1][0] == "OidbSvcTrpcTcp.0x102a_1"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    assert [field.value.decode() for field in request[1]] == list(QZONE_DOMAINS)


async def test_qzone_credentials_cache_avoids_repeat_calls() -> None:
    client = FakeClient(
        _pskey_reply({"qzone.qq.com": "pskey"}),
        _client_key_reply(),
    )
    credentials = QzoneCredentials()
    first = await credentials.fetch(client, 10001)
    second = await credentials.fetch(client, 10002)
    assert second["pskey"] == first["pskey"]
    assert second["uin"] == "10002"
    assert len(client.calls) == 2


async def test_qzone_credentials_preserves_pskey_if_client_key_fails() -> None:
    client = FakeClient(
        _pskey_reply({"qzone.qq.com": "pskey"}),
        _oidb_reply(0x102A, 1, b"", result=69, message="no client key"),
    )
    result = await QzoneCredentials().fetch(client, 10001)
    assert result["pskey"] == "pskey"
    assert result["client_key"] == ""
    assert result["key_index"] == 19
    assert result["client_key_expire"] == 0


async def test_qzone_credentials_requires_qzone_pskey() -> None:
    client = FakeClient(_pskey_reply({"qun.qq.com": "only-qun"}))
    with pytest.raises(MessageSendError, match="qzone.qq.com"):
        await QzoneCredentials().fetch(client, 10001)
    assert len(client.calls) == 1


def test_qzone_gtk_uses_hash33() -> None:
    expected = 5381
    for character in "abc":
        expected += (expected << 5) + ord(character)
    assert _gtk("abc") == expected & 0x7FFFFFFF
