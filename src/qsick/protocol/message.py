"""Normalized message model shared by events, the store and the actions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .elements import Element, normalize_all, preview


@dataclass(slots=True)
class Message:
    message_id: int
    seq: int
    time: int
    chat_type: str  # group | private
    chat_id: int
    sender_uin: int
    #: 群名（私聊为空）。事件里的 `group_name` 从这里来，与 NapCat 的 `peerName` 同源。
    #: 放在这里而不是 chat_id 后面：带默认值的字段不能排在无默认值字段之前。
    chat_name: str = ""
    sender_name: str = ""
    sender_uid: str = ""
    card: str = ""
    role: str = "member"
    account: str = ""
    elements: list[Element] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    native: dict[str, Any] = field(default_factory=dict)

    @property
    def is_group(self) -> bool:
        return self.chat_type == "group"

    @property
    def text(self) -> str:
        return preview(self.elements, limit=10_000)

    @property
    def sender_label(self) -> str:
        """`昵称（QQ号）` — both halves are needed, for different readers.

        The nickname is what a person recognises; the number is the only part a client can act on
        (mention, look up, correlate with a log line). Showing one alone loses the other: a name
        matching several members is ambiguous, and a bare number says nothing at a glance.
        """
        name = self.sender_name.strip()
        uin = self.sender_uin
        if name and uin:
            return f"{name}（{uin}）"
        if name:
            return name
        if uin:
            return str(uin)
        return "未知"

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> "Message":
        chat = payload.get("chat") or {}
        sender = payload.get("sender") or {}
        chat_type = str(chat.get("type") or payload.get("chat_type") or "group")
        chat_id = _int(chat.get("id", payload.get("group_id", payload.get("chat_id", 0))))
        return cls(
            message_id=_int(payload.get("message_id")),
            seq=_int(payload.get("seq", payload.get("message_seq"))),
            time=_int(payload.get("time")),
            chat_type=chat_type,
            chat_id=chat_id,
            chat_name=str(chat.get("name") or payload.get("chat_name") or ""),
            # `uin` is the internal name; `user_id` is what an OneBot event calls it. Reading only
            # the internal one recorded sender 0 for **every** cached message, because the cache
            # feeds this the event's own `sender` object (`{user_id, nickname, card, role}`). That
            # made the sender look like "nobody" in the message page and left the cache unable to
            # answer "who wrote this" at all.
            sender_uin=_int(sender.get("uin", sender.get("user_id", payload.get("user_id", 0)))),
            sender_name=str(sender.get("nickname") or sender.get("name") or sender.get("card") or ""),
            sender_uid=str(sender.get("uid") or ""),
            card=str(sender.get("card") or ""),
            role=str(sender.get("role") or "member"),
            elements=normalize_all(payload.get("elements")),
            account=str(payload.get("account") or ""),
            raw=payload,
            native=payload.get("native") if isinstance(payload.get("native"), dict) else {},
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "seq": self.seq,
            "time": self.time,
            "chat": {"type": self.chat_type, "id": self.chat_id},
            "sender": {
                "uin": self.sender_uin,
                "uid": self.sender_uid,
                "nickname": self.sender_name,
                "card": self.card,
                "role": self.role,
            },
            "elements": [element.to_dict() for element in self.elements],
            "account": self.account,
            "native": self.native,
        }


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
