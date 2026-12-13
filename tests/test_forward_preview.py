from __future__ import annotations

import asyncio
from types import SimpleNamespace

from qsick.onebot.actions.base import ActionError
from qsick.onebot.actions.message.get_forward_msg import _handle
from qsick.protocol.elements import Element
from qsick.protocol.message import Message
from qsick.storage import MemoryStore


def test_forward_card_preview_is_used_when_native_expansion_fails() -> None:
    xml = (
        '<msg brief="[聊天记录]"><item>'
        "<title>群聊的聊天记录</title>"
        "<title>甲: 第一条</title>"
        "<title>乙: 第二条</title>"
        "<summary>查看2条转发消息</summary>"
        "</item></msg>"
    )
    store = MemoryStore()
    store.put(Message(
        99, 1, 1700000000, "group", 1057604000, 1, account="3905548034",
        elements=[Element("forward", {"res_id": "res-1", "summary": "", "content": [], "xml": xml})],
    ))
    ctx = SimpleNamespace(
        store=store,
        runtime=SimpleNamespace(instances=None, cache_store=store, store=store),
        account="3905548034",
    )

    async def failing_call(*args, **kwargs):
        raise ActionError("native expansion failed")

    ctx.call = failing_call
    out = asyncio.run(_handle(
        ctx, id="res-1", root_msg_id=99, chat_type="group", chat_id=1057604000))

    assert out["summary"] == "查看2条转发消息"
    assert out["preview"] is True
    assert [node["data"]["nickname"] for node in out["message"]] == ["甲", "乙"]
    assert out["message"][0]["data"]["content"][0]["data"]["text"] == "第一条"
