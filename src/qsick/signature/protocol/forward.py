"""Merged-forward retrieval for the signature transport.

``get_forward_msg`` can resolve a forward card through the LongMsg TRPC
service when no conversation context is available.  The request and response
shapes follow the QQNT LongMsg protocol; the compressed payload contains one
``MultiMsg`` action whose message bodies are CommonMessages.  Forward nodes
also use ``msgType=9`` (ForwardFakePrivateMessage), which the message layer
accepts as a private-style message, matching SnowLuma's node handling.
"""

from __future__ import annotations

import gzip
import logging
import zlib
from typing import Any

from . import oidb
from .errors import MessageSendError
from .messaging import MessageLayer
from .proto import pb_fields, pb_message, pb_string, pb_varint

LONG_MSG_COMMAND = "trpc.group.long_msg_interface.MsgService.SsoRecvLongMsg"
logger = logging.getLogger(__name__)

_ATTEMPTS_GROUP = (
    (1, (2, 1, 3, 0)),
    (1, (2, 0, 0, 0)),
    (3, (2, 1, 3, 0)),
)
_ATTEMPTS_PRIVATE = (
    (3, (2, 1, 3, 0)),
    (1, (2, 0, 0, 0)),
    (1, (2, 1, 3, 0)),
)


def _inflate(data: bytes) -> bytes:
    for function in (gzip.decompress, zlib.decompress):
        try:
            return function(data)
        except Exception:  # noqa: BLE001 - try the next wire compression
            continue
    raise MessageSendError("forward payload could not be decompressed")


class MessageForwarder:
    def __init__(self, messages: MessageLayer) -> None:
        self._messages = messages

    async def send(
        self, client: Any, op: str, params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        params = params or {}
        if op not in ("forward.get", "forward.get.by_resid"):
            raise MessageSendError(f"signature transport does not implement {op}")
        res_id = str(params.get("res_id") or params.get("id") or "").strip()
        if not res_id:
            raise MessageSendError("forward retrieval requires res_id")
        if "is_group" in params:
            is_group = bool(params.get("is_group"))
        else:
            chat = params.get("chat")
            is_group = not (
                isinstance(chat, dict) and str(chat.get("type") or "") == "private"
            )
        self_uid = str(getattr(client, "uid", "") or "")
        if not self_uid:
            raise MessageSendError("forward retrieval needs the current UID")

        sep = res_id.find(":")
        outer_res_id = res_id[:sep] if sep > 0 else res_id
        target_name = res_id[sep + 1:] if sep > 0 else "MultiMsg"
        attempts = _ATTEMPTS_GROUP if is_group else _ATTEMPTS_PRIVATE
        last_error: Exception | None = None
        messages: list[bytes] = []
        for acquire, attributes in attempts:
            info = (
                pb_message(1, pb_string(2, self_uid))
                + pb_string(2, outer_res_id)
                + pb_varint(3, acquire)
            )
            settings = b"".join(
                pb_varint(index + 1, value)
                for index, value in enumerate(attributes)
            )
            request = pb_message(1, info) + pb_message(15, settings)
            try:
                response = await client.call(
                    LONG_MSG_COMMAND, request, encrypt_type="d2",
                )
                if response.ret_code != 0:
                    raise MessageSendError(
                        f"LongMsg rejected: {response.extra or response.ret_code}",
                        code=response.ret_code,
                    )
                messages = self._extract_messages(response.payload, target_name)
                if messages:
                    break
            except Exception as exc:  # noqa: BLE001 - try the next wire variant
                last_error = exc
        if not messages:
            if last_error is not None:
                raise last_error
            raise MessageSendError("LongMsg returned no messages")

        nodes: list[dict[str, Any]] = []
        unreadable: list[dict[str, Any]] = []
        for raw in messages:
            message = self._messages.parse_common_message(raw)
            if message is None or not message.elements:
                unreadable.append(self._describe_raw_message(raw, parsed=message is not None))
                continue
            sender_uin = int(message.sender_uin or 0)
            node_data: dict[str, Any] = {
                "user_id": sender_uin,
                "nickname": message.sender_card or message.sender_nickname,
                "time": int(message.time or 0),
                "message_seq": int(message.seq or 0),
                "content": message.elements,
            }
            if message.message_id:
                node_data["message_id"] = str(message.message_id)
            if sender_uin > 0:
                node_data["avatar_url"] = (
                    f"https://q.qlogo.cn/headimg_dl?dst_uin={sender_uin}&spec=0&img_type=jpg"
                )
            nodes.append({"type": "node", "data": node_data})
        if not nodes:
            logger.warning(
                "signature forward %s returned %d bodies but no readable nodes: %s",
                res_id[:20] + ("..." if len(res_id) > 20 else ""),
                len(messages),
                unreadable[:6],
            )
            raise MessageSendError("forward contained no readable messages")
        return {"message": nodes}

    @staticmethod
    def _describe_raw_message(
        raw: bytes, *, parsed: bool
    ) -> dict[str, Any]:
        """Small, content-free shape summary for a failed forward node."""

        description: dict[str, Any] = {"raw_bytes": len(raw), "parsed": parsed}
        try:
            fields = pb_fields(raw)
            content = pb_fields(oidb.field_bytes(fields, 2))
            body = pb_fields(oidb.field_bytes(fields, 3))
            routing = pb_fields(oidb.field_bytes(fields, 1))
            rich = pb_fields(oidb.field_bytes(body, 1))
            elements = oidb.all_bytes(rich, 2)
            description.update(
                {
                    "msg_type": oidb.field_int(content, 1),
                    "sub_type": oidb.field_int(content, 2),
                    "routing_fields": sorted(routing.keys()),
                    "rich_bytes": len(oidb.field_bytes(body, 1)),
                    "msg_content_bytes": len(oidb.field_bytes(body, 2)),
                    "element_count": len(elements),
                    "element_fields": [
                        sorted(pb_fields(elem).keys())
                        for elem in elements[:8]
                    ],
                }
            )
        except Exception:  # noqa: BLE001 - diagnostics must not hide the failure
            pass
        return description

    @staticmethod
    def _extract_messages(payload: bytes, target_name: str) -> list[bytes]:
        root = pb_fields(payload)
        result = pb_fields(oidb.field_bytes(root, 1))
        compressed = oidb.field_bytes(result, 4)
        if not compressed:
            # Some proxy implementations hand back only the compressed body.
            compressed = payload
        inflated = _inflate(compressed)
        long_msg = pb_fields(inflated)
        selected: list[bytes] = []
        for raw_action in oidb.all_bytes(long_msg, 2):
            action = pb_fields(raw_action)
            command = oidb.field_text(action, 1)
            if target_name and command == target_name:
                selected = oidb.all_bytes(
                    pb_fields(oidb.field_bytes(action, 2)), 1,
                )
                break
            if command == "MultiMsg" and not selected:
                selected = oidb.all_bytes(
                    pb_fields(oidb.field_bytes(action, 2)), 1,
                )
        if not selected:
            selected = oidb.all_bytes(long_msg, 1)
        if not selected:
            raise MessageSendError("LongMsg response contained no message bodies")
        return selected


__all__ = ["MessageForwarder", "LONG_MSG_COMMAND"]
