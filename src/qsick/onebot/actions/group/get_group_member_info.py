"""获取群成员信息."""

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
    ctx: Any, group_id: int, user_id: int, no_cache: bool = False, **_: Any
) -> dict[str, Any]:
    data = await call(
        ctx, "group.member", {"group_id": group_id, "user_id": user_id, "no_cache": no_cache}, "get group member"
    )
    out = member_json(group_id, data)
    # 与成员列表一样：这里见过之后，消息事件才能给这个成员补上 sex/age/level/title。
    runtime = getattr(ctx, "runtime", None)
    note = getattr(runtime, "note_members", None)
    if note is not None:
        try:
            note(getattr(ctx, "account", ""), group_id, [out])
        except Exception:  # noqa: BLE001
            pass
    return out


class GetGroupMemberInfoAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
