"""获取待处理的群通知（入群申请、邀请、管理员变动）.

这是**唯一**能拿到两样东西的地方：

* 申请人的 uid —— `flag` 之外的另一个必需信息。OLPush 帧里只有 uid，而申请人通常不在任何我们
  在的群里，所以 uid→uin 表无法解析；这就是事件流里 `user_id` 曾经是 0 的原因。
* `flag`（内核叫 `seq`）—— 审批时必须回传的不透明字符串。

两者都来自内核的通知列表，不是从消息事件里推出来的。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


def _row(raw: dict[str, Any]) -> dict[str, Any]:
    """把 payload 的一行整理成调用方需要的形状，不猜缺失的字段。"""
    return {
        "flag": raw.get("flag", ""),
        "type": raw.get("type", 0),
        "status": raw.get("status", 0),
        "group_id": raw.get("group_id", 0),
        "group_name": raw.get("group_name", ""),
        # OneBot 的 `user_id` 是 QQ 号；这里给的是 uid，因为申请人的号还解析不出来。
        # 名字里带 _uid 就是为了不让调用方把它当成 QQ 号用。
        "user_id_uid": raw.get("user_id_uid", ""),
        "nickname": raw.get("nickname", ""),
        "inviter_uid": raw.get("inviter_uid", ""),
        "inviter_nickname": raw.get("inviter_nickname", ""),
        "comment": raw.get("comment", ""),
        "action_time": raw.get("action_time", ""),
        # 这一行来自哪个 doubt 桶。审批时必须原样回传给 `operateSysNotify`，否则客户端会去错的
        # 列表里找这条通知——那正是"列表里有、却批不了"的成因。
        "doubt": bool(raw.get("doubt")),
    }


async def _handle(ctx: Any, count: Any = None, timeout_ms: Any = None, doubt: Any = None,
                  include_all: Any = False, **_: Any) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if count not in (None, ""):
        params["count"] = int(count)
    if timeout_ms not in (None, ""):
        params["timeout_ms"] = int(timeout_ms)
    # 不传 doubt 时两侧都查（payload 的默认行为）；传了就只查那一侧。
    if doubt not in (None, ""):
        params["doubt"] = doubt in (True, "true", 1, "1")
    data = await call(ctx, "group.notices", params, "group notices")
    # OneBot's get_group_notices only exposes approvable join requests (type 7).
    # Milky's get_group_notifications covers the whole GroupNotification union, so
    # its resolver asks for all rows and maps them in the bridge.
    include = include_all in (True, "true", 1, "1")
    notifies = [_row(item) for item in (data.get("notifies") or [])
                if isinstance(item, dict) and (include or item.get("type") == 7)]
    return {
        "count": len(notifies),
        "doubt": bool(data.get("doubt")),
        "notifies": notifies,
    }


class GetGroupNoticesAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
