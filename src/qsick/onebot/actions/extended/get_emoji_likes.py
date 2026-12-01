"""`get_emoji_likes`：按表情取回应者（NapCat 的独立动作）。

它和 `get_msg_emoji_likes` 不是别名关系：后者回答"这条消息上有哪些表情"，返回
`likes/users`；这个动作按 `emoji_id` 查"点了这个表情的人"，返回 `emoji_like_list`，并且
`count=0` 表示一直翻到最后一页。两者底层都是 `message.reactions`
（`Msg.getMsgEmojiLikesList`），只是投影不同。

`user_id` 填的是内核返回的 tiny id，不是 QQ 号——NapCat 把它当 QQ 号返回，但本仓库拿不到
uid→uin 的反查时不猜，另一个字段 `tiny_id` 保留原名。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call

#: `count=0` 表示"全部"。页大小由内核决定，这里给一个上限，避免服务端不置 is_last_page 时死循环。
MAX_PAGES = 20


async def _handle(ctx: Any, message_id: Any = None, emoji_id: Any = "", emoji_type: Any = None,
                  count: Any = 0, group_id: Any = None, **_: Any) -> dict[str, Any]:
    if message_id in (None, ""):
        raise ActionError("get_emoji_likes: message_id is required", models.BAD_REQUEST)
    emoji = str(emoji_id if emoji_id not in (None, "") else "").strip()
    if not emoji:
        raise ActionError("get_emoji_likes: emoji_id is required", models.BAD_REQUEST)
    try:
        wanted = int(count or 0)
    except (TypeError, ValueError):
        raise ActionError("get_emoji_likes: count must be an integer", models.BAD_REQUEST) from None
    # 与 NapCat 相同的缺省推断：长 ID（>3 位）是商城表情，否则是内置表情。
    kind = str(emoji_type) if emoji_type not in (None, "") else ("2" if len(emoji) > 3 else "1")

    rows: list[dict[str, Any]] = []
    cookie = ""
    for _page in range(MAX_PAGES):
        payload: dict[str, Any] = {"message_id": str(message_id), "emoji_id": emoji,
                                   "emoji_type": kind}
        if wanted > 0:
            payload["count"] = wanted
        if cookie:
            payload["cookie"] = cookie
        data = await call(ctx, "message.reactions", payload, "emoji likes")
        users = data.get("users") if isinstance(data, dict) else None
        for row in users or []:
            if not isinstance(row, dict):
                continue
            tiny = str(row.get("tiny_id") or "")
            rows.append({"user_id": tiny, "tiny_id": tiny,
                         "nick_name": str(row.get("nickname") or "")})
        if wanted > 0 or not isinstance(data, dict) or data.get("is_last_page"):
            break
        cookie = str(data.get("cookie") or "")
        if not cookie:
            break
    return {"emoji_like_list": rows}


class GetEmojiLikesAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
