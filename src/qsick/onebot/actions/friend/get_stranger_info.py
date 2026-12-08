"""获取陌生人信息."""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import (
    Action,
    ActionError,
    call,
    public_entity_data,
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


async def _friend_category(ctx: Any, user_id: int) -> dict[str, Any]:
    """Return the native category for one friend, or an empty mapping."""
    try:
        data = await call(ctx, "friend.categories", {}, "friend categories")
    except Exception:  # noqa: BLE001 - category is optional metadata
        return {}
    categories = data if isinstance(data, list) else data.get("categories", [])
    if not isinstance(categories, list):
        return {}
    for category in categories:
        if not isinstance(category, dict):
            continue
        for friend in category.get("buddyList") or []:
            if not isinstance(friend, dict):
                continue
            if int(friend.get("uin", friend.get("user_id", 0)) or 0) != int(user_id):
                continue
            out: dict[str, Any] = {}
            if category.get("categoryId") is not None:
                out["category_id"] = int(category["categoryId"])
            if isinstance(category.get("categoryName"), str):
                out["category_name"] = category["categoryName"]
            return out
    return {}


async def _handle(ctx: Any, user_id: int, no_cache: bool = False,
                  include_category: bool = False, **_: Any) -> dict[str, Any]:
    data = await call(ctx, "friend.info", {"user_id": user_id, "no_cache": no_cache}, "get stranger info")
    out = {
        **public_entity_data(data),
        "user_id": int(data.get("uin", data.get("user_id", user_id))),
        "nickname": data.get("nickname", ""),
        "sex": data.get("sex", "unknown"),
        "age": data.get("age", 0),
    }
    if include_category:
        out.update(await _friend_category(ctx, int(user_id)))
    # `friend.info` exposes the profile's long nickname as `long_nick`; OneBot and
    # Milky call the same fact `bio` / `personal_note`. Keeping it only under the
    # internal name made `get_user_profile.bio` look present but always empty.
    long_nick = data.get("long_nick")
    if long_nick not in (None, ""):
        out.setdefault("bio", str(long_nick))
        out.setdefault("personal_note", str(long_nick))
    return out


class GetStrangerInfoAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
