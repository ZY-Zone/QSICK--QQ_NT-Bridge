"""Offline tests for signature voice-to-text (pttTrans + Event 0x210/61)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qsick.signature.protocol import MSG_PUSH_COMMAND, MessageSendError
from qsick.signature.protocol import oidb
from qsick.signature.protocol.engine import QrLoginEngine
from qsick.signature.protocol.messaging import CachedMessage, MessageLayer
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.ptt_trans import (
    PTT_TRANS_C2C_COMMAND,
    PTT_TRANS_GROUP_COMMAND,
    build_ptt_trans_request,
)
from qsick.signature.protocol.sso import AppProfile

SELF_UIN = 12345
FRIEND_UIN = 20002
GROUP_ID = 30001
VOICE_ID = 7001
NATIVE_MSG_ID = 7
VOICE_UUID = "voice-uuid"
VOICE_MD5 = "00112233445566778899aabbccddeeff"


def _ack(*, is_group: bool = False, text: str = "", err_code: int = 0) -> bytes:
    result = pb_varint(1, NATIVE_MSG_ID) + pb_varint(2, err_code & 0xFFFFFFFF)
    if text:
        result += pb_string(9 if is_group else 8, text)
    return pb_varint(1, 1 if is_group else 2) + pb_message(
        2 if is_group else 3, result
    )


def _ptt_push(
    *,
    msg_id: int = NATIVE_MSG_ID,
    text: bytes = b"",
    offset: int = 0,
    total_len: int = 0,
    chunk_len: int = 0,
    seq: int = 0,
) -> bytes:
    item = pb_varint(1, msg_id)
    if seq:
        item += pb_varint(5, seq)
    if total_len:
        item += pb_varint(4, total_len)
    if offset:
        item += pb_varint(6, offset)
    if chunk_len:
        item += pb_varint(7, chunk_len)
    if text:
        item += pb_bytes(8, text)
    content = pb_varint(1, 1) + pb_message(2, item)
    body = pb_message(2, content)
    common = (
        pb_message(2, pb_varint(1, 528) + pb_varint(2, 61))
        + pb_message(3, body)
    )
    return pb_message(1, common)


class _PttClient:
    connected = True
    uin = SELF_UIN

    def __init__(self, ack_payload: bytes, on_call: Any = None) -> None:
        self.ack_payload = ack_payload
        self.on_call = on_call
        self.calls: list[tuple[str, bytes, str, bool]] = []

    async def call(
        self,
        command: str,
        payload: bytes,
        *,
        encrypt_type: str = "d2",
        timeout: float | None = None,
        sign: bool = True,
    ) -> Any:
        self.calls.append((command, payload, encrypt_type, sign))
        if self.on_call is not None:
            self.on_call()
        return SimpleNamespace(ret_code=0, extra="", payload=self.ack_payload)


def _voice_message(
    *,
    chat_type: str = "private",
    native_msg_id: int = NATIVE_MSG_ID,
    include_record: bool = True,
    random: int = 123,
) -> CachedMessage:
    elements = [{
        "type": "record",
        "data": {
            "file_id": VOICE_UUID,
            "file_size": 2686,
            "md5": VOICE_MD5,
            "duration": 8,
            "voice_format": 1,
        },
    }] if include_record else [{"type": "text", "data": {"text": "hi"}}]
    return CachedMessage(
        message_id=VOICE_ID,
        seq=53,
        time=1700000000,
        chat_type=chat_type,
        chat_id=GROUP_ID if chat_type == "group" else FRIEND_UIN,
        sender_uin=FRIEND_UIN,
        sender_uid="u_friend",
        sender_nickname="Friend",
        sender_card="",
        sender_role="member",
        elements=elements,
        account=str(SELF_UIN),
        random=random,
        native_msg_id=native_msg_id,
    )


def _layer(
    message: CachedMessage | None = None,
    events: list[dict[str, Any]] | None = None,
) -> MessageLayer:
    layer = MessageLayer(
        AppProfile.for_platform("linux"),
        (events if events is not None else []).append,
    )
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    if message is not None:
        layer.records[message.message_id] = message
    return layer


def test_build_ptt_trans_request_encodes_group_and_c2c_fields() -> None:
    group = pb_fields(build_ptt_trans_request(
        is_group=True,
        msg_id=NATIVE_MSG_ID,
        sender_uin=FRIEND_UIN,
        peer_uin=GROUP_ID,
        uuid=VOICE_UUID,
        md5=VOICE_MD5.upper(),
        duration=8,
        size=2686,
        voice_format=1,
    ))
    assert oidb.field_int(group, 1) == 1
    assert oidb.field_int(group, 5) == 1
    assert oidb.field_int(group, 6) == 1
    assert oidb.field_int(group, 10) == 0
    item = pb_fields(oidb.field_bytes(group, 2))
    assert oidb.field_int(item, 1) == NATIVE_MSG_ID
    assert oidb.field_int(item, 2) == FRIEND_UIN
    assert oidb.field_int(item, 3) == GROUP_ID
    assert oidb.field_text(item, 5) == VOICE_MD5
    assert oidb.field_text(item, 9) == VOICE_UUID

    c2c = pb_fields(build_ptt_trans_request(
        is_group=False,
        msg_id=NATIVE_MSG_ID,
        sender_uin=FRIEND_UIN,
        peer_uin=SELF_UIN,
        uuid=VOICE_UUID,
        md5=VOICE_MD5,
        duration=8,
        size=2686,
        voice_format=1,
    ))
    assert oidb.field_int(c2c, 1) == 2
    item = pb_fields(oidb.field_bytes(c2c, 3))
    assert oidb.field_int(item, 1) == NATIVE_MSG_ID
    assert oidb.field_int(item, 2) == FRIEND_UIN
    assert oidb.field_int(item, 3) == SELF_UIN
    assert oidb.field_text(item, 4) == VOICE_UUID
    assert oidb.field_text(item, 9) == VOICE_MD5


async def test_fetch_ptt_text_awaits_push_and_reassembles_utf8_chunks() -> None:
    layer = _layer(_voice_message())

    def deliver() -> None:
        first = _ptt_push(
            text=b"\xe4\xbd", offset=0, total_len=6, chunk_len=2, seq=0,
        )
        second = _ptt_push(
            text=b"\xa0\xe5\xa5\xbd", offset=2, total_len=6, chunk_len=4, seq=1,
        )
        assert layer.handle_push(
            SimpleNamespace(command=MSG_PUSH_COMMAND, payload=first)
        )
        assert layer.handle_push(
            SimpleNamespace(command=MSG_PUSH_COMMAND, payload=second)
        )

    client = _PttClient(_ack(), deliver)
    result = await layer.fetch_ptt_text(client, {"message_id": VOICE_ID})
    assert result == {"message_id": str(VOICE_ID), "text": "你好"}
    assert layer._ptt_waiters == {}
    command, body, encrypt_type, sign = client.calls[0]
    assert command == PTT_TRANS_C2C_COMMAND
    assert encrypt_type == "d2"
    assert sign is False
    fields = pb_fields(body)
    assert oidb.field_int(fields, 1) == 2
    item = pb_fields(oidb.field_bytes(fields, 3))
    assert oidb.field_int(item, 1) == NATIVE_MSG_ID
    assert oidb.field_int(item, 2) == FRIEND_UIN
    assert oidb.field_int(item, 3) == SELF_UIN
    assert oidb.field_int(item, 5) == 8
    assert oidb.field_int(item, 6) == 2686
    assert oidb.field_int(item, 7) == 1


async def test_fetch_ptt_text_accepts_inline_ack_text() -> None:
    layer = _layer(_voice_message())
    client = _PttClient(_ack(text="already transcribed"))
    result = await layer.fetch_ptt_text(client, {"message_id": VOICE_ID})
    assert result["text"] == "already transcribed"
    assert layer._ptt_waiters == {}


async def test_fetch_ptt_text_group_uses_group_command_and_inline_result() -> None:
    layer = _layer(_voice_message(chat_type="group"))
    client = _PttClient(_ack(is_group=True, text="group text"))
    result = await layer.fetch_ptt_text(client, {"message_id": VOICE_ID})
    assert result == {"message_id": str(VOICE_ID), "text": "group text"}
    command, body, _encrypt_type, sign = client.calls[0]
    assert command == PTT_TRANS_GROUP_COMMAND
    assert sign is False
    fields = pb_fields(body)
    assert oidb.field_int(fields, 1) == 1
    item = pb_fields(oidb.field_bytes(fields, 2))
    assert oidb.field_int(item, 1) == NATIVE_MSG_ID
    assert oidb.field_int(item, 2) == FRIEND_UIN
    assert oidb.field_int(item, 3) == GROUP_ID
    assert oidb.field_text(item, 5) == VOICE_MD5
    assert oidb.field_text(item, 9) == VOICE_UUID


async def test_fetch_ptt_text_raises_for_ack_error_and_cleans_waiter() -> None:
    layer = _layer(_voice_message())
    client = _PttClient(_ack(err_code=9))
    with pytest.raises(MessageSendError) as caught:
        await layer.fetch_ptt_text(client, {"message_id": VOICE_ID})
    assert caught.value.code == 9
    assert layer._ptt_waiters == {}


async def test_fetch_ptt_text_times_out_without_push() -> None:
    layer = _layer(_voice_message())
    client = _PttClient(_ack())
    with pytest.raises(MessageSendError, match="超时"):
        await layer.fetch_ptt_text(
            client, {"message_id": VOICE_ID}, timeout=0.02,
        )
    assert layer._ptt_waiters == {}


async def test_fetch_ptt_text_requires_cached_voice_and_native_id() -> None:
    client = _PttClient(_ack())
    layer = _layer()
    with pytest.raises(MessageSendError, match="先见过"):
        await layer.fetch_ptt_text(client, {"message_id": VOICE_ID})

    layer = _layer(_voice_message(include_record=False))
    with pytest.raises(MessageSendError, match="没有语音"):
        await layer.fetch_ptt_text(client, {"message_id": VOICE_ID})

    layer = _layer(_voice_message(native_msg_id=0, random=0))
    with pytest.raises(MessageSendError, match="原生 msgId"):
        await layer.fetch_ptt_text(client, {"message_id": VOICE_ID})
    assert client.calls == []


async def test_engine_fetch_ptt_text_dispatches_c2c(tmp_path: Path) -> None:
    client = _PttClient(_ack(text="engine"))
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = client
    engine._state["logged_in"] = True
    engine._messages.bind_identity(SELF_UIN, "u_self", "Self")
    engine._messages.records[VOICE_ID] = _voice_message()
    result = await engine.send("fetch_ptt_text", {"message_id": VOICE_ID})
    assert result == {"message_id": str(VOICE_ID), "text": "engine"}
    assert client.calls[0][0] == PTT_TRANS_C2C_COMMAND
    assert client.calls[0][3] is False


def test_ptt_push_is_consumed_not_forwarded_as_unknown_olpush() -> None:
    events: list[dict[str, Any]] = []
    layer = _layer(events=events)
    payload = _ptt_push(text=b"hello")
    assert layer.handle_push(
        SimpleNamespace(command=MSG_PUSH_COMMAND, payload=payload)
    )
    assert events == []
