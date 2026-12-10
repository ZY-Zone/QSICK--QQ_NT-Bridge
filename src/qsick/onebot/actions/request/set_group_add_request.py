"""处理群请求（同意 / 拒绝 / 忽略）.

OneBot 的 `flag` 是审批时原样回传的不透明字符串。真正能审批的值是内核通知对象的 `seq`，
它**不在**入群申请的事件里 —— 事件只有群号、申请人 uid 与附言，所以要先 `get_group_notices`
查一次拿到 `flag`，再调这里。

为了让消费者不必自己补这一步，事件里发的是**自描述**的复合 flag：

    group:<群号>:<申请人 uid>

`set_group_add_request` 认得出这种形式，替调用方去待处理列表里换成真 `seq`（以及 `doubt` 桶）。
下面三种输入都接受：

* 纯数字 —— 就是内核的 `seq`，原样透传；
* `group:<群号>:<uid>` —— 事件里给的形式，按群号 + uid 去 `group.notices` 里查；
* 任何其它字符串 —— 当作 `seq` 透传，内核对不上会自己报错（不去猜它是什么）。

本次修复的三处：

* 老实现调 `request.group`，而 payload 里没有这个 op —— 每次调用都回
  `Unsupported operation: request.group`。这与 `download_file`、`oidb_call` 是同一类缺陷：
  动作声明了一个不存在的 op，"已实现"只体现在目录里。
* `type` 在老实现里是必填的字符串，可它只用来区分 add / invite；内核的 `operateSysNotify`
  要的是通知的类型码。现在把它当可选的数值透传，缺省 0 由内核按 `seq` 判定。
* 事件里的复合 flag 原先无法用于审批 —— 消费者拿到 request 事件却批不了。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call

#: OneBot 的 `sub_type` / `type` -> 内核操作。`NTGroupRequestOperateTypes`：1 同意 / 2 拒绝 / 3 忽略。
_ACTIONS = {"agree": "agree", "approve": "agree", "refuse": "refuse", "reject": "refuse",
            "ignore": "ignore"}

#: 复合 flag 的前缀，与 `olpush.PushEventMapper._group_request` 里发的形式对应。
_COMPOSITE_PREFIX = "group:"


async def _resolve_flag(ctx: Any, flag: str) -> tuple[str, bool | None]:
    """把 flag 换成内核的 `seq`，并顺带带回它所在的 `doubt` 桶。

    只有复合形式需要查列表；数字和未知字符串都原样返回（未知的交给内核判定，不猜）。
    """
    if not flag.startswith(_COMPOSITE_PREFIX):
        return flag, None
    parts = flag.split(":")
    if len(parts) < 3 or not parts[1] or not parts[2]:
        raise ActionError(f"set_group_add_request: malformed flag {flag!r}; "
                          "expected group:<group_id>:<user_uid>", models.BAD_REQUEST)
    group_id, uid = parts[1], parts[2]
    data = await call(ctx, "group.notices", {}, "group notices")
    rows = [row for row in (data.get("notifies") or [])
            if isinstance(row, dict)
            and str(row.get("group_id") or "") == group_id
            and str(row.get("user_id_uid") or "") == uid]
    if not rows:
        raise ActionError(
            f"set_group_add_request: no pending group notification matches {flag} "
            "(it may already be handled, or the list has not arrived yet)",
            models.BAD_REQUEST)
    # 同一申请人可能既有待处理、又有历史行；优先 `status == 0`（待处理），仍并列就取第一条。
    pending = [row for row in rows if not row.get("status")]
    row = (pending or rows)[0]
    seq = str(row.get("flag") or row.get("seq") or "")
    if not seq:
        raise ActionError(f"set_group_add_request: the notification for {flag} carries no seq",
                          models.BAD_REQUEST)
    return seq, bool(row.get("doubt"))


async def _handle(ctx: Any, flag: str = "", sub_type: str = "", approve: Any = True,
                  reason: str = "", type: Any = "", group_id: Any = None,
                  doubt: Any = None, **_: Any) -> dict[str, Any]:
    if not flag:
        raise ActionError("set_group_add_request: flag is required "
                          "(the request event carries one, or read get_group_notices)",
                          models.BAD_REQUEST)
    seq, row_doubt = await _resolve_flag(ctx, str(flag))
    request_type = sub_type or (str(type) if isinstance(type, str) else "")
    agreed = approve in (True, "true", 1, "1")
    invite = request_type in ("invite", "invited_join_request")
    payload: dict[str, Any] = {"seq": seq, "action": _ACTIONS["agree" if agreed else "refuse"]}
    # `type` doubles as the OneBot sub-type string and the kernel's numeric notify type. A numeric
    # value is passed through; a string is not, because it means add/invite rather than a notify type.
    if invite:
        # The reference implementation synthesizes the qun.invite card as GroupNotify type=1 with
        # doubt=false; that is the shape operateSysNotify accepts.
        payload["type"] = 1
        payload["doubt"] = False
    elif isinstance(type, int) and not isinstance(type, bool):
        payload["type"] = type
    if group_id not in (None, ""):
        payload["group_code"] = str(group_id)
    if reason:
        payload["postscript"] = str(reason)
    # Which bucket the notification was found in, as `get_group_notices` reported it.
    #
    # `operateSysNotify(doubt, ...)` takes that flag as its first argument, and the client looks the
    # notification up in the list that flag selects. Passing `false` for a row that came from the
    # `true` bucket asks it to act on something that is not in the list it is looking at.
    #
    # 复合 flag 的桶由 `_resolve_flag` 查出来；老调用方显式传的 `doubt` 优先。
    # Omitted means false, which is what every earlier caller sent -- so a caller that does not know
    # about the field keeps behaving exactly as before.
    if doubt not in (None, "") and not invite:
        payload["doubt"] = doubt in (True, "true", 1, "1")
    elif row_doubt is not None and not invite:
        payload["doubt"] = row_doubt
    result = await call(ctx, "group.request.operate", payload, "handle group request")
    out: dict[str, Any] = {"flag": seq, "action": payload["action"]}
    if request_type:
        out["sub_type"] = request_type
    if "doubt" in payload:
        out["doubt"] = payload["doubt"]
    if result.get("result") is not None:
        out["result"] = result["result"]
    return out


class SetGroupAddRequestAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
