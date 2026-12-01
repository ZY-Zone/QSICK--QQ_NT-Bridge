"""待处理的好友申请（`get_friend_requests`）。

这不是 OneBot v11 公开 API，NapCat 也没有；Milky 的 `get_friend_requests` 与 SnowLuma 的调用方
都需要它，而 OneBot 侧只能靠 `request/friend` 事件拿 `flag`——那条 OLPush 帧不带 `reqTime`，
所以同意申请时需要一份能查到 `reqTime` 的列表。

数据来自内核 `getBuddyReq()`（经 `onBuddyReqChange` 回来）。内核对象原样放进 `raw`，
`reqTime` 就是 OneBot 的 `flag`。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


def _clean(value: Any) -> str:
    """过滤箱的 `msg` 实测是 NUL 填充的二进制串；只留可打印内容。"""
    return "".join(ch for ch in str(value or "") if ch.isprintable()).strip()


def _row(raw: Any) -> dict[str, Any]:
    """按 2026-12-01 实抓的 `buddyReqs[]` 形状映射：`friendUid`/`reqTime`/`friendNick`/`extWords`。"""
    item = raw if isinstance(raw, dict) else {}
    req_time = str(item.get("reqTime") or "")
    # The transport resolves uid -> uin in one profile batch; 0 means "not known", never a guess.
    uin = str(item.get("friendUin") or "").strip()
    return {
        # OneBot 的 flag 就是 reqTime；内核对象里另有一个 `flag` 字段（恒 0），不是它。
        "flag": req_time,
        "user_id": int(uin) if uin.isdigit() else 0,
        "req_time": req_time,
        "user_id_uid": str(item.get("friendUid") or ""),
        "nick_name": str(item.get("friendNick") or ""),
        "message": _clean(item.get("extWords")),
        "source": str(item.get("addSource") or ""),
        "decided": bool(item.get("isDecide")),
        "agreed": bool(item.get("isAgreed")),
        "initiator": bool(item.get("isInitiator")),
        "doubt": bool(item.get("isDoubt")),
        "req_type": item.get("reqType"),
        "raw": item,
    }


async def _handle(ctx: Any, **_: Any) -> dict[str, Any]:
    data = await call(ctx, "friend.requests", {}, "friend requests")
    rows = [item for item in (data.get("requests") or []) if isinstance(item, dict)]
    return {"count": len(rows), "requests": [_row(item) for item in rows]}


class GetFriendRequestsAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
