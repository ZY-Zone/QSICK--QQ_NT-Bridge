"""获取消息.

先查本地库，查不到才问载荷。

为什么要跨库查：`ctx.store` 是**主实例**（默认实例）的库——实测就是
`data/instances/C0/messages.db`，一个只有一条占位行的空库。真实消息落在各账号自己的实例库
或全局消息缓存里。原先只查 `ctx.store`，于是任何消息都"不在缓存里"，转而问载荷的
`messageRefs`（进程内 Map，会话一重启就空），最终回一句"这条消息本会话没见过"——
看着像消息不存在，其实是查错了库。

这和媒体反查是同一个坑，所以复用同一份候选顺序（`media_lookup.candidate_stores`）：
请求账号自己的实例库 → 上下文库 → 全局缓存 → 主实例 → 其余实例。
"""

from __future__ import annotations

import asyncio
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
from qsick.onebot.media_lookup import candidate_stores, find_message
from qsick.protocol import elements as E


async def _cached_seq(ctx: Any, seq: int, group_id: Any, user_id: Any) -> Any | None:
    """Find a cached message by conversation sequence.

    Reply payloads for images and faces often carry a `message_id` that is a
    related record id, not the target's stored id.  The sequence, however, is
    conversation-local and is present on both the reply and the cached target.
    Search every candidate store before falling back to the native history
    call -- the latter takes a message id in QQNT, while the OneBot-facing
    history actions expose a sequence, so a sequence-only history request is
    not reliable for an uncached target.
    """
    if seq <= 0:
        return None
    if group_id not in (None, "", 0, "0"):
        chat_type, chat_id = "group", group_id
    elif user_id not in (None, "", 0, "0"):
        chat_type, chat_id = "private", user_id
    else:
        return None
    for store in candidate_stores(ctx):
        finder = getattr(store, "find_seq", None)
        if not callable(finder):
            continue
        try:
            found = await asyncio.to_thread(finder, chat_type, chat_id, seq)
        except Exception:  # noqa: BLE001 - one broken store must not block the rest
            continue
        if found is not None:
            return found
    return None


async def _handle(ctx: Any, message_id: int = 0, message_seq: Any = None,
                  group_id: Any = None, user_id: Any = None, **_: Any) -> dict[str, Any]:
    try:
        wanted_seq = int(message_seq) if message_seq not in (None, "", 0, "0") else 0
    except (TypeError, ValueError):
        wanted_seq = 0
    if wanted_seq > 0:
        cached = await _cached_seq(ctx, wanted_seq, group_id, user_id)
        if cached is not None:
            return message_json(ctx, cached)

    if message_id:
        stored = find_message(ctx, message_id)
        if stored is not None:
            return message_json(ctx, stored)
        # The compact reference index survives even when the caller only has the
        # message id. It gives the history fallback the conversation and seq
        # without requiring the process-local messageRefs map.
        if message_seq in (None, "", 0, "0"):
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
                message_seq = ref.get("seq")
                if str(ref.get("chat_type")) == "group":
                    group_id = ref.get("chat_id")
                else:
                    user_id = ref.get("chat_id")
    # A Milky get_message addresses a sequence, and the bridge may have
    # resolved it from history without putting it back into messageRefs.
    # Read the anchored history row directly before falling back to the
    # process-local native index.
    if message_seq not in (None, "", 0, "0"):
        try:
            seq = int(message_seq)
        except (TypeError, ValueError):
            seq = 0
        if seq > 0 and (group_id not in (None, "") or user_id not in (None, "")):
            params = {"message_seq": seq, "count": 3}
            op = "history.group" if group_id not in (None, "") else "history.private"
            params["group_id" if op == "history.group" else "user_id"] = (
                group_id if op == "history.group" else user_id)
            data = await call(ctx, op, params, "get message history")
            for item in data.get("messages", []) if isinstance(data, dict) else []:
                if not isinstance(item, dict) or str(item.get("message_seq")) != str(seq):
                    continue
                return message_json_payload(ctx, item)
    if not message_id:
        raise ActionError(f"message {message_id!r} is not in the cache", models.NOT_FOUND)
    # 本地确实没有（例如消息早于本进程的缓存），才让会话自己去找。
    data = await call(ctx, "message.get", {"message_id": message_id}, "get message")
    return message_json_payload(ctx, data)


class GetMsgAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
