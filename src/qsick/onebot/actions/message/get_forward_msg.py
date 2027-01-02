"""获取合并转发内容 (OneBot v11).

Accepts either a numeric message ID (the forward's own message) or a forward
resource ID. Native retrieval is the verified `getMultiMsg` path; children are
already canonical messages, so they are returned as standard `node` segments.
"""

from __future__ import annotations

import html
import re
from types import SimpleNamespace
from typing import Any

from qsick.onebot.actions.base import Action, ActionError, call, forward_node_json
from qsick.onebot.media_lookup import candidate_stores
from qsick.protocol.elements import _forward_summary

WHERE = "get forward message"


def _keep_forward_raw(ctx: Any) -> bool:
    """Whether forward nodes should keep their per-segment QQ raw snapshots."""
    config = getattr(ctx, "config", None)
    return bool(getattr(config, "forward_raw_snapshot", False))


def _strip_forward_raw(value: Any) -> Any:
    """Return forward node content without raw snapshots.

    The payload action already omits them when the switch is off, before the result
    crosses the native reply buffer. This mirror keeps transports that predate or ignore
    that option from leaking `raw` into the public action result.
    """
    if isinstance(value, list):
        return [_strip_forward_raw(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {key: item for key, item in value.items() if key != "raw"}
    data = out.get("data")
    if isinstance(data, dict):
        cleaned = dict(data)
        # Unknown elements carry their original QQ object in `data.raw`; it is the
        # snapshot, not part of the extracted segment data, so the switch covers it too.
        if out.get("type") == "unknown":
            cleaned.pop("raw", None)
        for key in ("content", "message"):
            if isinstance(cleaned.get(key), list):
                cleaned[key] = [_strip_forward_raw(item) for item in cleaned[key]]
        out["data"] = cleaned
    return out


def _preview_nodes(xml: str) -> list[dict[str, Any]]:
    """Turn QQ's forward-card preview titles into node segments.

    The native client occasionally refuses to expand a card (result=5), but
    the card XML still contains the sender/text preview lines.  They are not
    the complete 61-message record, so keep each line as a text node rather
    than fabricating images or IDs.
    """
    nodes: list[dict[str, Any]] = []
    for raw in re.findall(r"<title\b[^>]*>(.*?)</title>", xml, re.I | re.S):
        text = html.unescape(re.sub(r"<[^>]+>", "", raw)).strip()
        if not text or ": " not in text:
            continue
        nickname, body = text.split(": ", 1)
        if not nickname or not body:
            continue
        nodes.append({"type": "node", "data": {
            "user_id": 0,
            "nickname": nickname.strip(),
            "time": 0,
            "content": [{"type": "text", "data": {"text": body.strip()}}],
        }})
    return nodes


def _cached_forward(stored: Any) -> dict[str, Any] | None:
    """Recover a forward card from the cached native element/XML."""
    if stored is None:
        return None
    for element in getattr(stored, "elements", None) or []:
        if getattr(element, "type", "") != "forward":
            continue
        data = getattr(element, "data", None) or {}
        xml = str(data.get("xml") or data.get("xml_content") or "")
        if not xml:
            continue
        summary = _forward_summary(data)
        nodes = _preview_nodes(xml)
        if not summary and not nodes:
            continue
        return {
            "message": nodes,
            "messages": [forward_node_json({
                "sender": {"uin": n["data"]["user_id"],
                           "nickname": n["data"]["nickname"]},
                "time": n["data"]["time"],
                "elements": n["data"]["content"],
            }) for n in nodes],
            "summary": summary,
            "preview": True,
        }
    return None


async def _handle(ctx: Any, id: str = "", message_id: Any = None, chat_type: str = "",
                  chat_id: Any = None, root_msg_id: Any = None, msg_id: Any = None,
                  **_: Any) -> dict[str, Any]:
    res_id = str(id or message_id or "").strip()
    if not res_id:
        raise ActionError("get_forward_msg requires id or message_id")
    keep_raw = _keep_forward_raw(ctx)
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
        data = await call(ctx, "forward.get.by_resid", {"res_id": res_id, "keep_raw": keep_raw}, WHERE)
        nodes = data.get("message") or []
        if not isinstance(nodes, list) or not nodes:
            raise ActionError(f"{WHERE}: forward returned no readable messages")
        if not keep_raw:
            nodes = _strip_forward_raw(nodes)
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
    if stored is None and root.isdigit():
        stored = _lookup(ctx, root)
    try:
        data = await call(ctx, "forward.get", {
            "res_id": res_id, "chat": chat,
            "keep_raw": keep_raw,
            **({"root_msg_id": root} if root else {}),
            **({"msg_id": msg_id} if msg_id not in (None, "") else {}),
        }, WHERE)
    except ActionError:
        # Some clients cannot expand the card any more (QQNT result=5), but
        # the cached XML still has its summary and preview titles.
        cached = _cached_forward(stored)
        if cached is not None:
            return cached
        raise
    nodes = data.get("message") or []
    if not isinstance(nodes, list) or not nodes:
        cached = _cached_forward(stored)
        if cached is not None:
            return cached
        raise ActionError(f"{WHERE}: forward returned no readable messages")
    if not keep_raw:
        nodes = _strip_forward_raw(nodes)
    result = {"message": nodes, "messages": [forward_node_json({"sender": {"uin": n["data"].get("user_id", 0), "nickname": n["data"].get("nickname", "")}, "time": n["data"].get("time", 0), "elements": n["data"].get("content", [])}) for n in nodes]}
    for element in getattr(stored, "elements", None) or []:
        if getattr(element, "type", "") == "forward":
            summary = _forward_summary(getattr(element, "data", None) or {})
            if summary:
                result["summary"] = summary
            break
    return result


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
