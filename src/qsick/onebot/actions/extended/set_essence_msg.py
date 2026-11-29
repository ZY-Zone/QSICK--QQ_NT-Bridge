"""OneBot adapter for `set_essence_msg`.

NapCat 的 `set_essence_msg` 只有 `message_id` 一个参数，内核要三个（群号、序号、随机数）。
缺的部分由 `. _essence_params` 从消息缓存补齐；补不出来就明确失败，不猜。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call

from ._essence_params import essence_params

OP = "set_essence_msg"


async def _handle(ctx: Any, message_id: Any = None, group_id: Any = None,
                  msg_seq: Any = None, msg_random: Any = None, **_: Any) -> dict[str, Any]:
    payload = essence_params(OP, ctx, message_id, group_id, msg_seq, msg_random)
    result = await call(ctx, OP, payload, "set essence message")
    out: dict[str, Any] = {"message_id": payload["message_id"],
                           "group_id": int(payload["group_id"])}
    if isinstance(result, dict) and "ok" in result:
        out["ok"] = result["ok"]
    return out


class SetEssenceMsgAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
