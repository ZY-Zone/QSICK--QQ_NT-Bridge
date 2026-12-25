"""Local-history fallback for the recent-contact queries.

QQ's native recent-contact list is a local kernel snapshot rather than a
server API.  When a transport cannot provide that snapshot (the signature
transport), QSICK can still derive recent C2C/group conversations from its
own persisted message stores.  The result intentionally does not invent pin,
unread, or remark metadata that the stores do not carry.
"""

from __future__ import annotations

import inspect
from typing import Any

from .media_lookup import candidate_stores


async def _store_messages(store: Any, limit: int, account: str) -> list[Any]:
    recent = getattr(store, "recent", None)
    if not callable(recent):
        return []
    try:
        messages = recent(limit, account=account)
    except TypeError:
        messages = recent(limit)
    except Exception:  # noqa: BLE001 - one unusable store must not hide the others
        return []
    if inspect.isawaitable(messages):
        # Store methods are synchronous in QSICK, but keep the fallback usable
        # for async test doubles and future stores.
        messages = await messages
    return list(messages or [])


async def build_recent_contacts(ctx: Any, count: int = 50) -> list[dict[str, Any]]:
    """Derive a recent-contact list from QSICK's persisted messages."""

    try:
        wanted = int(count or 50)
    except (TypeError, ValueError):
        wanted = 50
    wanted = max(1, min(500, wanted))
    account = str(getattr(ctx, "account", "") or "")
    limit = min(10_000, max(1_000, wanted * 50))

    conversations: dict[tuple[str, int], dict[str, Any]] = {}
    for store in candidate_stores(ctx):
        for message in await _store_messages(store, limit, account):
            chat_type = str(getattr(message, "chat_type", "") or "")
            if chat_type not in ("private", "group"):
                continue
            try:
                chat_id = int(getattr(message, "chat_id", 0) or 0)
            except (TypeError, ValueError):
                continue
            if chat_id <= 0:
                continue
            message_account = str(getattr(message, "account", "") or "")
            if account and message_account != account:
                continue
            try:
                message_time = int(getattr(message, "time", 0) or 0)
                message_id = int(getattr(message, "message_id", 0) or 0)
            except (TypeError, ValueError):
                continue
            key = (chat_type, chat_id)
            current = conversations.get(key)
            is_newer = current is None or (message_time, message_id) > (
                current["last_time"], current["message_id"],
            )
            sender_uin = int(getattr(message, "sender_uin", 0) or 0)
            sender_name = str(getattr(message, "sender_name", "") or "")
            sender_uid = str(getattr(message, "sender_uid", "") or "")
            chat_name = str(getattr(message, "chat_name", "") or "")
            if is_newer:
                conversations[key] = {
                    "chat_type": chat_type,
                    "chat_id": chat_id,
                    "last_time": message_time,
                    "message_id": message_id,
                    "last_message_id": str(message_id),
                    "sender_uin": sender_uin,
                    "sender_name": sender_name,
                    "sender_uid": sender_uid,
                    "chat_name": chat_name or (current.get("chat_name", "") if current else ""),
                    "card": str(getattr(message, "card", "") or ""),
                    "peer_name": current.get("peer_name", "") if current else "",
                    "peer_uid": current.get("peer_uid", "") if current else "",
                }
            entry = conversations[key]
            if chat_type == "private" and sender_uin == chat_id:
                if sender_name:
                    entry["peer_name"] = sender_name
                if sender_uid:
                    entry["peer_uid"] = sender_uid
            if chat_type == "group" and chat_name and not entry.get("chat_name"):
                entry["chat_name"] = chat_name

    rows: list[dict[str, Any]] = []
    for entry in conversations.values():
        chat_type = entry["chat_type"]
        chat_id = int(entry["chat_id"])
        if chat_type == "group":
            nickname = entry.get("chat_name") or entry.get("sender_name") or ""
        else:
            nickname = entry.get("peer_name") or entry.get("chat_name") or entry.get("sender_name") or ""
        rows.append({
            "chat_type": chat_type,
            "peer_uid": (entry.get("peer_uid") if chat_type == "private" else ""),
            "peer_uin": str(chat_id),
            "nickname": nickname,
            "card": entry.get("card") or "",
            "remark": "",
            "last_message_id": entry["last_message_id"],
            "last_time": entry["last_time"],
            "is_top": False,
        })
    rows.sort(key=lambda row: (int(row["last_time"]), int(row["last_message_id"])), reverse=True)
    return rows[:wanted]


__all__ = ["build_recent_contacts"]
