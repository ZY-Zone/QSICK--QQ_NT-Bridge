"""SnowLuma 形状的两个表情回应动作：只做字段名映射，不是新能力。

底层能力载荷早就有（`message.emoji_like` → `setMsgEmojiLikes`、`message.reactions` →
`getMsgEmojiLikesList`）。这两个动作以前各自声明了一个不存在的 op 名
（`set_group_reaction` / `message.emoji_likes`），于是实机一律 `Unsupported operation`。

这里用假的 ctx 驱动真正的处理函数，断言"送去哪个 op、带什么字段"——参数名错了就是错了，
不需要 QQ 进程也能看出来。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from qsick.onebot import models
from qsick.onebot.actions.base import ActionError
from qsick.onebot.actions.extended.get_msg_emoji_likes import _handle as get_likes
from qsick.onebot.actions.extended.set_group_reaction import _handle as set_reaction

from identities import ACCOUNTS, AVAILABLE, SKIP_REASON

ACCOUNT = ACCOUNTS.account


class _Result:
    def __init__(self, data: dict) -> None:
        self.ok = True
        self.data = data
        self.message = ""


def _ctx(recorded: list, data: dict) -> SimpleNamespace:
    async def call(op, params, *, timeout=None):
        recorded.append((op, dict(params)))
        return _Result(data)

    # `store=None`：动作里的缓存补全自己会吞掉异常，这里就是要它"补不出来"。
    return SimpleNamespace(call=call, store=None, account=ACCOUNT)


def test_set_group_reaction_maps_snowluma_fields_onto_the_real_op():
    recorded: list = []
    ctx = _ctx(recorded, {"message_id": "9001", "emoji_id": "128077", "set": True,
                          "chat_type": "group"})
    result = asyncio.run(set_reaction(ctx, message_id=9001, code="128077",
                                      is_set=True, group_id=1057604000))
    [(op, params)] = recorded
    assert op == "message.emoji_like"
    assert params["emoji_id"] == "128077"
    assert params["set"] is True
    assert params["group_id"] == 1057604000
    assert params["account"] == ACCOUNT
    assert result["emoji_id"] == "128077"


def test_set_group_reaction_removes_when_is_set_is_false():
    recorded: list = []
    ctx = _ctx(recorded, {"message_id": "9001", "emoji_id": "1", "set": False})
    asyncio.run(set_reaction(ctx, message_id=9001, code=1, is_set=False, group_id=1))
    [(_, params)] = recorded
    # 布尔值一路传下去：数字 1 在客户端是"撤销"，被强转就会反转语义
    assert params["set"] is False
    assert params["emoji_id"] == "1"


def test_set_group_reaction_defaults_to_adding():
    recorded: list = []
    ctx = _ctx(recorded, {"message_id": "9001", "emoji_id": "1", "set": True})
    asyncio.run(set_reaction(ctx, message_id=9001, code="1"))
    [(_, params)] = recorded
    assert params["set"] is True


def test_get_msg_emoji_likes_reads_the_real_op_and_names_the_tiny_id_honestly():
    recorded: list = []
    ctx = _ctx(recorded, {"users": [{"tiny_id": "t_1", "nickname": "甲", "head_url": "https://a"}],
                          "cookie": "c1", "is_last_page": True, "is_first_page": True})
    result = asyncio.run(get_likes(ctx, message_id=9001))
    [(op, params)] = recorded
    assert op == "message.reactions"
    assert params["message_id"] == "9001"
    assert result["likes"] == [{"user_id": "t_1", "tiny_id": "t_1", "nick_name": "甲",
                                "head_url": "https://a"}]
    # 两份是同一批行：SnowLuma 读 likes，本仓库其它地方读 users
    assert result["users"] == result["likes"]
    assert result["is_last_page"] is True


def test_get_msg_emoji_likes_passes_the_paging_and_emoji_fields_through():
    recorded: list = []
    ctx = _ctx(recorded, {"users": [], "cookie": ""})
    asyncio.run(get_likes(ctx, message_id=9001, emoji_id="128077", emoji_type="1",
                          count=50, cookie="page2"))
    [(_, params)] = recorded
    assert params == {"message_id": "9001", "emoji_id": "128077", "emoji_type": "1",
                      "count": 50, "cookie": "page2", "account": ACCOUNT}


def test_get_msg_emoji_likes_requires_a_message_id():
    recorded: list = []
    ctx = _ctx(recorded, {})
    with pytest.raises(ActionError) as caught:
        asyncio.run(get_likes(ctx, message_id=None))
    assert caught.value.retcode == models.BAD_REQUEST
    assert recorded == [], "缺参数不该往载荷发请求"


def test_get_msg_emoji_likes_rejects_a_non_integer_count():
    recorded: list = []
    ctx = _ctx(recorded, {})
    with pytest.raises(ActionError) as caught:
        asyncio.run(get_likes(ctx, message_id=9001, count="many"))
    assert caught.value.retcode == models.BAD_REQUEST
    assert recorded == []

pytestmark = pytest.mark.skipif(not AVAILABLE, reason=SKIP_REASON)
