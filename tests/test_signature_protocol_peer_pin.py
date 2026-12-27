"""Offline tests for signature peer pin/unpin operations."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qsick.signature.protocol import oidb
from qsick.signature.protocol.engine import QrLoginEngine
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_varint,
)


class _FakeClient:
    connected = True
    sign_mode = "auto"

    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes, bool]] = []

    async def call(
        self,
        command: str,
        payload: bytes,
        *,
        encrypt_type: str = "d2",
        timeout: float | None = None,
        sign: bool = True,
    ) -> Any:
        self.calls.append((command, payload, sign))
        return SimpleNamespace(
            ret_code=0,
            extra="",
            payload=pb_varint(3, 0) + pb_bytes(4, b""),
        )


async def _engine(client: _FakeClient, tmp_path: Path) -> QrLoginEngine:
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = client
    engine._state["logged_in"] = True
    engine._state["uin"] = 12345

    async def resolve_uid(_client: Any, user_id: int) -> str:
        return "u_friend" if user_id == 20002 else ""

    engine._directory.resolve_uid = resolve_uid  # type: ignore[method-assign]
    return engine


async def test_peer_pin_group_encodes_unpin_request(tmp_path: Path) -> None:
    client = _FakeClient()
    engine = await _engine(client, tmp_path)
    result = await engine.send(
        "peer.pin",
        {"message_scene": "group", "peer_id": 456, "is_pinned": False},
    )
    assert result == {
        "message_scene": "group",
        "peer_id": 456,
        "is_pinned": False,
        "ok": True,
    }
    command, payload, sign = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x5d6_1"
    assert sign is False
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x5D6
    assert oidb.field_int(envelope, 2) == 1
    assert oidb.field_int(envelope, 12) == 0
    body = pb_fields(oidb.field_bytes(envelope, 4))
    assert oidb.field_int(body, 1) == 0
    assert oidb.field_int(body, 3) == 11
    target = pb_fields(oidb.field_bytes(body, 2))
    assert oidb.field_int(target, 2) == 456
    item = pb_fields(oidb.field_bytes(target, 400))
    assert oidb.field_int(item, 1) == 13569
    assert 2 in item
    assert oidb.field_bytes(item, 2) == b""


async def test_peer_pin_friend_requires_uid_and_stays_unsigned_by_default(
    tmp_path: Path,
) -> None:
    client = _FakeClient()
    engine = await _engine(client, tmp_path)
    result = await engine.send(
        "peer.pin",
        {
            "message_scene": "friend",
            "peer_id": 20002,
            "is_pinned": True,
            "timestamp": 1700000000,
        },
    )
    assert result["message_scene"] == "friend"
    assert result["peer_id"] == 20002
    assert result["is_pinned"] is True
    command, payload, sign = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x5d6_18"
    assert sign is False
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x5D6
    assert oidb.field_int(envelope, 2) == 18
    body = pb_fields(oidb.field_bytes(envelope, 4))
    assert oidb.field_int(body, 1) == 0
    assert oidb.field_int(body, 3) == 1
    target = pb_fields(oidb.field_bytes(body, 2))
    assert oidb.field_text(target, 1) == "u_friend"
    item = pb_fields(oidb.field_bytes(target, 400))
    assert oidb.field_int(item, 1) == 13578
    assert oidb.field_bytes(item, 2) == (1700000000).to_bytes(4, "big")


async def test_peer_pin_requires_friend_uid_mapping(tmp_path: Path) -> None:
    client = _FakeClient()
    engine = await _engine(client, tmp_path)
    with pytest.raises(MessageSendError, match="no UID mapping"):
        await engine.send(
            "peer.pin",
            {"message_scene": "friend", "peer_id": 99999, "is_pinned": True},
        )
    assert client.calls == []


async def test_peer_pin_rejects_unknown_scene(tmp_path: Path) -> None:
    client = _FakeClient()
    engine = await _engine(client, tmp_path)
    with pytest.raises(MessageSendError, match="message_scene"):
        await engine.send(
            "peer.pin",
            {"message_scene": "channel", "peer_id": 1, "is_pinned": True},
        )
