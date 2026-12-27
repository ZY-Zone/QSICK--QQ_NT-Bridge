"""Offline tests for signature-mode server history."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from qsick.signature.protocol import oidb
from qsick.signature.protocol.directory import Directory
from qsick.signature.protocol.history import (
    GROUP_HISTORY_COMMAND,
    PRIVATE_HISTORY_COMMAND,
    ROAM_HISTORY_COMMAND,
    MessageHistory,
)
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
PEER_UIN = 20002
GROUP_ID = 30003


def _elem_text(text: str) -> bytes:
    return pb_message(1, pb_string(1, text))


def _common_message(
    *,
    group: bool,
    from_uin: int,
    from_uid: str,
    msg_uid: int,
    seq: int,
    nt_seq: int,
    text: str,
    chat_id: int,
    time: int = 1700000000,
) -> bytes:
    if group:
        routing = (
            pb_varint(1, from_uin)
            + pb_string(2, from_uid)
            + pb_message(
                8,
                pb_varint(1, chat_id)
                + pb_varint(2, 2)
                + pb_string(7, "Group"),
            )
        )
    else:
        routing = (
            pb_varint(1, from_uin)
            + pb_string(2, from_uid)
            + pb_varint(5, chat_id)
            + pb_message(7, pb_string(6, "Peer"))
        )
    content = (
        pb_varint(1, 82 if group else 166)
        + pb_varint(4, 7)
        + pb_varint(5, seq)
        + pb_varint(6, time)
        + pb_varint(11, nt_seq)
        + pb_varint(12, msg_uid)
    )
    body = pb_message(
        1,
        pb_message(2, _elem_text(text))
        + pb_message(2, pb_message(16, pb_string(1, "MemberName"))),
    )
    return pb_message(1, routing) + pb_message(2, content) + pb_message(3, body)


def _group_reply(*messages: bytes) -> bytes:
    body = pb_varint(1, 0) + b"".join(pb_message(6, item) for item in messages)
    return pb_message(1, 0) + pb_message(3, body)


def _c2c_reply(*messages: bytes) -> bytes:
    return pb_message(1, 0) + b"".join(pb_message(7, item) for item in messages)


def _group_list_reply(latest_seq: int) -> bytes:
    info = pb_varint(3, 500) + pb_varint(4, 2) + pb_string(5, "Group")
    custom = pb_varint(5, latest_seq)
    group = pb_varint(3, GROUP_ID) + pb_message(4, info) + pb_message(5, custom)
    body = pb_message(2, group)
    envelope = (
        pb_varint(1, 0xFE5)
        + pb_varint(2, 2)
        + pb_varint(3, 0)
        + pb_message(4, body)
        + pb_varint(12, 0)
    )
    return envelope


class FakeClient:
    def __init__(self, *responses: bytes) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, bytes]] = []

    async def call(self, command: str, payload: bytes, *, encrypt_type: str = "d2",
                   timeout: float | None = None) -> Any:
        self.calls.append((command, payload))
        return SimpleNamespace(ret_code=0, extra="", payload=self.responses.pop(0))


def _layer() -> MessageLayer:
    layer = MessageLayer(AppProfile.for_platform("linux"), lambda _event: None)
    layer.bind_identity(SELF_UIN, "u_self", "Self")
    return layer


async def test_group_history_anchored_and_reverse_order() -> None:
    client = FakeClient(_group_reply(
        _common_message(
            group=True, from_uin=PEER_UIN, from_uid="u_peer", msg_uid=111,
            seq=100, nt_seq=0, text="older", chat_id=GROUP_ID,
        ),
        _common_message(
            group=True, from_uin=PEER_UIN, from_uid="u_peer", msg_uid=112,
            seq=101, nt_seq=0, text="newer", chat_id=GROUP_ID,
        ),
    ))
    directory = Directory(AppProfile.for_platform("linux"))
    history = MessageHistory(_layer(), directory)
    result = await history.send(client, "history.group", {
        "group_id": GROUP_ID, "message_seq": 101, "count": 2, "reverse_order": True,
    })
    payloads = result["messages"]
    assert [item["seq"] for item in payloads] == [101, 100]
    assert payloads[0]["chat"] == {"type": "group", "id": GROUP_ID, "name": "Group"}
    assert payloads[0]["sender"]["nickname"] == "MemberName"
    command, payload = client.calls[0]
    assert command == GROUP_HISTORY_COMMAND
    root = pb_fields(payload)
    info = pb_fields(oidb.field_bytes(root, 1))
    assert oidb.field_int(info, 1) == GROUP_ID
    assert oidb.field_int(info, 2) == 72
    assert oidb.field_int(info, 3) == 101
    assert oidb.field_int(root, 2) == 1


async def test_group_history_latest_uses_group_sequence() -> None:
    latest = _common_message(
        group=True, from_uin=PEER_UIN, from_uid="u_peer", msg_uid=121,
        seq=200, nt_seq=0, text="latest", chat_id=GROUP_ID,
    )
    client = FakeClient(
        _group_list_reply(200),
        _group_reply(latest),
    )
    history = MessageHistory(_layer(), Directory(AppProfile.for_platform("linux")))
    result = await history.send(client, "history.group", {"group_id": GROUP_ID, "count": 1})
    assert [item["seq"] for item in result["messages"]] == [200]
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0xfe5_2"
    req = pb_fields(oidb.field_bytes(pb_fields(client.calls[1][1]), 1))
    assert oidb.field_int(req, 2) == 171
    assert oidb.field_int(req, 3) == 200


async def test_group_history_latest_prefers_local_newer_sequence_over_cached_info() -> None:
    latest = _common_message(
        group=True, from_uin=PEER_UIN, from_uid="u_peer", msg_uid=122,
        seq=205, nt_seq=0, text="local-latest", chat_id=GROUP_ID,
    )
    layer = _layer()
    parsed = layer.parse_common_message(latest)
    assert parsed is not None
    layer.remember_history([parsed])
    directory = Directory(AppProfile.for_platform("linux"))
    await directory.send(FakeClient(_group_list_reply(100)), "group.list", {})
    # Both the cached and the fresh group listing still report 100.
    client = FakeClient(
        _group_list_reply(100),
        _group_reply(latest),
    )
    history = MessageHistory(layer, directory)
    result = await history.send(client, "history.group", {"group_id": GROUP_ID, "count": 1})
    assert [item["seq"] for item in result["messages"]] == [205]
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0xfe5_2"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[1][1]), 1))
    assert oidb.field_int(request, 2) == 176
    assert oidb.field_int(request, 3) == 205


async def test_private_history_latest_uses_roam() -> None:
    messages = (
        _common_message(
            group=False, from_uin=PEER_UIN, from_uid="u_peer", msg_uid=201,
            seq=301, nt_seq=401, text="one", chat_id=PEER_UIN,
        ),
        _common_message(
            group=False, from_uin=SELF_UIN, from_uid="u_self", msg_uid=202,
            seq=302, nt_seq=402, text="two", chat_id=PEER_UIN,
        ),
    )
    client = FakeClient(_c2c_reply(*messages))
    layer = _layer()
    directory = Directory(
        AppProfile.for_platform("linux"), uid_lookup=lambda uin: "u_peer" if uin == PEER_UIN else "",
    )
    history = MessageHistory(layer, directory)
    result = await history.send(client, "history.private", {"user_id": PEER_UIN, "count": 2})
    assert [item["seq"] for item in result["messages"]] == [301, 302]
    assert result["messages"][1]["sender"]["uin"] == SELF_UIN
    assert client.calls[0][0] == ROAM_HISTORY_COMMAND
    request = pb_fields(client.calls[0][1])
    assert oidb.field_text(request, 1) == "u_peer"
    assert oidb.field_int(request, 4) == 2
    assert oidb.field_int(request, 5) == 1
    assert layer.private_nt_sequence(PEER_UIN, 301) == 401


async def test_private_history_anchor_uses_nt_sequence() -> None:
    anchor = _common_message(
        group=False, from_uin=PEER_UIN, from_uid="u_peer", msg_uid=301,
        seq=555, nt_seq=777, text="anchor", chat_id=PEER_UIN,
    )
    layer = _layer()
    parsed = layer.parse_common_message(anchor)
    assert parsed is not None
    layer.remember_history([parsed])
    reply = _c2c_reply(
        _common_message(
            group=False, from_uin=PEER_UIN, from_uid="u_peer", msg_uid=302,
            seq=556, nt_seq=770, text="history", chat_id=PEER_UIN,
        ),
    )
    client = FakeClient(reply)
    directory = Directory(
        AppProfile.for_platform("linux"), uid_lookup=lambda uin: "u_peer",
    )
    history = MessageHistory(layer, directory)
    result = await history.send(client, "history.private", {
        "user_id": PEER_UIN, "message_seq": 555, "count": 1,
    })
    assert [item["seq"] for item in result["messages"]] == [556]
    assert client.calls[0][0] == PRIVATE_HISTORY_COMMAND
    request = pb_fields(client.calls[0][1])
    assert oidb.field_text(request, 2) == "u_peer"
    assert oidb.field_int(request, 3) == 748
    assert oidb.field_int(request, 4) == 777
