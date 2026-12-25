"""检查能否发送图片."""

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


async def _handle(ctx: Any, **_: Any) -> dict[str, Any]:
    # The signature transport now has an NTV2 image upload/send path.  In
    # normal mode its account is routed through the injected transport, whose
    # name is not "signature", so also match the active signature account.
    # The plain headless/pipe transports still do not advertise this here.
    transport_name = getattr(getattr(ctx, "transport", None), "name", "")
    if transport_name in ("mock", "signature"):
        return {"yes": True}
    runtime = getattr(ctx, "runtime", None)
    signature = getattr(runtime, "signature", None) if runtime is not None else None
    if signature is not None:
        try:
            status = signature.status()
            account = str((status.get("account") or {}).get("uin") or "").strip()
            wanted = str(getattr(ctx, "self_id", 0) or "").strip()
            if account and account == wanted:
                return {"yes": True}
        except Exception:  # noqa: BLE001 - a status probe must not break capability reporting
            pass
    return {"yes": False}


class CanSendImageAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
