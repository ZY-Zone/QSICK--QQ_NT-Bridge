"""按标识符解析媒体地址（动作层共用）。

`media_info` 走载荷的 `media.url`，而那个 op **只实现了语音**——图片、文件、闪传都会
得到一句 `media.url handles voice only`。所以这三个种类的「只给 file/file_id」路径
以前是必然失败的，即使取址逻辑本身早就写好了（事件路径一直在用）。

这里把事件路径那套搬过来：先跨库反查会话，再用 `ctx.media`（MediaResolver）取址。
反查不到就明确说缺什么，不猜。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import media_lookup
from qsick.protocol.elements import Element


async def resolve_identifier(ctx: Any, kind: str, identifier: str, *,
                             chat_type: str = "", chat_id: Any = None) -> dict[str, Any]:
    """把 ``file``/``file_id`` 解析成一个可取址的结果。

    返回 ``{"url", "file_id", "kind", "chat_type", "chat_id", "element_id", "message_id",
    "note"}``；解析不出来抛 :class:`LookupError`（调用方转成 ActionError）。
    """
    needle = str(identifier or "").strip()
    if not needle:
        raise LookupError("requires file/file_id")

    scope = str(chat_type or "").strip()
    peer = chat_id
    element: Element | None = None
    message_id: Any = None

    located = await media_lookup.find_media_element(ctx, needle)
    if located is not None:
        element = located["element"]
        message_id = located.get("message_id")
        if not scope:
            scope = str(located.get("chat_type") or "")
        if peer in (None, "", 0, "0"):
            peer = located.get("chat_id")

    if element is None:
        # 缓存里没有这条媒体：仍然可以试，但必须知道它是哪个会话的——图片要按 appid
        # 选 rkey，文件要按群/私聊走不同命令。
        if not scope:
            raise LookupError(
                f"cannot resolve {kind} URL from the identifier alone: it is not in the message "
                "cache, so pass chat_type and chat_id (or message_id + element_id) as well")
        element = Element(type=kind, data={"file_id": needle})

    if scope not in ("group", "private"):
        raise LookupError(f"unknown chat type {scope!r}; expected group or private")

    resolver = getattr(ctx, "media", None)
    if resolver is None:
        raise LookupError("no media resolver is available in this context")

    url = await resolver.url_for(element, scope=scope, account=str(getattr(ctx, "account", "") or ""),
                                 peer=peer)
    if not url:
        raise LookupError(
            f"the {kind} element was found but no URL could be built for it "
            f"(scope={scope}, chat_id={peer})")

    return {
        "url": url,
        "file_id": str((getattr(element, "data", {}) or {}).get("file_id")
                       or (getattr(element, "data", {}) or {}).get("file") or needle),
        "kind": kind,
        "chat_type": scope,
        "chat_id": peer,
        "element_id": str((getattr(element, "data", {}) or {}).get("element_id") or ""),
        "message_id": message_id,
        "note": "remote URL only; no local element was downloaded",
    }
