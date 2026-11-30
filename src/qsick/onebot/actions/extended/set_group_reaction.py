"""群聊表情回应 (SnowLuma)。

SnowLuma 用 `code` / `is_set` 这套字段名，底层能力和 NapCat 的 `set_msg_emoji_like` 是同一个
（`message.emoji_like` → `setMsgEmojiLikes`，Milky 协议的 `send_group_message_reaction` 走同一条
路，已实机验证）。所以这里只做字段名映射，补全规则直接复用 `set_msg_emoji_like` 的实现：
显式传的会话优先，其次消息缓存，补不出来就交给 payload 自己的索引判断。

`code` 在 SnowLuma 里可以是字符串或数字，一律 `str()`：payload 把它当 emoji id 原样下传。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action
from qsick.onebot.actions.interaction.set_msg_emoji_like import _handle as _set_msg_emoji_like


async def _handle(ctx: Any, message_id: Any = None, code: Any = "",
                  is_set: bool = True, group_id: Any = None,
                  user_id: Any = None, message_seq: Any = None,
                  **_: Any) -> dict[str, Any]:
    return await _set_msg_emoji_like(
        ctx,
        message_id=message_id,
        emoji_id=str(code if code is not None else ""),
        set=bool(is_set),
        group_id=group_id,
        user_id=user_id,
        message_seq=message_seq,
    )


class SetGroupReactionAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
