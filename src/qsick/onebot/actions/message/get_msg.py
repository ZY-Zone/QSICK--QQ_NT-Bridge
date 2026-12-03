"""获取消息.

先查本地库，查不到才问载荷。

为什么要跨库查：`ctx.store` 是**主实例**（默认实例）的库——实测就是
`data/instances/C0/messages.db`，一个只有一条占位行的空库。真实消息落在各账号自己的实例库
或全局消息缓存里。原先只查 `ctx.store`，于是任何消息都"不在缓存里"，转而问载荷的
`messageRefs`（进程内 Map，会话一重启就空），最终回一句"这条消息本会话没见过"——
看着像消息不存在，其实是查错了库。

这和媒体反查是同一个坑，所以复用同一份候选顺序（`media_lookup.candidate_stores`）：
请求账号自己的实例库 → 上下文库 → 全局缓存 → 主实例 → 其余实例。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import (
    Action,
    ActionError,
    call,
    chat,
    forward_node_json,
    media_info,
    member_json,
    message_json,
    message_json_payload,
    message_to_elements,
    send_message,
)
from qsick.onebot.media_lookup import find_message
from qsick.protocol import elements as E


async def _handle(ctx: Any, message_id: int, **_: Any) -> dict[str, Any]:
    stored = find_message(ctx, message_id)
    if stored is not None:
        return message_json(ctx, stored)
    # 本地确实没有（例如消息早于本进程的缓存），才让会话自己去找。
    data = await call(ctx, "message.get", {"message_id": message_id}, "get message")
    return message_json_payload(ctx, data)


class GetMsgAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
