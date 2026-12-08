"""获取好友列表."""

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


def _friend_row(friend: dict[str, Any], category: dict[str, Any] | None = None) -> dict[str, Any]:
    row = {
        **public_entity_data(friend),
        "user_id": int(friend.get("uin", friend.get("user_id", 0))),
        "nickname": friend.get("nickname", ""),
        "remark": friend.get("remark", ""),
    }
    if category is not None:
        if category.get("categoryId") is not None:
            row["category_id"] = int(category["categoryId"])
        if isinstance(category.get("categoryName"), str):
            row["category_name"] = category["categoryName"]
    return row


async def _handle(ctx: Any, **_: Any) -> list[dict[str, Any]]:
    ttl = ctx.config.onebot.cache_seconds
    if ttl > 0:
        cached = ctx.cache.get("friend.list")
        if cached is not None:
            return cached
    # `friend.categories` is the native record that carries both the profile and
    # its category. Prefer it; the flat `friend.list` remains the fallback for a
    # client whose category cache is unavailable.
    result: list[dict[str, Any]] | None = None
    try:
        data = await call(ctx, "friend.categories", {}, "get friend categories")
        if isinstance(data, list):
            categories = data
        elif isinstance(data, dict) and isinstance(data.get("categories"), list):
            categories = data["categories"]
        else:
            categories = None
        if categories is not None:
            result = []
            seen: set[int] = set()
            for category in categories:
                if not isinstance(category, dict):
                    continue
                for friend in category.get("buddyList") or []:
                    if not isinstance(friend, dict):
                        continue
                    row = _friend_row(friend, category)
                    if row["user_id"] in seen:
                        continue
                    seen.add(row["user_id"])
                    result.append(row)
    except Exception:  # noqa: BLE001 - fall back to the flat list
        result = None
    if result is None:
        data = await call(ctx, "friend.list", {}, "get friend list")
        friends = data if isinstance(data, list) else data.get("friends", [])
        result = [_friend_row(friend) for friend in friends if isinstance(friend, dict)]
    if ttl > 0:
        ctx.cache.set("friend.list", result, ttl)
    return result


class GetFriendListAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
