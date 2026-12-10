"""获取待处理的群通知（入群申请、邀请、管理员变动）.

这是**唯一**能拿到两样东西的地方：

* 申请人的 uid —— `flag` 之外的另一个必需信息。OLPush 帧里只有 uid，而申请人通常不在任何我们
  在的群里，所以 uid→uin 表无法解析；这就是事件流里 `user_id` 曾经是 0 的原因。
* `flag`（内核叫 `seq`）—— 审批时必须回传的不透明字符串。

两者都来自内核的通知列表，不是从消息事件里推出来的。
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

from qsick.onebot.actions.base import Action, ActionError, call
from qsick.onebot import models
from qsick.onebot.media_lookup import candidate_stores
from qsick.protocol import pb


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


_INVITE_TYPE = 1





def _invite_card(element: Any) -> dict[str, Any] | None:
    """Extract the qun.invite card fields the reference implementation uses to synthesize a request."""
    data = getattr(element, "data", {}) or {}
    raw = data.get("data")
    if not isinstance(raw, str) or "qun.invite" not in raw and "group/invite_join" not in raw:
        return None
    try:
        payload = json.loads(raw)
        jump = str((((payload.get("meta") or {}).get("news") or {}).get("jumpUrl") or ""))
        query = parse_qs(urlsplit(jump).query)
        group = int((query.get("groupcode") or [0])[0])
        seq = str((query.get("msgseq") or [""])[0])
        sender = str((query.get("senderuin") or [""])[0])
        receiver = str((query.get("receiveruin") or [""])[0])
        name = str((query.get("groupname") or [""])[0])
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not group or not seq.isdigit():
        return None
    return {"flag": seq, "seq": seq, "type": _INVITE_TYPE, "status": 1,
            "group_id": group, "group_name": name,
            "user_id_uid": receiver, "nickname": "",
            "inviter_uid": sender, "inviter_nickname": "",
            "comment": "", "action_time": "", "doubt": False,
            "target_user_uid": receiver}


async def _cached_invites(ctx: Any) -> list[dict[str, Any]]:
    """Invitation cards carry the same msgseq that operational APIs accept.

    getSingleScreenNotifies does not expose type 22 on this client, but the
    qun.invite ark card does carry groupcode/msgseq/senderuin. the reference implementation builds a
    synthetic type=1 notify from exactly these fields.
    """
    joined: set[int] = set()
    try:
        listed = await call(ctx, "group.list", {}, "group membership")
        rows = listed if isinstance(listed, list) else listed.get("groups", [])
        joined = {int(row.get("group_id") or 0) for row in rows if isinstance(row, dict)}
    except Exception:  # noqa: BLE001
        joined = set()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    account = str(getattr(ctx, "account", "") or "")
    for store in candidate_stores(ctx):
        recent = getattr(store, "recent", None)
        if not callable(recent):
            continue
        try:
            messages = recent(500, account=account)
        except TypeError:
            messages = recent(500)
        for message in messages or []:
            for element in getattr(message, "elements", []) or []:
                card = _invite_card(element)
                if not card or card["seq"] in seen or card["group_id"] in joined:
                    continue
                seen.add(card["seq"])
                out.append(card)
    return out


async def _handle(ctx: Any, count: Any = None, timeout_ms: Any = None, doubt: Any = None,
                  include_all: Any = False, group_id: Any = None, **_: Any) -> dict[str, Any]:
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
    if include:
        known = {str(item.get("flag") or "") for item in notifies}
        try:
            cards = await _cached_invites(ctx)
        except Exception:  # noqa: BLE001 - notifications stay usable
            cards = []
        notifies.extend(_row(item) for item in cards
                        if str(item.get("flag") or "") not in known)
    if group_id not in (None, ""):
        try:
            wanted = int(group_id)
        except (TypeError, ValueError):
            raise ActionError("get_group_notices: group_id must be a positive integer",
                              models.BAD_REQUEST) from None
        if wanted <= 0:
            raise ActionError("get_group_notices: group_id must be a positive integer",
                              models.BAD_REQUEST)
        notifies = [item for item in notifies
                    if int(item.get("group_id") or 0) == wanted]
    return {
        "count": len(notifies),
        "doubt": bool(data.get("doubt")),
        "notifies": notifies,
    }


class GetGroupNoticesAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
