"""OneBot adapter for `delete_essence_msg`.

与 `set_essence_msg` 同一套补齐规则（见 `._essence_params`）；内核参数集完全一样，只是方法不同。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call

from ._essence_params import essence_params

OP = "delete_essence_msg"


async def _handle(ctx: Any, message_id: Any = None, group_id: Any = None,
                  msg_seq: Any = None, msg_random: Any = None, **_: Any) -> dict[str, Any]:
    payload = essence_params(OP, ctx, message_id, group_id, msg_seq, msg_random)
    result = await call(ctx, OP, payload, "remove essence message")
    out: dict[str, Any] = {"message_id": payload["message_id"],
                           "group_id": int(payload["group_id"])}
    if isinstance(result, dict) and "ok" in result:
        out["ok"] = result["ok"]
    return out


class DeleteEssenceMsgAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
