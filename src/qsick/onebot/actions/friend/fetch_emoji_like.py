"""某个表情的回应者（`fetch_emoji_like`）。

NapCat 的语义是"按表情查回应列表"：`getMsgEmojiLikesList(peer, msgSeq, emojiId, emojiType,
cookie, count)`。本仓库的 `message.reactions` 就是同一个内核方法，所以这里不再送
`message.emoji_like.fetch`（该 op 不存在，实机一律 `Unsupported operation`），而是直接复用。

返回形状按 NapCat 的 `FetchEmojiLike`：`emojiLikesList[{tinyId,nickName,headUrl}]` + 分页字段。
`emoji_likes` 保留旧字段，避免已有的 QSICK 调用方断掉。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


async def _handle(ctx: Any, message_id: Any = None, emojiId: Any = "", emojiType: Any = "",
                  count: Any = None, cookie: Any = "", **extra: Any) -> dict[str, Any]:
    # 同时接受 QSICK 习惯的 snake_case，避免两套调用方各写一份适配。
    mid = message_id if message_id not in (None, "") else extra.get("message_id")
    if mid in (None, ""):
        raise ActionError("fetch_emoji_like: message_id is required", models.BAD_REQUEST)
    emoji = emojiId not in (None, "") and emojiId or extra.get("emoji_id")
    kind = emojiType not in (None, "") and emojiType or extra.get("emoji_type")

    payload: dict[str, Any] = {"message_id": str(mid)}
    if emoji not in (None, ""):
        payload["emoji_id"] = str(emoji)
    if kind not in (None, ""):
        payload["emoji_type"] = str(kind)
    if count not in (None, ""):
        try:
            payload["count"] = int(count)
        except (TypeError, ValueError):
            raise ActionError("fetch_emoji_like: count must be an integer", models.BAD_REQUEST) from None
    if cookie not in (None, ""):
        payload["cookie"] = str(cookie)

    data = await call(ctx, "message.reactions", payload, "fetch emoji likes")
    users = data.get("users") if isinstance(data, dict) else None
    rows = [
        {
            "tinyId": str(row.get("tiny_id") or ""),
            "nickName": str(row.get("nickname") or ""),
            "headUrl": str(row.get("head_url") or ""),
        }
        for row in users or [] if isinstance(row, dict)
    ]
    return {
        "emojiLikesList": rows,
        "cookie": str(data.get("cookie") or "") if isinstance(data, dict) else "",
        "isLastPage": bool(data.get("is_last_page")) if isinstance(data, dict) else False,
        "isFirstPage": bool(data.get("is_first_page")) if isinstance(data, dict) else False,
        # NapCat 的 result 是内核状态码；走到这里说明调用本身成功，失败会抛 ActionError。
        "result": 0,
        "errMsg": "",
        # 旧字段：此前这里返回 {emoji_likes: [...]}，保留它以免调用方断掉。
        "emoji_likes": rows,
    }


class FetchEmojiLikeAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
