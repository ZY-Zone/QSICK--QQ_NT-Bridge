"""获取运行状态。

与 WebUI 同源：读 `runtime.session_rows()`——会话行就是 WebUI 账号页渲染的那份内存快照
（每会话的 `running` / `logged_in` / `account`），由各会话自己的状态推送维护。

以前这里读 `ctx.login`，那是**运行时级视图**（"至少有一个实例在线"），于是：
  * `online`/`good` 两个号回同一个值，A 号掉线而 B 号在线时仍报在线；
  * `nickname` 取主实例的，多账号下答的是另一个号的昵称。
`get_login_info` 早前就修过同一类问题（改用 `ctx.login_state_for()`），`get_status` 漏了。

顺序：会话行 → 请求账号的登录态 → 运行时视图。前两个都按账号，最后一个只在没有会话
（非 pipe 部署）且拿不到登录态时兜底。
"""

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


def _session_row(ctx: Any, user_id: int) -> dict[str, Any] | None:
    """This account's row from the snapshot the WebUI renders, or None when it has none."""
    rows = getattr(getattr(ctx, "runtime", None), "session_rows", None)
    if not callable(rows):
        return None
    try:
        candidates = rows() or []
    except Exception:  # noqa: BLE001 - a status answer must not fail over its own lookup
        return None
    wanted = str(user_id)
    for row in candidates:
        if not isinstance(row, dict):
            continue
        if str((row.get("account") or {}).get("uin") or "") == wanted:
            return row
    return None


def _runtime_status(ctx: Any, user_id: int) -> dict[str, Any] | None:
    """The runtime's own answer for this account, when it has one.

    `Runtime.account_status` is the single implementation: the heartbeat and the accounts page call
    it too, so going through it here is what keeps the three answers identical rather than merely
    similar.
    """
    resolver = getattr(getattr(ctx, "runtime", None), "account_status", None)
    if not callable(resolver):
        return None
    try:
        status = resolver(user_id)
    except Exception:  # noqa: BLE001 - a status answer must not fail over its own lookup
        return None
    return status if isinstance(status, dict) and status else None


async def _handle(ctx: Any, **_: Any) -> dict[str, Any]:
    user_id = ctx.self_id
    status = _runtime_status(ctx, user_id)
    if status is not None:
        return {
            "online": bool(status.get("online")),
            "good": bool(status.get("good")),
            "user_id": status.get("user_id") or user_id,
            "nickname": str(status.get("nickname") or ""),
        }
    row = _session_row(ctx, user_id)
    if row is not None:
        account = row.get("account") or {}
        logged_in = bool(row.get("logged_in"))
        return {
            # `online` means "this account can be used", so it needs both the process and the login:
            # a session that is up but not logged in is not online, whatever its connection says.
            "online": bool(row.get("running")) and logged_in,
            "good": logged_in,
            "user_id": user_id,
            "nickname": str(account.get("nickname") or ""),
        }
    state = ctx.login_state_for() if hasattr(ctx, "login_state_for") else None
    if state is not None:
        logged_in = bool(state.logged_in)
        return {
            # `LoginState.online` defaults to True and is only cleared on logout, so it must be
            # combined with `logged_in` -- otherwise an account with a state row but no session reads
            # as online.
            "online": logged_in and bool(state.online),
            "good": logged_in,
            "user_id": user_id,
            "nickname": str(state.nickname or ""),
        }
    return {
        "online": bool(ctx.login.online and ctx.login.logged_in),
        "good": bool(ctx.login.logged_in),
        "user_id": user_id,
        "nickname": str(ctx.login.nickname or ""),
    }


class GetStatusAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
