"""过滤箱里的好友申请（`get_doubt_friends_add_request`）。

数据来自内核 `getDoubtBuddyReq(date, count, '')`（经 `onDoubtBuddyReqChange` 回来）。
内核对象原样放进 `raw`；`flag` 取 `uid`——NapCat 也是这么给过滤箱申请编号的。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


def _clean(value: Any) -> str:
    """实测的 `msg` 是 NUL 填充的二进制串；只留可打印内容。"""
    return "".join(ch for ch in str(value or "") if ch.isprintable()).strip()


def _row(raw: Any) -> dict[str, Any]:
    """按 2026-12-01 实抓的 `doubtList[]` 形状映射：`uid`/`nick`/`reqTime`/`msg`/`reason`。"""
    item = raw if isinstance(raw, dict) else {}
    # The transport resolves uid -> uin in one profile batch; 0 means "not known", never a guess.
    uin = str(item.get("friendUin") or "").strip()
    return {
        "flag": str(item.get("uid") or ""),
        "user_id": int(uin) if uin.isdigit() else 0,
        "req_time": str(item.get("reqTime") or ""),
        "user_id_uid": str(item.get("uid") or ""),
        "nick_name": str(item.get("nick") or ""),
        "message": _clean(item.get("msg")),
        "reason": str(item.get("reason") or ""),
        "source": str(item.get("source") or ""),
        "raw": item,
    }


async def _handle(ctx: Any, count: Any = None, **_: Any) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if count not in (None, ""):
        params["count"] = int(count)
    data = await call(ctx, "friend.requests.doubt", params, "doubt friend requests")
    rows = [item for item in (data.get("requests") or []) if isinstance(item, dict)]
    return {"count": len(rows), "requests": [_row(item) for item in rows]}


class GetDoubtFriendsAddRequestAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
