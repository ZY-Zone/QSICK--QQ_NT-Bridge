"""Shared action primitives.

Every action lives in its own module and subclasses :class:`Action`. The JSON
catalog (``actions.json``) owns names, categories, parameters and status; modules
own behaviour. That split means adding an action is "one file + one JSON entry",
and a plugin can contribute either half.
"""

from __future__ import annotations

import asyncio

import json
import re
from typing import Any

from ...protocol import elements as E
from .. import models
from ..context import ActionContext
from ..registry import ActionError

CQ_RE = re.compile(r"\[CQ:([A-Za-z0-9_.-]+)((?:,[^,\]]+)*)\]")
CQ_UNESCAPE = (("&#91;", "["), ("&#93;", "]"), ("&#44;", ","), ("&amp;", "&"))


class Action:
    """A single OneBot action."""

    #: Filled by the loader from ``actions.json`` so a module can inspect itself.
    name: str = ""
    category: str = ""
    status: str = "implemented"
    hint: str = ""

    async def run(self, ctx: ActionContext, **params: Any) -> Any:
        raise NotImplementedError


class PayloadAction(Action):
    """Adapter action: validate params in the core, execute the payload op.

    The payload op is named after the action and receives the same parameter
    object, so the wire implementation lives in the native layer while the
    OneBot contract (names, validation, retcodes) stays here.

    Field-name folding happens in ``ActionRegistry.dispatch`` before this runs, so every action shape
    gets it -- including the several that are not PayloadActions and read params directly. Doing it
    here as well would fold twice; the second pass is harmless but the duplication invites drift.
    """

    op: str = ""

    async def run(self, ctx: ActionContext, **params: Any) -> Any:
        return await call(ctx, self.op or self.name, params, self.name or self.op)


class PlannedAction(Action):
    """A registered-but-unwired action: the loader attaches hint/status.

    It raises :class:`ActionError` with the catalog hint, so callers always get a
    useful message instead of a silent no-op.
    """

    async def run(self, ctx: ActionContext, **params: Any) -> Any:
        raise ActionError(self.hint or "not implemented yet", models.NOT_IMPLEMENTED)


# --------------------------------------------------------------------- helpers


#: How long to wait for a message that carries media, in seconds.
#:
#: A text send answers in well under a second, but a picture has to be staged, hashed and uploaded inside QQ
#: before the receipt comes back. The native sender budgets 15 s plus a 60 s media grace for exactly that, so a
#: fixed 20 s here cut it off mid-upload: the consumer got a failed send and the reply never appeared, which
#: reads as "the bot ignored me". Comfortably above the sender's own ceiling, so its error wins when there is
#: a real one.
MEDIA_SEND_TIMEOUT = 90.0
#: Video uploads stream many 1 MiB Highway blocks; the 90 s image budget is
#: not enough for a normal phone clip.  Keep the long budget only for video.
VIDEO_SEND_TIMEOUT = 1800.0
VIDEO_DOWNLOAD_MAX_BYTES = 1024 * 1024 * 1024
VIDEO_DOWNLOAD_TIMEOUT = 300.0

#: Segment types that make a send slow enough to need `MEDIA_SEND_TIMEOUT`.
SLOW_SEND_TYPES = frozenset({"image", "record", "video", "file", "node", "forward", "multi_forward"})


async def call(ctx: ActionContext, op: str, params: dict[str, Any], what: str,
               *, timeout: float | None = None) -> dict[str, Any]:
    from ...transport.base import TransportError

    # Stamp the account here, at the one place every handler's payload passes through.
    #
    # Handlers build their own payloads -- `send_message` assembles `{chat, elements}`, a mute builds
    # `{group_id, ...}` -- and none of them carried the account. The transport therefore received no account and
    # had to pick a session by guesswork: correct with one session running, and with two either the wrong account
    # or none at all. That is how a reply could be sent by an account nobody addressed.
    account = str(getattr(ctx, "account", "") or "").strip()
    if account and "account" not in params:
        params = {**params, "account": account}

    try:
        result = await ctx.call(op, params, timeout=timeout)
    except TransportError as exc:
        raise ActionError(f"{what}: {exc}", models.UPSTREAM) from exc
    if not result.ok:
        raise ActionError(f"{what}: {result.message or 'payload error'}", models.UPSTREAM)
    return result.data or {}


def chat(kind: str, ident: int) -> dict[str, Any]:
    if ident <= 0:
        raise ActionError(f"invalid {kind} id {ident}")
    return {"type": kind, "id": ident}


def parse_cq(text: str) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    cursor = 0
    for match in CQ_RE.finditer(text):
        if match.start() > cursor:
            segments.append({"type": "text", "data": {"text": unescape(text[cursor : match.start()])}})
        cq_type = match.group(1)
        params: dict[str, Any] = {}
        for pair in match.group(2).split(",")[1:]:
            key, _, value = pair.partition("=")
            if key:
                params[key] = unescape(value)
        segments.append(cq_to_segment(cq_type, params))
        cursor = match.end()
    if cursor < len(text):
        segments.append({"type": "text", "data": {"text": unescape(text[cursor:])}})
    return segments


def unescape(text: str) -> str:
    for source, target in CQ_UNESCAPE:
        text = text.replace(source, target)
    return text


def cq_to_segment(cq_type: str, params: dict[str, Any]) -> dict[str, Any]:
    if cq_type == "text":
        return {"type": "text", "data": {"text": params.get("text", "")}}
    if cq_type == "at":
        return {"type": "at", "data": {"qq": params.get("qq", "all")}}
    if cq_type == "face":
        return {"type": "face", "data": {"id": params.get("id", "0")}}
    if cq_type == "reply":
        return {"type": "reply", "data": {"id": params.get("id", "")}}
    if cq_type in ("image", "record", "video", "file"):
        # sub_type 是 OneBot 表达图片子类型的地方（1 = 收藏表情）。漏掉它，
        # 用 CQ 码发表情同样会退化成普通图片。
        data = {k: v for k, v in params.items() if k in ("file", "url", "name", "file_id", "sub_type")}
        return {"type": cq_type, "data": data}
    if cq_type in ("json", "xml", "markdown", "miniapp"):
        return {"type": cq_type, "data": {"data": params.get("data", "")}}
    if cq_type in ("dice", "rps"):
        return {"type": cq_type, "data": {"result": params.get("result", 0)}}
    if cq_type == "mface":
        return {
            "type": "mface",
            "data": {
                "emoji_id": params.get("emoji_id", ""),
                "emoji_package_id": params.get("emoji_package_id", 0),
                "key": params.get("key", ""),
                "summary": params.get("summary", ""),
            },
        }
    if cq_type == "contact":
        return {"type": "contact", "data": {"type": params.get("type", "qq"), "id": params.get("id", "")}}
    if cq_type == "location":
        return {
            "type": "location",
            "data": {
                "lat": params.get("lat", 0),
                "lon": params.get("lon", 0),
                "title": params.get("title", ""),
                "content": params.get("content", ""),
            },
        }
    if cq_type == "music":
        data = {k: v for k, v in params.items() if k in ("type", "id", "url", "audio", "title", "image", "content")}
        return {"type": "music", "data": data}
    return {"type": "unknown", "data": {"original_type": cq_type, **params}}


def public_entity_data(data: dict[str, Any]) -> dict[str, Any]:
    """Copy verified public entity fields, never native credential/raw envelopes."""
    public = {
        "user_id", "uin", "uid", "qid", "nickname", "remark", "sex", "age",
        "country", "province", "city", "area", "birthday", "personal_note", "bio",
        "signature", "email", "avatar", "avatar_url", "category_id", "category_name",
        "group_id", "group_name", "group_remark", "member_count", "max_member_count",
        "group_create_time", "created_time", "group_level", "group_memo", "description",
        "create_time", "question", "announcement", "owner", "owner_id", "owner_uid",
        "card", "role", "join_time", "last_sent_time", "level",
        "unfriendly", "title", "special_title", "title_expire_time", "card_changeable",
        "shut_up_timestamp", "shut_up_end_time", "is_robot", "is_bot", "is_vip", "is_svip",
        "vip_level", "qq_level", "status", "ext_status", "relation_flags",
    }
    out = dict(data)
    return {key: value for key, value in out.items()
            if key in public and (value is None or isinstance(value, (str, int, float, bool)))}


async def _materialize_http_media(elements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """HTTP(S) media URIs -> local temp paths before the native sender sees them.

    The native media preparer accepts local paths, file:// and base64://, but not
    http(s)://. Milky's OutgoingSegment spec accepts all three URI schemes, so a
    remote image would otherwise reach the preparer as a non-existent local path.
    """
    import asyncio

    from ..media_fetch import MediaFetchError, download_to_temp

    for element in elements:
        if not isinstance(element, dict) or element.get("type") not in {"image", "record", "video", "file"}:
            continue
        data = element.get("data")
        if not isinstance(data, dict):
            continue
        reference = next((data.get(key) for key in ("file", "file_id", "path", "url")
                          if isinstance(data.get(key), str) and data.get(key).strip()), "")
        if not reference.lower().startswith(("http://", "https://")):
            continue
        try:
            if element.get("type") == "video":
                local = await asyncio.to_thread(
                    download_to_temp,
                    reference,
                    max_bytes=VIDEO_DOWNLOAD_MAX_BYTES,
                    timeout=VIDEO_DOWNLOAD_TIMEOUT,
                )
            else:
                local = await asyncio.to_thread(download_to_temp, reference)
        except MediaFetchError as exc:
            raise ActionError(f"{element.get('type')}: cannot download {reference}: {exc}",
                              models.UPSTREAM) from exc
        data["file"] = str(local)
        data["file_id"] = str(local)
        data.pop("url", None)
    return elements


async def send_message(ctx: ActionContext, chat: dict[str, Any], message: Any, auto_escape: bool) -> dict[str, Any]:
    payload = {"chat": chat, "elements": message_to_elements(message, auto_escape)}
    payload["elements"] = await _materialize_http_media(payload["elements"])
    # Media gets the longer budget; a plain text send keeps the short one so a wedged session is still reported
    # quickly instead of being waited on for a minute and a half.
    slow = any(str(element.get("type") or "") in SLOW_SEND_TYPES for element in payload["elements"])
    video = any(
        str(element.get("type") or "") == "video"
        for element in payload["elements"]
    )
    data = await call(ctx, "message.send", payload, "send message",
                      timeout=(
                          VIDEO_SEND_TIMEOUT
                          if video
                          else (MEDIA_SEND_TIMEOUT if slow else None)
                      ))
    message_id = data.get("message_id", 0)
    # Same exactness rule as the event marker: an integer above 2^53 cannot
    # round-trip through a JavaScript client.  The headless path already hands
    # us a string; signature sends used to leak the raw local synthetic int.
    public_message_id = (
        str(message_id)
        if isinstance(message_id, int) and message_id > 9007199254740991
        else message_id
    )
    out = {"message_id": public_message_id, "message_id_str": str(message_id)}
    for key in ("message_seq", "time"):
        if key in data:
            out[key] = data[key]
    # Record the (sequence, message id) pair for both protocols, not just Milky.
    #
    # `recall_*` and any reply/reaction that names a message by sequence need this mapping, and a
    # message this process sent is not in the store unless the network profile reports self
    # messages. It used to be remembered only on the Milky send path, so a message sent through
    # OneBot v11 could not afterwards be recalled or quoted by anyone resolving through the bridge.
    try:
        from ..milky_bridge import remember_sent

        rule = chat.get("type")
        peer = chat.get("id")
        if rule in ("group", "private"):
            remember_sent(ctx.account, rule, peer, out.get("message_seq"), public_message_id)
    except Exception:  # noqa: BLE001 - bookkeeping must never fail a successful send
        pass
    return out


async def ensure_send_receipt(
    ctx: ActionContext, out: dict[str, Any], *, canonical: bool = False
) -> dict[str, Any]:
    """Fill a missing ``message_seq`` from the just-sent message if possible.

    the other reference implementation's adapter confirms a group send by calling ``get_msg`` and
    requiring a positive ``message_seq``. The native receipt normally carries
    it; an older payload can return only ``message_id``. Resolve that one gap
    here instead of returning a value the consumer has to treat as unknown.
    """
    message_id = str(out.get("message_id") or "").strip()
    current_seq = str(out.get("message_seq") or "").strip()
    if message_id in ("", "0") or (not canonical and current_seq not in ("", "0")):
        return out
    # `ctx.store` is the primary instance in multi-account runs. Look through
    # the event's account store and the remaining instance stores as well.
    def locate_record() -> Any | None:
        stores: list[Any] = [getattr(ctx, "store", None)]
        runtime = getattr(ctx, "runtime", None)
        instances = getattr(runtime, "instances", None)
        names = list(instances.names()) if instances is not None else []
        account = str(getattr(ctx, "account", "") or "")
        if instances is not None and account in names:
            stores.insert(0, instances.instance(account).store)
        if instances is not None:
            for name in names:
                stores.append(instances.instance(name).store)
        seen: set[int] = set()
        for store in stores:
            if store is None or id(store) in seen:
                continue
            seen.add(id(store))
            try:
                found = store.get(int(message_id))
            except (AttributeError, TypeError, ValueError):
                continue
            if found is not None:
                return found
        return None

    try:
        record = locate_record()
        record_seq = int(getattr(record, "seq", 0) or 0) if record is not None else 0
        # The self-message event may land just after the send action returns.
        for _ in range(20 if canonical and record_seq <= 0 else 0):
            await asyncio.sleep(0.05)
            record = locate_record()
            record_seq = int(getattr(record, "seq", 0) or 0) if record is not None else 0
            if record_seq > 0:
                break
        if record_seq > 0:
            out["message_seq"] = record_seq
            if getattr(record, "time", None) not in (None, 0):
                out.setdefault("time", record.time)
            return out
    except (AttributeError, TypeError, ValueError):
        pass
    try:
        detail = await call(ctx, "message.get", {"message_id": message_id}, "sent receipt")
        if isinstance(detail, dict):
            for key in ("message_seq", "time"):
                if key in detail and (key not in out or not out[key]
                                      or (key == "message_seq" and canonical)):
                    out[key] = detail[key]
    except Exception:  # noqa: BLE001 - receipt enrichment must not fail a sent message
        pass
    return out


def message_to_elements(message: Any, auto_escape: bool = False) -> list[dict[str, Any]]:
    if isinstance(message, str):
        segments = parse_cq(message) if not auto_escape else [{"type": "text", "data": {"text": message}}]
    elif isinstance(message, dict):
        segments = [message]
    elif isinstance(message, list):
        segments = message
    else:
        raise ActionError("message must be a string, object or array")

    out: list[dict[str, Any]] = []
    for segment in segments:
        if not isinstance(segment, dict):
            raise ActionError("message segment must be an object")
        try:
            element = E.from_onebot(segment)
        except ValueError as exc:
            # 字段值不合法是调用方的问题，不该落到 1500（内部错误）。
            raise ActionError(f"{segment.get('type')}: {exc}", models.BAD_REQUEST) from exc
        if element.type == "unknown":
            raise ActionError(f"unsupported message segment type {segment.get('type')!r}")
        out.append(element.to_dict())
    if not out:
        raise ActionError("message is empty")
    return out


def message_json_payload(ctx: ActionContext, payload: dict[str, Any]) -> dict[str, Any]:
    from ...protocol.message import Message

    message = Message.from_payload(payload)
    out = {
        "message_id": message.message_id,
        "message_id_str": str(message.message_id),
        "real_id": message.message_id,
        "message_seq": message.seq,
        "time": message.time,
        "message_type": message.chat_type,
        "sender": {
            **public_entity_data(payload.get("sender") or {}),
            "user_id": message.sender_uin,
            "nickname": message.sender_name,
            "card": message.card,
            "role": message.role,
        },
        "message": [E.to_onebot(element) for element in message.elements],
        "raw_message": E.to_cq_string(message.elements),
        "font": 0,
    }
    if message.is_group:
        out["group_id"] = message.chat_id
    else:
        out["user_id"] = message.chat_id
    return out


def message_json(ctx: ActionContext, message: Any) -> dict[str, Any]:
    return message_json_payload(ctx, message.to_dict())


def member_json(group_id: int, data: dict[str, Any]) -> dict[str, Any]:
    """OneBot v11 group member object.

    Optional fields are emitted only when the source actually carries them, so a
    consumer can tell "unknown" from a fabricated default.
    """
    out: dict[str, Any] = {
        **public_entity_data(data),
        "group_id": group_id,
        "user_id": int(data.get("uin", data.get("user_id", 0))),
        "nickname": data.get("nickname", ""),
        "card": data.get("card", ""),
        "role": data.get("role", "member"),
        "join_time": data.get("join_time", 0),
        "last_sent_time": data.get("last_sent_time", 0),
        "level": str(data.get("level", "0")),
    }
    if "title" not in out and "special_title" in out:
        out["title"] = out["special_title"]
    if "shut_up_end_time" not in out and "shut_up_timestamp" in out:
        out["shut_up_end_time"] = out["shut_up_timestamp"]
    return out


async def media_info(ctx: ActionContext, kind: str, file_id: str, *, scope: str = "",
                     peer: Any = None) -> dict[str, Any]:
    """问服务端要一段媒体的地址。

    ``scope``/``peer`` 是这段媒体所在会话。语音**必须**给：它的地址来自 NTV2 富媒体
    （群 OIDB 0x126E_200 / 私聊 0x126D_200），载荷要先知道消息在哪个群/哪个私聊才构造得出
    请求；只给 fileUuid 的话它会回 ``group_id must be a positive canonical decimal ID``。
    图片不需要（它有 rkey 下载路由），所以这两个参数是可选的。
    """
    if not file_id:
        raise ActionError(f"{kind}: file or file_id is required")
    params: dict[str, Any] = {"kind": kind, "file_id": file_id}
    if scope:
        params["scope"] = scope
        if peer not in (None, "", 0, "0"):
            params["group_id" if scope == "group" else "user_id"] = peer
    data = await call(ctx, "media.url", params, f"{kind} url")
    return {"file": file_id, "url": data.get("url", ""), "expires_in": data.get("expires_in", 0)}


def forward_node_json(node: dict[str, Any]) -> dict[str, Any]:
    sender = node.get("sender") or {}
    out = {
        "sender": {"user_id": sender.get("uin", 0), "nickname": sender.get("nickname", "")},
        "time": node.get("time", 0),
        "message": [E.to_onebot(E.normalize(item)) for item in node.get("elements", [])],
    }
    # Preserve only real metadata; a message id is not a sequence and an avatar URL is not guessed.
    for key, sources in (("message_id", ("message_id",)), ("message_seq", ("message_seq", "seq")),
                         ("avatar_url", ("avatar_url",))):
        for source in sources:
            if node.get(source) is not None:
                out[key] = node[source]
                break
    return out


def param(name: str, kind: str = "str", required: bool = False, default: Any = None, desc: str = "") -> dict[str, Any]:
    """Build a catalog parameter entry (used by generators and plugins)."""
    return {"name": name, "kind": kind, "required": required, "default": default, "desc": desc}


def to_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)
