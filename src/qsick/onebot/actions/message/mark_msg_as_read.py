"""标记已读."""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


async def _handle(ctx: Any, message_id: int = 0, group_id: Any = None,
                  user_id: Any = None, message_seq: Any = None, **_: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"message_id": message_id}
    for key, value in (("group_id", group_id), ("user_id", user_id),
                       ("message_seq", message_seq)):
        if value not in (None, ""):
            payload[key] = value
    return await call(ctx, "message.read", payload, "mark as read")


class MarkMsgAsReadAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
