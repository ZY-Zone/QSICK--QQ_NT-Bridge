"""获取群列表."""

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


async def _handle(ctx: Any, **_: Any) -> list[dict[str, Any]]:
    ttl = ctx.config.onebot.cache_seconds
    if ttl > 0:
        cached = ctx.cache.get("group.list")
        if cached is not None:
            return cached
    data = await call(ctx, "group.list", {}, "get group list")
    groups = data if isinstance(data, list) else data.get("groups", [])
    result = [
        {
            **public_entity_data(group),
            "group_id": int(group.get("group_id", 0)),
            "group_name": group.get("group_name", ""),
            "member_count": group.get("member_count", 0),
            "max_member_count": group.get("max_member_count", 0),
        }
        for group in groups
    ]
    # The group-list event is cache-backed and often only carries the basic
    # fields. Fetch the detail for rows that are still missing the optional
    # GroupEntity facts; do not issue one query per complete row.
    #
    # Cap the detail probes: Linux accounts can own dozens of groups, and a
    # sequential group.info per row would turn a list call into a timeout.
    optional = ("remark", "created_time", "description", "question", "announcement")
    pending = [row for row in result
               if not all(row.get(key) not in (None, "") for key in optional)]
    for row in pending[:12]:
        try:
            detail = await call(ctx, "group.info", {
                "group_id": row["group_id"], "no_cache": False,
            }, "get group detail")
        except Exception:  # noqa: BLE001 - the list remains usable
            continue
        if not isinstance(detail, dict):
            continue
        for key in optional:
            if row.get(key) in (None, "") and detail.get(key) not in (None, ""):
                row[key] = detail[key]
        if row.get("owner") in (None, "") and detail.get("owner") not in (None, ""):
            row["owner"] = detail["owner"]
    if ttl > 0:
        ctx.cache.set("group.list", result, ttl)
    return result


class GetGroupListAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
