"""戳群友."""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


async def _handle(ctx: Any, user_id: int = 0, group_id: int = 0, **_: Any) -> None:
    # Both ids are mandatory for a *group* poke, and a missing one is a caller error rather than
    # something to paper over: without a group this would silently become a private poke to the same
    # person, which is a different action doing something the caller did not ask for.
    if not group_id:
        raise ActionError("group_poke requires group_id", models.BAD_REQUEST)
    if not user_id:
        raise ActionError("group_poke requires user_id", models.BAD_REQUEST)
    await call(ctx, "poke.send", {"user_id": user_id, "group_id": group_id}, "send poke")


class GroupPokeAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
