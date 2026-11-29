"""戳好友."""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


async def _handle(ctx: Any, user_id: int = 0, group_id: int = 0, **_: Any) -> None:
    if not user_id:
        raise ActionError("friend_poke requires user_id", models.BAD_REQUEST)
    # `group_id` is deliberately NOT forwarded.
    #
    # This handler used to send the parameter with its numeric default, i.e. `group_id: 0`, and the
    # payload side required a positive group id before it looked at anything else -- so a friend poke
    # always failed with a group-code complaint. A friend poke has no group, so the field is omitted
    # rather than sent as zero.
    del group_id
    await call(ctx, "poke.send", {"user_id": user_id}, "send poke")


class FriendPokeAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
