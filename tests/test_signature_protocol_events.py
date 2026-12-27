"""Offline tests for signature events derived from canonical messages."""

from __future__ import annotations

from typing import Any

import pytest

from qsick.signature.protocol.messaging import CachedMessage, MessageLayer
from qsick.signature.protocol.sso import AppProfile

SELF_UIN = 12345
FRIEND_UIN = 20002
GROUP_ID = 30001


def _message(
    *,
    chat_type: str = "group",
    file_name: str = "report.zip",
    include_file: bool = True,
    bus_id: int | None = None,
) -> CachedMessage:
    elements: list[dict[str, Any]] = []
    if include_file:
        data: dict[str, Any] = {
            "file_id": "file-uuid",
            "file_name": file_name,
            "file_size": 1234,
        }
        if bus_id is not None:
            data["bus_id"] = bus_id
        elements.append({"type": "file", "data": data})
    else:
        elements.append({"type": "text", "data": {"text": "hi"}})
    return CachedMessage(
        message_id=7001,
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
    )


def _layer(events: list[dict[str, Any]]) -> MessageLayer:
    layer = MessageLayer(AppProfile.for_platform("linux"), events.append)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    return layer


@pytest.mark.parametrize("command", ["message.group", "message.sent"])
def test_group_file_message_emits_group_upload_notice(command: str) -> None:
    events: list[dict[str, Any]] = []
    layer = _layer(events)
    layer._emit_message(command, _message())
    assert [event["qsick_cmd"] for event in events] == [
        command,
        "notice.group_upload",
    ]
    assert events[1]["payload"] == {
        "group_id": GROUP_ID,
        "user_id": FRIEND_UIN,
        "file": {
            "id": "file-uuid",
            "name": "report.zip",
            "size": 1234,
            "busid": 102,
        },
    }


def test_group_upload_notice_honours_explicit_bus_id() -> None:
    events: list[dict[str, Any]] = []
    layer = _layer(events)
    layer._emit_message("message.group", _message(bus_id=7))
    assert events[1]["payload"]["file"]["busid"] == 7


def test_private_file_message_does_not_emit_group_upload() -> None:
    events: list[dict[str, Any]] = []
    layer = _layer(events)
    layer._emit_message("message.private", _message(chat_type="private"))
    assert [event["qsick_cmd"] for event in events] == ["message.private"]


def test_group_file_without_a_name_does_not_emit_group_upload() -> None:
    events: list[dict[str, Any]] = []
    layer = _layer(events)
    layer._emit_message("message.group", _message(file_name=""))
    assert [event["qsick_cmd"] for event in events] == ["message.group"]


def test_history_remembering_does_not_emit_group_upload() -> None:
    events: list[dict[str, Any]] = []
    layer = _layer(events)
    layer.remember_history([_message()])
    assert events == []
