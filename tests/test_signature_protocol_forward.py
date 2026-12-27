"""Offline tests for signature-mode merged-forward retrieval."""

from __future__ import annotations

import gzip
import json
import zlib
from types import SimpleNamespace
from typing import Any

import pytest

from qsick.signature.protocol import oidb
from qsick.signature.protocol.forward import LONG_MSG_COMMAND, MessageForwarder
from qsick.signature.protocol.forward_send import ForwardSender, ForwardTarget
from qsick.signature.protocol.messaging import MessageLayer
from qsick.signature.protocol.errors import MessageSendError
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


class SequenceClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes]] = []
        self.uid = "u_self"

    async def call(self, command: str, payload: bytes, *, encrypt_type: str = "d2",
                   timeout: float | None = None) -> Any:
        self.calls.append((command, payload))
        return SimpleNamespace(
            ret_code=0,
            extra="",
            payload=pb_message(2, pb_string(3, f"res-{len(self.calls)}")),
        )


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


async def test_forward_upload_piggybacks_nested_nodes_and_lightapp_preview() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    sender = ForwardSender(layer)
    nodes = sender._parse_nodes({
        "messages": [{
            "type": "node",
            "data": {
                "user_id": 20002,
                "nickname": "Outer",
                "time": 1700000000,
                "source": "custom-source",
                "summary": "custom-summary",
                "prompt": "custom-prompt",
                "news": [{"text": "custom-news"}],
                "content": [{
                    "type": "node",
                    "data": {
                        "user_id": 20003,
                        "nickname": "Inner",
                        "time": 1700000001,
                        "content": [{
                            "type": "text",
                            "data": {"text": "leaf"},
                        }],
                    },
                }],
            },
        }],
    })
    assert nodes[0].inner_forward is not None
    assert len(nodes[0].inner_forward) == 1
    assert nodes[0].elements == []

    client = SequenceClient()
    await sender._upload(
        client,
        nodes=nodes,
        is_group=True,
        chat_id=123456,
        target_uid="",
    )
    assert len(client.calls) == 2

    def request_result(raw: bytes) -> dict[int, list[Any]]:
        request = pb_fields(raw)
        info = pb_fields(oidb.field_bytes(request, 2))
        return pb_fields(gzip.decompress(oidb.field_bytes(info, 4)))

    inner_result = request_result(client.calls[0][1])
    inner_actions = [
        pb_fields(action) for action in oidb.all_bytes(inner_result, 2)
    ]
    assert len(inner_actions) == 1
    assert oidb.field_text(inner_actions[0], 1) == "MultiMsg"

    outer_result = request_result(client.calls[1][1])
    actions = [
        pb_fields(action) for action in oidb.all_bytes(outer_result, 2)
    ]
    assert len(actions) == 2
    assert oidb.field_text(actions[0], 1) == "MultiMsg"
    command = oidb.field_text(actions[1], 1)
    assert command and command != "MultiMsg"
    piggyback_bodies = oidb.all_bytes(
        pb_fields(oidb.field_bytes(actions[1], 2)), 1
    )
    assert len(piggyback_bodies) == 1

    outer_bodies = oidb.all_bytes(
        pb_fields(oidb.field_bytes(actions[0], 2)), 1
    )
    assert len(outer_bodies) == 1
    node = pb_fields(outer_bodies[0])
    body = pb_fields(oidb.field_bytes(node, 3))
    rich = pb_fields(oidb.field_bytes(body, 1))
    elements = oidb.all_bytes(rich, 2)
    assert len(elements) == 1
    element = pb_fields(elements[0])
    card_payload = oidb.field_bytes(
        pb_fields(oidb.field_bytes(element, 51)), 1
    )
    assert card_payload[:1] == b"\x01"
    card = json.loads(zlib.decompress(card_payload[1:]).decode("utf-8"))
    assert card["app"] == "com.tencent.multimsg"
    detail = card["meta"]["detail"]
    assert detail["resid"] == "res-1"
    assert detail["uniseq"] == command
    assert json.loads(card["extra"])["filename"] == command
    assert detail["source"] == "custom-source"
    assert detail["summary"] == "custom-summary"
    assert card["prompt"] == "custom-prompt"
    assert detail["news"] == [{"text": "custom-news"}]


def test_forward_nesting_depth_is_bounded() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    sender = ForwardSender(layer)
    leaf = {
        "type": "node",
        "data": {
            "user_id": 20002,
            "content": [{"type": "text", "data": {"text": "leaf"}}],
        },
    }

    def wrap(inner: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "node",
            "data": {"user_id": 20002, "content": [inner]},
        }

    with pytest.raises(MessageSendError, match="forward nesting depth exceeds 3"):
        sender._parse_nodes({
            "messages": [wrap(wrap(wrap(leaf)))],
        })


async def test_forward_node_forward_element_builds_flat_card() -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    sender = ForwardSender(layer)
    nodes = sender._parse_nodes({
        "messages": [{
            "type": "node",
            "data": {
                "user_id": 20002,
                "content": [{
                    "type": "forward",
                    "data": {
                        "res_id": "nested-res",
                        "summary": "nested summary",
                        "count": 2,
                    },
                }],
            },
        }],
    })
    assert nodes[0].elements[0]["type"] == "forward"
    built = await sender._build_node_elements(
        SequenceClient(),
        nodes[0],
        is_group=True,
        chat_id=123456,
        target_uid="",
    )
    assert len(built) == 1
    rich_msg = pb_fields(oidb.field_bytes(pb_fields(built[0]), 12))
    payload = oidb.field_bytes(rich_msg, 1)
    assert oidb.field_int(rich_msg, 2) == 35
    xml = zlib.decompress(payload[1:]).decode("utf-8")
    assert 'm_resid="nested-res"' in xml
    assert 'tSum="2"' in xml


async def test_forward_expansion_converts_single_forward_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    sender = ForwardSender(layer)
    fetched: list[dict[str, Any]] = []

    async def fake_fetch(self, client, op, params=None):
        fetched.append(dict(params or {}))
        return {
            "message": [{
                "type": "node",
                "data": {
                    "user_id": 20003,
                    "nickname": "Inner",
                    "time": 1700000001,
                    "content": [{"type": "text", "data": {"text": "leaf"}}],
                },
            }]
        }

    monkeypatch.setattr(MessageForwarder, "send", fake_fetch)
    raw_nodes = [{
        "type": "node",
        "data": {
            "user_id": 20002,
            "nickname": "Outer",
            "time": 1700000000,
            "content": [{
                "type": "forward",
                "data": {"res_id": "inner-card"},
            }],
        },
    }]
    target = ForwardTarget(chat_type="group", chat_id=123456)
    expanded = await sender._expand_forward_nodes(
        None,
        raw_nodes,
        source_is_group=True,
        target=target,
        target_uid="",
        depth=0,
    )
    assert fetched == [{"res_id": "inner-card", "is_group": True}]
    assert expanded[0]["data"]["user_id"] == 20002
    inner = expanded[0]["data"]["content"]
    assert inner[0]["type"] == "node"
    assert inner[0]["data"]["content"] == [
        {"type": "text", "data": {"text": "leaf"}}
    ]
    nodes = sender._parse_nodes({"messages": expanded})
    assert nodes[0].inner_forward is not None
    assert len(nodes[0].inner_forward) == 1


async def test_forward_expansion_reuploads_mixed_forward_element(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    sender = ForwardSender(layer)
    uploaded: list[dict[str, Any]] = []

    async def fake_fetch(self, client, op, params=None):
        return {
            "message": [{
                "type": "node",
                "data": {
                    "user_id": 20003,
                    "nickname": "Inner",
                    "time": 1700000001,
                    "content": [{"type": "text", "data": {"text": "leaf"}}],
                },
            }]
        }

    async def fake_upload(self, client, *, nodes, is_group, chat_id, target_uid):
        uploaded.append({
            "nodes": nodes,
            "is_group": is_group,
            "chat_id": chat_id,
            "target_uid": target_uid,
        })
        return "new-mixed-res"

    monkeypatch.setattr(MessageForwarder, "send", fake_fetch)
    monkeypatch.setattr(ForwardSender, "_upload", fake_upload)
    raw_nodes = [{
        "type": "node",
        "data": {
            "user_id": 20002,
            "nickname": "Outer",
            "content": [
                {"type": "text", "data": {"text": "before"}},
                {"type": "forward", "data": {"res_id": "inner-card"}},
            ],
        },
    }]
    expanded = await sender._expand_forward_nodes(
        None,
        raw_nodes,
        source_is_group=True,
        target=ForwardTarget(chat_type="group", chat_id=123456),
        target_uid="",
        depth=0,
    )
    assert len(uploaded) == 1
    assert uploaded[0]["is_group"] is True
    assert uploaded[0]["chat_id"] == 123456
    assert uploaded[0]["nodes"][0].elements == [
        {"type": "text", "data": {"text": "leaf"}}
    ]
    elements = expanded[0]["data"]["content"]
    assert elements[0] == {"type": "text", "data": {"text": "before"}}
    assert elements[1]["type"] == "forward"
    assert elements[1]["data"]["res_id"] == "new-mixed-res"
    assert elements[1]["data"]["count"] == 1


async def test_forward_expansion_depth_is_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    sender = ForwardSender(layer)
    fetched: list[dict[str, Any]] = []

    async def fake_fetch(self, client, op, params=None):
        fetched.append(dict(params or {}))
        return {
            "message": [{
                "type": "node",
                "data": {
                    "user_id": 20003,
                    "content": [{
                        "type": "forward",
                        "data": {"res_id": f"next-{len(fetched)}"},
                    }],
                },
            }]
        }

    monkeypatch.setattr(MessageForwarder, "send", fake_fetch)
    raw_nodes = [{
        "type": "node",
        "data": {
            "user_id": 20002,
            "content": [{
                "type": "forward",
                "data": {"res_id": "card-1"},
            }],
        },
    }]
    with pytest.raises(MessageSendError, match="forward nesting depth exceeds 3"):
        await sender._expand_forward_nodes(
            None,
            raw_nodes,
            source_is_group=True,
            target=ForwardTarget(chat_type="group", chat_id=123456),
            target_uid="",
            depth=0,
        )
    assert len(fetched) == 2


class _StubMessageLayer:
    self_uin = SELF_UIN

    def __init__(self, record: Any) -> None:
        self.record = record
        self.sent: list[dict[str, Any]] = []

    def get(self, message_id: int) -> Any:
        return self.record if message_id == self.record.message_id else None

    async def send(self, client: Any, params: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(params)
        return {"message_id": 7001}


async def test_forward_group_single_msg_copies_cached_content() -> None:
    record = SimpleNamespace(
        message_id=42,
        elements=[{"type": "text", "data": {"text": "copied"}}],
    )
    layer = _StubMessageLayer(record)
    result = await ForwardSender(layer).send(
        None,
        "forward_group_single_msg",
        {"message_id": 42, "group_id": 123456},
    )
    assert result == {"message_id": 7001}
    assert layer.sent == [
        {
            "chat": {"type": "group", "id": 123456},
            "elements": [{"type": "text", "data": {"text": "copied"}}],
        }
    ]
    assert layer.sent[0]["elements"] is not record.elements


async def test_forward_group_single_msg_supports_private_target() -> None:
    record = SimpleNamespace(
        message_id=43,
        elements=[{"type": "text", "data": {"text": "copied"}}],
    )
    layer = _StubMessageLayer(record)
    result = await ForwardSender(layer).send(
        None,
        "forward_group_single_msg",
        {"message_id": 43, "user_id": 20002},
    )
    assert result == {"message_id": 7001}
    assert layer.sent[0]["chat"] == {"type": "private", "id": 20002}


async def test_forward_friend_single_msg_copies_cached_content() -> None:
    record = SimpleNamespace(
        message_id=48,
        elements=[{"type": "text", "data": {"text": "copied friend"}}],
    )
    layer = _StubMessageLayer(record)
    result = await ForwardSender(layer).send(
        None,
        "forward_friend_single_msg",
        {"message_id": 48, "user_id": 20002},
    )
    assert result == {"message_id": 7001}
    assert layer.sent[0]["chat"] == {"type": "private", "id": 20002}
    assert layer.sent[0]["elements"] == [
        {"type": "text", "data": {"text": "copied friend"}}
    ]


async def test_forward_group_single_msg_reuploads_nested_forward_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = SimpleNamespace(
        message_id=45,
        chat_type="group",
        elements=[{"type": "forward", "data": {"res_id": "old-res"}}],
    )
    layer = _StubMessageLayer(record)
    fetched: list[tuple[str, dict[str, Any]]] = []
    uploaded: list[dict[str, Any]] = []

    async def fake_fetch(self, client, op, params=None):
        fetched.append((op, dict(params or {})))
        return {
            "message": [{
                "type": "node",
                "data": {
                    "user_id": 20002,
                    "nickname": "Nick",
                    "time": 1700000000,
                    "content": [{"type": "text", "data": {"text": "inner"}}],
                },
            }]
        }

    async def fake_upload(self, client, *, nodes, is_group, chat_id, target_uid):
        uploaded.append({
            "nodes": nodes,
            "is_group": is_group,
            "chat_id": chat_id,
            "target_uid": target_uid,
        })
        return "new-res"

    monkeypatch.setattr(MessageForwarder, "send", fake_fetch)
    monkeypatch.setattr(ForwardSender, "_upload", fake_upload)
    result = await ForwardSender(layer).send(
        None,
        "forward_group_single_msg",
        {"message_id": 45, "group_id": 123456},
    )
    assert result == {"message_id": 7001}
    assert fetched == [
        ("forward.get.by_resid", {"res_id": "old-res", "is_group": True}),
    ]
    assert len(uploaded) == 1
    assert uploaded[0]["is_group"] is True
    assert uploaded[0]["chat_id"] == 123456
    assert uploaded[0]["target_uid"] == ""
    assert len(uploaded[0]["nodes"]) == 1
    sent = layer.sent[0]["elements"][0]
    assert sent["type"] == "forward"
    assert sent["data"]["res_id"] == "new-res"
    assert sent["data"]["count"] == 1
    assert record.elements == [{"type": "forward", "data": {"res_id": "old-res"}}]


async def test_forward_group_single_msg_requires_cached_source() -> None:
    layer = _StubMessageLayer(SimpleNamespace(message_id=44, elements=[]))
    with pytest.raises(MessageSendError, match="not in the signature message cache"):
        await ForwardSender(layer).send(
            None,
            "forward_group_single_msg",
            {"message_id": 404, "group_id": 123456},
        )


async def test_forward_group_single_msg_uses_action_store_fallback() -> None:
    layer = _StubMessageLayer(SimpleNamespace(message_id=99, elements=[]))
    result = await ForwardSender(layer).send(
        None,
        "forward_group_single_msg",
        {
            "message_id": 46,
            "group_id": 123456,
            "_source_elements": [
                {"type": "text", "data": {"text": "from the host store"}},
            ],
            "_source_chat_type": "group",
        },
    )
    assert result == {"message_id": 7001}
    assert layer.sent == [
        {
            "chat": {"type": "group", "id": 123456},
            "elements": [
                {"type": "text", "data": {"text": "from the host store"}},
            ],
        }
    ]
