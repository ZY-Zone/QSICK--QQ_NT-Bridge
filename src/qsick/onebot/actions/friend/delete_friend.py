"""删除好友."""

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
from qsick.protocol import elements as E


async def _handle(
    ctx: Any, user_id: int, block: bool = False, **_: Any
) -> None:
    if block:
        await call(
            ctx,
            "friend.delete.oidb",
            {"user_id": user_id, "block": True},
            "delete friend (OIDB)",
        )
        return
    try:
        await call(ctx, "friend.delete", {"user_id": user_id}, "delete friend")
    except ActionError:
        # The kernel delBuddy path answers a business error on this client; 0x126B_0
        # is the same operation the other reference implementation uses and is the fallback that can complete.
        await call(
            ctx,
            "friend.delete.oidb",
            {"user_id": user_id, "block": False},
            "delete friend (OIDB)",
        )


class DeleteFriendAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
