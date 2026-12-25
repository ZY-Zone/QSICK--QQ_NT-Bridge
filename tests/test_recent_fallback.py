"""Fallback recent-contact lists for transports without a native snapshot."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from qsick.onebot.actions.extended.get_recent_contact_list import (
    GetRecentContactListAction,
)
from qsick.onebot.actions.friend.get_recent_contact import GetRecentContactAction
from qsick.onebot.recent_fallback import build_recent_contacts
from qsick.protocol.message import Message


def _message(
    message_id: int, chat_type: str, chat_id: int, *, time: int,
    sender_uin: int, sender_name: str = "", sender_uid: str = "",
    card: str = "", chat_name: str = "", account: str = "123",
) -> Message:
    return Message(
        message_id=message_id,
        seq=message_id,
        time=time,
        chat_type=chat_type,
        chat_id=chat_id,
        sender_uin=sender_uin,
        sender_name=sender_name,
        sender_uid=sender_uid,
        card=card,
        chat_name=chat_name,
        account=account,
    )


class FakeStore:
    def __init__(self, messages: list[Message]) -> None:
        self.messages = messages

    def recent(self, limit: int = 50, *, account: str = "") -> list[Message]:
        return list(self.messages[-limit:])


class UnsupportedCtx:
    def __init__(self, op: str, store: FakeStore) -> None:
        self.account = "123"
        self.runtime = None
        self.store = store
        self.op = op
        self.calls: list[str] = []

    async def call(self, op: str, params: dict[str, Any], *, timeout: float | None = None) -> Any:
        self.calls.append(op)
        return SimpleNamespace(
            ok=False,
            message=f"MessageSendError: signature transport does not implement {self.op}",
            data=None,
        )


async def test_build_recent_contacts_merges_and_sorts_conversations() -> None:
    store = FakeStore([
        _message(1, "private", 20002, time=100, sender_uin=20002,
                 sender_name="Peer", sender_uid="u_peer"),
        _message(2, "private", 20002, time=200, sender_uin=123,
                 sender_name="Self"),
        _message(3, "group", 30003, time=150, sender_uin=40004,
                 sender_name="Member", chat_name="Group Name"),
        _message(4, "group", 30003, time=300, sender_uin=40005,
                 sender_name="Other"),
        _message(5, "private", 20002, time=400, sender_uin=999,
                 sender_name="Other Account", account="999"),
    ])
    ctx = SimpleNamespace(account="123", store=store, runtime=None)
    rows = await build_recent_contacts(ctx, 10)
    assert [row["peer_uin"] for row in rows] == ["30003", "20002"]
    group, private = rows
    assert group["chat_type"] == "group"
    assert group["nickname"] == "Group Name"
    assert group["last_time"] == 300
    assert group["last_message_id"] == "4"
    assert group["is_top"] is False
    assert private["chat_type"] == "private"
    assert private["nickname"] == "Peer"
    assert private["peer_uid"] == "u_peer"
    assert private["last_time"] == 200
    assert private["last_message_id"] == "2"


async def test_recent_contact_action_falls_back_when_transport_lacks_op() -> None:
    store = FakeStore([
        _message(7, "private", 20002, time=100, sender_uin=20002,
                 sender_name="Peer", sender_uid="u_peer"),
    ])
    ctx = UnsupportedCtx("recent.contacts", store)
    result = await GetRecentContactAction().run(ctx, count=5)
    assert ctx.calls == ["recent.contacts"]
    assert result[0]["peer_uin"] == "20002"
    assert result[0]["nickname"] == "Peer"


async def test_recent_contact_list_action_falls_back_when_transport_lacks_op() -> None:
    store = FakeStore([
        _message(8, "group", 30003, time=100, sender_uin=40004,
                 sender_name="Member", chat_name="Group"),
    ])
    ctx = UnsupportedCtx("recent.list", store)
    result = await GetRecentContactListAction().run(ctx, count=5)
    assert ctx.calls == ["recent.list"]
    assert result == [{
        "chat_type": "group",
        "peer_uid": "",
        "peer_uin": "30003",
        "nickname": "Group",
        "card": "",
        "remark": "",
        "last_message_id": "8",
        "last_time": 100,
        "is_top": False,
    }]
