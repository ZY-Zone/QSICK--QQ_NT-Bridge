"""Turn reference-only media into something a consumer can actually fetch.

Order of preference:

1. an image URL re-signed with a fresh rkey, or a market face's public GIF (both built locally),
2. the payload's own URL builder (it knows the current appid/route — voice is its only kind),
3. nothing — the segment still carries ``file_id`` so a later call can retry.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from ..log import get_logger
from ..transport.base import Transport
from .elements import Element, image_identity, mface_url
from .rkey import RKeyManager

log = get_logger("Protocol.Media")

IMAGE_HOST = "https://gchat.qpic.cn"
#: 事件路径上取文件地址的预算（秒）。与参考实现的 `getFileUrl(..., 1500)` 同量级：
#: 这是一条消息的派发路径，不能为了一张文件的链接把后面所有消息堵住。
FILE_URL_EVENT_BUDGET = 1.5

APPID_PRIVATE = "1406"
APPID_GROUP = "1407"

_MD5_HEX = re.compile(r"^[0-9a-fA-F]{32}$")


class MediaResolver:
    def __init__(self, transport: Transport, rkey: RKeyManager) -> None:
        self._transport = transport
        self._rkey = rkey

    async def url_for(self, element: Element, *, scope: str = "group", account: str = "",
                      peer: Any = None, message_id: Any = None) -> str | None:
        """A URL this element's content can be fetched from, or None.

        `peer` is the conversation the message belongs to (a group number or a user number). It is
        required for the kinds whose URL comes from a command that has to name the chat -- voice and
        video are the cases that forced it: their addresses come from NTV2 rich media
        (`media.url` -> OIDB 0x126E_200 / 0x126D_200, or `getVideoPlayUrlV2`).

        `message_id` is needed for video as well: `getVideoPlayUrlV2(peer, msgId, elementId, ...)`
        cannot identify the element without it.
        """
        # 图片和商城表情不走载荷。
        #
        # 载荷那侧的 `media.url` 只为语音和视频实现：传别的种类一律回 UNSUPPORTED（
        # `headless_actions.cjs` 里 `if (kind !== 'record' && kind !== 'video')`）。所以对图片问它必输，代价是每条
        # 图片消息多一次注定失败的 IPC 往返 —— 日志里那行 `media.url rejected kind=image`
        # 就是这么来的。这两类的地址本地就能拼，直接拼。
        if element.type == "image":
            return await self._image_url(element, scope, account)
        if element.type == "mface":
            # 表情包的 GIF 是公开 CDN，与 `to_onebot` 用同一个构造函数，不会给出两个地址。
            return mface_url(str(element.data.get("emoji_id") or "")) or None
        if element.type == "file":
            return await self._file_url(element, scope, peer, account)
        payload_url = await self._payload_url(element, scope, peer, account,
                                              message_id=message_id)
        return payload_url or None

    async def _payload_url(self, element: Element, scope: str, peer: Any = None,
                           account: str = "", *, message_id: Any = None) -> str | None:
        params: dict[str, Any] = {
            "kind": element.type,
            "scope": scope,
            "file_id": element.data.get("file_id") or element.data.get("file") or "",
        }
        # The account this media belongs to.
        #
        # `actions.base.call` stamps `account` onto every transport request it makes; this resolver
        # calls the transport directly and so has to carry it itself. Without it, two logged-in
        # sessions refuse the request -- measured: `media.url rejected: the request does not say
        # which account should execute it, and several sessions are running`. Pictures survived that
        # because they have a second route (the rkey builder); voice has only this one, so the whole
        # URL was silently absent from the event.
        if str(account or "").strip():
            params["account"] = str(account).strip()
        # The chat the message belongs to. Only sent when known: an empty group_id would be read as
        # "group 0" rather than "no group".
        if peer not in (None, "", 0, "0"):
            params["group_id" if scope == "group" else "user_id"] = peer
        for key in ("file_name", "name", "file_size", "element_id", "msg_id", "file_set_id"):
            if element.data.get(key) is not None:
                params[key] = element.data[key]
        if message_id not in (None, "", 0, "0"):
            params["message_id"] = str(message_id)
        try:
            result = await self._transport.send("media.url", params)
        except Exception as exc:  # transport may be mid-reconnect
            log.trace("media.url failed", kind=element.type, error=str(exc))
            return None
        if not result.ok:
            log.trace("media.url rejected", kind=element.type, reason=result.message)
            return None
        url = result.data.get("url") if isinstance(result.data, dict) else None
        return str(url) if url else None

    async def _image_url(self, element: Element, scope: str, account: str = "") -> str | None:
        appid, file_id = self._image_target(element, scope)
        stored = str(element.data.get("url") or "")
        if appid and file_id and _MD5_HEX.match(file_id):
            # `fileid` 本身是 md5（32 位 hex）时，`/download` **一律** 400——同一枚新取的
            # rkey 配上带 `spec=0` 的地址也一样。这类图片只能走 md5 直链。
            #
            # 实测矩阵（两枚 rkey × 有无 spec=0 都试过）：
            #   fileid=Eh…（NTV2） /download+spec=0 -> 200，字节与 file_size 一致
            #   fileid=<md5>      /download+spec=0 -> 400
            #   fileid=<md5>      gchatpic_new     -> 命中时 200，未命中 404（CDN 侧已无此图）
            # 所以 md5 形态不是"不可用"，而是"要换一条路"。
            return f"{IMAGE_HOST}/gchatpic_new/0/0-0-{file_id.upper()}/0"
        if appid and file_id:
            # 用哪个 rkey 由 appid 决定，不由当前消息落在哪个会话决定：一张从私聊转发进群的图片，
            # 地址仍写着 1406，拿群 rkey 去签它服务器会拒。
            key_scope = "group" if appid == APPID_GROUP else "private"
            rkey = await self._rkey.get(key_scope, account)
            if rkey:
                # `&spec=0` 不是可选项。实测同一枚 NTV2 fileid、同一枚新取的 group rkey：
                #   不带 spec  -> HTTP 400
                #   带  spec=0 -> HTTP 200，字节数与元素 file_size 完全一致
                # 参考实现拼的也是这个形状（`apis/file.ts:getImageUrlFromParsedUrl`）。
                # 少了它，所有重铸出来的图片地址都会 400——看起来像"图片过期"，
                # 其实是地址不完整。
                return f"{IMAGE_HOST}/download?appid={appid}&fileid={file_id}&rkey={rkey}&spec=0"
            if image_identity(stored) is not None:
                # Keep a freshly received NTV2 URL when a new rkey cannot be
                # minted (e.g. the signature transport's rkey call failed). A
                # stale token is still closer to the content than replacing
                # the URL with a legacy MD5 link that is often 404 for NTV2
                # file ids.
                log.debug(
                    "image has no fresh rkey; keeping the stored NTV2 url",
                    file_id=str(file_id)[:16],
                )
                return None
            log.debug("image has no rkey yet; trying the md5 route", file_id=str(file_id)[:16])
        # 没有 file_id（或没有 rkey 可用）时，md5 是最后的兜底：不需要 rkey。
        md5 = self._image_md5(element)
        if md5:
            return f"{IMAGE_HOST}/gchatpic_new/0/0-0-{md5}/0"
        return None

    @staticmethod
    def _image_target(element: Element, scope: str) -> tuple[str, str]:
        """重铸时该用的 appid 与 fileid。

        元素自带的地址是权威来源：它是服务器当初签发这张图片时给的 appid（1406 私聊 /
        1407 群），而 `fileid` 就是下载接口要的那个标识。两者与元素上的 `file_id` 实测一致
        （包括 md5 形态的 fileid 也是这样），所以先取地址里的值，再退回元素字段与 scope 默认值。
        """
        stored = str(element.data.get("url") or "")
        identity = image_identity(stored)
        if identity is not None:
            return identity
        appid = str(element.data.get("appid") or
                    (APPID_GROUP if scope == "group" else APPID_PRIVATE))
        file_id = str(element.data.get("file_id") or element.data.get("file") or "")
        return appid, file_id

    @staticmethod
    def _image_md5(element: Element) -> str:
        """这张图片的 md5（大写），没有就返回空串。"""
        for key in ("md5", "md5_hex", "file_md5"):
            value = str(element.data.get(key) or "").strip()
            if _MD5_HEX.match(value):
                return value.upper()
        file_id = str(element.data.get("file_id") or "").strip()
        return file_id.upper() if _MD5_HEX.match(file_id) else ""

    async def _file_url(self, element: Element, scope: str, peer: Any = None,
                        account: str = "") -> str | None:
        """文件的下载地址。

        参考实现在事件路径上就地取它（`api/msg.ts:fileElement` → `FileApi.getFileUrl` →
        OIDB 的 `GetGroupFileUrl` / `GetPrivateFileUrl`），失败就少一个 `url` 字段。照做，
        因为下游确实是拿事件里的 `url` 渲染链接的（下游适配器 的
        `_build_file_text_segment` 只拼文本，从不下载字节；没有 url 就没有"链接:"那一段）。

        **群走 OIDB 0x6D6_2，私聊走 OIDB 0xE37_1200**。两条都在事件路径上就地取，与参考实现
        `api/msg.ts:fileElement` 一致（它在事件里 await `FileApi.getFileUrl`，取不到就少一个
        url 字段）。私聊那条要的是元素的 `file10MMd5` 作为 `fileHash`——不是 `fileMd5`。

        成本：一次 OIDB 往返。实测群文件 536 ms（`/62bf9517-…` → `gzc-download.ftn.qq.com`
        直链，HTTP 200 / `application/zip` / 2738187 字节，与元素里的 `file_size` 一致）。
        文件消息远少于图片，这个延迟换一个能点的链接是划算的。
        """
        # 元素自带地址时先用它：免费且精确，只是实测这个字段从来没被填过。
        known = str(element.data.get("download_url") or "").strip()
        if known:
            return known
        file_id = str(element.data.get("file_id") or element.data.get("file") or "").strip()
        if not file_id:
            return None
        if peer in (None, "", 0, "0"):
            # 两条路线都要命名会话：群要 group_id，私聊要 user_id 才能解析出对方的 uid。
            return None
        file_name = str(element.data.get("file_name") or element.data.get("name") or "").strip()
        if scope == "group":
            op = "group.file.download"
            params: dict[str, Any] = {"group_id": peer, "file_id": file_id}
            if file_name:
                # 落盘时的文件名：带上它，下载下来的就是消息里显示的那个名字。
                params["file_name"] = file_name
        elif scope == "private":
            op = "private.file.download_url"
            # `fileHash` 要的是 `file10MMd5`，不是 `fileMd5`/`md5HexStr`。参考实现传给
            # `GetPrivateFileUrl` 的就是元素上的 `file10MMd5`（`api/msg.ts:184`），少了它服务端
            # 无法完成请求。元素没带时才退回 `md5`，聊胜于无。
            file_hash = str(element.data.get("file_10m_md5")
                            or element.data.get("md5") or "").strip()
            params = {"user_id": peer, "file_id": file_id}
            if file_hash:
                params["file_hash"] = file_hash
        else:
            return None
        if str(account or "").strip():
            params["account"] = str(account).strip()
        try:
            # 事件路径只给这么点预算：这是一条消息的派发路径，卡住的查询会把后面所有消息一起
            # 堵住。参考实现对同一个调用给的也是 1500 ms（`getFileUrl(..., 1500)`），取不到就
            # 少一个 url 字段——与它一致。真正想等的时候走动作 `get_private_file_url`，那条
            # 路径的预算由动作自己决定。
            result = await asyncio.wait_for(self._transport.send(op, params),
                                            timeout=FILE_URL_EVENT_BUDGET)
        except asyncio.TimeoutError:
            log.debug("file url gave up on the event path", kind=op)
            return None
        except Exception as exc:  # noqa: BLE001 - 取不到链接不是丢消息的理由
            log.trace("file url failed", kind=op, error=str(exc))
            return None
        if not result.ok:
            log.debug("file url rejected", kind=op, reason=result.message)
            return None
        url = result.data.get("url") if isinstance(result.data, dict) else None
        return str(url) if url else None
