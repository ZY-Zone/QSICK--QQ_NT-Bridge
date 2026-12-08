"""Milky 消息段 <-> 内部部件。

Milky 的段在线上是 `{"type": ..., "data": {...}}`（规范 struct/IncomingSegment）。本模块内部
先拼扁平段 `{"type": "text", "text": "..."}`，由 `parts_to_segments` 统一包成 `data`；解码两种形状都收。
字段名与 CQ 码和 v11 都不同，所以这里单独写一份，而不是去
改 v11 的 codec——两份 codec 各自对着自己的规范，改一个不会悄悄影响另一个。

字段映射：

| Milky 接收段 | 内部部件 | 备注 |
| --- | --- | --- |
| `text` | `text` | |
| `mention` | `at` | Milky 的 `name` 在内部 `at` 部件里也留着（`name` 键），有就带回来 |
| `mention_all` | `at`（qq=`all`） | |
| `face` | `emotion` | 只有 `face_id`，其余语义 Milky 也没表达 |
| `reply` | `reply` | |
| `image` / `record` / `video` / `file` | 同名媒体部件 | `resource_id` <-> `file_id`；`temp_url` <-> `url`；宽高、时长、摘要、`sub_type` 按规范名对齐 |
| `forward` | `forward` | |
| `market_face` | `mface` 透传 | 内部未建模，按 unknown 原样保留 |
| `light_app` | `json` 透传 | |
| `xml` / `markdown` | 同名透传 | |

不认识的段一律进 `unknown` 部件，绝不静默丢弃——这是 `protocols/base.py` 的约定，也是唯一能
让上层看见"有东西来了但我不认"的方式。
"""

from __future__ import annotations

from typing import Any

from ..base import (
    KIND_AT,
    KIND_EMOTION,
    KIND_REPLY,
    KIND_TEXT,
    KIND_UNKNOWN,
    MEDIA_KINDS,
    PartError,
)

#: 接收段里能直接对上内部媒体部件的类型。
_MEDIA_TAGS = {
    "image": "image",
    "record": "record",
    "video": "video",
    "file": "file",
}

#: 内部部件编码成 Milky 发送段时，段类型就是部件类型（除了下面这几个）。
_KIND_TO_TAG = {
    "text": "text",
    "at": "mention",
    "emotion": "face",
    "reply": "reply",
    "image": "image",
    "record": "record",
    "video": "video",
    "forward": "forward",
}

#: 内部 kind 与发送段名不同的那批。
_RENAMED = {"json": "light_app", "mface": "market_face"}


# --------------------------------------------------------------------- 解码


def segment_to_part(segment: Any) -> dict[str, Any]:
    """一个 Milky 接收段 -> 一个内部部件。"""
    if not isinstance(segment, dict):
        raise PartError(f"segment must be an object, got {type(segment).__name__}")
    segment = _unwrap_segment(segment)
    tag = str(segment.get("type") or "").strip()
    if not tag:
        raise PartError("segment needs a 'type'")

    if tag == "text":
        return {"kind": KIND_TEXT, "text": str(segment.get("text") or "")}

    if tag == "mention":
        qq = segment.get("user_id")
        if qq is None or str(qq) == "":
            raise PartError("mention segment needs 'user_id'")
        part: dict[str, Any] = {"kind": KIND_AT, "qq": str(qq)}
        # `name` is optional in the spec (v1.2) and must not be invented; keep it when sent.
        if segment.get("name") not in (None, ""):
            part["name"] = str(segment["name"])
        return part

    if tag == "mention_all":
        return {"kind": KIND_AT, "qq": "all"}

    if tag == "face":
        face_id = segment.get("face_id", segment.get("id"))
        if face_id is None or str(face_id) == "":
            raise PartError("face segment needs 'face_id'")
        return {"kind": KIND_EMOTION, "emotion": {"id": str(face_id)}}

    if tag == "reply":
        # The spec's field is `message_seq` (see `04-数据结构.md`, `type = reply`). It is a
        # conversation-local sequence, **not** a message ID, so it cannot be stored in `id` even
        # though both are integers -- doing so sent a sequence to a path that looks messages up by
        # ID, and the send failed with "reply message_id must be an exact positive decimal string".
        #
        # Both spellings are accepted because `message_id` / `id` are what this adapter used before
        # and existing callers rely on them; `message_seq` is preferred when present.
        seq = segment.get("message_seq")
        if seq not in (None, ""):
            return {"kind": KIND_REPLY, "message_seq": str(seq)}
        ident = segment.get("message_id", segment.get("id"))
        if ident is None or str(ident) == "":
            raise PartError("reply segment needs 'message_seq'")
        # Milky 的 message_id 是 int64，可能超出 JS 安全整数范围；内部一律按字符串存。
        return {"kind": KIND_REPLY, "id": str(ident)}

    if tag in _MEDIA_TAGS:
        payload: dict[str, Any] = {}
        # `resource_id` 是 Milky 的稳定句柄；内部的 `file_id` 与之对应。其余字段按规范名对齐：
        # 接收段叫 `temp_url` / `file_name` / `file_size`，内部叫 `url` / `file_name` / `file_size`。
        for source, target in (("resource_id", "file_id"), ("file_id", "file_id"),
                               ("temp_url", "url"), ("url", "url"),
                               ("file_name", "file_name"), ("name", "name"),
                               ("file_size", "file_size"), ("size", "size"),
                               ("width", "width"), ("height", "height"),
                               ("summary", "summary"), ("duration", "duration")):
            value = segment.get(source)
            if value not in (None, "") and target not in payload:
                payload[target] = value
        if segment.get("sub_type") not in (None, ""):
            payload["sub_type"] = _sub_type_to_internal(segment["sub_type"])
        # The internal send path (OneBot's `_media_in`) reads the file name as `name`; the Milky
        # spec calls it `file_name`. Carry both so a name sent by a Milky client is not dropped.
        if payload.get("file_name") and not payload.get("name"):
            payload["name"] = payload["file_name"]
        return {"kind": _MEDIA_TAGS[tag], **payload}

    # 未建模但语义清楚的：按规范字段名映射回内部形状，其余原样带上。
    #
    # Milky 这几类段的字段名和 OneBot 不同（`json_payload` / `xml_payload` / `forward_id` /
    # `app_name`），只改 `type` 名会让 OB11 侧读到 `data` 为空。
    if tag == "light_app":
        # 规范名是 `json_payload`；旧客户端（以及内部扁平形状）用 `data`，两种都收。
        payload = segment.get("json_payload", segment.get("data"))
        data = {"data": str(payload if payload is not None else "")}
        if segment.get("app_name") not in (None, ""):
            data["app"] = str(segment["app_name"])
        return {"kind": KIND_UNKNOWN, "type": "json", "data": data}
    if tag == "xml":
        data = {"data": str(segment.get("xml_payload", segment.get("data")) or "")}
        if segment.get("service_id") not in (None, ""):
            data["service_id"] = segment["service_id"]
        return {"kind": KIND_UNKNOWN, "type": "xml", "data": data}
    if tag in ("market_face", "mface"):
        data = {key: value for key, value in segment.items()
                if key not in ("type", "data") and key not in ("emoji_package_id", "emoji_id", "key")}
        data.update({key: segment[key] for key in ("emoji_package_id", "emoji_id", "key")
                     if segment.get(key) not in (None, "")})
        return {"kind": KIND_UNKNOWN, "type": "mface", "data": data}
    if tag == "forward":
        data = {"id": str(segment.get("forward_id") or "")}
        for extra in ("title", "preview", "summary"):
            if segment.get(extra) not in (None, ""):
                data[extra] = segment[extra]
        return {"kind": KIND_UNKNOWN, "type": "forward", "data": data}
    forwarded = {key: value for key, value in segment.items() if key != "type"}
    return {"kind": KIND_UNKNOWN, "type": tag, "data": forwarded}


def segments_to_parts(segments: Any) -> list[dict[str, Any]]:
    """整条消息的段数组 -> 内部部件数组。单个段坏了只丢那一段。"""
    if not isinstance(segments, list):
        raise PartError("message segments must be an array")
    parts: list[dict[str, Any]] = []
    for segment in segments:
        try:
            parts.append(segment_to_part(segment))
        except PartError:
            # 一个坏段不该让整条消息被判废：把它留成 unknown，上层至少知道有这么一段。
            parts.append({"kind": KIND_UNKNOWN, "type": "malformed",
                          "data": {"raw": segment}})
    return parts


# --------------------------------------------------------------------- 编码


def part_to_segment(part: dict[str, Any]) -> dict[str, Any]:
    """一个内部部件 -> 一个 Milky 发送段。"""
    kind = str(part.get("kind") or "")

    if kind == KIND_TEXT:
        return {"type": "text", "text": str(part.get("text") or "")}

    if kind == KIND_AT:
        qq = str(part.get("qq") or "")
        if qq == "all":
            return {"type": "mention_all"}
        segment: dict[str, Any] = {"type": "mention", "user_id": _number_or_text(qq)}
        if part.get("name") not in (None, ""):
            segment["name"] = str(part["name"])
        return segment

    if kind == KIND_EMOTION:
        emotion = part.get("emotion") or {}
        return {
            "type": "face",
            "face_id": str(emotion.get("id") or ""),
            # The spec makes `is_large` part of the face segment. OneBot's face
            # object has no dedicated field for it, so an absent value is false.
            "is_large": bool(emotion.get("is_large", False)),
        }

    if kind == KIND_REPLY:
        # The spec names `message_seq`. Emit it whenever the source carried one, and fall back to
        # `message_id` only when it did not -- a client that reads the documented field should not
        # have to guess which of the two it is looking at.
        # 规范里 reply 的必需字段只有 `message_seq`；没有它就编不出合规的段。
        # 以前这里回落成 `message_id`，而规范里没有这个字段——客户端按文档读 `message_seq`
        # 会读到 undefined。所以两种内部拼法都归到 `message_seq` 上。
        sequence = part.get("seq")
        if sequence in (None, ""):
            sequence = part.get("id")
        if sequence in (None, ""):
            raise PartError("reply segment needs a message sequence to encode")
        return {"type": "reply", "message_seq": _number_or_text(sequence)}

    if kind in MEDIA_KINDS:
        return _media_segment(kind, part)

    if kind == KIND_UNKNOWN:
        tag = str(part.get("type") or "")
        data = part.get("data") if isinstance(part.get("data"), dict) else {}
        if tag in ("json", "light_app"):
            # 规范：`{app_name, json_payload}`。内部是 `{data: <json 字符串>, app?}`。
            payload = data.get("json_payload", data.get("data"))
            app_name = data.get("app_name") or data.get("app") or ""
            if not app_name:
                app_name = _app_name_from_payload(payload)
            return {"type": "light_app", "app_name": str(app_name),
                    "json_payload": str(payload if payload is not None else "")}
        if tag == "xml":
            # 规范：`{service_id, xml_payload}`。
            return {"type": "xml",
                    "service_id": _as_int(data.get("service_id")),
                    "xml_payload": str(data.get("xml_payload", data.get("data")) or "")}
        if tag == "markdown":
            return {"type": "markdown",
                    "content": str(data.get("content", data.get("data")) or "")}
        if tag == "forward":
            # 规范：`{forward_id, title?, preview?, summary?}`；内部把 id 叫 `id`。
            identifier = data.get("forward_id", data.get("id"))
            out: dict[str, Any] = {"type": "forward", "forward_id": str(identifier or "")}
            for extra in ("title", "preview", "summary"):
                if data.get(extra) not in (None, ""):
                    out[extra] = data[extra]
            return out
        if tag in ("mface", "market_face"):
            return {"type": "market_face", **data}
        # 内部认不出、Milky 也没有对应发送段：整个段透传，标签保持原样。
        return {"type": tag or "unknown", **data}

    # 其余按 rename 表处理（forward 之类）。
    tag = _RENAMED.get(kind, _KIND_TO_TAG.get(kind, kind))
    return {"type": tag}


def parts_to_segments(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """内部部件数组 -> 规范形状的 Milky 段数组：`{"type": ..., "data": {...}}`。

    规范（struct/IncomingSegment）里段字段只有 `type` 和 `data`，内容全在 `data` 下。
    以前输出的是扁平的 `{"type": "text", "text": ...}`，客户端读 `data.text` 读到空，
    表现为推送"没有内容"。
    """
    return [wrap_segment(part_to_segment(part)) for part in parts if isinstance(part, dict)]


# --------------------------------------------------------------------- 发送侧
#
# 发送段与接收段不是同一套结构：接收的 image/record/video 带
# `resource_id` / `temp_url` / 宽高/时长，发送时规范只接受 `uri`（以及可选的
# summary / sub_type / thumb_uri）。把接收形状直接回给协议端，协议端会读不到
# 必需的 `uri`，图片/语音/视频因此发不出去。以下函数只用于 API 入站，即
# `send_*_message` 的 message 参数，不用于事件推送。


def outgoing_segments_to_parts(segments: list[Any]) -> list[dict[str, Any]]:
    """Milky 发送段数组 -> 内部部件数组（API 请求方向）。"""
    if not isinstance(segments, list):
        raise PartError("message segments must be an array")
    parts: list[dict[str, Any]] = []
    for segment in segments:
        if not isinstance(segment, dict):
            raise PartError(f"segment must be an object, got {type(segment).__name__}")
        parts.extend(_outgoing_segment_to_parts(segment))
    return parts


def _outgoing_segment_to_parts(segment: dict[str, Any]) -> list[dict[str, Any]]:
    flat = _unwrap_segment(segment)
    tag = str(flat.get("type") or "").strip()
    if not tag:
        raise PartError("segment needs a 'type'")

    # 文本、@、表情、回复的字段与接收方向相同。
    if tag in ("text", "mention", "mention_all", "face", "reply"):
        return [segment_to_part(flat)]

    if tag in _MEDIA_TAGS:
        if tag == "file":
            # 规范没有发送侧 file 段；文件要走 upload_*_file，硬塞一个 file_id
            # 到消息里会让协议端在反序列化 OutgoingSegment 时失败。
            raise PartError(
                "Milky message sending has no 'file' segment; use upload_group_file/upload_private_file"
            )
        uri = flat.get("uri")
        if uri in (None, ""):
            raise PartError(f"{tag} outgoing segment needs 'uri'")
        part: dict[str, Any] = {"kind": tag, "file": str(uri), "url": str(uri)}
        if tag == "image":
            if flat.get("summary") not in (None, ""):
                part["summary"] = str(flat["summary"])
            if flat.get("sub_type") not in (None, ""):
                part["sub_type"] = _sub_type_to_internal(flat["sub_type"])
        elif tag == "video":
            thumb = flat.get("thumb_uri")
            if thumb not in (None, ""):
                part["thumb"] = str(thumb)
        return [part]

    if tag == "forward":
        messages = flat.get("messages")
        if not isinstance(messages, list) or not messages:
            raise PartError("forward outgoing segment needs a non-empty 'messages' array")
        nodes: list[dict[str, Any]] = []
        for message in messages:
            if not isinstance(message, dict):
                raise PartError("forwarded message must be an object")
            segments = message.get("segments")
            if not isinstance(segments, list):
                raise PartError("forwarded message needs 'segments'")
            content = [_to_onebot(part) for part in outgoing_segments_to_parts(segments)]
            nodes.append({
                "kind": KIND_UNKNOWN,
                "type": "node",
                "data": {
                    "user_id": message.get("user_id") if message.get("user_id") is not None else 0,
                    "nickname": str(message.get("sender_name") or ""),
                    "content": content,
                },
            })
        return nodes

    if tag == "light_app":
        payload = flat.get("json_payload")
        if payload in (None, ""):
            raise PartError("light_app outgoing segment needs 'json_payload'")
        data: dict[str, Any] = {"data": str(payload)}
        if flat.get("app_name") not in (None, ""):
            data["app"] = str(flat["app_name"])
        return [{"kind": KIND_UNKNOWN, "type": "json", "data": data}]

    # 规范没有这个发送段（market_face/xml/markdown/file 等）。明确拒绝，不把
    # 一个协议端无法反序列化的段发出去。
    raise PartError(f"Milky has no outgoing segment type {tag!r}")


def _to_onebot(part: dict[str, Any]) -> dict[str, Any]:
    # 内部动作层的线格式仍是 v11 段；节点 content 需要先转成 v11。
    from ..onebotv11.codec import part_to_segment as to_onebot

    return to_onebot(part)


def parts_to_outgoing_segments(parts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """内部部件数组 -> Milky API 可接受的发送段数组。

    这是 ``encode_action`` 用于 WebUI/插件测试的发送侧表达式；真实网络发送
    走 ``outgoing_segments_to_parts`` 的反方向。只在这里补发送侧字段，事件
    推送继续用 ``parts_to_segments`` 的接收形状。
    """
    out: list[dict[str, Any]] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        out.extend(_part_to_outgoing_segments(part))
    return [wrap_segment(segment) for segment in out]


def _part_to_outgoing_segments(part: dict[str, Any]) -> list[dict[str, Any]]:
    kind = str(part.get("kind") or "")
    if kind in (KIND_TEXT, KIND_AT, KIND_EMOTION, KIND_REPLY):
        return [part_to_segment(part)]
    if kind in _MEDIA_TAGS:
        if kind == "file":
            raise PartError(
                "Milky message sending has no 'file' segment; use upload_group_file/upload_private_file"
            )
        uri = next((part.get(key) for key in ("file", "url", "file_id", "path")
                    if part.get(key) not in (None, "")), None)
        if uri is None:
            raise PartError(f"{kind} outgoing segment needs a file or uri")
        segment: dict[str, Any] = {"type": kind, "uri": str(uri)}
        if kind == "image":
            if part.get("summary") not in (None, ""):
                segment["summary"] = str(part["summary"])
            if part.get("sub_type") is not None:
                sub_type = _sub_type_to_milky(part["sub_type"])
                if sub_type:
                    segment["sub_type"] = sub_type
        elif kind == "video":
            thumb = part.get("thumb") or part.get("thumb_uri")
            if thumb not in (None, ""):
                segment["thumb_uri"] = str(thumb)
        return [segment]
    if kind == KIND_UNKNOWN:
        tag = str(part.get("type") or "")
        data = part.get("data") if isinstance(part.get("data"), dict) else {}
        if tag in ("json", "light_app"):
            payload = data.get("json_payload", data.get("data"))
            if payload in (None, ""):
                raise PartError("light_app outgoing segment needs 'json_payload'")
            return [{"type": "light_app", "json_payload": str(payload)}]
        if tag == "node":
            content = data.get("content")
            if not isinstance(content, list):
                raise PartError("forward node needs a content array")
            messages = [{
                "user_id": data.get("user_id") if data.get("user_id") is not None else 0,
                "sender_name": str(data.get("nickname") or ""),
                "segments": parts_to_outgoing_segments(content),
            }]
            return [{"type": "forward", "messages": messages}]
        if tag == "forward":
            # 内部有时把 forward 的 id 放在 data.id；发送侧没有 id 形式，不能硬编。
            raise PartError("forward sending needs node messages, not a forward_id")
        if tag in ("mface", "market_face"):
            raise PartError("Milky has no outgoing market_face segment")
        raise PartError(f"Milky has no outgoing segment type {tag!r}")
    raise PartError(f"Milky has no outgoing segment for internal kind {kind!r}")


def wrap_segment(flat: dict[str, Any]) -> dict[str, Any]:
    """扁平段 -> `{"type", "data"}`。"""
    return {"type": flat.get("type"), "data": {k: v for k, v in flat.items() if k != "type"}}


def _unwrap_segment(segment: dict[str, Any]) -> dict[str, Any]:
    """`{"type", "data"}` -> 扁平段；本来就扁平的原样返回（兼容旧客户端）。"""
    data = segment.get("data")
    if isinstance(data, dict):
        return {**data, "type": segment.get("type")}
    return segment


#: 规范里每个媒体段带了哪些字段。只输出这一组里**真有值**的那些，不补默认值：
#: 编出来的 `width: 0` 会被客户端当成真实宽高显示。
_MEDIA_FIELDS = {
    "image": ("width", "height", "summary"),
    "record": ("duration",),
    "video": ("width", "height", "duration"),
    "file": ("file_name", "file_size"),
}


def _as_int(value: Any) -> int:
    """规范里的 `int32` 字段：拿不到数字就写 0，不把字符串塞进去。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _app_name_from_payload(payload: Any) -> str:
    """从 JSON 载荷里取小程序名。

    规范把 `app_name` 定为必填，而内部只有载荷本身；载荷是 JSON 时读它的 `app` 字段，读不到就留空
    ——编一个名字比留空更容易误导人。
    """
    import json

    if not isinstance(payload, str) or not payload.strip():
        return ""
    try:
        parsed = json.loads(payload)
    except ValueError:
        return ""
    if isinstance(parsed, dict):
        for key in ("app", "app_name", "appName"):
            if isinstance(parsed.get(key), str) and parsed[key]:
                return parsed[key]
    return ""


def _media_segment(kind: str, part: dict[str, Any]) -> dict[str, Any]:
    """内部媒体部件 -> 规范形状的 Milky 媒体段。

    文件段在规范里用 `file_id` / `file_name` / `file_size`，其余媒体段用 `resource_id` +
    `temp_url`。以前所有媒体都只发 `resource_id` 和 `url`，于是客户端拿不到宽高、时长、
    文件名——这些值在内部部件里本来就有。
    """
    tag = _KIND_TO_TAG.get(kind, "file")
    segment: dict[str, Any] = {"type": tag}
    if tag == "file":
        for target, sources in (("file_id", ("file_id", "file", "resource_id")),
                                ("file_name", ("file_name", "name")),
                                ("file_size", ("file_size", "size"))):
            value = next((part.get(key) for key in sources if part.get(key) not in (None, "")), None)
            if value is not None:
                segment[target] = value
        return segment
    # 内部用 `file` / `file_id` 两种拼法都见过，发送统一成 `resource_id`。
    for source in ("file_id", "file", "resource_id"):
        value = part.get(source)
        if isinstance(value, str) and value:
            segment["resource_id"] = value
            break
    # `temp_url` 按规范是"临时 URL"。内部为了让 OB11 侧能播放，取不到地址时会把本地路径放进
    # `url`（NapCat 的行为）；那是文件系统路径，不是 URL，放进 `temp_url` 只会让 Milky 客户端
    # 拿着一张废票去请求。没有真地址就不带这个字段。
    url = str(part.get("url") or "")
    if url.startswith(("http://", "https://")):
        segment["temp_url"] = url
    for field in _MEDIA_FIELDS.get(tag, ()):
        if part.get(field) is not None:
            segment[field] = part[field]
    if tag == "image" and part.get("sub_type") is not None:
        sub_type = _sub_type_to_milky(part["sub_type"])
        if sub_type:
            segment["sub_type"] = sub_type
    return segment


def _sub_type_to_milky(value: Any) -> str:
    """内部图片子类型 -> 规范的 `normal` / `sticker`。

    宿主给的是数字（`picSubType`，1 = 收藏表情/贴纸）。认不出来就给空串，让调用方省略这个
    字段——写一个猜的 `normal` 会把贴纸说成普通图片。
    """
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("normal", "sticker"):
            return lowered
        if not lowered.isdigit():
            return ""
        value = int(lowered)
    if isinstance(value, bool) or not isinstance(value, int):
        return ""
    if value == 1:
        return "sticker"
    return "normal" if value == 0 else ""


def _sub_type_to_internal(value: Any) -> Any:
    """规范的 `normal` / `sticker` -> 内部数字，其余原样返回。"""
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "sticker":
            return 1
        if lowered == "normal":
            return 0
    return value


def _number_or_text(value: Any) -> Any:
    """QQ 号与消息 id：能当整数就用整数，否则原样给字符串。

    Milky 的 `uin`/`int64` 在规范里是数字。但消息 id 是 64 位，超出 JSON 数字的精确范围
    时转成数字会静默改值——那种错在接收端表现为"引用了不存在的消息"。所以只有确实能精确
    表示时才转。
    """
    text = str(value if value is not None else "").strip()
    if not text:
        return 0
    if text.lstrip("-").isdigit():
        number = int(text)
        if -(2 ** 53) < number < 2 ** 53:
            return number
    return text
