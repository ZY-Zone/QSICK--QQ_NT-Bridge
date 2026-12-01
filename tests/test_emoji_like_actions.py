"""`fetch_emoji_like` 与 `get_emoji_likes` 的 NapCat 兼容。

两条以前都死在"op 不存在"：

* `fetch_emoji_like` 送 `message.emoji_like.fetch`，载荷里没有；
* `get_emoji_likes` 是目录里的 pending 条目。

现在前者复用 `message.reactions`（同一个内核方法 `getMsgEmojiLikesList`），后者是
`get_msg_emoji_likes` 的别名。测试用假的 ctx 钉住"送到哪个 op、返回什么形状"。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from qsick.onebot.actions.extended.get_emoji_likes import GetEmojiLikesAction
from qsick.onebot.actions.friend.fetch_emoji_like import FetchEmojiLikeAction
from qsick.onebot.actions.loader import build_registry
from qsick.onebot.registry import ActionError
from qsick.onebot import models


class Ctx:
    def __init__(self, data):
        self.queue = list(data) if isinstance(data, list) else [data]
        self.calls = []

    async def call(self, op, params, timeout=None):
        self.calls.append((op, params))
        data = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
        return SimpleNamespace(ok=True, message="", data=data)


REACTIONS = {
    "users": [{"tiny_id": "t1", "nickname": "n1", "head_url": "h1"}],
    "cookie": "c1",
    "is_last_page": True,
    "is_first_page": False,
}


def ctx():
    return Ctx(REACTIONS)


def test_get_emoji_likes_is_its_own_action():
    """它和 get_msg_emoji_likes 的投影不同，不能当别名。"""
    registry = build_registry()
    spec = registry.get("get_emoji_likes")
    assert spec is not None
    assert spec.name == "get_emoji_likes"


async def test_get_emoji_likes_pages_until_last_page():
    context = Ctx([
        {"users": [{"tiny_id": "t1", "nickname": "n1"}], "cookie": "c1", "is_last_page": False},
        {"users": [{"tiny_id": "t2", "nickname": "n2"}], "cookie": "", "is_last_page": True},
    ])
    result = await GetEmojiLikesAction().run(context, message_id="42", emoji_id="1")
    assert [row["tiny_id"] for row in result["emoji_like_list"]] == ["t1", "t2"]
    assert context.calls[1][1]["cookie"] == "c1"
    # count=0 才分页；短 ID（<=3 位）推断 type=1
    assert context.calls[0][1]["emoji_type"] == "1"


async def test_get_emoji_likes_infers_a_market_emoji_type():
    context = Ctx([{"users": [], "is_last_page": True}])
    await GetEmojiLikesAction().run(context, message_id="42", emoji_id="1234567", count=5)
    assert context.calls[0][1]["emoji_type"] == "2"
    assert context.calls[0][1]["count"] == 5


async def test_get_emoji_likes_requires_emoji_and_message():
    with pytest.raises(ActionError):
        await GetEmojiLikesAction().run(Ctx([]), message_id="42")
    with pytest.raises(ActionError):
        await GetEmojiLikesAction().run(Ctx([]), emoji_id="1")


async def test_fetch_uses_the_reactions_op_not_the_missing_fetch_op():
    context = ctx()
    await FetchEmojiLikeAction().run(
        context, message_id="42", emojiId="128077", emojiType="1", count=10, cookie="c0")
    op, payload = context.calls[0]
    assert op == "message.reactions"
    assert payload == {"message_id": "42", "emoji_id": "128077",
                       "emoji_type": "1", "count": 10, "cookie": "c0"}


async def test_fetch_returns_napcat_shape_and_keeps_the_old_field():
    result = await FetchEmojiLikeAction().run(ctx(), message_id="42", emojiId="1")
    assert result["emojiLikesList"] == [{"tinyId": "t1", "nickName": "n1", "headUrl": "h1"}]
    assert result["emoji_likes"] == result["emojiLikesList"]
    assert result["cookie"] == "c1"
    assert result["isLastPage"] is True
    assert result["isFirstPage"] is False
    assert result["result"] == 0


async def test_fetch_accepts_snake_case_aliases():
    context = ctx()
    await FetchEmojiLikeAction().run(context, message_id="42", emoji_id="7", emoji_type="2")
    _, payload = context.calls[0]
    assert payload["emoji_id"] == "7"
    assert payload["emoji_type"] == "2"


async def test_fetch_requires_a_message_id():
    with pytest.raises(ActionError) as error:
        await FetchEmojiLikeAction().run(ctx())
    assert error.value.retcode == models.BAD_REQUEST
