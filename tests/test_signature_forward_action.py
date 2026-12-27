"""Action-layer fallback for forwarding sources absent from the signature cache."""

from __future__ import annotations

from types import SimpleNamespace

from qsick.onebot.actions import forward_source
from qsick.onebot.actions.extended import forward_group_single_msg as module
from qsick.onebot.actions.friend import forward_friend_single_msg as friend_module


class _Element:
    def to_dict(self) -> dict:
        return {"type": "text", "data": {"text": "from the host store"}}


def _context(transport_name: str, *, signature_account: str = "") -> SimpleNamespace:
    signature = None
    if signature_account:
        signature = SimpleNamespace(
            status=lambda: {"account": {"uin": signature_account}},
        )
    runtime = SimpleNamespace(signature=signature) if signature is not None else None
    return SimpleNamespace(
        transport=SimpleNamespace(name=transport_name),
        runtime=runtime,
        self_id=10001,
    )


async def test_action_adds_host_store_source_for_signature_account(monkeypatch) -> None:
    stored = SimpleNamespace(
        chat_type="group",
        elements=[_Element()],
    )
    calls: list[tuple[str, dict]] = []
    ctx = _context("signature")

    async def fake_call(context, op, params, label):
        calls.append((op, dict(params)))
        return {"message_id": 7001}

    monkeypatch.setattr(forward_source, "find_message", lambda context, mid: stored)
    monkeypatch.setattr(module, "call", fake_call)
    result = await module.ForwardGroupSingleMsgAction().run(
        ctx, message_id=42, group_id=123456,
    )
    assert result == {"message_id": 7001}
    op, params = calls[0]
    assert op == "forward_group_single_msg"
    assert params["message_id"] == 42
    assert params["group_id"] == 123456
    assert params["_source_elements"] == [
        {"type": "text", "data": {"text": "from the host store"}},
    ]
    assert params["_source_chat_type"] == "group"


async def test_action_detects_signature_account_in_mixed_mode(monkeypatch) -> None:
    stored = SimpleNamespace(chat_type="private", elements=[_Element()])
    calls: list[dict] = []
    ctx = _context("headless", signature_account="10001")

    async def fake_call(context, op, params, label):
        calls.append(dict(params))
        return {"message_id": 7001}

    monkeypatch.setattr(forward_source, "find_message", lambda context, mid: stored)
    monkeypatch.setattr(module, "call", fake_call)
    await module.ForwardGroupSingleMsgAction().run(
        ctx, message_id=43, user_id=20002,
    )
    assert calls[0]["_source_chat_type"] == "private"
    assert calls[0]["_source_elements"]


async def test_action_leaves_headless_requests_unchanged(monkeypatch) -> None:
    calls: list[dict] = []
    ctx = _context("headless")

    async def fake_call(context, op, params, label):
        calls.append(dict(params))
        return {"message_id": 7001}

    def unexpected_lookup(context, mid):
        raise AssertionError("headless forwarding must not use the signature fallback")

    monkeypatch.setattr(forward_source, "find_message", unexpected_lookup)
    monkeypatch.setattr(module, "call", fake_call)
    await module.ForwardGroupSingleMsgAction().run(
        ctx, message_id=44, group_id=123456,
    )
    assert calls == [{"message_id": 44, "group_id": 123456}]


async def test_friend_action_uses_host_store_fallback(monkeypatch) -> None:
    stored = SimpleNamespace(chat_type="private", elements=[_Element()])
    calls: list[tuple[str, dict]] = []
    ctx = _context("signature")

    async def fake_call(context, op, params, label):
        calls.append((op, dict(params)))
        return {"message_id": 7001}

    monkeypatch.setattr(forward_source, "find_message", lambda context, mid: stored)
    monkeypatch.setattr(friend_module, "call", fake_call)
    result = await friend_module.ForwardFriendSingleMsgAction().run(
        ctx, message_id=47, user_id=20002,
    )
    assert result == {"message_id": 7001}
    op, params = calls[0]
    assert op == "forward_friend_single_msg"
    assert params["user_id"] == 20002
    assert params["_source_chat_type"] == "private"
    assert params["_source_elements"]
