"""获取合并转发内容 (OneBot v11).

Accepts either a numeric message ID (the forward's own message) or a forward
resource ID. Native retrieval is the verified `getMultiMsg` path; children are
already canonical messages, so they are returned as standard `node` segments.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from qsick.onebot.actions.base import Action, ActionError, call, forward_node_json
from qsick.onebot.media_lookup import candidate_stores

WHERE = "get forward message"


async def _handle(ctx: Any, id: str = "", message_id: Any = None, chat_type: str = "",
                  chat_id: Any = None, root_msg_id: Any = None, **_: Any) -> dict[str, Any]:
    res_id = str(id or message_id or "").strip()
    if not res_id:
        raise ActionError("get_forward_msg requires id or message_id")
    kind = str(chat_type or "").strip()
    target = chat_id
    stored = None
    if not kind or target in (None, ""):
        # Fall back to the stored message, which knows its own conversation.
        stored = _lookup(ctx, res_id)
        if stored is not None:
            kind = stored.chat_type
            target = stored.chat_id
    if kind not in ("group", "private") or target in (None, ""):
        # No cached conversation (after restart, or the caller only has the
        # forward resource id): use the service-side LongMsg resource.
        data = await call(ctx, "forward.get.by_resid", {"res_id": res_id}, WHERE)
        nodes = data.get("message") or []
        if not isinstance(nodes, list) or not nodes:
            raise ActionError(f"{WHERE}: forward returned no readable messages")
        return {"message": nodes, "messages": [
            forward_node_json({
                "sender": {"uin": n["data"].get("user_id", 0),
                           "nickname": n["data"].get("nickname", "")},
                "time": n["data"].get("time", 0),
                "elements": n["data"].get("content", []),
            }) for n in nodes
        ]}
    chat = {"type": kind, "id": str(target)}
    # `getMultiMsg(peer, rootMsgId, resId)` has three distinct ids: the
    # forward card's message id is the root, the resource is resId. Passing
    # the resId as both fails with a generic server error.
    root = str(root_msg_id or getattr(stored, "message_id", "") or id or "")
    data = await call(ctx, "forward.get", {
        "res_id": res_id, "chat": chat,
        **({"root_msg_id": root} if root else {}),
    }, WHERE)
    nodes = data.get("message") or []
    if not isinstance(nodes, list) or not nodes:
        raise ActionError(f"{WHERE}: forward returned no readable messages")
    # Keep a legacy key for existing QSICK callers, but `message` is the v11 shape.
    return {"message": nodes, "messages": [forward_node_json({"sender": {"uin": n["data"].get("user_id", 0), "nickname": n["data"].get("nickname", "")}, "time": n["data"].get("time", 0), "elements": n["data"].get("content", [])}) for n in nodes]}


def _lookup(ctx: Any, raw: str) -> Any:
    try:
        message_id = int(raw)
    except (TypeError, ValueError):
        message_id = 0
    for store in candidate_stores(ctx):
        getter = getattr(store, "get", None)
        if callable(getter) and message_id:
            try:
                found = getter(message_id)
            except Exception:  # noqa: BLE001
                found = None
            if found is not None:
                return found
        lookup = getattr(store, "forward_contexts", None)
        if callable(lookup):
            try:
                refs = lookup(str(raw), account=str(getattr(ctx, "account", "") or ""))
            except Exception:  # noqa: BLE001
                refs = []
            if refs:
                row = refs[0]
                return SimpleNamespace(chat_type=row.get("chat_type"),
                                       chat_id=row.get("chat_id"),
                                       message_id=row.get("message_id"))
    return None


class GetForwardMsgAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
