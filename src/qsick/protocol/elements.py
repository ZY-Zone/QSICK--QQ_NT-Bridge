"""Message elements: the neutral shape between the payload and OneBot.

The payload emits a JSON element list. Everything here is pure and synchronous;
URL enrichment is a separate awaitable step (:func:`resolve_media`) so that a
slow rkey fetch cannot stall a message that already has a URL.

Unknown element types are **kept**, not dropped: they become ``unknown``
segments carrying the original type name and the raw JSON, so a consumer can
still see that something arrived.
"""

from __future__ import annotations

import base64
import html
import json
import re
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable
from urllib.parse import parse_qs, urlsplit

from ..log import get_logger

log = get_logger("Protocol.Elements")

# OneBot-facing segment names we can produce.
ONE_BOT_TYPES = {
    "text",
    "at",
    "face",
    "reply",
    "image",
    "record",
    "video",
    "file",
    "json",
    "xml",
    "forward",
    "mface",
    "poke",
    "markdown",
    "dice",
    "rps",
    "contact",
    "location",
    "music",
    "miniapp",
    "flashtransfer",
    "flash_file",
    "onlinefile",
    "inline_keyboard",
    "share",
    "node",
    "shake",
    "anonymous",
    "unknown",
}

MEDIA_TYPES = {"image", "record", "video", "file", "mface", "flashtransfer", "flash_file", "onlinefile"}

#: Spellings that mean the same segment but that this project used to emit under its own name.
#:
#: `flash_file` was QSICK's own word for QQ's flash transfer. The reference implementation calls the segment `flashtransfer`
#: (`OB11MessageDataType.flashtransfer`), and consumers written against that shape switch on it --
#: so emitting `flash_file` reached them as an unrecognised segment. Old payloads are still accepted.
_ELEMENT_ALIASES = {"flash_file": "flashtransfer"}

#: Element fields that address a media item for a later download.
#:
#: `element_id` is the kernel's own handle for one element inside a message; `file_sub_id` and `md5`
#: are what a private file's URL command needs; `download_url` is filled only when QQ supplied one;
#: `path`/`local_path` say where the client already put the bytes. They travel on the OneBot segment
#: as extension fields because the standard shape has nowhere else to put them.
_MEDIA_IDENTITY_KEYS = ("element_id", "file_sub_id", "md5", "download_url", "path", "local_path")


@dataclass(slots=True)
class Element:
    type: str
    data: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type, "data": self.data}
        if self.raw is not None:
            out["raw"] = self.raw
        return out


def normalize(item: dict[str, Any]) -> Element:
    """Payload element -> :class:`Element`, preserving anything we do not know."""
    # 已经是 Element 就原样返回。
    #
    # 调用方经常两者混着用（合并转发的节点内容既可能是载荷给的 dict，也可能是已经从缓存读出
    # 来的 Element）。以前把 Element 当 dict 处理会退化成 `unknown`，等于把一段能解释的消息
    # 变成"不认识"——这类退化最难查，因为不报错。
    if isinstance(item, Element):
        return item
    if not isinstance(item, dict):
        return Element("unknown", {"value": repr(item)})
    etype = str(item.get("type") or "unknown")
    etype = _ELEMENT_ALIASES.get(etype, etype)
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    if etype == "unknown":
        # Round-trip of an already-normalized unknown element: keep it flat.
        return Element("unknown", dict(data), item.get("raw") if isinstance(item.get("raw"), dict) else None)
    if etype in ONE_BOT_TYPES:
        return Element(etype, dict(data), item.get("raw") if isinstance(item.get("raw"), dict) else None)
    return Element("unknown", {"original_type": etype, "data": dict(data)}, item if isinstance(item, dict) else None)


def normalize_all(items: Iterable[dict[str, Any]] | None) -> list[Element]:
    return [normalize(item) for item in (items or [])]


# --------------------------------------------------------------------------- url


UrlResolver = Callable[[Element], Awaitable[str | None]]


async def resolve_media(elements: list[Element], resolver: UrlResolver | None) -> list[Element]:
    """Fill ``data['url']`` for media elements that only carry an id or a host-relative path."""
    for element in elements:
        if element.type not in MEDIA_TYPES:
            continue
        stored = str(element.data.get("url") or "")
        # 图片的作废 rkey。
        #
        # 载荷把 QQ 元素自带的 `originImageUrl` 原样放进 `url`，那串地址里的 `rkey` 是**收到消息
        # 那一刻**嵌进去的。实测它对下载方一律返回 400（换 UA 无效），也就是说它看着像"完整的
        # 绝对地址"，实际上已经不能用了 —— `_fetchable_url` 只检查"有没有 rkey"，会把这种死链
        # 判成可用并跳过重建，于是图片整条不可用。
        #
        # 参考实现从不在收到时用那枚 rkey：它解析出 appid/fileid 再拿新 rkey 重铸（见
        # `参考实现`）。这里照做。
        if _image_needs_fresh_rkey(element, stored):
            rebuilt = None
            if resolver is not None:
                try:
                    rebuilt = await resolver(element)
                except Exception as exc:  # noqa: BLE001 - 取不到新签名不是丢消息的理由
                    log.debug("image rkey rebuild raised", kind=element.type,
                              error=f"{type(exc).__name__}: {exc}")
            if rebuilt:
                element.data["url"] = rebuilt
            else:
                # 留旧地址：它现在可能已经 400，但比一个空的 url 更接近可用，
                # 而且调用方还能看出"这里原本有地址"。
                log.debug("image kept a stale rkey url", kind=element.type,
                          file_id=str(element.data.get("file_id") or "")[:48])
            continue
        if _fetchable_url(stored):
            continue
        # QQ hands an image a host-relative path. `/gchatpic_new/...` is complete once given a host;
        # `/download?...` carries no rkey and the server refuses it, so it must be rebuilt.
        if stored.startswith("/gchatpic_new/"):
            element.data["url"] = IMAGE_HOST + stored
            continue
        url = None
        if resolver is not None:
            try:
                url = await resolver(element)
            except Exception as exc:  # a broken resolver must not lose the message
                url = None
                # Not silent any more: a swallowed resolver error is indistinguishable from "this
                # kind has no URL", and that ambiguity cost several rounds on voice forwarding.
                log.debug("media url resolver raised", kind=element.type,
                          error=f"{type(exc).__name__}: {exc}")
        if url:
            element.data["url"] = url
        elif stored.startswith("/"):
            # No token could be had. An absolute URL is still more useful than a bare path.
            element.data["url"] = IMAGE_HOST + stored
        elif resolver is not None:
            # No URL and nothing to fall back to: say so, with the kind and the id it does have.
            # Voice is the case that matters -- it is the only kind whose only route is the resolver,
            # so a `None` here means the segment goes out carrying a bare fileUuid.
            log.debug("media url unresolved", kind=element.type,
                      file_id=str(element.data.get("file_id") or element.data.get("file") or "")[:48])
    return elements


#: `appid` values QQ uses for NTV2 rich-media images: private chat and group.
IMAGE_APPIDS = ("1406", "1407")


def image_identity(url: str) -> tuple[str, str] | None:
    """``(appid, fileid)`` of an NTV2 image URL, or ``None`` when it is not one.

    Both parameters are read back out of the stored URL rather than guessed from the chat scope:
    QQ issues the picture under a specific appid, and re-signing against the other one yields a URL
    the host refuses. the reference implementation parses the same two parameters for the same reason.
    """
    if not url.startswith(("http://", "https://")):
        return None
    try:
        query = parse_qs(urlsplit(url).query)
    except ValueError:
        return None
    appid = str((query.get("appid") or [""])[0]).strip()
    fileid = str((query.get("fileid") or [""])[0]).strip()
    if appid in IMAGE_APPIDS and fileid:
        return appid, fileid
    return None


def _image_needs_fresh_rkey(element: Element, url: str) -> bool:
    """An image whose address still carries the rkey minted when the message arrived."""
    if element.type != "image":
        return False
    return image_identity(url) is not None


#: Host for the host-relative image paths QQ reports.
IMAGE_HOST = "https://gchat.qpic.cn"

#: 商城表情（mface）的 GIF 来源。`<前两位>/<emojiId>/raw300.gif` 是参考实现用的同一路径，
#: 实测公开可下载（200 / image/gif / `GIF89a`），不需要 rkey。
_MFACE_CDN = "https://gxh.vip.qq.com/club/item/parcel/item"


def mface_url(emoji_id: str) -> str:
    """商城表情的公网 GIF 地址；没有 ``emoji_id`` 时返回空串。

    地址由 ``emoji_id`` 的唯一前缀规则算出来，不依赖任何会话或签名，所以事件路径与 WebUI
    可以各自调用而不会得到两个不同的地址。
    """
    ident = str(emoji_id or "").strip()
    if not ident:
        return ""
    return f"{_MFACE_CDN}/{ident[:2]}/{ident}/raw300.gif"


def _fetchable_url(url: str) -> bool:
    """An absolute http(s) URL that does not still need an rkey."""
    if not url.startswith(("http://", "https://")):
        return False
    return not ("/download?" in url and "rkey=" not in url)


# ---------------------------------------------------------------------- onebot


def _forward_summary(data: dict[str, Any]) -> str:
    """Return the card summary, falling back to QQ's forward XML."""
    summary = str(data.get("summary") or "").strip()
    if summary:
        return summary
    xml = str(data.get("xml") or data.get("xml_content") or "")
    if not xml:
        return ""
    match = re.search(r"<summary\b[^>]*>(.*?)</summary>", xml, re.I | re.S)
    if match:
        text = html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
        if text:
            return text
    match = re.search(r"\bbrief=\"([^\"]*)\"", xml)
    if match:
        return html.unescape(match.group(1)).strip()
    return ""


def to_onebot(element: Element) -> dict[str, Any]:
    """Element -> OneBot segment.

    Shape follows OneBot v11 where the standard defines one; QSICK extensions
    (``onlinefile``, ``inline_keyboard``) keep explicit, namespaced keys instead of pretending to be ``json``.

    ``flashtransfer`` uses the reference implementation's name rather than a QSICK invention, because a consumer switches on the
    segment type string and anything unrecognised is dropped silently.
    """
    t = _ELEMENT_ALIASES.get(element.type, element.type)
    d = element.data

    if t == "text":
        return {"type": "text", "data": {"text": str(d.get("text", ""))}}
    if t == "at":
        qq = d.get("user_id", d.get("uin", "all"))
        data = {"qq": str(qq)}
        if d.get("name"):
            data["name"] = str(d["name"])
        return {"type": "at", "data": data}
    if t == "face":
        data = {"id": str(d.get("id", d.get("face_id", 0)))}
        if d.get("result_id") is not None:
            data["resultId"] = str(d["result_id"])
        return {"type": "face", "data": data}
    if t == "reply":
        ident = d.get("message_id", d.get("id"))
        if ident is None:
            return {"type": "reply", "data": {}}
        data = {"id": str(ident)}
        # Keep the conversation-local sequence as well.
        #
        # OneBot v11 addresses a reply by message ID and that is what `id` carries, but Milky's
        # spec addresses it by `message_seq`, and the payload reports both on an incoming reply.
        # Dropping the seq here forced the Milky side to either invent one or send an ID where the
        # spec says a sequence goes, so it is carried alongside instead of discarded.
        if d.get("seq") not in (None, ""):
            data["seq"] = str(d["seq"])
        return {"type": "reply", "data": data}
    if t == "image":
        return {"type": "image", "data": _media_data(d, summary_key="summary", extra=("sub_type", "flash"))}
    if t == "record":
        return {"type": "record", "data": _record_data(d)}
    if t == "video":
        data = _media_data(d, extra=("duration", "thumb"))
        # The reference implementation falls back to `element.filePath` when the rich-media URL cannot be obtained.
        # Keep that compatibility: the local path at least gives a consumer something it can
        # resolve on the same machine, and `resolve_media` replaces it with a real URL first when
        # `media.url`/getVideoPlayUrlV2 answers.
        if not data.get("url") and (d.get("path") or d.get("local_path")):
            data["url"] = str(d.get("path") or d.get("local_path"))
        return {"type": "video", "data": data}
    if t == "file":
        return {"type": "file", "data": _media_data(d, extra=("name", "file_name", "size", "file_size"))}
    if t == "flashtransfer":
        return {
            "type": "flashtransfer",
            "data": {
                "title": str(d.get("title", "")),
                "file_set_id": str(d.get("file_set_id", d.get("fileset_id", ""))),
                "scene_type": d.get("scene_type", 0),
                "thumb": str(d.get("thumb", "")),
            },
        }
    if t == "onlinefile":
        return {
            "type": "onlinefile",
            "data": {
                "msg_id": str(d.get("msg_id", "")),
                "element_id": str(d.get("element_id", "")),
                "file_name": str(d.get("file_name", d.get("name", ""))),
                "file_size": str(d.get("file_size", d.get("size", ""))),
                "is_dir": bool(d.get("is_dir", False)),
                "url": str(d.get("url", "")),
            },
        }
    if t == "mface":
        # 商城表情按参考实现的形状发成 `image` 段。
        #
        # 参考实现的转换器（`api/msg.ts:marketFaceElement`）根本不输出 `mface`：它把表情包变成
        # 一张有公网地址的 GIF，`type` 写 `image`，同时保留 key / emoji_id / emoji_package_id。
        # 只写纯元数据的 `mface` 段会整段被下游丢掉——实测 下游适配器 的分派里没有
        # `mface` 分支，也没有兜底，连占位文本都不会出现。
        #
        # 身份靠 `summary` 保留：适配器只要看到非空且不等于 `[图片]` 的 summary 就判成表情
        # （`codecs/inbound/message_codec.py`），参考实现的 `faceName`（如 `[委屈]`）正好是它。
        emoji_id = str(d.get("emoji_id", "")).strip()
        # 字段顺序与参考实现一致（summary, file, url, key, emoji_id, emoji_package_id），
        # 这样按段序比较 CQ 串/JSON 的调用方看到的是同一个形状。
        data: dict[str, Any] = {"summary": str(d.get("summary", ""))}
        if emoji_id:
            # 与参考实现相同的路径与文件名。
            data["file"] = f"{emoji_id[:2]}-{emoji_id}.gif"
            data["url"] = mface_url(emoji_id)
        data["key"] = str(d.get("key", ""))
        data["emoji_id"] = emoji_id
        data["emoji_package_id"] = d.get("emoji_package_id", 0)
        return {"type": "image", "data": data}
    if t == "poke":
        return {"type": "poke", "data": {"type": str(d.get("type", 0)), "id": str(d.get("id", 0))}}
    if t == "json":
        return {"type": "json", "data": {"data": _as_json_text(d.get("data", d.get("text", "")))}}
    if t == "xml":
        return {"type": "xml", "data": {"data": str(d.get("data", d.get("text", "")))}}
    if t == "markdown":
        return {"type": "markdown", "data": {"content": str(d.get("content", d.get("text", "")))}}
    if t == "forward":
        return {
            "type": "forward",
            "data": {
                "id": str(d.get("res_id", d.get("id", ""))),
                "summary": _forward_summary(d),
                "content": d.get("content") or [],
            },
        }
    if t == "dice":
        return {"type": "dice", "data": {"result": d.get("result", 0)}}
    if t == "rps":
        return {"type": "rps", "data": {"result": d.get("result", 0)}}
    if t == "contact":
        return {
            "type": "contact",
            "data": {
                "type": str(d.get("contact_type", d.get("type", "qq"))),
                "id": str(d.get("id", d.get("user_id", ""))),
            },
        }
    if t == "location":
        return {
            "type": "location",
            "data": {
                "lat": d.get("lat", 0),
                "lon": d.get("lon", 0),
                "title": str(d.get("title", "")),
                "content": str(d.get("content", "")),
            },
        }
    if t == "music":
        data: dict[str, Any] = {"type": str(d.get("platform", d.get("type", "custom")))}
        for key in ("id", "url", "audio", "title", "image", "content"):
            if d.get(key) is not None:
                data[key] = d[key]
        return {"type": "music", "data": data}
    if t == "miniapp":
        return {"type": "miniapp", "data": {"data": _as_json_text(d.get("data", ""))}}
    if t == "inline_keyboard":
        return {
            "type": "inline_keyboard",
            "data": {
                "bot_appid": d.get("bot_appid", 0),
                "rows": d.get("rows", []),
            },
        }
    if t == "share":
        return {
            "type": "share",
            "data": {
                "url": str(d.get("url", "")),
                "title": str(d.get("title", "")),
                "content": str(d.get("content", "")),
                "image": str(d.get("image", "")),
            },
        }
    if t == "node":
        return {"type": "node", "data": dict(d)}
    if t == "shake":
        return {"type": "shake", "data": {}}
    if t == "anonymous":
        return {"type": "anonymous", "data": dict(d)}
    # unknown: hand back everything, including the original type name.
    payload: dict[str, Any] = {"original_type": d.get("original_type", "unknown")}
    payload.update({k: v for k, v in d.items() if k != "original_type"})
    if element.raw is not None:
        payload["raw"] = element.raw
    return {"type": "unknown", "data": payload}


def _as_number(value: Any) -> Any:
    """把载荷里以字符串给出的整数值转成整数。

    原生层把 `fileSize` 当字符串传上来（实测 `"2336"`、`"111133"`、`"2522483"`），而 OneBot 的
    `file_size` 是数字——参考实现直接透传 `element.fileSize`，是数字。差一个类型不会报错，但会让
    消费者的 `size > limit` 变成字符串比较、JSON Schema 校验直接判失败。

    只有"确实是整数的字符串"才转；别的一律原样返回，编一个数字出来比留着字符串更糟。
    """
    if isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return int(text)
        if text.startswith("-") and text[1:].isdigit():
            return int(text)
    return value


def _record_data(d: dict[str, Any]) -> dict[str, Any]:
    """语音段，字段与参考实现的 `pttElement` 一致。

    参考实现的实际输出是（实测一条真实消息）：

        [CQ:record,file=a97889b7...amr,path=D:\\...\\a97889b7...amr,url=https://multimedia...&amp;...,file_size=2686]

    也就是说：

    * **`file` 是文件名**（`xxx.amr`）。它调的是
      `文件标识编码器.encode(peer, msgId, elementId, '', element.fileName)`，而那个
      `encode(data, endString = '', customUUID?)` 会把第五个参数**原样当返回值**——
      所以传进去的 `element.fileName` 就是 `file`，只有文件名为空时才回落到随机 UUID。
    * `path` 是本地路径，`url` 是可下载地址；取不到地址时参考实现把 `path` 放进 `url`。
    * `file_size` 是数字。
    * 顺序是 `file`、`path`、`url`、`file_size`。

    这里按同样的顺序重建，再补上 QSICK 自己的扩展字段。`fileUuid` 不能丢：参考实现只把它放在
    内存缓存里（24 小时），而 QSICK 的消息缓存要跨重启可用——重发和再查都靠它，所以它作为
    `file_id` 这个扩展键跟着走。
    """
    base = _media_data(d, extra=("duration",))
    name = str(d.get("name") or d.get("file_name") or "")
    uuid = str(d.get("file_id") or d.get("file") or "")
    path = str(d.get("path") or d.get("local_path") or "")
    url = str(d.get("url") or "")
    size = d.get("file_size", d.get("size"))

    out: dict[str, Any] = {"file": name or uuid}
    if path:
        out["path"] = path
    # 参考实现在同位置回落到 `element.filePath`：取不到地址时它不是留空，而是给本地路径。
    resolved = url if url.startswith(("http://", "https://")) else path
    if resolved:
        out["url"] = resolved
    if size is not None:
        out["file_size"] = _as_number(size)

    # QSICK 的扩展：名字与 uuid 在上面已经用过，这里只补它们没有占用的键。
    if name and name != out["file"]:
        out["name"] = name
    if uuid and uuid != out["file"]:
        out["file_id"] = uuid
    for key, value in base.items():
        if key in out or key in ("file", "url", "file_size", "path", "name", "file_id"):
            continue
        out[key] = value
    return out


def _media_data(d: dict[str, Any], *, summary_key: str | None = None, extra: tuple[str, ...] = ()) -> dict[str, Any]:
    out: dict[str, Any] = {"file": str(d.get("file_id", d.get("file", "")))}
    if d.get("url"):
        out["url"] = str(d["url"])
    if d.get("file_name") or d.get("name"):
        out["name"] = str(d.get("file_name", d.get("name")))
    size = d.get("file_size", d.get("size"))
    if size is not None:
        out["file_size"] = _as_number(size)
    # Identifiers a later download needs, carried through the OneBot segment shape.
    #
    # `media.download` correlates its completion callback by (message_id, element_id), and the
    # private-file URL command wants the md5 -- but a OneBot `file`/`image`/`record`/`video` segment
    # has no standard slot for either. Dropping them here is what made a cached private file
    # undownloadable: the event's `message` field is built by `to_onebot`, and the message cache
    # stores exactly that shape, so `element_id` never reached storage. `set_media_path` matches on
    # the same field, so it silently returned False for every file as well.
    #
    # These are extensions, like `width`/`height` below: nothing that reads the standard fields
    # changes, and a client that does not know them ignores them.
    for key in _MEDIA_IDENTITY_KEYS:
        value = d.get(key)
        if value is not None and value != "":
            out[key] = str(value)
    # Width/height are what the client needs to reserve layout space before the media
    # loads, and they are already in the element from the native picture/video fields.
    # They are kept as an extension (the reference implementation's schema omits them) so nothing that reads
    # the standard fields changes; the Milky encoder picks them up from here.
    for key in ("width", "height"):
        if d.get(key) is not None:
            out[key] = d[key]
    if summary_key and d.get(summary_key):
        out[summary_key] = str(d[summary_key])
    for key in extra:
        if d.get(key) is not None:
            out[key] = d[key]
    return out


def _as_json_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


# ------------------------------------------------------------------ from OneBot


def from_onebot(segment: dict[str, Any]) -> Element:
    """OneBot segment -> Element, used by the send path."""
    etype = str(segment.get("type", "unknown"))
    data = segment.get("data") if isinstance(segment.get("data"), dict) else {}
    if etype == "text":
        return Element("text", {"text": str(data.get("text", ""))})
    if etype == "at":
        qq = str(data.get("qq", "all"))
        return Element("at", {"user_id": qq if qq == "all" else int(qq)})
    if etype == "face":
        return Element("face", {"id": int(data.get("id", 0))})
    if etype == "reply":
        return Element("reply", {"message_id": data.get("id")})
    if etype == "image":
        # 商城表情在接收侧被表达成 image 段（`key` + `emoji_id` + `emoji_package_id`），
        # 因为参考实现的转换器就是这么做的、下游也认这个形状。要把收到的表情原样发回去，
        # 只有这一组字段能证明它本来是表情，所以这里认出来就还原成 mface。
        if data.get("key") and data.get("emoji_id"):
            return Element("mface", {k: data[k] for k in
                                     ("emoji_id", "emoji_package_id", "key", "summary") if k in data})
        return Element("image", _media_in(data))
    if etype == "record":
        return Element("record", _media_in(data))
    if etype == "video":
        return Element("video", _media_in(data))
    if etype == "file":
        return Element("file", _media_in(data))
    if etype == "json":
        return Element("json", {"data": data.get("data", "")})
    if etype == "xml":
        return Element("xml", {"data": data.get("data", "")})
    if etype == "markdown":
        return Element("markdown", {"content": data.get("content", "")})
    if etype == "forward":
        return Element("forward", {"res_id": str(data.get("id", "")), "content": data.get("content") or []})
    if etype in ("dice", "rps"):
        return Element(etype, {"result": data.get("result", 0)})
    # poke and inline_keyboard were produced by to_onebot but had no branch here, so a segment that
    # came out of our own encoder came back as "unknown". Measured: to_onebot({'poke',...}) yields
    # {'type':'poke','data':{...}} and from_onebot of that same segment returned type 'unknown'
    # (with the payload preserved under original_type). A caller that reads a message, forwards it
    # and re-sends would silently downgrade these.
    if etype == "poke":
        return Element("poke", {"type": str(data.get("type", "")), "id": str(data.get("id", "")),
                                **({"name": data["name"]} if data.get("name") else {})})
    if etype == "inline_keyboard":
        return Element("inline_keyboard", {"bot_appid": data.get("bot_appid"),
                                           "rows": data.get("rows") or []})
    if etype == "mface":
        # 发送方向：商城表情就是一张带贴纸三元组的超级表情，不需要上传媒体。
        # 缺 emoji_id 时交给 codec 判错，这里不替调用方猜一个编号。
        return Element("mface", {k: data[k] for k in
                                 ("emoji_id", "sticker_id", "emoji_package_id", "pack_id", "key", "summary")
                                 if k in data})
    # The two file-transfer variants are media with their own type, and are named in ONE_BOT_TYPES.
    # Both spellings are accepted here: `normalize` already aliases the old one, but a caller that builds an
    # Element by hand should not have to know which name is canonical.
    if etype in ("flashtransfer", "flash_file", "onlinefile"):
        return Element(etype, _media_in(data))
    if etype == "contact":
        return Element("contact", {"contact_type": str(data.get("type", "qq")), "id": str(data.get("id", ""))})
    if etype == "location":
        return Element(
            "location",
            {
                # 标准字段是 lat/lon；lng/longitude 是常见别名。缺省给 None 而不是 0：
                # 0 是一个合法坐标，会被 codec 当成"有坐标"去拼卡片，结果定位到 (0,0)。
                "lat": data.get("lat", data.get("latitude")),
                "lon": data.get("lon", data.get("lng", data.get("longitude"))),
                "title": data.get("title", ""),
                "content": data.get("content", ""),
            },
        )
    if etype == "music":
        mapped = {"platform": str(data.get("type", "custom"))}
        for key in ("id", "url", "audio", "title", "image", "content"):
            if data.get(key) is not None:
                mapped[key] = data[key]
        return Element("music", mapped)
    if etype == "miniapp":
        return Element("miniapp", {"data": data.get("data", "")})
    if etype == "mface":
        return Element(
            "mface",
            {
                "emoji_id": str(data.get("emoji_id", "")),
                "emoji_package_id": data.get("emoji_package_id", 0),
                "key": str(data.get("key", "")),
                "summary": str(data.get("summary", "")),
            },
        )
    if etype == "share":
        return Element(
            "share",
            {
                "url": str(data.get("url", "")),
                "title": str(data.get("title", "")),
                "content": str(data.get("content", "")),
                "image": str(data.get("image", "")),
            },
        )
    if etype == "node":
        return Element("node", dict(data))
    if etype == "shake":
        return Element("shake", {})
    if etype == "anonymous":
        return Element("anonymous", dict(data))
    return Element("unknown", {"original_type": etype, "data": data})


def _media_in(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("file", "url", "name", "file_id", "file_size", "path"):
        if data.get(key) is not None:
            out["file_id" if key == "file" else key] = data[key]
    # The identity fields have to survive this direction too. `to_onebot` now writes them onto the
    # segment, and a message read back out of the cache is parsed here -- a whitelist that dropped
    # them again would put `element_id` back out of reach for exactly the download that needs it.
    for key in _MEDIA_IDENTITY_KEYS:
        value = data.get(key)
        if value is not None and value != "":
            out[key] = str(value)
    # 图片子类型必须原样带过这一层。QQ 用 picSubType 区分"图片"与"表情"，宿主
    # 的 prepareImage 读不到就按 NORMAL(0) 发——收藏表情因此变成一张普通图片，
    # 动图也不再被当表情渲染。OneBot 客户端写 `sub_type`，WebUI 上传表单写
    # `pic_sub_type`，这里统一收敛成 `sub_type`（to_onebot 也是这个名字）。
    # 以前这份白名单只有 6 个键，两个名字一起被丢在了纯 Python 层。
    sub_type = data.get("sub_type", data.get("pic_sub_type"))
    if sub_type is not None:
        try:
            out["sub_type"] = int(sub_type)
        except (TypeError, ValueError):
            raise ValueError(f"sub_type must be an integer, got {sub_type!r}") from None
    # Animated emoji need the client-provided summary as well as the subtype:
    # QQ treats sub_type=1 plus summary "[动画表情]" as a market/sticker image
    # and renders it differently from a normal picture.
    if data.get("summary") is not None:
        out["summary"] = str(data["summary"])
    # Video metadata is accepted from clients that already probed/captured
    # the media.  Keeping it here lets the signature uploader honour a
    # caller-supplied cover and dimensions instead of discarding them.
    for key in ("duration", "width", "height", "thumb", "sha1"):
        if data.get(key) is not None:
            out[key] = data[key]
    return out


# ------------------------------------------------------------------------- text


def to_cq_string(elements: Iterable[Element]) -> str:
    """Best-effort CQ-ish rendering for ``raw_message`` / logs."""
    parts: list[str] = []
    for element in elements:
        if element.type == "text":
            parts.append(_escape(str(element.data.get("text", ""))))
        elif element.type == "at":
            qq = element.data.get("user_id", "all")
            parts.append(f"[CQ:at,qq={qq}]")
        elif element.type == "face":
            parts.append(f"[CQ:face,id={element.data.get('id', 0)}]")
        elif element.type == "mface":
            # 商城表情的**结构化**形态是 `image` 段（见 `to_onebot`），这里只负责可读文本。
            #
            # `raw_message` / WebUI 预览都走这条路径，写成 `[CQ:image,file=68-68e6...gif,
            # url=https://gxh.vip.qq.com/...]` 会变成一长串没人读的地址；而参考实现那个
            # `faceName`（`[委屈]`）恰好就是表情的名字，正好用来标出"这是一张动画表情"。
            # 客户端要的是 `message` 数组里的字段，不受这里影响。
            face_name = str(element.data.get("summary") or "").strip()
            # QQ 的表情名自带方括号（`[委屈]`）；再套一层会变成 `[动画表情:[委屈]]`，
            # 方括号嵌套容易让按括号扫描的调用方读错，所以剥掉外层那一对。
            if len(face_name) > 1 and face_name.startswith("[") and face_name.endswith("]"):
                face_name = face_name[1:-1].strip()
            parts.append(f"[动画表情:{_escape(face_name)}]" if face_name else "[动画表情]")
        elif element.type in ("image", "record", "video", "file"):
            # Render the segment, not the raw element.
            #
            # The reference implementation builds `raw_message` from the very segments it publishes
            # (`validSegments.map(encodeCQCode)`), so `file` there is the identity and the address
            # arrives as its own `url` attribute. Reading `element.data` here instead put the URL
            # into `file` and dropped every other field -- and once `file` went back to being the
            # `fileUuid`, that left `raw_message` with no address at all.
            parts.append(_cq_segment(to_onebot(element)))
        elif element.type == "forward":
            # OneBot v11 has a CQ form for a merged forward. Emitting it keeps `raw_message`
            # readable and round-trippable; the previous fallback collapsed a whole chat record
            # into an opaque `[QSICK:forward]` with no ID.
            parts.append(f"[CQ:forward,id={_cq_param(element.data.get('res_id', ''))}]")
        elif element.type == "markdown":
            # Same shape the reference implementation emits (`markdown` -> `{type:'markdown',data:{content}}`), so a
            # consumer that shows the card can read the text instead of an empty placeholder.
            parts.append(f"[CQ:markdown,content={_cq_param(element.data.get('content', ''))}]")
        elif element.type == "reply":
            parts.append(f"[CQ:reply,id={element.data.get('message_id', '')}]")
        elif element.type == "dice":
            parts.append(f"[CQ:dice,result={element.data.get('result', 0)}]")
        elif element.type == "rps":
            parts.append(f"[CQ:rps,result={element.data.get('result', 0)}]")
        elif element.type == "contact":
            parts.append(f"[CQ:contact,type={element.data.get('contact_type', 'qq')},id={element.data.get('id', '')}]")
        elif element.type == "location":
            parts.append(f"[CQ:location,lat={element.data.get('lat', 0)},lon={element.data.get('lon', 0)}]")
        elif element.type == "music":
            parts.append(f"[CQ:music,type={element.data.get('platform', 'custom')},id={element.data.get('id', '')}]")
        elif element.type in ("json", "xml"):
            # 卡片类元素（群在线文档、小程序、分享卡片）走参考实现的 `[CQ:json,data=…]` /
            # `[CQ:xml,data=…]` 形态。此前它们落到 else 变成 `[QSICK:json]`——`to_onebot` 一直是
            # 对的，但 `raw_message` 与只读 CQ 串的调用方拿到的是一句没有内容的占位符。
            #
            # 文档卡片的层级是 `data` → JSON 字符串 → `meta.news.{title,desc,jumpUrl}`；
            # CQ 形态只负责把它原样带出来（与参考实现一致），解析留给调用方。
            parts.append(_cq_segment(to_onebot(element)))
        elif element.type == "miniapp":
            parts.append("[CQ:miniapp]")
        elif element.type in ("flashtransfer", "flash_file", "onlinefile"):
            # 与参考实现的 `encodeCQCode` 对齐：段名就是 CQ 标签，data 的每个字段一个属性。
            # 此前发的是 `[QSICK:flashtransfer,…]` / `[QSICK:onlinefile,…]`——只有 QSICK 自己认得，
            # 按参考实现段名写的调用方在 `raw_message` 里会看到一条无法识别的标签。
            parts.append(_cq_segment(to_onebot(element)))
        elif element.type == "unknown":
            parts.append(f"[QSICK:unknown,type={element.data.get('original_type', '?')}]")
        else:
            parts.append(f"[QSICK:{element.type}]")
    return "".join(parts)


def _cq_segment(segment: dict[str, Any]) -> str:
    """One OneBot segment -> a CQ code, with all of its ``data`` fields in order.

    Mirrors the reference implementation's ``encodeCQCode``: it walks every key the segment carries, so ``file`` keeps
    its identity while ``url`` / ``file_size`` / ``duration`` arrive as attributes instead of being
    folded into one value.
    """
    tag = str(segment.get("type") or "")
    data = segment.get("data") if isinstance(segment.get("data"), dict) else {}
    rendered = "".join(f",{name}={_cq_param(value)}" for name, value in data.items()
                       if value is not None)
    return f"[CQ:{tag}{rendered}]"


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("[", "&#91;").replace("]", "&#93;")


def _cq_param(value: Any) -> str:
    """Escape a CQ attribute value.

    A CQ attribute ends at `,` or `]`, so both need escaping inside a value; `_escape` only
    handles brackets and the ampersand because it renders plain text, not attributes.
    Comma escaping matches the reference implementation's `CQCodeEscape`, so the same content parses back the same way.
    """
    return _escape(str(value if value is not None else "")).replace(",", "&#44;")


def preview(elements: Iterable[Element], limit: int = 120) -> str:
    text = to_cq_string(elements)
    return text if len(text) <= limit else text[: limit - 1] + "…"
