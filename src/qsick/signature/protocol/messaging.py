"""Minimal message send/receive layer for the signature transport.

Incoming QQ pushes (``trpc.msg.olpush.OlPushService.MsgPush``) are decoded
from CommonMessage into the canonical QSICK Message payload and emitted as::

    {"qsick_cmd": "message.group" | "message.private" | "message.sent",
     "payload": {"message_id", "seq", "time", "chat", "sender",
                 "elements", "account"}}

Outgoing messages use ``MessageSvc.PbSendMsg``.  Text, @ mentions, replies,
QQ faces, market faces, NTV2-hosted images and voice records are supported for sending; inbound NTV2
records (voice) and videos are also decoded, along with their legacy PTT and
VideoFile elements, C2C/group file elements, JSON/XML cards, forward cards and
official-bot markdown (including embedded image links).  A small cache remembers incoming and sent messages so a reply element
can be resolved back to its original sequence and sender UID, and remembers
UIN->UID mappings learned from inbound messages.
"""

from __future__ import annotations

import asyncio
import dataclasses
import html
import json
import logging
import re
import secrets
import time
import uuid
import zlib
from collections import OrderedDict
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from . import oidb
from .clock import ProtocolClock
from .errors import MessageSendError, SignatureError
from .files import (
    DEFAULT_GROUP_FILE_BUS_ID,
    PRIVATE_FILE_EXPIRE_SECONDS,
    PrivateFileUploader,
    build_private_file_extra,
)
from .rich_media import RichMediaUploader
from .proto import (
    ByteReader,
    ByteWriter,
    PbField,
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)
from .ptt_trans import (
    PTT_TRANS_C2C_COMMAND,
    PTT_TRANS_GROUP_COMMAND,
    PTT_TRANS_PUSH_SUBTYPE,
    PTT_TRANS_TIMEOUT,
    PttTransWaiter,
    build_ptt_trans_request,
    parse_ptt_trans_ack,
    parse_ptt_trans_push,
)
from .sso import AppProfile, SsoResponse
from .transport import QqSsoClient

logger = logging.getLogger(__name__)

MSG_PUSH_COMMAND = "trpc.msg.olpush.OlPushService.MsgPush"
PUSH_PARAMS_COMMAND = "trpc.msg.register_proxy.RegisterProxy.PushParams"
SEND_MESSAGE_COMMAND = "MessageSvc.PbSendMsg"
GROUP_RECALL_COMMAND = "trpc.msg.msg_svc.MsgService.SsoGroupRecallMsg"
C2C_RECALL_COMMAND = "trpc.msg.msg_svc.MsgService.SsoC2CRecallMsg"
READED_REPORT_COMMAND = "trpc.msg.msg_svc.MsgService.SsoReadedReport"
GROUP_ESSENCE_COMMAND = 0xEAC
MAX_CACHE = 4096
_SENDABLE_ELEMENTS = frozenset(
    {
        "text",
        "at",
        "reply",
        "face",
        "image",
        "record",
        "video",
        "mface",
        "json",
        "xml",
        "forward",
    }
)
_MAX_CARD_BYTES = 4 * 1024 * 1024
_MULTIMSG_FILE_NAME = re.compile(
    r"^MultiMsg_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_XML_ATTRIBUTE = re.compile(
    r"""([A-Za-z_:][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')"""
)

_GROUP_TYPE = 82
# 9 is ForwardFakePrivateMessage: the structure QQ uses for LongMsg forward
# nodes (subType 4), treated as a private message.
_PRIVATE_TYPES = {9, 166, 208, 529}
_SYS_MSG_0X210 = 528
_ONLINE_DEVICES_SUBTYPE = 349
_DEVICE_KINDS = (
    ("computer", {1, 5, 15}),
    ("phone", {2, 3, 4, 6, 7, 12}),
    ("pad", {8, 9, 10, 11, 13}),
)


# ---------------------------------------------------------------------------
# protobuf helpers
# ---------------------------------------------------------------------------


def _first_bytes(fields: dict[int, list[PbField]], number: int) -> bytes:
    field = pb_first(fields, number)
    if field is None or not isinstance(field.value, (bytes, bytearray)):
        return b""
    return bytes(field.value)


def _first_text(fields: dict[int, list[PbField]], number: int) -> str:
    field = pb_first(fields, number)
    if field is None or not isinstance(field.value, (bytes, bytearray)):
        return ""
    return bytes(field.value).decode("utf-8", "replace")


def _first_int(fields: dict[int, list[PbField]], number: int, default: int = 0) -> int:
    field = pb_first(fields, number)
    if field is None or not isinstance(field.value, int):
        return default
    return field.value


def _all_bytes(fields: dict[int, list[PbField]], number: int) -> list[bytes]:
    return [
        bytes(item.value)
        for item in fields.get(number, [])
        if isinstance(item.value, (bytes, bytearray))
    ]


def _all_ints(fields: dict[int, list[PbField]], number: int) -> list[int]:
    out: list[int] = []
    for item in fields.get(number, []):
        if isinstance(item.value, int):
            out.append(item.value)
        elif isinstance(item.value, (bytes, bytearray)):
            # proto3 packs repeated scalar fields by default; accept both.
            reader = ByteReader(item.value)
            while reader.remaining:
                value = 0
                shift = 0
                for _ in range(10):
                    byte = reader.u8()
                    value |= (byte & 0x7F) << shift
                    if not byte & 0x80:
                        break
                    shift += 7
                out.append(value)
    return out


def _signed32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _market_face_reserve() -> bytes:
    """The 44-byte MarketFace.pbReserve observed from QQ NT."""

    def size(width: int, height: int) -> bytes:
        return pb_varint(1, width) + pb_varint(2, height)

    previews = pb_message(1, size(300, 300)) + pb_message(1, size(200, 200))
    originals = pb_message(9, size(300, 300)) + pb_message(9, size(200, 200))
    return (
        previews
        + pb_varint(2, 0)
        + pb_bytes(5, b"")
        + pb_varint(6, 0)
        + pb_varint(7, 0)
        + pb_varint(8, 1)
        + originals
        + pb_varint(10, 0)
    )


def _xml_safe_text(value: Any) -> str:
    cleaned = "".join(
        char
        for char in str(value)
        if char in "\t\n\r" or ord(char) >= 0x20
    )
    return html.escape(cleaned, quote=True)


def build_forward_card_xml(
    *,
    res_id: str,
    summary: str = "",
    source: str = "",
    prompt: str = "",
    count: int = 0,
    news: list[Any] | None = None,
    file_name: str = "",
) -> str:
    """Build the serviceID 35 RichMsg preview for a flat merged forward."""

    if not res_id:
        raise MessageSendError("forward card requires a res_id")
    entries = list(news or [])
    try:
        total = int(count or 0)
    except (TypeError, ValueError):
        total = 0
    if total <= 0:
        total = max(len(entries), 1)
    source_text = str(source or "聊天记录")
    prompt_text = str(prompt or "[聊天记录]")
    summary_text = str(summary or (
        f"查看{total}条转发消息" if total > 1 else "查看转发消息"
    ))
    uniseq = str(file_name or uuid.uuid4())
    titles: list[str] = []
    for item in entries[:4]:
        if isinstance(item, Mapping):
            text = item.get("text", "")
        else:
            text = item
        titles.append(
            '<title color="#777777" size="26">'
            + _xml_safe_text(text)
            + "</title>"
        )
    escaped_source = _xml_safe_text(source_text)
    return (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes'?> "
        '<msg serviceID="35" templateID="1" action="viewMultiMsg"'
        f' brief="{_xml_safe_text(prompt_text)}"'
        f' m_fileName="{_xml_safe_text(uniseq)}"'
        f' m_resid="{_xml_safe_text(res_id)}"'
        f' tSum="{total}" flag="3">'
        '<item layout="1"> '
        f'<title color="#000000" size="34">{escaped_source}</title>'
        + "".join(titles)
        + " <hr></hr> "
        f'<summary color="#808080">{_xml_safe_text(summary_text)}</summary>'
        "</item> "
        f'<source name="{escaped_source}"></source>'
        " </msg>"
    )


def build_market_face_elem(data: Mapping[str, Any]) -> tuple[bytes, dict[str, Any]]:
    emoji_id = str(
        data.get("emoji_id")
        or data.get("sticker_id")
        or data.get("id")
        or ""
    ).strip()
    key = str(data.get("key") or "")
    if not emoji_id:
        raise MessageSendError("mface requires emoji_id")
    try:
        face_guid = bytes.fromhex(emoji_id)
    except ValueError as exc:
        raise MessageSendError(
            "mface emoji_id must be hexadecimal GUID bytes"
        ) from exc
    if not face_guid:
        raise MessageSendError("mface emoji_id must not be empty")
    if not key:
        raise MessageSendError(
            "mface requires key (taken from a received market face)"
        )
    try:
        package_id = int(
            data.get("emoji_package_id", data.get("pack_id", 0)) or 0
        )
    except (TypeError, ValueError) as exc:
        raise MessageSendError(
            "mface emoji_package_id must be an integer"
        ) from exc
    if package_id < 0:
        raise MessageSendError("mface emoji_package_id must not be negative")
    summary = str(
        data.get("summary") or data.get("name") or "[商城表情]"
    )
    market = (
        pb_string(1, summary)
        + pb_varint(2, 6)
        + pb_varint(3, 1)
        + pb_bytes(4, face_guid)
        + pb_varint(5, package_id)
        + pb_varint(6, 3)
        + pb_string(7, key)
        + pb_varint(9, 0)
        + pb_varint(10, 200)
        + pb_varint(11, 200)
        + pb_bytes(13, _market_face_reserve())
    )
    canonical = {
        "type": "mface",
        "data": {
            "emoji_id": emoji_id.lower(),
            "emoji_package_id": package_id,
            "key": key,
            "summary": summary,
        },
    }
    return pb_message(6, market), canonical


def build_card_elem(
    etype: str, data: Mapping[str, Any]
) -> tuple[bytes, dict[str, Any]]:
    raw_value = (
        data.get("data") or data.get("content") or data.get("text") or ""
    )
    if isinstance(raw_value, (dict, list)):
        content = json.dumps(raw_value, ensure_ascii=False)
    else:
        content = str(raw_value)
    if not content.strip():
        raise MessageSendError(f"{etype} card must not be empty")
    content_bytes = content.encode("utf-8")
    if len(content_bytes) > _MAX_CARD_BYTES:
        raise MessageSendError(
            f"{etype} card exceeds the {_MAX_CARD_BYTES} byte limit"
        )
    if etype == "xml":
        if not content.lstrip("\ufeff \t\r\n").startswith("<"):
            raise MessageSendError("xml card must start with '<'")
        try:
            service_id = int(
                data.get(
                    "service_id",
                    data.get("serviceId", data.get("sub_type", 35)),
                )
                or 35
            )
        except (TypeError, ValueError) as exc:
            raise MessageSendError(
                "xml card service_id must be an integer"
            ) from exc
        if service_id < 0:
            raise MessageSendError("xml card service_id must not be negative")
        payload = b"\x01" + zlib.compress(content_bytes)
        return (
            pb_message(
                12,
                pb_bytes(1, payload) + pb_varint(2, service_id),
            ),
            {"type": "xml", "data": {"data": content}},
        )
    try:
        json.loads(content.lstrip("\ufeff \t\r\n"))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise MessageSendError("json card is not valid JSON") from exc
    payload = b"\x01" + zlib.compress(content_bytes)
    return (
        pb_message(51, pb_bytes(1, payload)),
        {"type": "json", "data": {"data": content}},
    )


# ---------------------------------------------------------------------------
# cache model
# ---------------------------------------------------------------------------


@dataclasses.dataclass(slots=True)
class CachedMessage:
    message_id: int
    seq: int
    time: int
    chat_type: str
    chat_id: int
    sender_uin: int
    sender_uid: str
    sender_nickname: str
    sender_card: str
    sender_role: str
    elements: list[dict[str, Any]]
    account: str
    chat_name: str = ""
    self_sent: bool = False
    random: int = 0
    client_sequence: int = 0
    nt_sequence: int = 0
    server_sequence: int = 0
    native_msg_id: int = 0
    raw_elements: list[bytes] = dataclasses.field(default_factory=list)

    def payload(self) -> dict[str, Any]:
        chat: dict[str, Any] = {"type": self.chat_type, "id": self.chat_id}
        if self.chat_name:
            chat["name"] = self.chat_name
        return {
            "message_id": self.message_id,
            "seq": self.seq,
            "time": self.time,
            "chat": chat,
            "sender": {
                "uin": self.sender_uin,
                "uid": self.sender_uid,
                "nickname": self.sender_nickname,
                "card": self.sender_card,
                "role": self.sender_role,
            },
            "elements": self.elements,
            "account": self.account,
        }


def _sender_extra_from_rich_text(rich_text: bytes) -> dict[str, object]:
    """Extract sender metadata from the first Elem.extraInfo entry.

    QQNT carries this metadata on one of the message's elements (Elem f16).
    The fields are nick f1, groupCard f2, flags f4.
    """

    if not rich_text:
        return {}
    for raw_element in _all_bytes(pb_fields(rich_text), 2):
        extra_bytes = _first_bytes(pb_fields(raw_element), 16)
        if not extra_bytes:
            continue
        extra = pb_fields(extra_bytes)
        flags = _first_int(extra, 4)
        if flags & 0b01000:
            role = "owner"
        elif flags & 0b10000:
            role = "admin"
        else:
            role = "member"
        return {
            "nickname": _first_text(extra, 1),
            "group_card": _first_text(extra, 2),
            "role": role,
        }
    return {}


def _is_quoted_companion_mention(
    raw_element: bytes, sender_uin: int, sender_uid: str
) -> bool:
    elem = pb_fields(raw_element)
    text = pb_fields(_first_bytes(elem, 1))
    if not text:
        return False
    reserve = pb_fields(_first_bytes(text, 12))
    if _first_int(reserve, 3) != 2:
        return False
    return bool(
        (sender_uin and _first_int(reserve, 4) == sender_uin)
        or (sender_uid and _first_text(reserve, 9) == sender_uid)
    )


def _is_quoted_space(raw_element: bytes) -> bool:
    elem = pb_fields(raw_element)
    text = pb_fields(_first_bytes(elem, 1))
    return bool(
        text and _first_text(text, 1) == " " and not _first_bytes(text, 12)
    )


def _quoted_source_elements(
    raw_elements: list[bytes], *, is_group: bool
) -> list[bytes]:
    """Return content elements suitable for SourceMsg.elems.

    Drop a nested quoted SourceMsg together with its auto-inserted
    @mention/space companions, and drop reaction metadata (CommonElem
    serviceType=38) from the quoted preview.
    """

    quoted: list[bytes] = []
    index = 0
    while index < len(raw_elements):
        fields = pb_fields(raw_elements[index])
        source = _first_bytes(fields, 45)
        if source:
            nested = pb_fields(source)
            reserve = pb_fields(_first_bytes(nested, 8))
            if _first_int(reserve, 1) == 2:
                sender_uid = _first_text(reserve, 3)
            else:
                sender_uid = _first_text(reserve, 6)
            sender_uin = _first_int(nested, 2)
            index += 1
            if is_group:
                if index < len(raw_elements) and _is_quoted_companion_mention(
                    raw_elements[index], sender_uin, sender_uid
                ):
                    index += 1
                    if index < len(raw_elements) and _is_quoted_space(
                        raw_elements[index]
                    ):
                        index += 1
            continue
        common = _first_bytes(fields, 53)
        if common and _first_int(pb_fields(common), 1) == 38:
            index += 1
            continue
        quoted.append(raw_elements[index])
        index += 1
    return quoted


class MessageLayer:
    """Decode message pushes and send canonical messages over the SSO client."""

    def __init__(
        self,
        profile: AppProfile,
        emit: Callable[[dict[str, Any]], None],
        *,
        clock: ProtocolClock | None = None,
    ) -> None:
        self.profile = profile
        self._emit = emit
        self.clock = clock or ProtocolClock()
        self.records: "OrderedDict[int, CachedMessage]" = OrderedDict()
        self.uid_by_uin: dict[int, str] = {}
        self.name_by_uin: dict[int, str] = {}
        self.uid_resolver: Callable[[Any, int], Any] | None = None
        self.media = RichMediaUploader()
        self.private_files = PrivateFileUploader()
        self.self_uin = 0
        self.self_uid = ""
        self.self_nickname = ""
        self._recent_sends: "OrderedDict[tuple[int, int], float]" = OrderedDict()
        self._recent_send_random: dict[int, int] = {}
        self._recent_send_clients: dict[int, int] = {}
        self._pending_echoes: dict[int, CachedMessage] = {}
        self._online_devices: list[dict[str, Any]] | None = None
        self._ptt_waiters: dict[int, PttTransWaiter] = {}

    # ------------------------------------------------------------- identity
    def bind_identity(self, uin: int, uid: str, nickname: str) -> None:
        uin = int(uin or 0)
        if uin != self.self_uin:
            self.records.clear()
            self.uid_by_uin.clear()
            self.name_by_uin.clear()
            self._recent_sends.clear()
            self._recent_send_random.clear()
            self._recent_send_clients.clear()
            self._pending_echoes.clear()
            self._online_devices = None
            for waiter in self._ptt_waiters.values():
                if not waiter.future.done():
                    waiter.future.cancel()
            self._ptt_waiters.clear()
        self.self_uin = uin
        self.self_uid = str(uid or "")
        self.self_nickname = str(nickname or "")
        if self.self_uid:
            self.uid_by_uin[self.self_uin] = self.self_uid
        if self.self_nickname:
            self.name_by_uin[self.self_uin] = self.self_nickname

    # --------------------------------------------------------------- cache
    @property
    def ids(self) -> list[int]:
        return list(self.records.keys())

    @property
    def online_devices(self) -> list[dict[str, Any]] | None:
        """Last observed 0x210/349 device snapshot, or None if never seen."""

        if self._online_devices is None:
            return None
        return [dict(device) for device in self._online_devices]

    def get(self, message_id: int) -> CachedMessage | None:
        return self.records.get(int(message_id))

    def _remember(self, message: CachedMessage) -> None:
        self.records[message.message_id] = message
        self.records.move_to_end(message.message_id)
        while len(self.records) > MAX_CACHE:
            self.records.popitem(last=False)
        if message.sender_uin:
            if message.sender_uid:
                self.uid_by_uin[message.sender_uin] = message.sender_uid
            if message.sender_nickname:
                self.name_by_uin[message.sender_uin] = message.sender_nickname
            elif message.sender_card:
                self.name_by_uin.setdefault(message.sender_uin, message.sender_card)

    def _remember_uid(self, uin: int, uid: str) -> None:
        if uin and uid:
            self.uid_by_uin[int(uin)] = uid

    def _emit_message(self, command: str, message: CachedMessage) -> None:
        try:
            self._emit({"qsick_cmd": command, "payload": message.payload()})
        except Exception:  # noqa: BLE001 - emission must not break the read loop
            logger.exception("signature message event callback failed")
        self._emit_group_upload_notices(message)

    def _emit_group_upload_notices(self, message: CachedMessage) -> None:
        """Mirror the headless host's file-message→group_upload extraction.

        Headless/pipe notice extractors turn a file element in a group message
        into ``notice.group_upload``.  Signature messages carry canonical
        elements instead of QQNT's native fileElement, so synthesize the same
        notice here.  History loads never call ``_emit_message`` and therefore
        do not replay these notices.
        """

        if message.chat_type != "group":
            return
        for element in message.elements:
            if not isinstance(element, Mapping) or element.get("type") != "file":
                continue
            data = element.get("data")
            if not isinstance(data, Mapping):
                continue
            name = str(data.get("file_name") or data.get("name") or "").strip()
            if not name:
                continue
            try:
                size = int(data.get("file_size", data.get("size")) or 0)
            except (TypeError, ValueError):
                size = 0
            busid_raw = data.get("bus_id", data.get("busid"))
            try:
                busid = (
                    int(busid_raw)
                    if busid_raw not in (None, "")
                    else DEFAULT_GROUP_FILE_BUS_ID
                )
            except (TypeError, ValueError):
                busid = DEFAULT_GROUP_FILE_BUS_ID
            payload = {
                "group_id": int(message.chat_id),
                "user_id": int(message.sender_uin),
                "file": {
                    "id": str(data.get("file_id") or data.get("md5") or ""),
                    "name": name,
                    "size": max(0, size),
                    "busid": max(0, busid),
                },
            }
            try:
                self._emit({
                    "qsick_cmd": "notice.group_upload",
                    "payload": payload,
                })
            except Exception:  # noqa: BLE001 - notice must not block the message
                logger.exception("signature group upload notice callback failed")

    def _emit_olpush(self, payload: bytes) -> None:
        """Forward a non-chat MsgPush payload to the runtime's OLPush decoder.

        Group membership/admin/mute events, recalls, pokes and requests are
        not chat messages but share this command.  Runtime already maps them
        through ``olpush.PushEventMapper`` for the injected transport; this
        bridge lets the signature connection use the same decoder instead of
        reimplementing every notice shape.
        """

        try:
            self._emit({
                "qsick_cmd": "olpush.push",
                "payload": {"data_hex": bytes(payload).hex()},
            })
        except Exception:  # noqa: BLE001 - emission must not break the read loop
            logger.exception("signature raw push callback failed")

    # ------------------------------------------------------------- receives
    def handle_push(self, response: SsoResponse) -> bool:
        """Consume one server push.  Returns False if it was not a valid MsgPush."""

        if response.command != MSG_PUSH_COMMAND:
            return False
        try:
            if self._handle_system_push(response.payload):
                return True
        except Exception as exc:  # noqa: BLE001 - malformed system push must not kill the session
            logger.warning("cannot parse QQ system push: %s", exc)
        try:
            message = self._parse_msg_push(response.payload)
        except Exception as exc:  # noqa: BLE001 - malformed push must not kill the session
            logger.warning("cannot parse QQ MsgPush: %s", exc)
            return False
        if message is None:
            self._emit_olpush(response.payload)
            return True
        if message.self_sent and self._reconcile_echo(message):
            return True
        if message.message_id in self.records:
            return True
        self._remember(message)
        if message.self_sent:
            command = "message.sent"
        elif message.chat_type == "group":
            command = "message.group"
        else:
            command = "message.private"
        self._emit_message(command, message)
        return True

    def _handle_system_push(self, payload: bytes) -> bool:
        """Handle the few non-message MsgPush kinds we can expose locally."""

        push_fields = pb_fields(payload)
        common_bytes = _first_bytes(push_fields, 1)
        if not common_bytes:
            return False
        common = pb_fields(common_bytes)
        content = pb_fields(_first_bytes(common, 2))
        if _first_int(content, 1) != _SYS_MSG_0X210:
            return False
        subtype = _first_int(content, 2)
        if subtype == PTT_TRANS_PUSH_SUBTYPE:
            body = pb_fields(_first_bytes(common, 3))
            self._handle_ptt_trans_push(_first_bytes(body, 2))
            # Transcription results are internal completion signals, not
            # OneBot events.  Never let them fall through to the OLPush bridge.
            return True
        if subtype != _ONLINE_DEVICES_SUBTYPE:
            return False
        body = pb_fields(_first_bytes(common, 3))
        self._online_devices = self._decode_online_devices(_first_bytes(body, 2))
        return True

    def _handle_ptt_trans_push(self, content: bytes) -> None:
        push = parse_ptt_trans_push(content)
        if push is None:
            return
        waiter = self._ptt_waiters.get(push.msg_id)
        if waiter is None:
            return
        if waiter.feed(push):
            self._ptt_waiters.pop(push.msg_id, None)

    def handle_push_params(self, payload: bytes) -> bool:
        """Handle RegisterProxy.PushParams, the older online-device push shape."""

        fields = pb_fields(payload)
        devices: list[dict[str, Any]] = []
        seen_kinds: set[str] = set()
        for field in fields.get(4, []):
            if not isinstance(field.value, (bytes, bytearray)):
                continue
            item = pb_fields(bytes(field.value))
            client_type = _first_int(item, 6) or _first_int(item, 2)
            if client_type <= 0:
                continue
            client_type &= 0xFF
            device_kind = "unknown"
            for kind, client_types in _DEVICE_KINDS:
                if client_type in client_types:
                    device_kind = kind
                    break
            if device_kind in seen_kinds:
                continue
            seen_kinds.add(device_kind)
            devices.append({
                "app_id": 0,
                "instance_id": _first_int(item, 1),
                "client_type": client_type,
                "platform": _first_int(item, 4),
                "device_name": _first_text(item, 7) or _first_text(item, 5),
                "device_kind": device_kind,
            })
        self._online_devices = devices
        return True

    async def fetch_ptt_text(
        self,
        client: QqSsoClient,
        params: Mapping[str, Any],
        *,
        timeout: float = PTT_TRANS_TIMEOUT,
    ) -> dict[str, Any]:
        """Translate a cached voice message and await the 0x210/61 result."""

        if not isinstance(params, Mapping):
            raise MessageSendError("fetch_ptt_text parameters must be an object")
        raw_id = params.get("message_id", params.get("id"))
        try:
            message_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("fetch_ptt_text requires a message_id") from exc
        if message_id <= 0:
            raise MessageSendError("fetch_ptt_text requires a positive message_id")
        record = self.records.get(message_id)
        if record is None:
            raise MessageSendError(
                "语音转文字需要先见过这条消息（消息引用不在本会话里）"
            )
        element = next(
            (
                item for item in record.elements
                if isinstance(item, Mapping) and item.get("type") == "record"
            ),
            None,
        )
        if element is None:
            raise MessageSendError("这条消息里没有语音")
        data = element.get("data")
        if not isinstance(data, Mapping):
            raise MessageSendError("语音元素缺少字段")
        native_msg_id = int(record.native_msg_id or 0)
        if not native_msg_id and not record.self_sent:
            native_msg_id = int(record.random or 0)
        if native_msg_id <= 0:
            raise MessageSendError("这条语音缺少原生 msgId，无法请求转写")
        self_uin = int(self.self_uin or getattr(client, "uin", 0) or 0)
        sender_uin = int(record.sender_uin or 0)
        if sender_uin <= 0:
            raise MessageSendError("这条语音缺少发送者信息")
        is_group = record.chat_type == "group"
        if is_group or record.self_sent:
            peer_uin = int(record.chat_id or 0)
        else:
            peer_uin = self_uin
        if peer_uin <= 0:
            raise MessageSendError("这条语音缺少会话信息")
        file_uuid = str(data.get("file_id") or "").strip()
        md5 = str(data.get("md5") or "").strip().lower()
        if not file_uuid:
            raise MessageSendError("语音缺少 uuid/file token")
        if not md5:
            raise MessageSendError("语音缺少 md5")
        body = build_ptt_trans_request(
            is_group=is_group,
            msg_id=native_msg_id,
            sender_uin=sender_uin,
            peer_uin=peer_uin,
            uuid=file_uuid,
            md5=md5,
            duration=int(data.get("duration") or 0),
            size=int(data.get("file_size") or 0),
            voice_format=int(data.get("voice_format") or 1),
        )
        command = PTT_TRANS_GROUP_COMMAND if is_group else PTT_TRANS_C2C_COMMAND
        loop = asyncio.get_running_loop()
        existing = self._ptt_waiters.get(native_msg_id)
        if existing is not None and not existing.future.done():
            existing.future.set_exception(
                MessageSendError("语音转文字请求被新的请求取代")
            )
        waiter = PttTransWaiter(native_msg_id, loop.create_future())
        self._ptt_waiters[native_msg_id] = waiter
        text = ""
        try:
            response = await client.call(
                command,
                body,
                encrypt_type="d2",
                sign=False,
            )
            if response.ret_code != 0:
                raise MessageSendError(
                    f"{command} rejected: {response.extra or response.ret_code}",
                    code=response.ret_code,
                )
            raw = getattr(response, "payload", b"") or b""
            if isinstance(raw, str):
                raw = raw.encode("latin-1", "replace")
            try:
                ack = parse_ptt_trans_ack(bytes(raw), is_group=is_group)
            except Exception as exc:  # noqa: BLE001 - malformed upstream payload
                raise MessageSendError(
                    f"{command} returned a malformed response"
                ) from exc
            if ack is None:
                raise MessageSendError(f"{command} returned no result item")
            if ack.err_code:
                raise MessageSendError(
                    f"ptt translate failed: error={ack.err_code}",
                    code=ack.err_code,
                )
            if ack.text:
                text = ack.text
            else:
                try:
                    text = await asyncio.wait_for(waiter.future, timeout)
                except asyncio.TimeoutError:
                    raise MessageSendError(
                        "语音转文字超时（未收到结果推送）"
                    ) from None
        finally:
            if self._ptt_waiters.get(native_msg_id) is waiter:
                self._ptt_waiters.pop(native_msg_id, None)
        if not text:
            raise MessageSendError("语音转文字没有结果（可能未开启该功能）")
        return {"message_id": str(message_id), "text": str(text)}

    @staticmethod
    def _decode_online_devices(raw: bytes) -> list[dict[str, Any]]:
        fields = pb_fields(raw) if raw else {}
        devices: list[dict[str, Any]] = []
        seen_kinds: set[str] = set()
        for field in fields.get(5, []):
            if not isinstance(field.value, (bytes, bytearray)):
                continue
            item = pb_fields(bytes(field.value))
            app_id = _first_int(item, 1)
            raw_client_type = _first_int(item, 3)
            if app_id <= 0 or raw_client_type <= 0:
                continue
            client_type = raw_client_type & 0xFF
            device_kind = "unknown"
            for kind, client_types in _DEVICE_KINDS:
                if client_type in client_types:
                    device_kind = kind
                    break
            if device_kind in seen_kinds:
                continue
            seen_kinds.add(device_kind)
            devices.append({
                "app_id": app_id,
                "instance_id": _first_int(item, 2),
                "client_type": client_type,
                "platform": _first_int(item, 4),
                "device_name": _first_text(item, 5),
                "device_kind": device_kind,
            })
        return devices

    @staticmethod
    def _echo_local_id(random: int) -> int:
        return (0x10000000 << 32) | int(random)

    def _reconcile_echo(self, message: CachedMessage) -> bool:
        """Match a self echo to its optimistic local send record.

        The send response has no server message UID, so the send path uses a
        local synthetic ID and reserves (random, client_sequence).  When the
        self echo arrives we merge the server-assigned fields into that local
        record while keeping the outward local ID stable; this makes later
        recall/read calls by the send-result ID carry the real sequence,
        random and timestamp.
        """

        matched_random = 0
        if message.random and message.random in self._recent_send_random:
            matched_random = message.random
            client = self._recent_send_random.pop(matched_random, 0)
            self._recent_send_clients.pop(client, None)
            self._recent_sends.pop((matched_random, client), None)
        elif (
            message.client_sequence
            and message.client_sequence in self._recent_send_clients
        ):
            client = message.client_sequence
            matched_random = self._recent_send_clients.pop(client, 0)
            self._recent_send_random.pop(matched_random, None)
            self._recent_sends.pop((matched_random, client), None)
        if not matched_random:
            return False
        local_id = self._echo_local_id(matched_random)
        local = self.records.get(local_id)
        if local is None:
            self._pending_echoes[local_id] = message
            return True
        self._apply_echo(local, message)
        return True

    @staticmethod
    def _apply_echo(local: CachedMessage, echo: CachedMessage) -> None:
        """Copy server-assigned addressing fields from an echo to a send row."""

        server_sequence = echo.server_sequence or echo.seq
        if server_sequence:
            local.server_sequence = int(server_sequence)
        if echo.client_sequence:
            local.client_sequence = int(echo.client_sequence)
        if echo.nt_sequence:
            local.nt_sequence = int(echo.nt_sequence)
        elif echo.client_sequence:
            local.nt_sequence = int(echo.client_sequence)
        if echo.random:
            local.random = int(echo.random)
        if echo.native_msg_id:
            local.native_msg_id = int(echo.native_msg_id)
        if echo.raw_elements and not local.raw_elements:
            local.raw_elements = list(echo.raw_elements)
        if echo.time:
            local.time = int(echo.time)

    def _apply_pending_echo(self, message: CachedMessage) -> None:
        echo = self._pending_echoes.pop(message.message_id, None)
        if echo is not None:
            self._apply_echo(message, echo)

    def _parse_msg_push(self, payload: bytes) -> CachedMessage | None:
        push_fields = pb_fields(payload)
        common_bytes = _first_bytes(push_fields, 1)
        if not common_bytes:
            return None
        return self.parse_common_message(common_bytes)

    def parse_common_message(self, common_bytes: bytes) -> CachedMessage | None:
        """Decode one CommonMessage from a MsgPush or a history response."""

        if not common_bytes:
            return None
        common = pb_fields(common_bytes)
        routing = pb_fields(_first_bytes(common, 1))
        content = pb_fields(_first_bytes(common, 2))
        body = pb_fields(_first_bytes(common, 3))
        msg_type = _first_int(content, 1)
        if msg_type != _GROUP_TYPE and msg_type not in _PRIVATE_TYPES:
            return None
        from_uin = _first_int(routing, 1)
        from_uid = _first_text(routing, 2)
        to_uin = _first_int(routing, 5)
        to_uid = _first_text(routing, 6)
        is_self = bool(self.self_uin and from_uin == self.self_uin)

        chat_type = "group" if msg_type == _GROUP_TYPE else "private"
        chat_name = ""
        card = ""
        nickname = ""
        role = "member"
        rich_text = _first_bytes(body, 1)
        if chat_type == "group":
            group = pb_fields(_first_bytes(routing, 8))
            group_code = _first_int(group, 1)
            if not group_code:
                return None
            chat_id = group_code
            extra = _sender_extra_from_rich_text(rich_text)
            card = str(extra.get("group_card") or _first_text(group, 4))
            chat_name = _first_text(group, 7)
            nickname = str(extra.get("nickname") or "")
            role = str(extra.get("role") or "member")
        else:
            common_c2c = pb_fields(_first_bytes(routing, 7))
            c2c_name = _first_text(common_c2c, 6)
            chat_id = (to_uin if is_self and to_uin else from_uin)
            if is_self:
                nickname = self.self_nickname
            else:
                nickname = c2c_name
        if not chat_id:
            return None

        if is_self:
            sender_uin = self.self_uin
            sender_uid = self.self_uid or from_uid
            sender_nickname = self.self_nickname or nickname
        else:
            sender_uin = from_uin
            sender_uid = from_uid
            sender_nickname = nickname
        if sender_uid:
            self._remember_uid(sender_uin, sender_uid)
        self._remember_uid(to_uin, to_uid)

        random = _first_int(content, 4)
        sequence = _first_int(content, 5)
        msg_time = _first_int(content, 6)
        client_sequence = _first_int(content, 11)
        nt_sequence = client_sequence
        msg_uid = _first_int(content, 12)
        message_id = msg_uid or client_sequence or sequence
        if not message_id:
            return None
        elements = self._parse_elements(
            rich_text, file_extra=_first_bytes(body, 2)
        )
        if not elements:
            return None
        return CachedMessage(
            message_id=int(message_id),
            seq=int(sequence),
            time=int(msg_time or self.clock.now_int()),
            chat_type=chat_type,
            chat_id=int(chat_id),
            sender_uin=int(sender_uin),
            sender_uid=sender_uid,
            sender_nickname=sender_nickname,
            sender_card=card,
            sender_role=role,
            elements=elements,
            raw_elements=_all_bytes(pb_fields(rich_text), 2),
            account=str(self.self_uin),
            chat_name=chat_name,
            self_sent=is_self,
            random=int(random),
            client_sequence=int(client_sequence),
            nt_sequence=int(nt_sequence),
            server_sequence=int(sequence),
            native_msg_id=int(random),
        )

    def remember_history(self, messages: list[CachedMessage]) -> None:
        """Keep fetched history in the reply/dedup cache without emitting events."""

        for message in messages:
            if message.self_sent:
                local = self._match_local_sent(message)
                if local is not None:
                    server_id = int(message.message_id)
                    message.message_id = int(local.message_id)
                    previous = self.records.get(server_id)
                    if (
                        previous is not None
                        and previous is not local
                        and previous.self_sent
                        and message.client_sequence
                        and previous.client_sequence == message.client_sequence
                    ):
                        self.records.pop(server_id, None)
            self._remember(message)

    def _match_local_sent(
        self, message: CachedMessage
    ) -> CachedMessage | None:
        """Map an in-process self message from history to its local send row."""

        for local in reversed(list(self.records.values())):
            if not local.self_sent:
                continue
            if (
                local.chat_type != message.chat_type
                or int(local.chat_id) != int(message.chat_id)
            ):
                continue
            if (
                message.client_sequence
                and int(local.client_sequence or 0)
                == int(message.client_sequence)
            ):
                return local
            if (
                message.random
                and int(local.random or 0) == int(message.random)
            ):
                return local
            if (
                message.server_sequence
                and local.server_sequence
                and int(local.server_sequence)
                == int(message.server_sequence)
            ):
                return local
        return None

    def private_nt_sequence(self, user_id: int, message_seq: int) -> int:
        """Resolve a cached private message anchor to its NT sequence.

        C2C history requests use the conversation-wide NT sequence, while the
        event payload exposes the sender-local ContentHead sequence.  Prefer a
        local authoritative mapping, falling back to the value itself when no
        mapping is known.
        """

        for record in reversed(list(self.records.values())):
            if record.chat_type != "private" or record.chat_id != int(user_id):
                continue
            if int(message_seq) in (
                record.message_id, record.seq, record.nt_sequence, record.client_sequence,
            ) and record.nt_sequence:
                return int(record.nt_sequence)
        return 0

    def latest_group_seq(self, group_id: int) -> int:
        sequences = [
            record.seq for record in self.records.values()
            if record.chat_type == "group" and record.chat_id == int(group_id)
        ]
        return max(sequences, default=0)

    # ------------------------------------------------------------- elements
    def _parse_elements(
        self, rich_text: bytes, *, file_extra: bytes = b""
    ) -> list[dict[str, Any]]:
        if not rich_text and not file_extra:
            return []
        rich = pb_fields(rich_text) if rich_text else {}
        raw_elements = _all_bytes(rich, 2)
        # QQ sends legacy media elements together with modern NTV2 commonElem
        # elements for the same file.  Parse the modern form first so a message
        # never contains the same picture/voice/video twice.
        common_image_md5s: set[str] = set()
        common_video_ids: set[str] = set()
        has_common_record = False
        for raw in raw_elements:
            media = self._parse_common_media(raw)
            if media is not None:
                data = media.get("data", {})
                md5 = str(data.get("md5") or "").lower()
                if media["type"] == "image" and md5:
                    common_image_md5s.add(md5)
                elif media["type"] == "video":
                    file_id = str(data.get("file_id") or "")
                    if file_id:
                        common_video_ids.add(file_id)
                elif media["type"] == "record":
                    has_common_record = True
        out: list[dict[str, Any]] = []
        for elem_bytes in raw_elements:
            element = self._parse_elem(
                elem_bytes,
                image_md5s=common_image_md5s,
                video_ids=common_video_ids,
            )
            if element is not None:
                out.append(element)
        legacy_ptt = _first_bytes(rich, 4)
        if (
            legacy_ptt
            and not has_common_record
            and not any(item.get("type") == "record" for item in out)
        ):
            record = self._parse_legacy_ptt(legacy_ptt)
            if record is not None:
                out.append(record)
        not_online_file = _first_bytes(rich, 3)
        if not_online_file:
            file_element = self._parse_not_online_file(not_online_file)
            if file_element is not None:
                out.append(file_element)
        if file_extra:
            extra_fields = pb_fields(file_extra)
            extra_file = _first_bytes(extra_fields, 1)
            if extra_file:
                file_element = self._parse_not_online_file(extra_file)
                if file_element is not None:
                    out.append(file_element)
        # QQNT collapses a successfully decoded card/forward/markdown with its
        # plain compatibility text sibling.  Preserve the text if the rich
        # payload failed to decode so the message still has readable fallback
        # content.
        if any(
            item.get("type") in {"json", "xml", "forward", "markdown"}
            for item in out
        ):
            out = [
                item for item in out if item.get("type") != "text"
            ]
        # QQ also serializes a market face followed by a plain summary TextElem.
        # The market face itself carries that summary; drop the structural twin
        # so the sticker is not reported twice.
        if any(item.get("type") == "mface" for item in out):
            out = [item for item in out if item.get("type") != "text"]
        # An element type this layer does not decode yet must not turn into a
        # missing cache row.  Keep the message as an explicit unknown element;
        # later parser work can still be applied to new traffic.
        if not out and (raw_elements or legacy_ptt):
            logger.debug(
                "signature message has only unsupported elements; keeping placeholder "
                "(elem fields=%s)",
                [sorted(pb_fields(raw)) for raw in raw_elements],
            )
            out.append({"type": "unknown", "data": {"original_type": "signature"}})
        # The signature decoder is the source of element identity for this
        # transport.  Native QQ gives each media element an opaque id; raw
        # CommonMessage elements do not, so assign a stable per-message handle
        # after the duplicate/placeholder filtering above.  Only downloadable
        # media receive one; text/face/card elements do not need host APIs.
        for index, element in enumerate(out):
            if element.get("type") not in {"image", "record", "video", "file"}:
                continue
            element_data = element.get("data")
            if isinstance(element_data, dict):
                element_data.setdefault("element_id", f"sig:{index}")
        return out

    def _parse_common_media(self, data: bytes) -> dict[str, Any] | None:
        """Decode Elem.commonElem faces, markdown and NTV2 media."""

        fields = pb_fields(data)
        common_bytes = _first_bytes(fields, 53)
        if not common_bytes:
            return None
        common = pb_fields(common_bytes)
        service_type = _first_int(common, 1)
        if service_type in (33, 37):
            return self._parse_common_face(common, service_type)
        if service_type == 45:
            return self._parse_common_markdown(common)
        if service_type != 48:
            return None
        business_type = _first_int(common, 3)
        if business_type in (10, 20):
            return self._parse_common_image(common, is_group=business_type == 20)
        if business_type in (11, 21):
            return self._parse_common_video(common)
        if business_type in (12, 22):
            return self._parse_common_record(common)
        return None

    @staticmethod
    def _parse_common_face(
        common: dict[int, list[PbField]], service_type: int
    ) -> dict[str, Any] | None:
        """Decode the two QQ system-face encodings that ride in CommonElem.

        QQNT no longer uses only the legacy ``Elem.face``:

        * serviceType 33 + QSmallFaceExtra (field 1 = face id) for the newer
          small faces (ids >= 260);
        * serviceType 37 + QFaceExtra (field 3 = qsid/face id, optional field 6
          = inner id/result id) for animated/super faces.

        The corresponding OneBot face element uses the same face id/result
        pair; keeping the result id matters for dice/RPS and for forwarding a
        super face.
        """

        pb_elem = _first_bytes(common, 2)
        if not pb_elem:
            return None
        face_fields = pb_fields(pb_elem)
        if service_type == 33:
            if 1 not in face_fields:
                return None
            return {"type": "face", "data": {"id": str(_first_int(face_fields, 1))}}
        if 3 not in face_fields:
            return None
        data: dict[str, Any] = {"id": str(_first_int(face_fields, 3))}
        result_id = _first_text(face_fields, 6)
        if result_id:
            data["result_id"] = result_id
        return {"type": "face", "data": data}

    @staticmethod
    def _parse_common_markdown(
        common: dict[int, list[PbField]],
    ) -> dict[str, Any] | None:
        """Decode QQ official-bot markdown (CommonElem serviceType 45).

        Markdown content (including embedded image links) lives in
        MarkdownData.content (field 1).  QQ sends businessType 1 (classic),
        3 (flash-transfer cards) and 4 (current bot markdown); businessType 3
        is still rendered as markdown here unless a dedicated flash-transfer
        decoder is added.  The sibling plain-text compatibility element is
        removed later once a markdown element was decoded successfully.
        """

        business_type = _first_int(common, 3)
        if business_type not in (1, 3, 4):
            return None
        pb_elem = _first_bytes(common, 2)
        if not pb_elem:
            return None
        markdown = pb_fields(pb_elem)
        content = _first_text(markdown, 1)
        if not content:
            return None
        return {"type": "markdown", "data": {"content": content}}

    @staticmethod
    def _parse_market_face(data: bytes) -> dict[str, Any] | None:
        """Decode the legacy Elem.marketFace(6) shape used by QQ market faces."""

        fields = pb_fields(data)
        face_id = _first_bytes(fields, 4)
        if not face_id:
            return None
        return {
            "type": "mface",
            "data": {
                "emoji_id": face_id.hex(),
                "emoji_package_id": _first_int(fields, 5),
                "key": _first_text(fields, 7),
                "summary": _first_text(fields, 1),
            },
        }

    @staticmethod
    def _parse_msg_info(
        common: dict[int, list[PbField]],
    ) -> tuple[
        dict[int, list[PbField]],
        dict[int, list[PbField]],
        dict[int, list[PbField]],
        dict[int, list[PbField]],
    ] | None:
        msg_info = _first_bytes(common, 2)
        if not msg_info:
            return None
        info = pb_fields(msg_info)
        bodies = _all_bytes(info, 1)
        if not bodies:
            return None
        body = pb_fields(bodies[0])
        index = pb_fields(_first_bytes(body, 1))
        file_info = pb_fields(_first_bytes(index, 1))
        return info, body, index, file_info

    @staticmethod
    def _ntv2_file_payload(
        index: dict[int, list[PbField]],
        file_info: dict[int, list[PbField]],
    ) -> dict[str, Any] | None:
        file_uuid = _first_text(index, 2)
        file_name = _first_text(file_info, 4)
        md5_hex = _first_text(file_info, 2).lower()
        if not (file_uuid or md5_hex or file_name):
            return None
        data: dict[str, Any] = {"file_id": file_uuid or md5_hex or file_name}
        if file_name:
            data["file_name"] = file_name
        file_size = _first_int(file_info, 1)
        if file_size:
            data["file_size"] = file_size
        if md5_hex:
            data["md5"] = md5_hex
        sha1 = _first_text(file_info, 3)
        if sha1:
            data["sha1"] = sha1
        return data

    def _parse_common_record(
        self, common: dict[int, list[PbField]]
    ) -> dict[str, Any] | None:
        parsed = self._parse_msg_info(common)
        if parsed is None:
            return None
        _info, _body, index, file_info = parsed
        data = self._ntv2_file_payload(index, file_info)
        if data is None:
            return None
        duration = _first_int(file_info, 8)
        if duration:
            data["duration"] = duration
        file_type = pb_fields(_first_bytes(file_info, 5))
        voice_format = _first_int(file_type, 4)
        if voice_format:
            data["voice_format"] = voice_format
        return {"type": "record", "data": data}

    def _parse_common_video(
        self, common: dict[int, list[PbField]]
    ) -> dict[str, Any] | None:
        parsed = self._parse_msg_info(common)
        if parsed is None:
            return None
        _info, _body, index, file_info = parsed
        data = self._ntv2_file_payload(index, file_info)
        if data is None:
            return None
        duration = _first_int(file_info, 8)
        if duration:
            data["duration"] = duration
        width = _first_int(file_info, 6)
        height = _first_int(file_info, 7)
        if width:
            data["width"] = width
        if height:
            data["height"] = height
        return {"type": "video", "data": data}

    @staticmethod
    def _md5_raw(raw: bytes) -> str:
        if not raw:
            return ""
        text = raw.decode("ascii", "ignore").strip().lower()
        if len(text) == 32 and all(char in "0123456789abcdef" for char in text):
            return text
        return raw.hex()

    def _parse_legacy_ptt(self, data: bytes) -> dict[str, Any] | None:
        fields = pb_fields(data)
        file_uuid = _first_text(fields, 3)
        file_name = _first_text(fields, 5)
        md5_hex = self._md5_raw(_first_bytes(fields, 4))
        numeric_id = _first_int(fields, 8)
        file_id = file_uuid or md5_hex or (str(numeric_id) if numeric_id else "")
        if not (file_id or file_name):
            return None
        payload: dict[str, Any] = {"file_id": file_id or file_name}
        if file_name:
            payload["file_name"] = file_name
        file_size = _first_int(fields, 6)
        if file_size:
            payload["file_size"] = file_size
        if md5_hex:
            payload["md5"] = md5_hex
        duration = _first_int(fields, 19)
        if duration:
            payload["duration"] = duration
        url = _first_text(fields, 17)
        if url.startswith(("http://", "https://")):
            payload["url"] = url
        return {"type": "record", "data": payload}

    def _parse_legacy_video(self, data: bytes) -> dict[str, Any] | None:
        fields = pb_fields(data)
        file_uuid = _first_text(fields, 1)
        file_name = _first_text(fields, 3)
        md5_hex = self._md5_raw(_first_bytes(fields, 2))
        file_id = file_uuid or md5_hex or file_name
        if not file_id:
            return None
        payload: dict[str, Any] = {"file_id": file_id}
        if file_name:
            payload["file_name"] = file_name
        file_size = _first_int(fields, 6)
        if file_size:
            payload["file_size"] = file_size
        if md5_hex:
            payload["md5"] = md5_hex
        duration = _first_int(fields, 5)
        if duration:
            payload["duration"] = duration
        width = _first_int(fields, 16)
        height = _first_int(fields, 17)
        if width:
            payload["width"] = width
        if height:
            payload["height"] = height
        for raw_url in _all_bytes(fields, 21):
            url = raw_url.decode("utf-8", "replace")
            if url.startswith(("http://", "https://")):
                payload["url"] = url
                break
        return {"type": "video", "data": payload}

    @staticmethod
    def _file_element(
        *,
        file_id: str,
        file_name: str = "",
        file_size: int = 0,
        md5: str = "",
        file_10m_md5: str = "",
        download_url: str = "",
    ) -> dict[str, Any] | None:
        if not (file_id or file_name):
            return None
        data: dict[str, Any] = {"file_id": file_id or file_name}
        if file_name:
            data["file_name"] = file_name
        if file_size:
            data["file_size"] = file_size
        if md5:
            data["md5"] = md5
        if file_10m_md5:
            data["file_10m_md5"] = file_10m_md5
        if download_url:
            data["download_url"] = download_url
        return {"type": "file", "data": data}

    @staticmethod
    def _is_offline_file_receipt(fields: dict[int, list[PbField]]) -> bool:
        return _first_int(fields, 12) == 2 or (
            _first_int(fields, 1) == 1 and _first_int(fields, 9) == 2
        )

    def _parse_not_online_file(self, data: bytes) -> dict[str, Any] | None:
        fields = pb_fields(data)
        if self._is_offline_file_receipt(fields):
            return None
        file_uuid = _first_text(fields, 3)
        md5 = self._md5_raw(_first_bytes(fields, 4))
        file_name = _first_text(fields, 5)
        file_size = _first_int(fields, 6)
        file_hash = _first_text(fields, 57)
        download_url = ""
        for raw_url in _all_bytes(fields, 11):
            candidate = raw_url.decode("utf-8", "replace").strip()
            if candidate.startswith(("http://", "https://")):
                download_url = candidate
                break
        return self._file_element(
            file_id=file_uuid or md5 or file_name,
            file_name=file_name,
            file_size=file_size,
            md5=md5,
            file_10m_md5=file_hash,
            download_url=download_url,
        )

    def _parse_group_file_elem(self, data: bytes) -> dict[str, Any] | None:
        fields = pb_fields(data)
        return self._file_element(
            file_id=_first_text(fields, 3),
            file_name=_first_text(fields, 1),
            file_size=_first_int(fields, 2),
        )

    def _parse_trans_elem(self, data: bytes) -> dict[str, Any] | None:
        fields = pb_fields(data)
        if _first_int(fields, 1) != 24:
            return None
        value = _first_bytes(fields, 2)
        if len(value) < 3:
            return None
        length = int.from_bytes(value[1:3], "big")
        if length <= 0 or len(value) < 3 + length:
            return None
        extra = pb_fields(value[3:3 + length])
        inner = pb_fields(_first_bytes(extra, 7))
        info = pb_fields(_first_bytes(inner, 2))
        file_id = _first_text(info, 2)
        file_name = _first_text(info, 4) or _first_text(extra, 2)
        file_size = _first_int(info, 3)
        md5 = self._md5_raw(_first_bytes(info, 8))
        return self._file_element(
            file_id=file_id or md5 or file_name,
            file_name=file_name,
            file_size=file_size,
            md5=md5,
        )

    @staticmethod
    def _decode_card_bytes(data: bytes) -> str:
        if not data:
            return ""
        payload = data
        if payload[0] == 1:
            try:
                decompressor = zlib.decompressobj()
                inflated = decompressor.decompress(
                    payload[1:], _MAX_CARD_BYTES
                )
                if decompressor.unconsumed_tail:
                    return ""
                inflated += decompressor.flush()
            except zlib.error:
                return ""
            payload = inflated
        elif payload[0] == 0:
            payload = payload[1:]
        return payload.decode("utf-8", "replace").lstrip("\ufeff")

    @staticmethod
    def _xml_root_attributes(content: str) -> dict[str, str]:
        cursor = 1 if content.startswith("\ufeff") else 0
        length = len(content)
        while True:
            while cursor < length and content[cursor] in " \t\r\n":
                cursor += 1
            if content.startswith("<!--", cursor):
                end = content.find("-->", cursor + 4)
                if end < 0:
                    return {}
                cursor = end + 3
                continue
            if content.startswith("<?", cursor):
                end = content.find("?>", cursor + 2)
                if end < 0:
                    return {}
                cursor = end + 2
                continue
            break
        if not content.startswith("<msg", cursor):
            return {}
        cursor += 4
        if cursor < length and content[cursor] not in " \t\r\n/>":
            return {}
        start = cursor
        quote = ""
        end = cursor
        while end < length:
            char = content[end]
            if quote:
                if char == quote:
                    quote = ""
            elif char in "\"'":
                quote = char
            elif char == ">":
                break
            end += 1
        if end >= length:
            return {}
        attributes: dict[str, str] = {}
        for match in _XML_ATTRIBUTE.finditer(content[start:end]):
            name = match.group(1)
            raw = match.group(2) if match.group(2) is not None else match.group(3)
            if name not in attributes:
                attributes[name] = html.unescape(raw)
        return attributes

    def _parse_xml_card(
        self, text: str, *, raw_service_id: int = 0
    ) -> dict[str, Any] | None:
        stripped = text.lstrip("\ufeff \t\r\n")
        if not stripped.startswith("<"):
            return None
        attributes = self._xml_root_attributes(text)
        root_service = attributes.get("serviceID", "")
        if raw_service_id == 35 or root_service == "35":
            res_id = attributes.get("m_resid", "")
            file_name = attributes.get("m_fileName", "")
            if (
                not res_id
                and attributes.get("action") == "viewMultiMsg"
                and _MULTIMSG_FILE_NAME.match(file_name)
            ):
                res_id = file_name
            if res_id:
                data: dict[str, Any] = {
                    "res_id": res_id,
                    "summary": "",
                    "content": [],
                    "xml": text,
                }
                if file_name:
                    data["file_name"] = file_name
                return {"type": "forward", "data": data}
        return {"type": "xml", "data": {"data": text}}

    def _parse_json_card(self, text: str) -> dict[str, Any] | None:
        stripped = text.lstrip("\ufeff \t\r\n")
        try:
            payload = json.loads(stripped)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        if payload.get("app") == "com.tencent.multimsg":
            meta = payload.get("meta")
            detail = meta.get("detail") if isinstance(meta, dict) else None
            res_id = detail.get("resid") if isinstance(detail, dict) else None
            if isinstance(res_id, str) and res_id:
                summary = detail.get("summary") if isinstance(detail, dict) else ""
                return {
                    "type": "forward",
                    "data": {
                        "res_id": res_id,
                        "summary": summary if isinstance(summary, str) else "",
                        "content": [],
                        "data": text,
                    },
                }
        return {"type": "json", "data": {"data": text}}

    def _parse_rich_msg(self, data: bytes) -> dict[str, Any] | None:
        fields = pb_fields(data)
        text = self._decode_card_bytes(_first_bytes(fields, 1))
        if not text.strip():
            return None
        service_id = _first_int(fields, 2)
        stripped = text.lstrip("\ufeff \t\r\n")
        if stripped.startswith("<"):
            return self._parse_xml_card(text, raw_service_id=service_id)
        if service_id == 1 or stripped.startswith(("{", "[")):
            return self._parse_json_card(text)
        return None

    def _parse_light_app(self, data: bytes) -> dict[str, Any] | None:
        fields = pb_fields(data)
        text = self._decode_card_bytes(_first_bytes(fields, 1))
        if not text.strip():
            return None
        stripped = text.lstrip("\ufeff \t\r\n")
        if stripped.startswith("<"):
            return self._parse_xml_card(text)
        return self._parse_json_card(text)

    def _parse_common_image(
        self, common: dict[int, list[PbField]], *, is_group: bool
    ) -> dict[str, Any] | None:
        """Decode an NTV2 image carried in Elem.commonElem (serviceType 48)."""

        parsed = self._parse_msg_info(common)
        if parsed is None:
            return None
        info, body, index, file_info = parsed
        file_uuid = _first_text(index, 2)
        file_name = _first_text(file_info, 4)
        md5_hex = _first_text(file_info, 2).lower()
        if not (file_uuid or md5_hex or file_name):
            return None

        data_out: dict[str, Any] = {
            "file_id": file_uuid or md5_hex or file_name,
            "sub_type": 0,
        }
        if file_name:
            data_out["file_name"] = file_name
        file_size = _first_int(file_info, 1)
        if file_size:
            data_out["file_size"] = file_size
        if md5_hex:
            data_out["md5"] = md5_hex
        sha1 = _first_text(file_info, 3)
        if sha1:
            data_out["sha1"] = sha1
        width = _first_int(file_info, 6)
        height = _first_int(file_info, 7)
        if width:
            data_out["width"] = width
        if height:
            data_out["height"] = height

        ext = pb_fields(_first_bytes(info, 2))
        pic = pb_fields(_first_bytes(ext, 1))
        if pic:
            data_out["sub_type"] = _first_int(pic, 1)
            summary = _first_text(pic, 2)
            if summary:
                data_out["summary"] = summary

        picture = pb_fields(_first_bytes(body, 2))
        url = ""
        if picture:
            url_path = _first_text(picture, 1)
            domain = _first_text(picture, 3) or "multimedia.nt.qq.com.cn"
            url_ext = pb_fields(_first_bytes(picture, 2))
            parameter = (
                _first_text(url_ext, 1)
                or _first_text(url_ext, 2)
                or _first_text(url_ext, 3)
            )
            if url_path:
                if url_path.startswith(("http://", "https://")):
                    url = url_path + parameter
                else:
                    base = domain if domain.startswith(("http://", "https://")) else "https://" + domain
                    path = url_path if url_path.startswith("/") else "/" + url_path
                    url = base.rstrip("/") + path + parameter
        if not url and file_uuid:
            appid = 1407 if is_group else 1406
            url = (
                f"https://multimedia.nt.qq.com.cn/download?appid={appid}"
                f"&fileid={quote(file_uuid)}"
            )
        if url:
            data_out["url"] = url
        return {"type": "image", "data": data_out}

    def _parse_elem(
        self,
        data: bytes,
        *,
        image_md5s: set[str] | None = None,
        video_ids: set[str] | None = None,
    ) -> dict[str, Any] | None:
        fields = pb_fields(data)
        text_bytes = _first_bytes(fields, 1)
        if text_bytes:
            text_fields = pb_fields(text_bytes)
            text = _first_text(text_fields, 1)
            reserve_bytes = _first_bytes(text_fields, 12)
            if reserve_bytes:
                reserve = pb_fields(reserve_bytes)
                at_type = _first_int(reserve, 3)
                if at_type in (1, 2):
                    at_uin = _first_int(reserve, 4)
                    at_uid = _first_text(reserve, 9)
                    target: str | int = "all" if at_type == 1 else str(at_uin)
                    payload: dict[str, Any] = {"user_id": target}
                    if text:
                        payload["name"] = text
                    if at_uid:
                        payload["uid"] = at_uid
                    return {"type": "at", "data": payload}
            return {"type": "text", "data": {"text": text}}
        source_bytes = _first_bytes(fields, 45)
        if source_bytes:
            source = pb_fields(source_bytes)
            seqs = _all_ints(source, 1)
            attr = pb_fields(_first_bytes(source, 8))
            if _first_int(attr, 1) == 2:
                # Current SourceMsgResvAttr: oriMsgType=f1,
                # sourceMsgId=f2, senderUid=f3.
                source_id = _first_int(attr, 2)
                sender_uid = _first_text(attr, 3)
            else:
                # Compatibility with the legacy reserve shape previously
                # written by this implementation.
                source_id = _first_int(attr, 3)
                sender_uid = _first_text(attr, 6)
            sender_uin = _first_int(source, 2)
            seq = int(seqs[0]) if seqs else 0
            if seq and (not source_id or not sender_uid or not sender_uin):
                # Current QQNT may omit or change the reply reserve fields;
                # origSeqs still identifies the quoted conversation sequence.
                # Resolve the remaining metadata from messages we have seen.
                for record in reversed(list(self.records.values())):
                    if record.seq == seq:
                        source_id = source_id or record.message_id
                        sender_uid = sender_uid or record.sender_uid
                        sender_uin = sender_uin or record.sender_uin
                        break
            reply: dict[str, Any] = {
                "message_id": int(source_id),
                "seq": seq,
            }
            if sender_uin:
                reply["sender_uin"] = int(sender_uin)
            if sender_uid:
                reply["sender_uid"] = sender_uid
            return {"type": "reply", "data": reply}
        face_bytes = _first_bytes(fields, 2)
        if face_bytes:
            face = pb_fields(face_bytes)
            return {"type": "face", "data": {"id": str(_first_int(face, 1))}}
        market_face_bytes = _first_bytes(fields, 6)
        if market_face_bytes:
            market_face = self._parse_market_face(market_face_bytes)
            if market_face is not None:
                return market_face
        common_media = self._parse_common_media(data)
        if common_media is not None:
            return common_media
        video_bytes = _first_bytes(fields, 19)
        if video_bytes:
            video = self._parse_legacy_video(video_bytes)
            if video is not None:
                file_id = str(video.get("data", {}).get("file_id") or "")
                if video_ids and file_id in video_ids:
                    return None
                return video
        image_bytes = _first_bytes(fields, 4)
        if image_bytes:
            image = pb_fields(image_bytes)
            md5_bytes = _first_bytes(image, 7)
            md5_hex = self._md5_raw(md5_bytes)
            if md5_hex and image_md5s and md5_hex in image_md5s:
                return None
            reserve = pb_fields(_first_bytes(image, 29))
            url = (
                _first_text(image, 15)
                or _first_text(image, 14)
                or _first_text(image, 26)
                or _first_text(image, 12)
                or _first_text(reserve, 30)
            )
            file_token = _first_int(image, 23)
            payload = {
                "file_id": (
                    str(file_token)
                    if file_token
                    else (md5_hex or _first_text(image, 1))
                )
            }
            if url:
                payload["url"] = url
            if _first_int(image, 2):
                payload["file_size"] = _first_int(image, 2)
            if _first_int(image, 9):
                payload["width"] = _first_int(image, 9)
            if _first_int(image, 8):
                payload["height"] = _first_int(image, 8)
            if md5_hex:
                payload["md5"] = md5_hex
            sub_type = _first_int(reserve, 1)
            if sub_type:
                payload["sub_type"] = sub_type
            summary = _first_text(reserve, 8)
            if summary:
                payload["summary"] = summary
            return {"type": "image", "data": payload}
        custom_face_bytes = _first_bytes(fields, 8)
        if custom_face_bytes:
            custom = pb_fields(custom_face_bytes)
            md5_bytes = _first_bytes(custom, 13)
            if md5_bytes:
                md5_hex = self._md5_raw(md5_bytes)
                if image_md5s and md5_hex in image_md5s:
                    return None
                payload = {"file_id": md5_hex}
                url = (
                    _first_text(custom, 16)
                    or _first_text(custom, 15)
                    or _first_text(custom, 14)
                    or _first_text(custom, 31)
                )
                if url:
                    payload["url"] = url
                file_name = _first_text(custom, 2)
                if file_name:
                    payload["file_name"] = file_name
                if _first_int(custom, 25):
                    payload["file_size"] = _first_int(custom, 25)
                if _first_int(custom, 22):
                    payload["width"] = _first_int(custom, 22)
                if _first_int(custom, 23):
                    payload["height"] = _first_int(custom, 23)
                payload["md5"] = md5_hex
                reserve = pb_fields(_first_bytes(custom, 34))
                sub_type = _first_int(reserve, 1) or _first_int(custom, 17)
                if sub_type:
                    payload["sub_type"] = sub_type
                summary = _first_text(reserve, 9)
                if summary:
                    payload["summary"] = summary
                return {"type": "image", "data": payload}
        group_file_bytes = _first_bytes(fields, 13)
        if group_file_bytes:
            group_file = self._parse_group_file_elem(group_file_bytes)
            if group_file is not None:
                return group_file
        trans_elem_bytes = _first_bytes(fields, 5)
        if trans_elem_bytes:
            trans_elem = self._parse_trans_elem(trans_elem_bytes)
            if trans_elem is not None:
                return trans_elem
        rich_msg_bytes = _first_bytes(fields, 12)
        if rich_msg_bytes:
            card = self._parse_rich_msg(rich_msg_bytes)
            if card is not None:
                return card
        light_app_bytes = _first_bytes(fields, 51)
        if light_app_bytes:
            card = self._parse_light_app(light_app_bytes)
            if card is not None:
                return card
        return None

    async def _lookup_uid(self, client: QqSsoClient, user_id: int) -> str:
        uid = self.uid_by_uin.get(int(user_id), "")
        if uid:
            return uid
        resolver = self.uid_resolver
        if resolver is not None:
            try:
                uid = str(await resolver(client, int(user_id)) or "")
            except MessageSendError:
                raise
            except Exception as exc:  # noqa: BLE001 - surface the lookup failure as a send error
                raise MessageSendError(
                    f"failed to resolve target UID for {user_id}: {exc}"
                ) from exc
        if uid:
            self.uid_by_uin[int(user_id)] = uid
        return uid

    async def _private_target_uid(self, client: QqSsoClient, user_id: int) -> str:
        """Resolve the peer UID required by private-chat sends."""

        uid = await self._lookup_uid(client, user_id)
        if not uid:
            raise MessageSendError(
                "private send requires the target UID; "
                "it is unknown and no resolver returned one"
            )
        return uid

    def _media_upload_needs_signature(self, client: Any) -> bool:
        """Follow the configured sign mode for NTV2 upload commands.

        The reference Linux client does not sign the image upload OIDBs or
        HttpConn, while the Windows client does.  An explicit
        ``sign_mode="required"`` must not be bypassed by that platform policy,
        so required always signs and off never does.
        """

        mode = str(getattr(client, "sign_mode", "auto") or "auto").lower()
        if mode == "required":
            return True
        if mode == "off":
            return False
        return str(getattr(self.profile, "platform", "")).lower() != "linux"

    def _record_upload_needs_signature(self, client: Any) -> bool:
        """The voice upload OIDBs are unsigned in the reference clients."""

        mode = str(getattr(client, "sign_mode", "auto") or "auto").lower()
        if mode == "required":
            return True
        if mode == "off":
            return False
        return False

    def _video_upload_needs_signature(
        self, client: Any, *, is_group: bool
    ) -> bool:
        """Group video preflight is unsigned; private follows non-Linux."""

        mode = str(getattr(client, "sign_mode", "auto") or "auto").lower()
        if mode == "required":
            return True
        if mode == "off":
            return False
        if is_group:
            return False
        return str(getattr(self.profile, "platform", "")).lower() != "linux"

    @staticmethod
    def _image_send_elements(
        uploaded: Any, *, is_group: bool
    ) -> tuple[list[bytes], dict[str, Any]]:
        elems: list[bytes] = []
        if uploaded.compat_qmsg:
            elems.append(
                pb_message(8 if is_group else 4, uploaded.compat_qmsg)
            )
        common = (
            pb_varint(1, 48)
            + pb_bytes(2, uploaded.msg_info)
            + pb_varint(3, 20 if is_group else 10)
        )
        elems.append(pb_message(53, common))
        data: dict[str, Any] = {
            "file_id": (
                uploaded.file_uuid
                or uploaded.file_name
                or uploaded.md5_hex
            )
        }
        if uploaded.url:
            data["url"] = uploaded.url
        if uploaded.file_name:
            data["file_name"] = uploaded.file_name
        if uploaded.file_size:
            data["file_size"] = int(uploaded.file_size)
        if uploaded.md5_hex:
            data["md5"] = uploaded.md5_hex
        if uploaded.width:
            data["width"] = int(uploaded.width)
        if uploaded.height:
            data["height"] = int(uploaded.height)
        data["sub_type"] = int(uploaded.sub_type)
        if uploaded.summary:
            data["summary"] = uploaded.summary
        return elems, {"type": "image", "data": data}

    # ----------------------------------------------------------------- send
    async def send(self, client: QqSsoClient, params: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise MessageSendError("message.send parameters must be an object")
        chat = params.get("chat")
        if not isinstance(chat, Mapping):
            raise MessageSendError("message.send requires chat")
        chat_type = str(chat.get("type") or "")
        if chat_type not in ("group", "private"):
            raise MessageSendError("chat.type must be group or private")
        try:
            chat_id = int(chat.get("id") or 0)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("chat.id must be an integer") from exc
        if chat_id <= 0:
            raise MessageSendError("chat.id must be positive")
        elements = params.get("elements")
        if not isinstance(elements, list) or not elements:
            raise MessageSendError("message.send requires a non-empty elements list")
        for item in elements:
            if not isinstance(item, Mapping):
                raise MessageSendError("each element must be an object")
            etype = str(item.get("type") or "")
            if etype not in _SENDABLE_ELEMENTS:
                raise MessageSendError(
                    f"signature transport does not support element type {etype!r} yet"
                )

        is_group = chat_type == "group"
        target_uid = ""
        if not is_group:
            target_uid = await self._private_target_uid(client, chat_id)
        media_sign = self._media_upload_needs_signature(client)
        record_count = sum(
            1
            for item in elements
            if isinstance(item, Mapping) and str(item.get("type") or "") == "record"
        )

        built: list[bytes] = []
        canonical: list[dict[str, Any]] = []
        extra_rich: list[bytes] = []
        for item in elements:
            etype = str(item.get("type") or "")
            data = item.get("data") if isinstance(item.get("data"), Mapping) else {}
            if etype == "text":
                text = str(data.get("text") or "")
                built.append(pb_message(1, pb_string(1, text)))
                canonical.append({"type": "text", "data": {"text": text}})
            elif etype == "at":
                raw_target = data.get("user_id", data.get("qq", "all"))
                target = "all" if str(raw_target) == "all" else int(raw_target)
                if target == "all":
                    display, at_uid = self._mention_target(target, data)
                else:
                    provided = str(data.get("uid") or "").strip()
                    if provided:
                        self._remember_uid(int(target), provided)
                        enriched = {**data, "uid": provided}
                    else:
                        resolved = await self._lookup_uid(client, int(target))
                        if not resolved:
                            raise MessageSendError(
                                f"mention target UID is unknown for {target}"
                            )
                        enriched = {**data, "uid": resolved}
                    display, at_uid = self._mention_target(target, enriched)
                reserve = self._text_reserve(
                    at_type=1 if target == "all" else 2,
                    at_uin=0 if target == "all" else int(target),
                    at_uid="all" if target == "all" else at_uid,
                )
                built.append(pb_message(1, pb_string(1, display) + pb_bytes(12, reserve)))
                canonical_data: dict[str, Any] = {"user_id": target}
                if display:
                    canonical_data["name"] = display
                canonical.append({"type": "at", "data": canonical_data})
            elif etype == "reply":
                canonical_reply, reply_elems = self._build_reply(data, chat_type)
                built.extend(reply_elems)
                canonical.append(canonical_reply)
            elif etype == "face":
                try:
                    face_id = int(data.get("id", data.get("face_id", 0)) or 0)
                except (TypeError, ValueError) as exc:
                    raise MessageSendError("face id must be an integer") from exc
                if face_id <= 0:
                    raise MessageSendError("face id must be positive")
                if face_id < 260:
                    # Classic FaceElem.  QQ remaps newer face ids sent through
                    # this legacy element, so ids >= 260 use CommonElem 33.
                    built.append(pb_message(2, pb_varint(1, face_id)))
                else:
                    built.append(
                        pb_message(
                            53,
                            pb_varint(1, 33)
                            + pb_bytes(2, pb_varint(1, face_id))
                            + pb_varint(3, 1),
                        )
                    )
                canonical.append({"type": "face", "data": {"id": face_id}})
            elif etype == "mface":
                market, canonical_mface = build_market_face_elem(data)
                built.append(market)
                canonical.append(canonical_mface)
            elif etype in ("json", "xml"):
                card, canonical_card = build_card_elem(etype, data)
                built.append(card)
                canonical.append(canonical_card)
            elif etype == "forward":
                res_id = str(
                    data.get("res_id") or data.get("id") or ""
                ).strip()
                if not res_id:
                    raise MessageSendError("forward element requires res_id")
                xml_text = str(data.get("xml") or data.get("data") or "")
                count_value = data.get("count") or data.get("tsum") or 0
                if not xml_text:
                    xml_text = build_forward_card_xml(
                        res_id=res_id,
                        summary=str(data.get("summary") or ""),
                        source=str(data.get("source") or ""),
                        prompt=str(data.get("prompt") or ""),
                        count=count_value,
                        news=(
                            list(data.get("news") or [])
                            if isinstance(data.get("news"), (list, tuple))
                            else []
                        ),
                        file_name=str(
                            data.get("file_name")
                            or data.get("uniseq")
                            or ""
                        ),
                    )
                if not xml_text.lstrip("\ufeff \t\r\n").startswith("<"):
                    raise MessageSendError("forward card XML must start with '<'")
                content_bytes = xml_text.encode("utf-8")
                if len(content_bytes) > _MAX_CARD_BYTES:
                    raise MessageSendError(
                        f"forward card exceeds the {_MAX_CARD_BYTES} byte limit"
                    )
                try:
                    total = int(count_value or 0)
                except (TypeError, ValueError):
                    total = 0
                summary = str(data.get("summary") or "").strip()
                if not summary:
                    summary = (
                        f"查看{total}条转发消息"
                        if total > 1
                        else "查看转发消息"
                    )
                payload = b"\x01" + zlib.compress(content_bytes)
                built.append(
                    pb_message(
                        12,
                        pb_bytes(1, payload) + pb_varint(2, 35),
                    )
                )
                canonical.append(
                    {
                        "type": "forward",
                        "data": {
                            "res_id": res_id,
                            "summary": summary,
                            "content": [],
                            "xml": xml_text,
                        },
                    }
                )
            elif etype == "image":
                if self.self_uin <= 0:
                    raise MessageSendError("signature account identity is not available")
                uploaded = await self.media.upload_image(
                    client,
                    data=data,
                    is_group=is_group,
                    group_uin=chat_id if is_group else None,
                    target_uid=target_uid,
                    uin=self.self_uin,
                    sign=media_sign,
                )
                image_elems, canonical_image = self._image_send_elements(
                    uploaded, is_group=is_group
                )
                built.extend(image_elems)
                canonical.append(canonical_image)
            elif etype == "record":
                if self.self_uin <= 0:
                    raise MessageSendError("signature account identity is not available")
                uploaded = await self.media.upload_record(
                    client,
                    data=data,
                    is_group=is_group,
                    group_uin=chat_id if is_group else None,
                    target_uid=target_uid,
                    uin=self.self_uin,
                    sign=self._record_upload_needs_signature(client),
                    http_sign=media_sign,
                )
                common = (
                    pb_varint(1, 48)
                    + pb_bytes(2, uploaded.msg_info)
                    + pb_varint(3, 22 if is_group else 12)
                )
                built.append(pb_message(53, common))
                if not is_group and record_count == 1:
                    compat = uploaded.compat_qmsg
                    if not compat or not _first_bytes(pb_fields(compat), 4):
                        raise MessageSendError(
                            "private voice upload returned no legacy playback information"
                        )
                    extra_rich.append(compat)
                record_data: dict[str, Any] = {
                    "file_id": (
                        uploaded.file_uuid
                        or uploaded.file_name
                        or uploaded.md5_hex
                    ),
                    "duration": int(uploaded.duration),
                }
                if uploaded.file_name:
                    record_data["file_name"] = uploaded.file_name
                if uploaded.file_size:
                    record_data["file_size"] = int(uploaded.file_size)
                if uploaded.md5_hex:
                    record_data["md5"] = uploaded.md5_hex
                canonical.append({"type": "record", "data": record_data})
            elif etype == "video":
                if self.self_uin <= 0:
                    raise MessageSendError("signature account identity is not available")
                uploaded = await self.media.upload_video(
                    client,
                    data=data,
                    is_group=is_group,
                    group_uin=chat_id if is_group else None,
                    target_uid=target_uid,
                    uin=self.self_uin,
                    sign=self._video_upload_needs_signature(
                        client, is_group=is_group
                    ),
                    http_sign=media_sign,
                )
                common = (
                    pb_varint(1, 48)
                    + pb_bytes(2, uploaded.msg_info)
                    + pb_varint(3, 21 if is_group else 11)
                )
                built.append(pb_message(53, common))
                video_data: dict[str, Any] = {
                    "file_id": (
                        uploaded.file_uuid
                        or uploaded.file_name
                        or uploaded.md5_hex
                    ),
                }
                if uploaded.file_name:
                    video_data["file_name"] = uploaded.file_name
                if uploaded.file_size:
                    video_data["file_size"] = int(uploaded.file_size)
                if uploaded.md5_hex:
                    video_data["md5"] = uploaded.md5_hex
                if uploaded.sha1_hex:
                    video_data["sha1"] = uploaded.sha1_hex
                if uploaded.duration:
                    video_data["duration"] = int(uploaded.duration)
                if uploaded.width:
                    video_data["width"] = int(uploaded.width)
                if uploaded.height:
                    video_data["height"] = int(uploaded.height)
                canonical.append({"type": "video", "data": video_data})
        if not built:
            raise MessageSendError("message has no sendable elements")

        random = secrets.randbelow(0xFFFFFFFF) + 1
        client_sequence = secrets.randbelow(0x7FFFFFFF - 10000) + 10000
        message_id = (0x10000000 << 32) | random
        now = self.clock.now_int()
        request = self._build_send_request(
            chat_type=chat_type,
            chat_id=chat_id,
            built=built,
            extra_rich=extra_rich,
            client_sequence=client_sequence,
            random=random,
        )
        # Reserve the client correlation before the network round trip.  QQ can
        # deliver the self-message echo push before the send response is parsed;
        # without this reservation the echo is emitted first and the local
        # message.sent emission then produces a duplicate event and cache row.
        self._remember_send(random, client_sequence)
        try:
            response = await client.call(SEND_MESSAGE_COMMAND, request, encrypt_type="d2")
            if response.ret_code != 0:
                raise MessageSendError(
                    f"MessageSvc.PbSendMsg rejected: {response.extra or response.ret_code}",
                    code=response.ret_code,
                )
            result, err_msg, send_time, server_sequence, response_client = self._parse_send_response(
                response.payload
            )
            if result != 0:
                raise MessageSendError(
                    err_msg or f"MessageSvc.PbSendMsg failed with result {result}",
                    code=result,
                )
        except Exception:
            self._forget_send(random, client_sequence)
            raise
        selected_sequence = response_client or server_sequence or client_sequence
        sent_at = send_time if send_time > 0 else now
        message = CachedMessage(
            message_id=int(message_id),
            seq=int(selected_sequence),
            time=int(sent_at),
            chat_type=chat_type,
            chat_id=chat_id,
            sender_uin=self.self_uin,
            sender_uid=self.self_uid,
            sender_nickname=self.self_nickname,
            sender_card="",
            sender_role="member",
            elements=canonical,
            raw_elements=list(built),
            account=str(self.self_uin),
            self_sent=True,
            random=random,
            client_sequence=client_sequence,
            server_sequence=int(server_sequence or selected_sequence),
        )
        self._remember(message)
        self._apply_pending_echo(message)
        self._emit_message("message.sent", message)
        return {
            "message_id": int(message_id),
            "message_seq": int(selected_sequence),
            "seq": int(selected_sequence),
            "time": int(sent_at),
            "sequence": int(server_sequence),
            "client_sequence": int(client_sequence),
        }

    async def upload_private_file(
        self, client: QqSsoClient, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Upload a private file and post it through the trans0x211 route."""

        if not isinstance(params, Mapping):
            raise MessageSendError("upload_private_file parameters must be an object")
        try:
            user_id = int(params.get("user_id") or 0)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("upload_private_file user_id must be an integer") from exc
        if user_id <= 0:
            raise MessageSendError("upload_private_file requires a positive user_id")
        file_path = str(
            params.get("file_path")
            or params.get("file")
            or params.get("path")
            or ""
        ).strip()
        if not file_path:
            raise MessageSendError("upload_private_file requires a local file path")
        file_name = str(params.get("name") or params.get("file_name") or "").strip()
        if self.self_uin <= 0:
            raise MessageSendError("signature account identity is not available")
        target_uid = await self._private_target_uid(client, user_id)
        sender_uid = self.self_uid or str(getattr(client, "uid", "") or "")
        if not sender_uid:
            raise MessageSendError("signature account UID is not available")
        media_sign = self._media_upload_needs_signature(client)
        uploaded = await self.private_files.upload_private_file(
            client,
            sender_uin=self.self_uin,
            sender_uid=sender_uid,
            receiver_uid=target_uid,
            file_path=file_path,
            file_name=file_name,
            sign_upload=media_sign,
            sign_http=media_sign,
        )
        file_extra = build_private_file_extra(
            file_id=str(uploaded["file_id"]),
            file_name=str(uploaded["file_name"]),
            file_size=int(uploaded["file_size"]),
            md5=bytes(uploaded["md5"]),
            file_hash=str(uploaded.get("file_hash") or ""),
            expire_time=(
                self.clock.now_int() + PRIVATE_FILE_EXPIRE_SECONDS
            ),
        )
        random = secrets.randbelow(0xFFFFFFFF) + 1
        client_sequence = secrets.randbelow(0x7FFFFFFF - 10000) + 10000
        message_id = (0x10000000 << 32) | random
        now = self.clock.now_int()
        request = self._build_private_file_send_request(
            target_uin=user_id,
            target_uid=target_uid,
            file_extra=file_extra,
            client_sequence=client_sequence,
            random=random,
        )
        self._remember_send(random, client_sequence)
        try:
            response = await client.call(
                SEND_MESSAGE_COMMAND, request, encrypt_type="d2"
            )
            if response.ret_code != 0:
                raise MessageSendError(
                    f"MessageSvc.PbSendMsg rejected: {response.extra or response.ret_code}",
                    code=response.ret_code,
                )
            (
                result,
                err_msg,
                send_time,
                server_sequence,
                response_client,
            ) = self._parse_send_response(response.payload)
            if result != 0:
                raise MessageSendError(
                    err_msg or f"MessageSvc.PbSendMsg failed with result {result}",
                    code=result,
                )
        except Exception:
            self._forget_send(random, client_sequence)
            raise
        selected_sequence = response_client or server_sequence or client_sequence
        sent_at = send_time if send_time > 0 else now
        file_element = self._file_element(
            file_id=str(uploaded["file_id"]),
            file_name=str(uploaded["file_name"]),
            file_size=int(uploaded["file_size"]),
            md5=bytes(uploaded["md5"]).hex(),
            file_10m_md5=str(uploaded.get("file_hash") or ""),
        )
        elements = [file_element] if file_element is not None else []
        message = CachedMessage(
            message_id=int(message_id),
            seq=int(selected_sequence),
            time=int(sent_at),
            chat_type="private",
            chat_id=user_id,
            sender_uin=self.self_uin,
            sender_uid=sender_uid,
            sender_nickname=self.self_nickname,
            sender_card="",
            sender_role="member",
            elements=elements,
            account=str(self.self_uin),
            self_sent=True,
            random=random,
            client_sequence=client_sequence,
            server_sequence=int(server_sequence or selected_sequence),
        )
        self._remember(message)
        self._apply_pending_echo(message)
        self._emit_message("message.sent", message)
        return {
            "file_id": str(uploaded["file_id"]),
            "file_name": str(uploaded["file_name"]),
            "file_size": int(uploaded["file_size"]),
            "md5": bytes(uploaded["md5"]).hex(),
            "sha1": bytes(uploaded["sha1"]).hex(),
            "file_hash": str(uploaded.get("file_hash") or ""),
            "user_id": user_id,
            "chat_type": "private",
            "message_id": int(message_id),
            "message_seq": int(selected_sequence),
            "seq": int(selected_sequence),
            "time": int(sent_at),
            "sequence": int(server_sequence),
            "client_sequence": int(client_sequence),
            "fast_upload": bool(uploaded.get("fast_upload")),
            "ok": True,
            "file_id_pending": False,
            "msg_id": str(message_id),
        }

    async def recall(self, client: QqSsoClient, params: Mapping[str, Any]) -> dict[str, Any]:
        raw_id = params.get("message_id", params.get("id"))
        try:
            message_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("message.recall requires a message_id") from exc
        record = self.records.get(message_id)
        if record is None:
            raise MessageSendError(
                f"recall target {message_id} is not in the signature message cache; "
                "only recent received/sent messages can be recalled"
            )
        if record.chat_type == "group":
            sequence = int(record.server_sequence or record.seq)
            if sequence <= 0:
                raise MessageSendError(
                    f"recall target {message_id} has no usable conversation sequence"
                )
            request = (
                pb_varint(1, 1)
                + pb_varint(2, int(record.chat_id))
                + pb_message(
                    3,
                    pb_varint(1, sequence)
                    + pb_varint(2, 0)
                    + pb_varint(3, 0),
                )
                + pb_message(4, pb_varint(1, 0))
            )
            command = GROUP_RECALL_COMMAND
        else:
            target_uid = await self._lookup_uid(client, int(record.chat_id))
            if not target_uid:
                raise MessageSendError(
                    f"recall target {message_id} needs the peer UID, which is unknown"
                )
            content_sequence = int(record.server_sequence or record.seq)
            conversation_sequence = int(
                record.client_sequence or record.nt_sequence
            )
            if content_sequence <= 0:
                raise MessageSendError(
                    f"recall target {message_id} has no usable message sequence"
                )
            random = int(record.random) & 0xFFFFFFFF
            info = (
                # C2C recall: Info f1 is ContentHead.sequence
                # (f5) and f6 is the C2C conversation/NT sequence (f11).
                pb_varint(1, content_sequence)
                + pb_varint(2, random)
                + pb_varint(3, (0x01000000 << 32) | random)
                + pb_varint(4, int(record.time))
                + pb_varint(5, 0)
                + pb_varint(6, conversation_sequence)
            )
            request = (
                pb_varint(1, 1)
                + pb_string(3, target_uid)
                + pb_message(4, info)
                + pb_message(5, pb_varint(1, 0) + pb_varint(2, 0))
                + pb_varint(6, 0)
            )
            command = C2C_RECALL_COMMAND
        response = await client.call(command, request, encrypt_type="d2")
        if response.ret_code != 0:
            raise MessageSendError(
                f"{command} rejected: {response.extra or response.ret_code}",
                code=response.ret_code,
            )
        return {}

    async def read(self, client: QqSsoClient, params: Mapping[str, Any]) -> dict[str, Any]:
        """Mark a group or private conversation read up to one message sequence."""

        raw_id = params.get("message_id", params.get("id"))
        try:
            message_id = int(raw_id) if raw_id not in (None, "") else 0
        except (TypeError, ValueError) as exc:
            raise MessageSendError("message.read message_id must be an integer") from exc
        record = self.records.get(message_id) if message_id else None

        def _peer_int(key: str) -> int:
            value = params.get(key)
            if value in (None, "", 0, "0"):
                return 0
            try:
                return int(value)
            except (TypeError, ValueError) as exc:
                raise MessageSendError(f"message.read {key} must be an integer") from exc

        sequence = 0
        sent_at = 0
        if record is not None:
            chat_type = record.chat_type
            chat_id = int(record.chat_id)
            sequence = int(record.server_sequence or record.seq or 0)
            if chat_type == "private":
                # The C2C read report takes the conversation/NT sequence
                # (ContentHead f11), not the sender-local f5 sequence.
                sequence = int(
                    record.client_sequence
                    or record.nt_sequence
                    or sequence
                )
            sent_at = int(record.time or 0)
        else:
            group_id = _peer_int("group_id")
            user_id = _peer_int("user_id")
            if group_id:
                chat_type, chat_id = "group", group_id
            elif user_id:
                chat_type, chat_id = "private", user_id
            else:
                raise MessageSendError(
                    "message.read requires a cached message_id or "
                    "group_id/user_id with message_seq"
                )
            try:
                sequence = int(params.get("message_seq") or 0)
            except (TypeError, ValueError) as exc:
                raise MessageSendError(
                    "message.read message_seq must be an integer"
                ) from exc
        if sequence <= 0:
            try:
                sequence = int(params.get("message_seq") or 0)
            except (TypeError, ValueError):
                sequence = 0
            if sequence <= 0:
                raise MessageSendError(
                    "message.read requires a positive message sequence"
                )
        if chat_id <= 0:
            raise MessageSendError("message.read requires a positive conversation id")

        if chat_type == "group":
            request = pb_message(
                1,
                pb_varint(1, chat_id) + pb_varint(2, sequence),
            )
        elif chat_type == "private":
            target_uid = await self._lookup_uid(client, chat_id)
            if not target_uid:
                raise MessageSendError(
                    "message.read needs the peer UID, which is unknown"
                )
            if sent_at <= 0:
                raw_time = params.get("time")
                try:
                    sent_at = int(raw_time) if raw_time not in (None, "") else 0
                except (TypeError, ValueError) as exc:
                    raise MessageSendError(
                        "message.read time must be an integer"
                    ) from exc
            if sent_at <= 0:
                sent_at = self.clock.now_int()
            request = pb_message(
                2,
                pb_string(2, target_uid)
                + pb_varint(3, sent_at)
                + pb_varint(4, sequence),
            )
        else:
            raise MessageSendError(
                "message.read supports only group and private conversations"
            )

        response = await client.call(
            READED_REPORT_COMMAND, request, encrypt_type="d2"
        )
        if response.ret_code != 0:
            raise MessageSendError(
                f"SsoReadedReport rejected: {response.extra or response.ret_code}",
                code=response.ret_code,
            )
        return {
            "message_id": str(message_id),
            "message_seq": str(sequence),
            "chat_type": chat_type,
            "read": True,
            "via": "SsoReadedReport",
        }

    async def group_essence(
        self,
        client: QqSsoClient,
        params: Mapping[str, Any],
        *,
        remove: bool = False,
    ) -> dict[str, Any]:
        """Set or remove a group essence message via OIDB 0xEAC_1/2."""

        raw_message_id = params.get("message_id", params.get("id"))
        message_id = 0
        if raw_message_id not in (None, ""):
            try:
                message_id = int(raw_message_id)
            except (TypeError, ValueError):
                message_id = 0
        record = self.records.get(message_id) if message_id else None
        if record is not None and record.chat_type != "group":
            raise MessageSendError("group essence requires a group message")

        def _positive(value: Any, label: str) -> int:
            if value in (None, ""):
                return 0
            try:
                number = int(value)
            except (TypeError, ValueError) as exc:
                raise MessageSendError(
                    f"group essence {label} must be an integer"
                ) from exc
            return number if number > 0 else 0

        group_value = params.get("group_id")
        group_id = _positive(group_value, "group_id")
        if group_id and record is not None and int(record.chat_id) != group_id:
            raise MessageSendError(
                "group essence group_id does not match the cached message"
            )
        if not group_id and record is not None:
            group_id = int(record.chat_id or 0)
        if group_id <= 0:
            raise MessageSendError("group essence requires group_id")

        sequence = _positive(
            params.get("msg_seq", params.get("message_seq")), "msg_seq"
        )
        random = _positive(
            params.get("msg_random", params.get("message_random")),
            "msg_random",
        )
        if record is not None:
            if not sequence:
                sequence = int(record.server_sequence or record.seq or 0)
            if not random:
                random = int(record.random or 0)

        # A caller may only have message_id plus group and sequence (for
        # example when the QSICK message ids and the signature cache keys
        # differ).  In that case the cached record still carries the random
        # value the server needs.  Only scan when at least one anchor exists;
        # picking an arbitrary group record would be guessing.
        if (not sequence or not random) and (sequence or random):
            candidates = [record] if record is not None else list(
                reversed(self.records.values())
            )
            for cached in candidates:
                if cached is None or cached.chat_type != "group":
                    continue
                if int(cached.chat_id or 0) != group_id:
                    continue
                cached_sequence = int(
                    cached.server_sequence or cached.seq or 0
                )
                cached_random = int(cached.random or 0)
                if sequence and cached_sequence and cached_sequence != sequence:
                    continue
                if random and cached_random and cached_random != random:
                    continue
                if not sequence and cached_sequence:
                    sequence = cached_sequence
                if not random and cached_random:
                    random = cached_random
                if sequence and random:
                    break

        if sequence <= 0:
            raise MessageSendError(
                "group essence requires msg_seq or a cached message sequence"
            )
        if random <= 0:
            raise MessageSendError(
                "group essence requires msg_random or a cached message random"
            )

        body = (
            pb_varint(1, group_id)
            + pb_varint(2, sequence)
            + pb_varint(3, random)
        )
        result = await oidb.call(
            client,
            GROUP_ESSENCE_COMMAND,
            2 if remove else 1,
            body,
            reserved=0,
        )
        fields = pb_fields(result)
        error_code = oidb.field_int(fields, 10)
        if error_code:
            wording = oidb.field_text(fields, 1)
            raise MessageSendError(
                f"group essence {'remove' if remove else 'set'} rejected: "
                f"{wording or error_code}",
                code=error_code,
            )
        return {
            "group_id": group_id,
            "message_id": str(
                raw_message_id if raw_message_id not in (None, "") else message_id
            ),
            "ok": True,
        }

    # --------------------------------------------------------------- mention
    def _mention_target(
        self, target: str | int, data: Mapping[str, Any]
    ) -> tuple[str, str]:
        if target == "all":
            display = str(data.get("name") or "@全体成员")
            if not display.startswith("@"):
                display = "@" + display
            return display, ""
        uin = int(target)
        at_uid = str(data.get("uid") or self.uid_by_uin.get(uin) or "")
        name = str(
            data.get("name")
            or self.name_by_uin.get(uin)
            or self.uid_by_uin.get(uin)
            or uin
        )
        display = name if name.startswith("@") else "@" + name
        return display, at_uid

    @staticmethod
    def _text_reserve(*, at_type: int, at_uin: int, at_uid: str) -> bytes:
        out = bytearray()
        out += pb_varint(3, at_type)
        if at_uin:
            out += pb_varint(4, at_uin)
        if at_uid:
            out += pb_string(9, at_uid)
        return bytes(out)

    # ----------------------------------------------------------------- reply
    def _build_reply(
        self, data: Mapping[str, Any], chat_type: str
    ) -> tuple[dict[str, Any], list[bytes]]:
        raw_id = data.get("message_id", data.get("id"))
        if raw_id is None:
            raise MessageSendError("reply element requires message_id")
        try:
            target_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("reply message_id must be an integer") from exc
        target = self.records.get(target_id)
        seq = int(data.get("seq") or (target.seq if target else 0))
        if seq <= 0:
            raise MessageSendError(
                "reply target is not cached and no conversation sequence was provided"
            )
        sender_uid = str(
            data.get("sender_uid") or (target.sender_uid if target else "") or ""
        )
        sender_name = ""
        if target is not None:
            sender_name = target.sender_nickname or target.sender_card
        source_reserve = bytearray()
        # Current SourceMsgResvAttr layout:
        # f1 oriMsgType, f2 sourceMsgId, f3 senderUid.
        source_reserve += pb_varint(1, 2)
        source_reserve += pb_varint(2, target_id)
        if sender_uid:
            source_reserve += pb_string(3, sender_uid)
        # Flag stays 0.  Embedded quoted elements
        # let clients render the preview; the flag remains a fetch fallback.
        source_msg = pb_varint(1, seq)
        sender_uin_value = 0
        if target is not None:
            sender_uin_value = int(target.sender_uin or 0)
        if not sender_uin_value:
            try:
                sender_uin_value = int(data.get("sender_uin") or 0)
            except (TypeError, ValueError):
                sender_uin_value = 0
        if sender_uin_value:
            source_msg += pb_varint(2, sender_uin_value)
        source_msg += pb_varint(3, self.clock.now_int())
        if target is not None:
            for raw_element in _quoted_source_elements(
                target.raw_elements, is_group=target.chat_type == "group"
            ):
                source_msg += pb_message(5, raw_element)
        source_msg += pb_bytes(8, bytes(source_reserve))
        source_elem = pb_message(45, source_msg)
        elems = [source_elem]
        canonical_data: dict[str, Any] = {"message_id": target_id, "seq": seq}
        if sender_uid:
            canonical_data["sender_uid"] = sender_uid
        if target is not None and target.sender_uin:
            canonical_data["sender_uin"] = target.sender_uin
        canonical = {"type": "reply", "data": canonical_data}
        if chat_type == "group" and sender_uid:
            if not sender_name:
                sender_name = str(
                    data.get("sender_name")
                    or (target.sender_uin if target else "")
                    or "成员"
                )
            display = sender_name if sender_name.startswith("@") else "@" + sender_name
            reserve = self._text_reserve(at_type=2, at_uin=0, at_uid=sender_uid)
            elems.append(pb_message(1, pb_string(1, display) + pb_bytes(12, reserve)))
        return canonical, elems

    # --------------------------------------------------------------- request
    @staticmethod
    def _build_private_file_send_request(
        *,
        target_uin: int,
        target_uid: str,
        file_extra: bytes,
        client_sequence: int,
        random: int,
    ) -> bytes:
        trans_0x211 = (
            pb_varint(1, int(target_uin))
            + pb_varint(2, 4)
            + pb_string(8, target_uid)
        )
        routing = pb_message(15, trans_0x211)
        content_head = pb_varint(1, 1)
        message_body = pb_message(2, file_extra)
        writer = ByteWriter()
        writer.raw(pb_message(1, routing))
        writer.raw(pb_message(2, content_head))
        writer.raw(pb_message(3, message_body))
        writer.raw(pb_varint(4, client_sequence))
        writer.raw(pb_varint(5, random))
        return writer.build()

    def _build_send_request(
        self,
        *,
        chat_type: str,
        chat_id: int,
        built: list[bytes],
        extra_rich: list[bytes] | None = None,
        client_sequence: int,
        random: int,
    ) -> bytes:
        if chat_type == "group":
            routing = pb_message(2, pb_varint(1, chat_id))
        else:
            peer_uid = self.uid_by_uin.get(chat_id, "")
            c2c = bytearray()
            c2c += pb_varint(1, chat_id)
            if peer_uid:
                c2c += pb_string(2, peer_uid)
            routing = pb_message(1, bytes(c2c))
        content_head = pb_varint(1, 1)  # pkg_num
        rich_text = b"".join(pb_message(2, elem) for elem in built)
        if extra_rich:
            rich_text += b"".join(extra_rich)
        message_body = pb_message(1, rich_text)
        writer = ByteWriter()
        writer.raw(pb_message(1, routing))
        writer.raw(pb_message(2, content_head))
        writer.raw(pb_message(3, message_body))
        writer.raw(pb_varint(4, client_sequence))
        writer.raw(pb_varint(5, random))
        return writer.build()

    @staticmethod
    def _parse_send_response(payload: bytes) -> tuple[int, str, int, int, int]:
        fields = pb_fields(payload)
        result = _signed32(_first_int(fields, 1))
        err_msg = _first_text(fields, 2)
        send_time = _first_int(fields, 3)
        sequence = _first_int(fields, 11)
        client_sequence = _first_int(fields, 14)
        return result, err_msg, send_time, sequence, client_sequence

    def _remember_send(self, random: int, client_sequence: int) -> None:
        key = (random, client_sequence)
        self._recent_sends[key] = time.time()
        self._recent_sends.move_to_end(key)
        self._recent_send_random[random] = client_sequence
        self._recent_send_clients[client_sequence] = random
        while len(self._recent_sends) > 256:
            old_random, old_client = self._recent_sends.popitem(last=False)
            self._recent_send_random.pop(old_random, None)
            self._recent_send_clients.pop(old_client, None)

    def _forget_send(self, random: int, client_sequence: int) -> None:
        self._recent_sends.pop((random, client_sequence), None)
        self._recent_send_random.pop(random, None)
        self._recent_send_clients.pop(client_sequence, None)
        self._pending_echoes.pop(self._echo_local_id(random), None)


__all__ = ["CachedMessage", "MessageLayer", "MSG_PUSH_COMMAND", "SEND_MESSAGE_COMMAND"]
