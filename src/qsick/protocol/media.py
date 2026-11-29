"""Turn reference-only media into something a consumer can actually fetch.

Order of preference:

1. the payload's own URL builder (it knows the current appid/route),
2. an rkey-signed image URL (the one case the core can build on its own),
3. nothing — the segment still carries ``file_id`` so a later call can retry.
"""

from __future__ import annotations

from typing import Any

from ..log import get_logger
from ..transport.base import Transport
from .elements import Element
from .rkey import RKeyManager

log = get_logger("Protocol.Media")

IMAGE_HOST = "https://gchat.qpic.cn"
APPID_PRIVATE = "1406"
APPID_GROUP = "1407"


class MediaResolver:
    def __init__(self, transport: Transport, rkey: RKeyManager) -> None:
        self._transport = transport
        self._rkey = rkey

    async def url_for(self, element: Element, *, scope: str = "group", account: str = "",
                      peer: Any = None) -> str | None:
        """A URL this element's content can be fetched from, or None.

        `peer` is the conversation the message belongs to (a group number or a user number). It is
        required for the kinds whose URL comes from a command that has to name the chat -- voice is
        the case that forced it: its address comes from NTV2 rich media (`media.url` ->
        OIDB 0x126E_200 / 0x126D_200), which cannot be asked without knowing where the message is.
        """
        # 1. payload-side builder
        payload_url = await self._payload_url(element, scope, peer, account)
        if payload_url:
            return payload_url
        # 2. image URL from rkey
        if element.type == "image":
            return await self._image_url(element, scope, account)
        return None

    async def _payload_url(self, element: Element, scope: str, peer: Any = None,
                           account: str = "") -> str | None:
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
        file_id = element.data.get("file_id") or element.data.get("file")
        if not file_id:
            return None
        appid = str(element.data.get("appid") or (APPID_GROUP if scope == "group" else APPID_PRIVATE))
        rkey = await self._rkey.get("group" if scope == "group" else "private", account)
        if not rkey:
            log.debug("image has no rkey yet; leaving file_id", file_id=str(file_id)[:16])
            return None
        return f"{IMAGE_HOST}/download?appid={appid}&fileid={file_id}&rkey={rkey}"
