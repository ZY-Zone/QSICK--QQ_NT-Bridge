"""检查能否发送语音."""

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
    # Signature mode now has the NTV2 voice upload/send path.  Match the
    # active signature account as well: normal mode routes it through the
    # injected facade, whose name is not "signature".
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


class CanSendRecordAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
