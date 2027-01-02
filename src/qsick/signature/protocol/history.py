"""Server-backed group/private message history for the signature transport.

Group history uses ``SsoGetGroupMsg`` over sequence windows.  Private history
uses ``SsoGetRoamMsg`` for the latest page (NT sequences are conversation-wide
and cannot bootstrap an unknown conversation) and ``SsoGetC2cMsg`` with an
anchor once one is known.  All requests are spaced and capped like the QQNT
client to avoid server-side rate limiting.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from . import oidb
from .directory import Directory
from .errors import MessageSendError
from .messaging import CachedMessage, MessageLayer
from .proto import pb_fields, pb_message, pb_string, pb_varint

GROUP_HISTORY_COMMAND = "trpc.msg.register_proxy.RegisterProxy.SsoGetGroupMsg"
PRIVATE_HISTORY_COMMAND = "trpc.msg.register_proxy.RegisterProxy.SsoGetC2cMsg"
ROAM_HISTORY_COMMAND = "trpc.msg.register_proxy.RegisterProxy.SsoGetRoamMsg"

_CHUNK = 30
_MAX_REQUESTS = 12
_MAX_COUNT = 100
_MAX_SEQUENCE = 0xFFFFFFFF
_REQUEST_GAP = 0.3


def _signed32(value: int) -> int:
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def _int_param(params: Mapping[str, Any], name: str, *, required: bool = True) -> int:
    raw = params.get(name)
    if raw in (None, ""):
        if required:
            raise MessageSendError(f"history requires {name}")
        return 0
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise MessageSendError(f"{name} must be an integer") from exc
    if required and value <= 0:
        raise MessageSendError(f"{name} must be positive")
    if value < 0:
        raise MessageSendError(f"{name} must not be negative")
    return value


def _bool_param(params: Mapping[str, Any], *names: str) -> bool:
    for name in names:
        if name in params and params[name] not in (None, ""):
            value = params[name]
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on")
            return bool(value)
    return False


def _count_param(params: Mapping[str, Any]) -> int:
    raw = params.get("count")
    if raw in (None, ""):
        return 20
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise MessageSendError("count must be an integer") from exc
    return max(1, min(_MAX_COUNT, value))


class MessageHistory:
    """Fetch server-side conversation history and convert it to QSICK payloads."""

    def __init__(self, messages: MessageLayer, directory: Directory) -> None:
        self._messages = messages
        self._directory = directory

    async def send(self, client: Any, op: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        if op == "history.group":
            group_id = _int_param(params, "group_id")
            message_seq = _int_param(params, "message_seq", required=False)
            messages = await self._group_history(
                client,
                group_id,
                message_seq,
                _count_param(params),
                _bool_param(params, "reverse_order", "reverseOrder"),
            )
        elif op == "history.private":
            user_id = _int_param(params, "user_id")
            message_seq = _int_param(params, "message_seq", required=False)
            messages = await self._private_history(
                client,
                user_id,
                message_seq,
                _count_param(params),
                _bool_param(params, "reverse_order", "reverseOrder"),
            )
        else:
            raise MessageSendError(f"signature transport does not implement {op}")
        return {"messages": [message.payload() for message in messages]}

    async def _group_history(
        self,
        client: Any,
        group_id: int,
        message_seq: int,
        count: int,
        reverse_order: bool,
    ) -> list[CachedMessage]:
        anchor = int(message_seq or 0)
        if anchor <= 0:
            try:
                info = await self._directory.send(
                    client,
                    "group.info",
                    {"group_id": group_id, "no_cache": True},
                )
            except MessageSendError:
                info = {}
            anchor = int(info.get("latest_seq") or 0)
            anchor = max(anchor, self._messages.latest_group_seq(group_id))
            if anchor <= 0:
                raise MessageSendError(f"group {group_id} has no known message sequence")
        messages = await self._walk_back(
            lambda start, end: self._fetch_group_range(client, group_id, start, end),
            anchor,
            count,
            lambda message: message.seq,
        )
        if reverse_order:
            messages = list(reversed(messages))
        self._messages.remember_history(messages)
        return messages

    async def _private_history(
        self,
        client: Any,
        user_id: int,
        message_seq: int,
        count: int,
        reverse_order: bool,
    ) -> list[CachedMessage]:
        uid = await self._directory.resolve_uid(client, user_id)
        if not uid:
            raise MessageSendError(f"private history cannot resolve a UID for {user_id}")
        if int(message_seq or 0) <= 0:
            messages = await self._roam_latest(client, user_id, uid, count)
        else:
            anchor = self._messages.private_nt_sequence(user_id, int(message_seq)) or int(message_seq)
            messages = await self._walk_back(
                lambda start, end: self._fetch_c2c_range(client, user_id, uid, start, end),
                anchor,
                count,
                lambda message: message.nt_sequence or message.seq,
            )
        if reverse_order:
            messages = list(reversed(messages))
        self._messages.remember_history(messages)
        return messages

    async def _walk_back(
        self,
        fetch: Callable[[int, int], Awaitable[list[CachedMessage]]],
        anchor: int,
        count: int,
        sequence_of: Callable[[CachedMessage], int],
    ) -> list[CachedMessage]:
        if anchor <= 0:
            return []
        want = max(1, min(_MAX_COUNT, int(count)))
        collected: dict[int, CachedMessage] = {}
        cur_end = min(int(anchor), _MAX_SEQUENCE)
        requests = 0
        while len(collected) < want and cur_end >= 1 and requests < _MAX_REQUESTS:
            if requests:
                await asyncio.sleep(_REQUEST_GAP)
            start = max(1, cur_end - _CHUNK + 1)
            batch = await fetch(start, cur_end)
            requests += 1
            before = len(collected)
            oldest = cur_end
            for message in batch:
                sequence = int(sequence_of(message) or 0)
                if sequence < start or sequence > cur_end:
                    continue
                collected[sequence] = message
                oldest = min(oldest, sequence)
            if len(collected) == before:
                cur_end = start - 1
            else:
                cur_end = oldest - 1
        ordered = [collected[key] for key in sorted(collected)]
        return ordered[-want:]

    async def _fetch_group_range(
        self, client: Any, group_id: int, start: int, end: int,
    ) -> list[CachedMessage]:
        if start <= 0 or end <= 0 or start > end:
            return []
        info = pb_message(
            1,
            pb_varint(1, group_id) + pb_varint(2, start) + pb_varint(3, end),
        )
        payload = await client.call(
            GROUP_HISTORY_COMMAND, info + pb_varint(2, 1), encrypt_type="d2",
        )
        if payload.ret_code != 0:
            raise MessageSendError(
                f"SsoGetGroupMsg rejected: {payload.extra or payload.ret_code}",
                code=payload.ret_code,
            )
        root = pb_fields(payload.payload)
        result = _signed32(oidb.field_int(root, 1))
        if result:
            raise MessageSendError(
                f"SsoGetGroupMsg failed: {oidb.field_text(root, 2) or result}",
                code=result,
            )
        body = pb_fields(oidb.field_bytes(root, 3))
        inner = _signed32(oidb.field_int(body, 1))
        if inner:
            raise MessageSendError(
                f"SsoGetGroupMsg body failed: {oidb.field_text(body, 2) or inner}",
                code=inner,
            )
        out: list[CachedMessage] = []
        for raw in oidb.all_bytes(body, 6):
            message = self._messages.parse_common_message(raw)
            if message is None or message.chat_type != "group" or message.chat_id != group_id:
                continue
            out.append(message)
        out.sort(key=lambda message: message.seq)
        return out

    async def _fetch_c2c_range(
        self, client: Any, user_id: int, uid: str, start: int, end: int,
    ) -> list[CachedMessage]:
        if start <= 0 or end <= 0 or start > end:
            return []
        request = pb_string(2, uid) + pb_varint(3, start) + pb_varint(4, end)
        payload = await client.call(PRIVATE_HISTORY_COMMAND, request, encrypt_type="d2")
        if payload.ret_code != 0:
            raise MessageSendError(
                f"SsoGetC2cMsg rejected: {payload.extra or payload.ret_code}",
                code=payload.ret_code,
            )
        root = pb_fields(payload.payload)
        result = _signed32(oidb.field_int(root, 1))
        if result:
            raise MessageSendError(
                f"SsoGetC2cMsg failed: {oidb.field_text(root, 2) or result}",
                code=result,
            )
        out: list[CachedMessage] = []
        for raw in oidb.all_bytes(root, 7):
            message = self._messages.parse_common_message(raw)
            if message is None or message.chat_type != "private" or message.chat_id != user_id:
                continue
            out.append(message)
        out.sort(key=lambda message: message.nt_sequence or message.seq)
        return out

    async def _roam_latest(
        self, client: Any, user_id: int, uid: str, count: int,
    ) -> list[CachedMessage]:
        request = (
            pb_string(1, uid)
            + pb_varint(
                2, min(_MAX_SEQUENCE, self._messages.clock.now_int() + 1)
            )
            + pb_varint(3, 0)
            + pb_varint(4, max(1, min(_MAX_COUNT, int(count))))
            + pb_varint(5, 1)
        )
        payload = await client.call(ROAM_HISTORY_COMMAND, request, encrypt_type="d2")
        if payload.ret_code != 0:
            raise MessageSendError(
                f"SsoGetRoamMsg rejected: {payload.extra or payload.ret_code}",
                code=payload.ret_code,
            )
        root = pb_fields(payload.payload)
        result = _signed32(oidb.field_int(root, 1))
        if result == 100000301:
            return []
        if result:
            raise MessageSendError(
                f"SsoGetRoamMsg failed: {oidb.field_text(root, 2) or result}",
                code=result,
            )
        out: list[CachedMessage] = []
        for raw in oidb.all_bytes(root, 7):
            message = self._messages.parse_common_message(raw)
            if message is None or message.chat_type != "private" or message.chat_id != user_id:
                continue
            out.append(message)
        out.sort(key=lambda message: (message.nt_sequence or 0, message.time))
        return out[-count:]


__all__ = ["MessageHistory"]
