"""Outbound merged-forward upload and send for the signature transport.

The QQ protocol stores the forward nodes with ``SsoSendLongMsg`` and then
posts a normal chat message carrying a serviceID-35 preview card that points
at the returned ``resId``.  The node body uses the QQNT multi-message transmit
structure; the two requests are signed by the normal SSO path.
"""

from __future__ import annotations

import copy
import gzip
import json
import secrets
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from .errors import MessageSendError
from .forward import MessageForwarder
from .messaging import (
    MessageLayer,
    build_card_elem,
    build_forward_card_xml,
    build_market_face_elem,
)
from .proto import pb_bytes, pb_message, pb_string, pb_varint
from .transport import QqSsoClient

FORWARD_SEND_COMMAND = (
    "trpc.group.long_msg_interface.MsgService.SsoSendLongMsg"
)
MAX_FORWARD_NODES = 200
MAX_FORWARD_DEPTH = 3

# LongMsgAttr: SubCmd, ClientType, Platform, ProxyType.  The
# macOS-compatible tuple {4, 1, 7, 0} is used for the NTPC path.
_FORWARD_ATTR = (4, 1, 7, 0)
_FORWARD_SEND_OPS = frozenset(
    {
        "forward.send",
        "send_group_forward_msg",
        "send_private_forward_msg",
        "send_forward_msg",
    }
)
_FORWARD_UPLOAD_OPS = frozenset({"forward.upload", "upload_forward_msg"})
_FORWARD_COPY_OPS = frozenset(
    {"forward_group_single_msg", "forward_friend_single_msg"}
)
FORWARD_OPS = _FORWARD_SEND_OPS | _FORWARD_UPLOAD_OPS | _FORWARD_COPY_OPS
_NODE_ELEMENT_TYPES = frozenset(
    {
        "text",
        "at",
        "face",
        "image",
        "record",
        "video",
        "mface",
        "reply",
        "json",
        "xml",
    }
)


@dataclass(slots=True)
class ForwardNode:
    sender_uin: int
    sender_name: str
    sender_uid: str
    time: int
    sequence: int
    nt_sequence: int
    elements: list[dict[str, Any]]
    preview: str
    inner_forward: list["ForwardNode"] | None = None
    source: str = ""
    summary: str = ""
    prompt: str = ""
    news: list[dict[str, str]] | None = None


@dataclass(slots=True)
class ForwardUploadResult:
    res_id: str
    uuid: str
    bodies: list[bytes]
    actions: list[tuple[str, list[bytes]]]
    nodes: list[ForwardNode]


@dataclass(slots=True)
class ForwardTarget:
    chat_type: str
    chat_id: int
    target_uid: str = ""

    @property
    def is_group(self) -> bool:
        return self.chat_type == "group"


def _positive_int(value: Any, label: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise MessageSendError(f"{label} must be an integer") from exc
    if number <= 0:
        raise MessageSendError(f"{label} must be positive")
    return number


def _uint32(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if 0 < number <= 0xFFFFFFFF else 0


def _is_nested_node_array(value: Any) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(
            isinstance(item, Mapping)
            and str(item.get("type") or "") == "node"
            for item in value
        )
    )


def _forward_element_res_id(element: Mapping[str, Any]) -> str:
    data = element.get("data")
    data = data if isinstance(data, Mapping) else {}
    return str(
        data.get("res_id")
        or data.get("id")
        or element.get("res_id")
        or element.get("resId")
        or ""
    ).strip()


def _preview_for(elements: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for element in elements:
        etype = element.get("type")
        data = element.get("data") or {}
        if etype == "text":
            text = str(data.get("text") or "")
            if text:
                parts.append(text)
        elif etype == "at":
            name = str(data.get("name") or data.get("user_id") or "")
            parts.append(name if name.startswith("@") else "@" + name)
        elif etype in ("face",):
            parts.append("[表情]")
        elif etype == "mface":
            parts.append(str(data.get("summary") or "[商城表情]"))
        elif etype == "image":
            parts.append("[图片]")
        elif etype == "record":
            parts.append("[语音]")
        elif etype == "video":
            parts.append("[视频]")
        elif etype in ("json", "xml"):
            parts.append("[卡片]")
        elif etype == "forward":
            parts.append("[聊天记录]")
        elif etype == "reply":
            parts.append("")
    text = " ".join(part for part in parts if part).strip()
    return text[:120] if text else "[消息]"


def _normalize_node_elements(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        try:
            from qsick.onebot.actions.base import parse_cq

            segments = parse_cq(content)
        except Exception as exc:  # noqa: BLE001 - report malformed node content
            raise MessageSendError(f"invalid forward node CQ content: {exc}") from exc
    elif isinstance(content, Mapping):
        segments = [content]
    elif isinstance(content, list):
        segments = content
    else:
        raise MessageSendError("forward node content must be a string or array")

    normalized: list[dict[str, Any]] = []
    for segment in segments:
        if not isinstance(segment, Mapping):
            raise MessageSendError("forward node segment must be an object")
        etype = str(segment.get("type") or "").strip()
        raw = segment.get("data")
        data = raw if isinstance(raw, Mapping) else {}
        if etype == "text":
            text = str(data.get("text", segment.get("text", "")) or "")
            if text:
                normalized.append({"type": "text", "data": {"text": text}})
        elif etype == "at":
            target = data.get("user_id", data.get("qq", "all"))
            payload: dict[str, Any] = {"user_id": target}
            if data.get("name") is not None:
                payload["name"] = str(data["name"])
            if data.get("uid"):
                payload["uid"] = str(data["uid"])
            normalized.append({"type": "at", "data": payload})
        elif etype == "face":
            try:
                face_id = int(data.get("id", data.get("face_id", 0)) or 0)
            except (TypeError, ValueError) as exc:
                raise MessageSendError("face id must be an integer") from exc
            if face_id <= 0:
                raise MessageSendError("face id must be positive")
            normalized.append(
                {"type": "face", "data": {"id": face_id}}
            )
        elif etype in ("image", "record", "video"):
            if not data:
                raise MessageSendError(f"{etype} node element has no source")
            normalized.append({"type": etype, "data": dict(data)})
        elif etype == "mface":
            normalized.append({"type": "mface", "data": dict(data)})
        elif etype == "reply":
            raw_id = data.get("message_id", data.get("id"))
            if raw_id is None:
                raise MessageSendError("reply element requires message_id")
            payload = {"message_id": raw_id}
            for key in ("seq", "sender_uid", "sender_uin"):
                if data.get(key) is not None:
                    payload[key] = data[key]
            normalized.append({"type": "reply", "data": payload})
        elif etype in ("json", "xml"):
            normalized.append({"type": etype, "data": dict(data)})
        elif etype == "forward":
            res_id = _forward_element_res_id(segment)
            if not res_id:
                raise MessageSendError("forward element requires res_id")
            payload = dict(data)
            payload["res_id"] = res_id
            normalized.append({"type": "forward", "data": payload})
        else:
            raise MessageSendError(
                f"forward node element type {etype!r} is not supported"
            )
    if not normalized:
        raise MessageSendError("forward node has no sendable elements")
    return normalized


class ForwardSender:
    """Upload merged forwards and optionally post their preview card."""

    def __init__(self, messages: MessageLayer) -> None:
        self._messages = messages

    # ------------------------------------------------------------- target
    def _resolve_target(
        self, op: str, params: Mapping[str, Any]
    ) -> ForwardTarget | None:
        chat = params.get("chat")
        target: ForwardTarget | None = None
        if isinstance(chat, Mapping):
            chat_type = str(chat.get("type") or "")
            if chat_type not in ("group", "private"):
                raise MessageSendError("chat.type must be group or private")
            target = ForwardTarget(
                chat_type=chat_type,
                chat_id=_positive_int(chat.get("id"), "chat.id"),
            )
        else:
            group_id = params.get("group_id")
            user_id = params.get("user_id")
            message_type = str(params.get("message_type") or "")
            if message_type == "group" and group_id:
                target = ForwardTarget(
                    "group", _positive_int(group_id, "group_id")
                )
            elif message_type == "private" and user_id:
                target = ForwardTarget(
                    "private", _positive_int(user_id, "user_id")
                )
            elif group_id:
                target = ForwardTarget(
                    "group", _positive_int(group_id, "group_id")
                )
            elif user_id:
                target = ForwardTarget(
                    "private", _positive_int(user_id, "user_id")
                )

        if op == "send_group_forward_msg" and (
            target is None or not target.is_group
        ):
            raise MessageSendError(
                "send_group_forward_msg requires group_id or a group chat"
            )
        if op == "send_private_forward_msg" and (
            target is None or target.is_group
        ):
            raise MessageSendError(
                "send_private_forward_msg requires user_id or a private chat"
            )
        if op == "forward.send" and target is None:
            raise MessageSendError("forward.send requires a target chat")
        return target

    def _name_for_group(self, group_id: int) -> str:
        """Find a group display name in the recent message cache."""

        for record in reversed(tuple(self._messages.records.values())):
            if record.chat_type != "group" or int(record.chat_id) != group_id:
                continue
            name = str(record.chat_name or "").strip()
            if name:
                return name
        return ""

    def _name_for_peer(self, uin: int) -> str:
        """Best-effort display name for a private-chat peer."""

        name = str(self._messages.name_by_uin.get(uin) or "").strip()
        if name:
            return name
        for record in reversed(tuple(self._messages.records.values())):
            if int(record.sender_uin) != uin:
                continue
            name = str(
                record.sender_card or record.sender_nickname or ""
            ).strip()
            if name:
                return name
        return ""

    def _source_title(self, source: Any, *, target_is_group: bool) -> str:
        """Resolve the forward preview's title.

        QQ titles a private forward as ``<source chat name>的聊天记录``; a
        group source uses its group name.  OneBot/internal callers may pass the
        source as a chat object (``{"type": "private", "id": ...}``), so
        stringifying it would leak the mapping into the card title.
        """

        if isinstance(source, Mapping):
            kind = str(
                source.get("type") or source.get("chat_type") or ""
            ).strip().lower()
            raw_id = None
            for key in ("id", "chat_id", "user_id", "group_id", "uin"):
                value = source.get(key)
                if value not in (None, ""):
                    raw_id = value
                    break
            try:
                source_id = int(raw_id) if raw_id is not None else 0
            except (TypeError, ValueError):
                source_id = 0

            name = ""
            if source_id:
                if kind == "group":
                    name = self._name_for_group(source_id)
                elif source_id == self._messages.self_uin:
                    name = str(self._messages.self_nickname or "").strip()
                else:
                    name = self._name_for_peer(source_id)
            if not name:
                name = str(
                    source.get("name") or source.get("title") or ""
                ).strip()
            if name:
                return name if name.endswith("聊天记录") else f"{name}的聊天记录"
            if kind == "group":
                return "群聊的聊天记录"
            if kind in ("private", "friend"):
                return "聊天记录"
            return "群聊的聊天记录" if target_is_group else "聊天记录"

        text = str(source or "").strip()
        if text:
            return text
        return "群聊的聊天记录" if target_is_group else "聊天记录"

    async def _resolve_target_uid(
        self, client: QqSsoClient, target: ForwardTarget | None
    ) -> str:
        if target is None:
            return ""
        if target.is_group:
            return ""
        if target.target_uid:
            return target.target_uid
        target.target_uid = await self._messages._private_target_uid(
            client, target.chat_id
        )
        return target.target_uid

    async def _reupload_source_forwards(
        self,
        client: QqSsoClient,
        elements: list[dict[str, Any]],
        *,
        target: ForwardTarget,
        target_uid: str,
        source_is_group: bool,
    ) -> list[dict[str, Any]]:
        """Re-scope forward cards inside a copied message for the target.

        A LongMsg resId is bound to the chat where it was uploaded.  Reusing
        a source card in another chat yields a bubble the client cannot open,
        so fetch its nodes and upload them again for the target.  Nested cards
        are expanded recursively: a node whose only content is a forward card
        becomes an innerForward chain, while mixed content keeps the other
        elements and embeds a freshly uploaded preview.
        """

        out: list[dict[str, Any]] = []
        for element in elements:
            if not isinstance(element, Mapping) or element.get("type") != "forward":
                out.append(element)
                continue
            res_id = _forward_element_res_id(element)
            if not res_id:
                raise MessageSendError("forward element requires res_id")
            raw_nodes = await self._fetch_forward_nodes(
                client, res_id, source_is_group=source_is_group
            )
            expanded = await self._expand_forward_nodes(
                client,
                raw_nodes,
                source_is_group=source_is_group,
                target=target,
                target_uid=target_uid,
                depth=0,
            )
            nodes = self._parse_nodes({"messages": expanded})
            new_res_id = await self._upload(
                client,
                nodes=nodes,
                is_group=target.is_group,
                chat_id=target.chat_id,
                target_uid=target_uid if not target.is_group else "",
            )
            out.append(
                self._forward_preview_element(new_res_id, nodes, target)
            )
        return out

    async def _fetch_forward_nodes(
        self,
        client: QqSsoClient,
        res_id: str,
        *,
        source_is_group: bool,
    ) -> list[dict[str, Any]]:
        fetched = await MessageForwarder(self._messages).send(
            client,
            "forward.get.by_resid",
            {"res_id": res_id, "is_group": source_is_group},
        )
        raw_nodes = fetched.get("message") if isinstance(fetched, Mapping) else None
        if not isinstance(raw_nodes, list) or not raw_nodes:
            raise MessageSendError("forward content is empty")
        return raw_nodes

    def _forward_preview_element(
        self,
        res_id: str,
        nodes: list[ForwardNode],
        target: ForwardTarget,
    ) -> dict[str, Any]:
        return {
            "type": "forward",
            "data": {
                "res_id": res_id,
                "source": self._inner_source_title(
                    nodes, is_group=target.is_group
                ),
                "summary": f"查看{len(nodes)}条转发消息",
                "prompt": "[聊天记录]",
                "count": len(nodes),
                "news": self._inner_news(nodes),
            },
        }

    async def _expand_forward_nodes(
        self,
        client: QqSsoClient,
        raw_nodes: list[Mapping[str, Any]],
        *,
        source_is_group: bool,
        target: ForwardTarget,
        target_uid: str,
        depth: int,
    ) -> list[dict[str, Any]]:
        if depth >= MAX_FORWARD_DEPTH:
            raise MessageSendError(
                f"forward nesting depth exceeds {MAX_FORWARD_DEPTH}"
            )
        expanded: list[dict[str, Any]] = []
        for raw in raw_nodes:
            if not isinstance(raw, Mapping):
                expanded.append(raw)
                continue
            wrapper = str(raw.get("type") or "")
            node_data = raw.get("data") if wrapper == "node" else raw
            if not isinstance(node_data, Mapping):
                expanded.append(raw)
                continue
            content = (
                node_data.get("content")
                if node_data.get("content") is not None
                else node_data.get("message")
            )
            if not isinstance(content, list) or not content:
                expanded.append(raw)
                continue
            if not any(
                isinstance(item, Mapping)
                and str(item.get("type") or "") == "forward"
                for item in content
            ):
                expanded.append(raw)
                continue
            new_node_data = copy.deepcopy(dict(node_data))
            if len(content) == 1:
                res_id = _forward_element_res_id(content[0])
                if not res_id:
                    raise MessageSendError("nested forward id is missing")
                if depth + 1 >= MAX_FORWARD_DEPTH:
                    raise MessageSendError(
                        f"forward nesting depth exceeds {MAX_FORWARD_DEPTH}"
                    )
                inner_raw = await self._fetch_forward_nodes(
                    client, res_id, source_is_group=source_is_group
                )
                new_node_data["content"] = await self._expand_forward_nodes(
                    client,
                    inner_raw,
                    source_is_group=source_is_group,
                    target=target,
                    target_uid=target_uid,
                    depth=depth + 1,
                )
            else:
                new_elements: list[Any] = []
                for element in content:
                    if not (
                        isinstance(element, Mapping)
                        and str(element.get("type") or "") == "forward"
                    ):
                        new_elements.append(element)
                        continue
                    res_id = _forward_element_res_id(element)
                    if not res_id:
                        raise MessageSendError("nested forward id is missing")
                    if depth + 1 >= MAX_FORWARD_DEPTH:
                        raise MessageSendError(
                            f"forward nesting depth exceeds {MAX_FORWARD_DEPTH}"
                        )
                    inner_raw = await self._fetch_forward_nodes(
                        client, res_id, source_is_group=source_is_group
                    )
                    expanded_inner = await self._expand_forward_nodes(
                        client,
                        inner_raw,
                        source_is_group=source_is_group,
                        target=target,
                        target_uid=target_uid,
                        depth=depth + 1,
                    )
                    inner_nodes = self._parse_nodes(
                        {"messages": expanded_inner}
                    )
                    new_res_id = await self._upload(
                        client,
                        nodes=inner_nodes,
                        is_group=target.is_group,
                        chat_id=target.chat_id,
                        target_uid=(
                            target_uid if not target.is_group else ""
                        ),
                    )
                    new_elements.append(
                        self._forward_preview_element(
                            new_res_id, inner_nodes, target
                        )
                    )
                new_node_data["content"] = new_elements
            if wrapper == "node":
                expanded.append({"type": "node", "data": new_node_data})
            else:
                expanded.append(new_node_data)
        return expanded

    # --------------------------------------------------------------- nodes
    def _parse_nodes(
        self, params: Mapping[str, Any], *, depth: int = 0
    ) -> list[ForwardNode]:
        if depth >= MAX_FORWARD_DEPTH:
            raise MessageSendError(
                f"forward nesting depth exceeds {MAX_FORWARD_DEPTH}"
            )
        raw_messages = (
            params.get("messages")
            if params.get("messages") is not None
            else params.get("message")
        )
        if raw_messages is None:
            raise MessageSendError(
                "forward send requires messages or message"
            )
        if isinstance(raw_messages, Mapping):
            raw_messages = [raw_messages]
        if not isinstance(raw_messages, list):
            raise MessageSendError(
                "forward messages must be an array of nodes"
            )
        if not raw_messages:
            raise MessageSendError("forward messages must not be empty")
        if len(raw_messages) > MAX_FORWARD_NODES:
            raise MessageSendError(
                f"forward messages must not exceed {MAX_FORWARD_NODES} nodes"
            )

        nodes: list[ForwardNode] = []
        for raw in raw_messages:
            if not isinstance(raw, Mapping):
                raise MessageSendError("each forward node must be an object")
            if str(raw.get("type") or "") == "node":
                node_data = raw.get("data")
                if not isinstance(node_data, Mapping):
                    raise MessageSendError(
                        "a node entry requires a data object"
                    )
            else:
                node_data = raw

            content = (
                node_data.get("content")
                if node_data.get("content") is not None
                else node_data.get("message")
            )
            explicit_id = (
                node_data.get("id")
                if node_data.get("id") is not None
                else node_data.get("message_id")
            )
            record = None
            nested_content = _is_nested_node_array(content)
            content_missing = not nested_content and (content is None or (
                isinstance(content, (list, str, tuple))
                and len(content) == 0
            ))
            if content_missing and explicit_id not in (None, ""):
                try:
                    record = self._messages.get(int(explicit_id))
                except (TypeError, ValueError):
                    record = None
                if record is not None:
                    content = record.elements
                    content_missing = not content
            if content_missing:
                if explicit_id not in (None, ""):
                    raise MessageSendError(
                        "forward node references a message outside the "
                        "signature cache; supply node content instead"
                    )
                raise MessageSendError(
                    "a forward node needs content or a cached message id"
                )

            nested_content = _is_nested_node_array(content)
            inner_forward = None
            if nested_content:
                inner_forward = self._parse_nodes(
                    {"messages": content}, depth=depth + 1
                )
                elements: list[dict[str, Any]] = []
            else:
                elements = _normalize_node_elements(content)
            sender_raw = node_data.get("user_id")
            if sender_raw is None:
                sender_raw = node_data.get("uin")
            if sender_raw is None and isinstance(
                node_data.get("sender"), Mapping
            ):
                sender_raw = node_data["sender"].get("user_id")
            if sender_raw is None and record is not None:
                sender_raw = record.sender_uin
            if sender_raw is None:
                sender_raw = self._messages.self_uin
            sender_uin = _positive_int(sender_raw, "node user_id")

            sender_name = ""
            for candidate in (
                node_data.get("name"),
                node_data.get("nickname"),
                (
                    node_data.get("sender", {}).get("nickname")
                    if isinstance(node_data.get("sender"), Mapping)
                    else None
                ),
            ):
                if isinstance(candidate, str) and candidate.strip():
                    sender_name = candidate.strip()[:64]
                    break
            if not sender_name and record is not None:
                sender_name = (
                    record.sender_card or record.sender_nickname or ""
                )[:64]
            if not sender_name:
                sender_name = str(sender_uin)

            sender_uid = ""
            for candidate in (
                node_data.get("uid"),
                (
                    node_data.get("sender", {}).get("uid")
                    if isinstance(node_data.get("sender"), Mapping)
                    else None
                ),
            ):
                if isinstance(candidate, str) and candidate:
                    sender_uid = candidate
                    break
            if not sender_uid and record is not None:
                sender_uid = record.sender_uid

            node_time_raw = node_data.get("time")
            try:
                node_time = int(node_time_raw or 0)
            except (TypeError, ValueError):
                node_time = 0
            if node_time <= 0:
                node_time = (
                    int(record.time)
                    if record is not None
                    else self._messages.clock.now_int()
                )

            nt_sequence = _uint32(
                node_data.get("msg_seq")
                if node_data.get("msg_seq") is not None
                else node_data.get("msgSeq")
            )
            client_sequence = _uint32(
                node_data.get("client_seq")
                if node_data.get("client_seq") is not None
                else node_data.get("clientSeq")
            )
            sequence = client_sequence or nt_sequence
            source = str(node_data.get("source") or "").strip()
            summary = str(node_data.get("summary") or "").strip()
            prompt = str(node_data.get("prompt") or "").strip()
            raw_news = node_data.get("news")
            news: list[dict[str, str]] | None = None
            if isinstance(raw_news, list):
                parsed_news: list[dict[str, str]] = []
                for item in raw_news:
                    if isinstance(item, Mapping):
                        text = str(item.get("text") or "").strip()
                    elif isinstance(item, str):
                        text = item.strip()
                    else:
                        text = ""
                    if text:
                        parsed_news.append({"text": text})
                if parsed_news:
                    news = parsed_news
            nodes.append(
                ForwardNode(
                    sender_uin=sender_uin,
                    sender_name=sender_name,
                    sender_uid=sender_uid,
                    time=node_time,
                    sequence=sequence,
                    nt_sequence=nt_sequence,
                    elements=elements,
                    preview=_preview_for(elements) if elements else "[聊天记录]",
                    inner_forward=inner_forward,
                    source=source,
                    summary=summary,
                    prompt=prompt,
                    news=news,
                )
            )
        return nodes

    # ---------------------------------------------------------- wire builder
    async def _build_node_elements(
        self,
        client: QqSsoClient,
        node: ForwardNode,
        *,
        is_group: bool,
        chat_id: int,
        target_uid: str,
    ) -> list[bytes]:
        built: list[bytes] = []
        media_sign = self._messages._media_upload_needs_signature(client)
        record_sign = self._messages._record_upload_needs_signature(client)
        for element in node.elements:
            etype = str(element.get("type") or "")
            data = element.get("data")
            data = data if isinstance(data, Mapping) else {}
            if etype == "text":
                built.append(
                    pb_message(1, pb_string(1, str(data.get("text") or "")))
                )
            elif etype == "at":
                raw_target = data.get("user_id", data.get("qq", "all"))
                if str(raw_target) == "all":
                    display, at_uid = self._messages._mention_target(
                        "all", data
                    )
                    at_type = 1
                    at_uin = 0
                    at_uid = "all" if not at_uid else at_uid
                else:
                    target = _positive_int(raw_target, "at user_id")
                    provided = str(data.get("uid") or "").strip()
                    if provided:
                        self._messages._remember_uid(target, provided)
                        enriched = {**data, "uid": provided}
                    else:
                        resolved = await self._messages._lookup_uid(
                            client, target
                        )
                        if not resolved:
                            raise MessageSendError(
                                f"mention target UID is unknown for {target}"
                            )
                        enriched = {**data, "uid": resolved}
                    display, at_uid = self._messages._mention_target(
                        target, enriched
                    )
                    at_type = 2
                    at_uin = target
                reserve = self._messages._text_reserve(
                    at_type=at_type, at_uin=at_uin, at_uid=at_uid
                )
                built.append(
                    pb_message(
                        1,
                        pb_string(1, display) + pb_bytes(12, reserve),
                    )
                )
            elif etype == "face":
                built.append(
                    pb_message(
                        2,
                        pb_varint(1, _positive_int(data.get("id"), "face id")),
                    )
                )
            elif etype == "mface":
                elem, _ = build_market_face_elem(data)
                built.append(elem)
            elif etype == "image":
                if self._messages.self_uin <= 0:
                    raise MessageSendError(
                        "signature account identity is not available"
                    )
                uploaded = await self._messages.media.upload_image(
                    client,
                    data=data,
                    is_group=is_group,
                    group_uin=chat_id if is_group else None,
                    target_uid=target_uid,
                    uin=self._messages.self_uin,
                    sign=media_sign,
                )
                elems, _ = self._messages._image_send_elements(
                    uploaded, is_group=is_group
                )
                built.extend(elems)
            elif etype == "record":
                if self._messages.self_uin <= 0:
                    raise MessageSendError(
                        "signature account identity is not available"
                    )
                uploaded = await self._messages.media.upload_record(
                    client,
                    data=data,
                    is_group=is_group,
                    group_uin=chat_id if is_group else None,
                    target_uid=target_uid,
                    uin=self._messages.self_uin,
                    sign=record_sign,
                    http_sign=media_sign,
                )
                common = (
                    pb_varint(1, 48)
                    + pb_bytes(2, uploaded.msg_info)
                    + pb_varint(3, 22 if is_group else 12)
                )
                built.append(pb_message(53, common))
            elif etype == "video":
                if self._messages.self_uin <= 0:
                    raise MessageSendError(
                        "signature account identity is not available"
                    )
                uploaded = await self._messages.media.upload_video(
                    client,
                    data=data,
                    is_group=is_group,
                    group_uin=chat_id if is_group else None,
                    target_uid=target_uid,
                    uin=self._messages.self_uin,
                    sign=self._messages._video_upload_needs_signature(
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
            elif etype == "reply":
                _, reply_elems = self._messages._build_reply(
                    data, "group" if is_group else "private"
                )
                built.extend(reply_elems)
            elif etype == "forward":
                res_id = _forward_element_res_id(element)
                if not res_id:
                    raise MessageSendError("forward element requires res_id")
                count_value = data.get("count") or data.get("tsum") or 0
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
                card, _ = build_card_elem(
                    "xml", {"data": xml_text, "service_id": 35}
                )
                built.append(card)
            elif etype in ("json", "xml"):
                card, _ = build_card_elem(etype, data)
                built.append(card)
            else:  # pragma: no cover - _normalize_node_elements gates this
                raise MessageSendError(
                    f"forward node element type {etype!r} is not supported"
                )
        if not built:
            raise MessageSendError("forward node has no sendable elements")
        return built

    def _build_node_envelope(
        self,
        node: ForwardNode,
        built: list[bytes],
        *,
        is_group: bool,
        chat_id: int,
        self_uid: str,
    ) -> bytes:
        if is_group:
            group = (
                pb_varint(1, chat_id)
                + pb_string(4, node.sender_name)
                + pb_varint(5, 2)
            )
            routing = pb_varint(1, node.sender_uin) + pb_message(8, group)
        else:
            if not self_uid:
                raise MessageSendError(
                    "signature account UID is not available for a private "
                    "forward node"
                )
            routing = (
                pb_varint(1, node.sender_uin)
                + pb_message(7, pb_string(6, node.sender_name))
                + pb_string(6, self_uid)
            )
        content_head = bytearray()
        # Private LongMsg nodes use type=9/subType=4
        # (ForwardFakePrivateMessage); keep the QQNT shape unless a native
        # capture proves otherwise.
        content_head += pb_varint(1, 82 if is_group else 9)
        if not is_group:
            content_head += pb_varint(2, 4)
        msg_id = secrets.randbelow(0xFFFFFFFF) + 1
        if is_group:
            sequence = node.nt_sequence or (
                secrets.randbelow(0xFFFFFFFF) + 1
            )
        else:
            sequence = node.sequence or (
                secrets.randbelow(0xFFFFFFFF) + 1
            )
        content_head += pb_varint(4, msg_id)
        content_head += pb_varint(5, sequence)
        content_head += pb_varint(6, max(int(node.time), 1))
        if not is_group and node.nt_sequence:
            content_head += pb_varint(11, node.nt_sequence)
        rich_text = b"".join(pb_message(2, elem) for elem in built)
        body = pb_message(1, rich_text)
        return (
            pb_message(1, routing)
            + pb_message(2, bytes(content_head))
            + pb_message(3, body)
        )

    @staticmethod
    def _build_long_msg_action(
        command: str, node_bodies: list[bytes]
    ) -> bytes:
        action_data = b"".join(
            pb_message(1, body) for body in node_bodies
        )
        action = pb_string(1, command) + pb_message(2, action_data)
        return pb_message(2, action)

    def _build_long_msg_result(
        self,
        node_bodies: list[bytes],
        actions: list[tuple[str, list[bytes]]] | None = None,
    ) -> bytes:
        parts = [self._build_long_msg_action("MultiMsg", node_bodies)]
        for command, bodies in actions or []:
            parts.append(self._build_long_msg_action(command, bodies))
        return b"".join(parts)

    def _inner_source_title(
        self, nodes: list[ForwardNode], *, is_group: bool
    ) -> str:
        if not nodes:
            return "聊天记录"
        if is_group:
            return "群聊的聊天记录"
        seen: set[str] = set()
        names: list[str] = []
        for node in nodes:
            name = str(node.sender_name or node.sender_uin).strip()
            if not name or name in seen:
                continue
            seen.add(name)
            names.append(name)
            if len(names) >= 4:
                break
        return f"{'和'.join(names)}的聊天记录" if names else "聊天记录"

    @staticmethod
    def _inner_news(nodes: list[ForwardNode]) -> list[dict[str, str]]:
        return [
            {
                "text": (
                    f"{node.sender_name or node.sender_uin}: {node.preview}"
                )
            }
            for node in nodes[:4]
        ]

    def _nested_forward_preview(
        self,
        node: ForwardNode,
        inner: ForwardUploadResult,
        *,
        is_group: bool,
    ) -> dict[str, Any]:
        source = node.source or self._inner_source_title(
            inner.nodes, is_group=is_group
        )
        summary = node.summary or f"查看{len(inner.nodes)}条转发消息"
        prompt = node.prompt or "[聊天记录]"
        news = node.news or self._inner_news(inner.nodes)
        light_app = {
            "app": "com.tencent.multimsg",
            "config": {
                "autosize": 1,
                "forward": 1,
                "round": 1,
                "type": "normal",
                "width": 300,
            },
            "desc": prompt,
            "extra": json.dumps(
                {"filename": inner.uuid, "tsum": len(inner.nodes)},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            "meta": {
                "detail": {
                    "news": news,
                    "resid": inner.res_id,
                    "source": source,
                    "summary": summary,
                    "uniseq": inner.uuid,
                }
            },
            "prompt": prompt,
            "ver": "0.0.0.5",
            "view": "contact",
        }
        return {"type": "json", "data": {"data": light_app}}

    def _build_send_long_msg_request(
        self,
        *,
        is_group: bool,
        chat_id: int,
        target_uid: str,
        payload: bytes,
    ) -> bytes:
        if is_group:
            info = (
                pb_varint(1, 3)
                + pb_message(2, pb_string(2, str(chat_id)))
                + pb_varint(3, chat_id)
                + pb_bytes(4, payload)
            )
        else:
            if not target_uid:
                raise MessageSendError(
                    "target friend UID is not available for a private "
                    "forward upload"
                )
            info = (
                pb_varint(1, 1)
                + pb_message(2, pb_string(2, target_uid))
                + pb_bytes(4, payload)
            )
        attr = (
            pb_varint(1, _FORWARD_ATTR[0])
            + pb_varint(2, _FORWARD_ATTR[1])
            + pb_varint(3, _FORWARD_ATTR[2])
            + pb_varint(4, _FORWARD_ATTR[3])
        )
        return pb_message(2, info) + pb_message(15, attr)

    async def _upload(
        self,
        client: QqSsoClient,
        *,
        nodes: list[ForwardNode],
        is_group: bool,
        chat_id: int,
        target_uid: str,
    ) -> str:
        result = await self._upload_level(
            client,
            nodes=nodes,
            is_group=is_group,
            chat_id=chat_id,
            target_uid=target_uid,
        )
        return result.res_id

    async def _upload_level(
        self,
        client: QqSsoClient,
        *,
        nodes: list[ForwardNode],
        is_group: bool,
        chat_id: int,
        target_uid: str,
    ) -> ForwardUploadResult:
        self_uid = str(self._messages.self_uid or "")
        rendered: list[ForwardNode] = []
        actions: list[tuple[str, list[bytes]]] = []
        for node in nodes:
            if node.inner_forward:
                inner = await self._upload_level(
                    client,
                    nodes=node.inner_forward,
                    is_group=is_group,
                    chat_id=chat_id,
                    target_uid=target_uid,
                )
                actions.append((inner.uuid, inner.bodies))
                actions.extend(inner.actions)
                preview = self._nested_forward_preview(
                    node, inner, is_group=is_group
                )
                rendered.append(
                    replace(
                        node,
                        elements=[preview],
                        preview="[聊天记录]",
                        inner_forward=None,
                    )
                )
            else:
                rendered.append(node)
        node_bodies: list[bytes] = []
        for node in rendered:
            built = await self._build_node_elements(
                client,
                node,
                is_group=is_group,
                chat_id=chat_id,
                target_uid=target_uid,
            )
            node_bodies.append(
                self._build_node_envelope(
                    node,
                    built,
                    is_group=is_group,
                    chat_id=chat_id,
                    self_uid=self_uid,
                )
            )
        payload = gzip.compress(
            self._build_long_msg_result(node_bodies, actions)
        )
        request = self._build_send_long_msg_request(
            is_group=is_group,
            chat_id=chat_id,
            target_uid=target_uid,
            payload=payload,
        )
        response = await client.call(
            FORWARD_SEND_COMMAND, request, encrypt_type="d2"
        )
        if response.ret_code != 0:
            raise MessageSendError(
                f"SsoSendLongMsg rejected: "
                f"{response.extra or response.ret_code}",
                code=response.ret_code,
            )
        from .proto import pb_fields, pb_first

        root = pb_fields(response.payload)
        result = pb_fields(
            pb_first(root, 2).as_bytes() if pb_first(root, 2) else b""
        )
        res_id_field = pb_first(result, 3)
        res_id = (
            res_id_field.as_text().strip()
            if res_id_field is not None
            else ""
        )
        if not res_id:
            raise MessageSendError(
                "SsoSendLongMsg returned an empty forward resId"
            )
        return ForwardUploadResult(
            res_id=res_id,
            uuid=str(uuid.uuid4()),
            bodies=node_bodies,
            actions=actions,
            nodes=nodes,
        )

    # -------------------------------------------------------------- public
    async def send(
        self, client: QqSsoClient, op: str, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        if op not in FORWARD_OPS:
            raise MessageSendError(f"unsupported forward operation {op!r}")
        if not isinstance(params, Mapping):
            raise MessageSendError("forward parameters must be an object")
        if self._messages.self_uin <= 0:
            raise MessageSendError("signature account identity is not available")
        if op in _FORWARD_COPY_OPS:
            return await self._copy_single(client, params)

        target = self._resolve_target(op, params)
        upload_only = op in _FORWARD_UPLOAD_OPS
        if op == "send_forward_msg" and target is None:
            upload_only = True
        if target is None and not upload_only:
            raise MessageSendError(f"{op} requires a target chat")

        nodes = self._parse_nodes(params)
        if op == "send_group_forward_msg" or op == "send_private_forward_msg":
            if target is None:
                raise MessageSendError(f"{op} requires a target chat")

        target_uid = await self._resolve_target_uid(client, target)
        if target is None:
            is_group = False
            upload_chat_id = 0
            upload_target_uid = str(self._messages.self_uid or "")
        else:
            is_group = target.is_group
            upload_chat_id = target.chat_id
            upload_target_uid = target_uid
        res_id = await self._upload(
            client,
            nodes=nodes,
            is_group=is_group,
            chat_id=upload_chat_id,
            target_uid=upload_target_uid,
        )
        if upload_only:
            return {
                "message_id": 0,
                "res_id": res_id,
                "forward_id": res_id,
            }
        if target is None or (op == "forward.send" and target is None):
            raise MessageSendError(f"{op} requires a target chat")

        preview = params.get("forward") if isinstance(
            params.get("forward"), Mapping
        ) else {}
        source = self._source_title(
            params.get("source") or preview.get("source"),
            target_is_group=target.is_group,
        )
        summary = str(
            params.get("summary")
            or preview.get("summary")
            or f"查看{len(nodes)}条转发消息"
        )
        prompt = str(
            params.get("prompt")
            or preview.get("prompt")
            or "[聊天记录]"
        )
        supplied_news = params.get("news") or preview.get("news")
        if isinstance(supplied_news, list):
            news = supplied_news
        else:
            news = [
                {"text": f"{node.sender_name}: {node.preview}"}
                for node in nodes[:4]
            ]
        result = await self._messages.send(
            client,
            {
                "chat": {"type": target.chat_type, "id": target.chat_id},
                "elements": [
                    {
                        "type": "forward",
                        "data": {
                            "res_id": res_id,
                            "source": source,
                            "summary": summary,
                            "prompt": prompt,
                            "count": len(nodes),
                            "news": news,
                        },
                    }
                ],
            },
        )
        result["res_id"] = res_id
        result["forward_id"] = res_id
        return result

    async def _copy_single(
        self, client: QqSsoClient, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Copy one cached message's content to the target chat.

        ``forward_group_single_msg`` is not a merged-forward card:
        it parses the source message and sends its content to the destination
        as a normal message.  The signature transport prefers its message cache
        and can also use the action-layer fallback from the host message store
        when that bounded cache no longer holds the source.
        """

        raw_id = params.get("message_id", params.get("id"))
        try:
            message_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise MessageSendError(
                "forward_group_single_msg requires a numeric message_id"
            ) from exc
        if message_id <= 0:
            raise MessageSendError(
                "forward_group_single_msg requires a positive message_id"
            )
        record = self._messages.get(message_id)
        source_elements = params.get("_source_elements")
        if record is None:
            if not isinstance(source_elements, list) or not source_elements:
                raise MessageSendError(
                    f"forward source message {message_id} is not in the "
                    "signature message cache"
                )
            elements = copy.deepcopy(source_elements)
            source_chat_type = str(params.get("_source_chat_type") or "")
        else:
            elements = copy.deepcopy(record.elements)
            source_chat_type = str(getattr(record, "chat_type", "") or "")
        target = self._resolve_target("forward.send", params)
        if target is None:
            raise MessageSendError(
                "forward_group_single_msg requires group_id or user_id"
            )
        if any(
            isinstance(element, Mapping) and element.get("type") == "forward"
            for element in elements
        ):
            target_uid = (
                await self._resolve_target_uid(client, target)
                if not target.is_group
                else ""
            )
            elements = await self._reupload_source_forwards(
                client,
                elements,
                target=target,
                target_uid=target_uid,
                source_is_group=(
                    source_chat_type.lower() != "private"
                ),
            )
        result = await self._messages.send(
            client,
            {
                "chat": {"type": target.chat_type, "id": target.chat_id},
                # Keep the cached source untouched for later recall/reply/
                # conversion operations while MessageLayer builds the wire
                # elements for the new message.
                "elements": elements,
            },
        )
        return {"message_id": int(result.get("message_id") or 0)}


__all__ = [
    "FORWARD_SEND_COMMAND",
    "FORWARD_OPS",
    "ForwardNode",
    "ForwardSender",
    "ForwardTarget",
    "MAX_FORWARD_NODES",
]
