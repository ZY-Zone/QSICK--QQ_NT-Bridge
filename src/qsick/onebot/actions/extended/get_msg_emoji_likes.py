"""获取消息表情回应列表 (SnowLuma)。

载荷侧的 `message.reactions` 已经实现（`getMsgEmojiLikesList`），SnowLuma 这个动作以前送去一个
不存在的 op 名 `message.emoji_likes`，所以实机一律 `Unsupported operation`。

**它回答的是"某个表情的点赞者"，不是"这条消息上的全部表情"。** 后者的来源是
`group_msg_emoji_like` 通知（`likes: [{emoji_id, count}]`），内核的列表接口按表情查，问不出
"一共有哪些表情"。所以这里：

* `emoji_id` 不传时沿用载荷的默认（👍，`128077`）——名字不在乎，但**必须**说清楚它默认了什么；
 * 结果同时给出 `likes` / `users` 两份（SnowLuma 的调用方读 `likes`，本仓库其它地方读 `users`），
 * 每行保留 `tiny_id` 原名，另给 `user_id`（SnowLuma 的形状）。注意 `tiny_id` **不是** QQ 号：
 * NapCat 的 `get_emoji_likes` 也是原样回 tinyId，不做解析。

要枚举这条消息上出现过哪些表情，读事件流里的 `notice/group_msg_emoji_like`，不要指望这个动作。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


async def _handle(ctx: Any, message_id: Any = None, emoji_id: Any = "",
                  emoji_type: Any = None, count: Any = None, cookie: Any = "",
                  **_: Any) -> dict[str, Any]:
    if message_id in (None, ""):
        raise ActionError("get_msg_emoji_likes: message_id is required", models.BAD_REQUEST)
    payload: dict[str, Any] = {"message_id": str(message_id)}
    if emoji_id not in (None, ""):
        payload["emoji_id"] = str(emoji_id)
    if emoji_type not in (None, ""):
        payload["emoji_type"] = str(emoji_type)
    if count not in (None, ""):
        try:
            payload["count"] = int(count)
        except (TypeError, ValueError):
            raise ActionError("get_msg_emoji_likes: count must be an integer", models.BAD_REQUEST) from None
    if cookie not in (None, ""):
        payload["cookie"] = str(cookie)

    data = await call(ctx, "message.reactions", payload, "emoji likes")
    users = data.get("users") if isinstance(data, dict) else None
    rows: list[dict[str, Any]] = []
    for row in users or []:
        if not isinstance(row, dict):
            continue
        tiny = str(row.get("tiny_id") or "")
        rows.append({
            # SnowLuma 的形状要 user_id；值就是 tiny id——它不是 QQ 号，不能假装是。
            "user_id": tiny,
            "tiny_id": tiny,
            "nick_name": str(row.get("nickname") or ""),
            "head_url": str(row.get("head_url") or ""),
        })
    return {
        "likes": rows,
        "users": rows,
        "emoji_id": str(payload.get("emoji_id") or ""),
        "cookie": str(data.get("cookie") or "") if isinstance(data, dict) else "",
        "is_last_page": bool(data.get("is_last_page")) if isinstance(data, dict) else False,
        "is_first_page": bool(data.get("is_first_page")) if isinstance(data, dict) else False,
    }


class GetMsgEmojiLikesAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
