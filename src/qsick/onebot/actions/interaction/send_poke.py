"""发送戳一戳（群聊或私聊自动路由）."""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


async def _handle(ctx: Any, user_id: int = 0, group_id: int = 0, **_: Any) -> None:
    if not user_id:
        raise ActionError("send_poke requires user_id", models.BAD_REQUEST)
    payload: dict[str, Any] = {"user_id": user_id}
    # Routing is decided by whether a group was named. Sending `group_id: 0` (the parameter's
    # numeric default) reached the payload as a group code and was rejected before the private
    # branch could be taken, so the field is only present when there is a real group.
    if group_id:
        payload["group_id"] = group_id
    await call(ctx, "poke.send", payload, "send poke")


class SendPokeAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
