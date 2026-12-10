"""Shared Ark-card queries used by the the reference implementation-compatible actions.

the reference implementation's ``SharePeer``/``ShareGroupEx`` family only *builds* the card JSON;
the misleadingly named ``send_*`` aliases do the same and do not send a
message.  Keep that behaviour: callers can put the returned Ark into a
``json``/``ark`` message themselves.
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import ActionError, call


async def share_peer(
    ctx: Any,
    user_id: int = 0,
    group_id: int = 0,
    phone_number: str = "",
    **_: Any,
) -> Any:
    """Return the platform's Ark JSON for a user or a group."""
    if group_id:
        result = await call(ctx, "group.share_ark", {"group_id": group_id}, "share group ark")
        if isinstance(result, dict) and isinstance(result.get("ark_json"), str):
            return result["ark_json"]
        raise ActionError("share peer: group.share_ark returned no ark_json", models.UPSTREAM)

    if not user_id:
        raise ActionError("ArkSharePeer requires user_id or group_id", models.BAD_REQUEST)

    result = await call(
        ctx,
        "friend.share_ark",
        {"user_id": user_id, "phone_number": str(phone_number or "")},
        "share friend ark",
    )
    if isinstance(result, dict) and isinstance(result.get("ark_msg"), str):
        # The reference implementation returns the native structure (``arkMsg``); keep the native
        # spelling because callers may already parse that shape.
        return {"arkMsg": result["ark_msg"]}
    raise ActionError("share peer: friend.share_ark returned no ark_msg", models.UPSTREAM)


async def share_group(ctx: Any, group_id: int, **_: Any) -> str:
    """Return the group recommendation Ark JSON (the reference implementation shape: a string)."""
    result = await call(ctx, "group.share_ark", {"group_id": group_id}, "share group ark")
    if isinstance(result, dict) and isinstance(result.get("ark_json"), str):
        return result["ark_json"]
    raise ActionError("share group: group.share_ark returned no ark_json", models.UPSTREAM)
