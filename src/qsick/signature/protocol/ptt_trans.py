"""Voice-to-text transport helpers for ``pttTrans`` (Event 0x210/61).

The synchronous response only acknowledges the request; the recognised text
arrives later on a ``MsgPush`` with ``contentHead.msgType=528`` /
``subType=61``.  The push item echoes the request's native QQ message id, which
is the correlation key.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

from . import oidb
from .errors import MessageSendError
from .proto import pb_fields, pb_message, pb_string, pb_varint

PTT_TRANS_C2C_COMMAND = "pttTrans.TransC2CPttReq"
PTT_TRANS_GROUP_COMMAND = "pttTrans.TransGroupPttReq"
PTT_TRANS_PUSH_TYPE = 528
PTT_TRANS_PUSH_SUBTYPE = 61
PTT_TRANS_TIMEOUT = 20.0


def _signed32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _positive(name: str, value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise MessageSendError(f"pttTrans {name} must be an integer") from exc
    if number <= 0:
        raise MessageSendError(f"pttTrans {name} must be positive")
    return number


def _non_negative(name: str, value: Any) -> int:
    try:
        number = int(value or 0)
    except (TypeError, ValueError) as exc:
        raise MessageSendError(f"pttTrans {name} must be an integer") from exc
    if number < 0:
        raise MessageSendError(f"pttTrans {name} must not be negative")
    return number


def build_ptt_trans_request(
    *,
    is_group: bool,
    msg_id: int,
    sender_uin: int,
    peer_uin: int,
    uuid: str,
    md5: str,
    duration: int,
    size: int,
    voice_format: int,
    file_id: int = 0,
    event_type: int = 0,
) -> bytes:
    """Encode one pttTrans request using the wrapper's fixed flags."""

    msg_id = _positive("msg_id", msg_id)
    sender_uin = _positive("sender_uin", sender_uin)
    peer_uin = _positive("peer_uin", peer_uin)
    uuid = str(uuid or "").strip()
    md5 = str(md5 or "").strip().lower()
    if not uuid:
        raise MessageSendError("pttTrans requires a voice uuid/file token")
    if not md5:
        raise MessageSendError("pttTrans requires a voice md5")
    duration = _non_negative("duration", duration)
    size = _non_negative("size", size)
    voice_format = _non_negative("format", voice_format)
    file_id = _non_negative("file_id", file_id)
    event_type = _non_negative("event_type", event_type)

    if is_group:
        item = (
            pb_varint(1, msg_id)
            + pb_varint(2, sender_uin)
            + pb_varint(3, peer_uin)
            + pb_varint(4, file_id)
            + pb_string(5, md5)
            + pb_varint(6, duration)
            + pb_varint(7, size)
            + pb_varint(8, voice_format)
            + pb_string(9, uuid)
            + pb_varint(10, event_type)
        )
        return (
            pb_varint(1, 1)
            + pb_message(2, item)
            + pb_varint(5, 1)
            + pb_varint(6, 1)
            + pb_varint(10, 0)
        )

    item = (
        pb_varint(1, msg_id)
        + pb_varint(2, sender_uin)
        + pb_varint(3, peer_uin)
        + pb_string(4, uuid)
        + pb_varint(5, duration)
        + pb_varint(6, size)
        + pb_varint(7, voice_format)
        + pb_varint(8, event_type)
        + pb_string(9, md5)
    )
    return (
        pb_varint(1, 2)
        + pb_message(3, item)
        + pb_varint(5, 1)
        + pb_varint(6, 1)
        + pb_varint(10, 0)
    )


@dataclasses.dataclass(slots=True)
class PttTransAck:
    msg_id: int
    err_code: int
    text: str


def parse_ptt_trans_ack(payload: bytes, *, is_group: bool) -> PttTransAck | None:
    """Decode the synchronous result (``None`` when the scene item is absent)."""

    root = pb_fields(bytes(payload or b""))
    item = pb_fields(oidb.field_bytes(root, 2 if is_group else 3))
    if not item:
        return None
    return PttTransAck(
        msg_id=oidb.field_int(item, 1),
        err_code=_signed32(oidb.field_int(item, 2)),
        # These text tags are the result-item positions for an already-
        # transcribed voice; an empty value simply means "await push".
        text=oidb.field_text(item, 9 if is_group else 8),
    )


@dataclasses.dataclass(slots=True)
class PttTransPush:
    msg_id: int
    seq: int
    total_len: int
    offset: int
    chunk_len: int
    text: bytes
    sender_uin: int = 0
    receiver_uin: int = 0


def parse_ptt_trans_push(content: bytes) -> PttTransPush | None:
    """Decode ``MsgBody.msgContent`` of an Event 0x210 subType-61 push."""

    root = pb_fields(bytes(content or b""))
    item = pb_fields(oidb.field_bytes(root, 2))
    if not item:
        return None
    msg_id = oidb.field_int(item, 1)
    if msg_id <= 0:
        return None
    text = oidb.field_bytes(item, 8)
    return PttTransPush(
        msg_id=msg_id,
        seq=oidb.field_int(item, 5),
        total_len=oidb.field_int(item, 4),
        offset=oidb.field_int(item, 6),
        chunk_len=oidb.field_int(item, 7) or len(text),
        text=text,
        sender_uin=oidb.field_int(item, 9),
        receiver_uin=oidb.field_int(item, 10),
    )


@dataclasses.dataclass(slots=True)
class PttTransWaiter:
    """One pending transcription, defensively reassembling UTF-8 chunks."""

    msg_id: int
    future: asyncio.Future[str]
    expected_len: int = 0
    chunks: dict[int, bytes] = dataclasses.field(default_factory=dict)

    def _assemble(self) -> bytes | None:
        if self.expected_len <= 0 or 0 not in self.chunks:
            return None
        cursor = 0
        parts: list[bytes] = []
        for offset in sorted(self.chunks):
            chunk = self.chunks[offset]
            if offset > cursor:
                return None
            if offset + len(chunk) <= cursor:
                continue
            if offset < cursor:
                chunk = chunk[cursor - offset:]
            parts.append(chunk)
            cursor += len(chunk)
        blob = b"".join(parts)
        if len(blob) < self.expected_len:
            return None
        return blob[:self.expected_len]

    def feed(self, push: PttTransPush) -> bool:
        if push.msg_id != self.msg_id or self.future.done():
            return False
        if push.total_len <= 0:
            if not push.text:
                return False
            self.future.set_result(push.text.decode("utf-8", "replace"))
            return True
        self.expected_len = max(self.expected_len, int(push.total_len))
        self.chunks[int(push.offset)] = bytes(push.text)
        blob = self._assemble()
        if blob is None:
            return False
        text = blob.decode("utf-8", "replace")
        if not text:
            return False
        self.future.set_result(text)
        return True


__all__ = [
    "PTT_TRANS_C2C_COMMAND",
    "PTT_TRANS_GROUP_COMMAND",
    "PTT_TRANS_PUSH_SUBTYPE",
    "PTT_TRANS_PUSH_TYPE",
    "PTT_TRANS_TIMEOUT",
    "PttTransAck",
    "PttTransPush",
    "PttTransWaiter",
    "build_ptt_trans_request",
    "parse_ptt_trans_ack",
    "parse_ptt_trans_push",
]
