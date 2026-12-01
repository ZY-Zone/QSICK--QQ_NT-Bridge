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


def _row(raw: Any) -> dict[str, Any]:
    item = raw if isinstance(raw, dict) else {}
    req_time = item.get("reqTime")
    return {
        "flag": str(req_time) if req_time not in (None, "") else "",
        "req_time": req_time,
        "user_id_uid": str(item.get("friendUid") or item.get("sourceUid") or ""),
        "nick_name": str(item.get("friendNick") or item.get("nick") or ""),
        "message": str(item.get("msg") or item.get("reason") or ""),
        "source": str(item.get("source") or ""),
        "raw": item,
    }


async def _handle(ctx: Any, **_: Any) -> dict[str, Any]:
    data = await call(ctx, "friend.requests", {}, "friend requests")
    rows = [item for item in (data.get("requests") or []) if isinstance(item, dict)]
    return {"count": len(rows), "requests": [_row(item) for item in rows]}


class GetFriendRequestsAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
