"""Offline tests for signature-mode merged-forward retrieval."""

from __future__ import annotations

import gzip
from types import SimpleNamespace
from typing import Any

from qsick.signature.protocol import oidb
from qsick.signature.protocol.forward import LONG_MSG_COMMAND, MessageForwarder
from qsick.signature.protocol.messaging import MessageLayer
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.sso import AppProfile

SELF_UIN = 10000


def _group_common() -> bytes:
    routing = (
        pb_varint(1, 20002)
        + pb_string(2, "u_sender")
        + pb_message(
            8,
            pb_varint(1, 123456)
            + pb_string(4, "Card")
            + pb_string(7, "Group"),
        )
    )
    content = (
        pb_varint(1, 82)
        + pb_varint(4, 7)
        + pb_varint(5, 9)
        + pb_varint(6, 1700000000)
        + pb_varint(11, 0)
        + pb_varint(12, 111)
    )
    element = pb_message(1, pb_string(1, "hello"))
    body = pb_message(1, pb_message(2, element))
    return pb_message(1, routing) + pb_message(2, content) + pb_message(3, body)


def _long_msg_response() -> bytes:
    msg_body = _group_common()
    action_data = pb_message(1, msg_body)
    action = pb_string(1, "MultiMsg") + pb_message(2, action_data)
    result = pb_message(2, action)
    compressed = gzip.compress(result)
    result_wrapper = pb_string(3, "res-id") + pb_bytes(4, compressed)
    return pb_message(1, result_wrapper)


def _forward_node_common() -> bytes:
    routing = (
        pb_varint(1, 20002)
        + pb_string(2, "u_forward")
        + pb_varint(5, SELF_UIN)
        + pb_message(7, pb_string(6, "ForwardSender"))
    )
    content = (
        pb_varint(1, 9)
        + pb_varint(2, 4)
        + pb_varint(4, 7)
        + pb_varint(5, 9)
        + pb_varint(6, 1700000000)
        + pb_varint(11, 3)
        + pb_varint(12, 222)
    )
    element = pb_message(1, pb_string(1, "forwarded text"))
    body = pb_message(1, pb_message(2, element))
    return pb_message(1, routing) + pb_message(2, content) + pb_message(3, body)


def _long_msg_response_for(msg_body: bytes) -> bytes:
    action_data = pb_message(1, msg_body)
    action = pb_string(1, "MultiMsg") + pb_message(2, action_data)
    result = pb_message(2, action)
    compressed = gzip.compress(result)
    result_wrapper = pb_string(3, "res-id") + pb_bytes(4, compressed)
    return pb_message(1, result_wrapper)


class FakeClient:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.calls: list[tuple[str, bytes]] = []
        self.uid = "u_self"

    async def call(self, command: str, payload: bytes, *, encrypt_type: str = "d2",
                   timeout: float | None = None) -> Any:
        self.calls.append((command, payload))
        return SimpleNamespace(ret_code=0, extra="", payload=self.payload)


async def test_forward_get_by_resid_decodes_long_msg() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    client = FakeClient(_long_msg_response())
    result = await MessageForwarder(layer).send(
        client, "forward.get.by_resid", {"res_id": "res-id"},
    )
    nodes = result["message"]
    assert len(nodes) == 1
    node = nodes[0]["data"]
    assert node["user_id"] == 20002
    assert node["nickname"] == "Card"
    assert node["time"] == 1700000000
    assert node["content"][0]["type"] == "text"
    assert node["content"][0]["data"]["text"] == "hello"
    assert client.calls[0][0] == LONG_MSG_COMMAND
    request = pb_fields(client.calls[0][1])
    info = pb_fields(oidb.field_bytes(request, 1))
    uid = pb_fields(oidb.field_bytes(info, 1))
    assert oidb.field_text(uid, 2) == "u_self"
    assert oidb.field_text(info, 2) == "res-id"
    assert oidb.field_int(info, 3) == 1
    settings = pb_fields(oidb.field_bytes(request, 15))
    assert oidb.field_int(settings, 1) == 2


async def test_forward_get_uses_requested_action() -> None:
    msg_body = _group_common()
    action_data = pb_message(1, msg_body)
    multi = pb_string(1, "MultiMsg") + pb_message(2, action_data)
    inner = pb_string(1, "Inner") + pb_message(2, action_data)
    compressed = gzip.compress(pb_message(2, multi) + pb_message(2, inner))
    payload = pb_message(1, pb_string(3, "outer") + pb_bytes(4, compressed))
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    result = await MessageForwarder(layer).send(
        FakeClient(payload), "forward.get", {"res_id": "outer:Inner", "chat": {"type": "group"}},
    )
    assert result["message"]


async def test_forward_get_accepts_forward_fake_private_nodes() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    result = await MessageForwarder(layer).send(
        FakeClient(_long_msg_response_for(_forward_node_common())),
        "forward.get.by_resid",
        {"res_id": "res-id"},
    )
    assert len(result["message"]) == 1
    node = result["message"][0]["data"]
    assert node["user_id"] == 20002
    assert node["nickname"] == "ForwardSender"
    assert node["time"] == 1700000000
    assert node["message_seq"] == 9
    assert node["content"] == [
        {"type": "text", "data": {"text": "forwarded text"}}
    ]
