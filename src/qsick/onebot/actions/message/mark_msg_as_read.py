"""标记已读."""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call
from qsick.onebot.media_lookup import candidate_stores


async def _handle(ctx: Any, message_id: int = 0, group_id: Any = None,
                  user_id: Any = None, message_seq: Any = None,
                  time: Any = None, **_: Any) -> dict[str, Any]:
    if message_id and (group_id in (None, "") and user_id in (None, "")
                       or message_seq in (None, "", 0, "0")):
        ref = None
        for store in candidate_stores(ctx):
            lookup = getattr(store, "ref", None)
            if not callable(lookup):
                continue
            try:
                ref = lookup(int(message_id))
            except (TypeError, ValueError):
                ref = None
            if ref:
                break
        if ref:
                if str(ref.get("chat_type")) == "group":
                    group_id = group_id if group_id not in (None, "") else ref.get("chat_id")
                else:
                    user_id = user_id if user_id not in (None, "") else ref.get("chat_id")
                if message_seq in (None, "", 0, "0"):
                    message_seq = ref.get("seq")
                if time in (None, ""):
                    time = ref.get("time")
    payload: dict[str, Any] = {"message_id": message_id}
    for key, value in (("group_id", group_id), ("user_id", user_id),
                       ("message_seq", message_seq), ("time", time)):
        if value not in (None, ""):
            payload[key] = value
    return await call(ctx, "message.read", payload, "mark as read")


class MarkMsgAsReadAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
