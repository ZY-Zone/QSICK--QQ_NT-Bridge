"""Signature-side ``media.download`` for cached message elements.

The raw protocol message carries no native element handle, so inbound media
elements receive ``sig:<index>`` identities.  This module resolves such an
element (or a descriptor copied by the OneBot action when the bounded engine
cache has already evicted the message), obtains a fresh download URL through
the existing signature ``rkey`` / ``media.url`` / file OIDB operations, and
streams the bytes to a local path.
"""

from __future__ import annotations

import asyncio
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from qsick.protocol.elements import image_identity
from qsick.protocol.media import APPID_GROUP, APPID_PRIVATE, IMAGE_HOST

from .errors import MessageSendError

DOWNLOADABLE = frozenset({"file", "image", "record", "video"})
MAX_MEDIA_DOWNLOAD_BYTES = 1024 * 1024 * 1024
DOWNLOAD_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_MD5_HEX = re.compile(r"^[0-9a-fA-F]{32}$")


def _positive_int(value: Any, label: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise MessageSendError(f"{label} must be an integer") from exc
    if number <= 0:
        raise MessageSendError(f"{label} must be positive")
    return number


def _synthetic_index(element_id: str) -> int | None:
    if not element_id.startswith("sig:"):
        return None
    try:
        index = int(element_id[4:])
    except ValueError:
        return None
    return index if index >= 0 else None


class SignatureMediaDownloader:
    def __init__(
        self,
        messages: Any,
        directory: Any,
        *,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._messages = messages
        self._directory = directory
        self.http_transport = http_transport

    # ------------------------------------------------------------ element
    @staticmethod
    def _chat(params: Mapping[str, Any]) -> tuple[str, int] | None:
        chat = params.get("chat")
        if not isinstance(chat, Mapping):
            return None
        chat_type = str(chat.get("type") or "")
        if chat_type not in ("group", "private"):
            raise MessageSendError("media.download chat.type must be group or private")
        return chat_type, _positive_int(chat.get("id"), "media.download chat.id")

    @staticmethod
    def _find_element(
        elements: list[dict[str, Any]], element_id: str
    ) -> dict[str, Any] | None:
        if not element_id:
            return None
        index = _synthetic_index(element_id)
        if index is not None:
            return elements[index] if 0 <= index < len(elements) else None
        for item in elements:
            data = item.get("data")
            if isinstance(data, Mapping) and str(
                data.get("element_id") or ""
            ) == element_id:
                return item
        return None

    def _resolve_element(
        self, params: Mapping[str, Any]
    ) -> tuple[dict[str, Any], str, int]:
        message_id = params.get("message_id")
        element_id = str(params.get("element_id") or "").strip()
        requested_chat = self._chat(params)
        record = None
        if message_id not in (None, ""):
            try:
                record = self._messages.get(int(message_id))
            except (TypeError, ValueError) as exc:
                raise MessageSendError(
                    "media.download message_id must be an integer"
                ) from exc

        element: dict[str, Any] | None = None
        chat_type = requested_chat[0] if requested_chat else ""
        chat_id = requested_chat[1] if requested_chat else 0
        if record is not None:
            record_chat = (record.chat_type, int(record.chat_id))
            if requested_chat and requested_chat != record_chat:
                raise MessageSendError(
                    "media.download chat does not match the cached message"
                )
            chat_type, chat_id = record_chat
            element = self._find_element(record.elements, element_id)

        if element is None:
            descriptor = params.get("element")
            if isinstance(descriptor, Mapping):
                element_type = str(descriptor.get("type") or "")
                element_data = descriptor.get("data")
                if element_type in DOWNLOADABLE and isinstance(
                    element_data, Mapping
                ):
                    element = {
                        "type": element_type,
                        "data": dict(element_data),
                    }
        if element is None:
            if element_id:
                raise MessageSendError(
                    "media.download element is not available in the signature cache"
                )
            raise MessageSendError(
                "media.download requires a cached element or element_id"
            )
        if not chat_type or chat_id <= 0:
            raise MessageSendError(
                "media.download requires chat when the message is not cached"
            )
        element_type = str(element.get("type") or "")
        if element_type not in DOWNLOADABLE:
            raise MessageSendError(
                f"media.download cannot download element type {element_type!r}"
            )
        return element, chat_type, chat_id

    # --------------------------------------------------------------- URLs
    async def _rkeys(self, client: Any) -> dict[int, str]:
        """Fetch download rkeys, returning type -> token."""

        try:
            result = await self._directory.send(client, "rkey", {})
        except MessageSendError:
            return {}
        tokens: dict[int, str] = {}
        for entry in result.get("rkeys") or []:
            if not isinstance(entry, Mapping):
                continue
            try:
                key_type = int(entry.get("type") or 0)
            except (TypeError, ValueError):
                continue
            token = str(entry.get("rkey") or "").strip()
            for prefix in ("&rkey=", "rkey=", "&", "?"):
                if token.startswith(prefix):
                    token = token[len(prefix):]
            if key_type and token:
                tokens[key_type] = token
        return tokens

    async def _image_url(
        self,
        client: Any,
        data: Mapping[str, Any],
        chat_type: str,
    ) -> str:
        stored = str(data.get("url") or data.get("download_url") or "").strip()
        identity = image_identity(stored)
        appid = identity[0] if identity else ""
        file_id = identity[1] if identity else ""
        if not file_id:
            file_id = str(
                data.get("file_id") or data.get("file") or ""
            ).strip()
        if not appid:
            appid = str(
                data.get("appid")
                or (APPID_GROUP if chat_type == "group" else APPID_PRIVATE)
            )
        if file_id and _MD5_HEX.match(file_id):
            return f"{IMAGE_HOST}/gchatpic_new/0/0-0-{file_id.upper()}/0"
        if appid and file_id:
            tokens = await self._rkeys(client)
            scope_type = 20 if appid == APPID_GROUP else 10
            token = tokens.get(scope_type) or tokens.get(2)
            if token:
                return (
                    f"{IMAGE_HOST}/download?appid={appid}&fileid={file_id}"
                    f"&rkey={token}&spec=0"
                )
            if stored:
                return stored
        md5 = str(data.get("md5") or "").strip()
        if md5 and _MD5_HEX.match(md5):
            return f"{IMAGE_HOST}/gchatpic_new/0/0-0-{md5.upper()}/0"
        if stored:
            return stored
        raise MessageSendError("image has no downloadable URL")

    async def resolve_image_url(self, client: Any, image: str) -> str:
        """Resolve an OCR/action image handle to an http(s) URL.

        The public OneBot action accepts an http(s) URL or an image file_id
        from the bounded signature message cache.  Cached image elements are
        searched newest first; a bare
        MD5 falls back to QQ's public gchatpic URL pattern.  Local files are
        deliberately not read or uploaded by this method.
        """

        value = str(image or "").strip()
        if not value:
            raise MessageSendError("image must not be empty")
        if value.startswith(("http://", "https://")):
            return value
        for record in reversed(tuple(self._messages.records.values())):
            elements = getattr(record, "elements", None)
            if not isinstance(elements, list):
                continue
            for item in elements:
                if not isinstance(item, Mapping):
                    continue
                if str(item.get("type") or "") != "image":
                    continue
                data = item.get("data")
                if not isinstance(data, Mapping):
                    continue
                candidates = {
                    str(data.get(key) or "").strip()
                    for key in ("file_id", "file", "md5", "file_name")
                }
                if value in candidates:
                    return await self._image_url(
                        client, data, str(record.chat_type)
                    )
        if _MD5_HEX.match(value):
            return await self._image_url(client, {"md5": value}, "group")
        raise MessageSendError(
            "ocr_image needs an http(s) image url or a cached image file_id; "
            "local-file OCR is not supported by the signature transport"
        )

    async def _ntv2_url(
        self,
        client: Any,
        data: Mapping[str, Any],
        chat_type: str,
        chat_id: int,
        kind: str,
    ) -> str:
        file_id = str(
            data.get("file_id") or data.get("file") or ""
        ).strip()
        fallback = str(data.get("url") or data.get("download_url") or "").strip()
        if not file_id:
            if fallback:
                return fallback
            raise MessageSendError(f"{kind} has no file_id")
        params: dict[str, Any] = {"kind": kind, "file_id": file_id}
        if chat_type == "group":
            params["group_id"] = chat_id
        else:
            params["user_id"] = chat_id
        try:
            result = await self._directory.send(client, "media.url", params)
        except MessageSendError:
            if fallback:
                return fallback
            raise
        url = str(result.get("url") or "").strip()
        if not url:
            if fallback:
                return fallback
            raise MessageSendError(f"{kind} did not resolve to a URL")
        return url

    async def _file_url(
        self,
        client: Any,
        data: Mapping[str, Any],
        chat_type: str,
        chat_id: int,
    ) -> str:
        file_id = str(
            data.get("file_id") or data.get("file") or ""
        ).strip()
        fallback = str(
            data.get("download_url") or data.get("url") or ""
        ).strip()
        if not file_id:
            if fallback:
                return fallback
            raise MessageSendError("file has no file_id")
        if chat_type == "group":
            params = {
                "group_id": chat_id,
                "file_id": file_id,
                "file_name": str(data.get("file_name") or data.get("name") or ""),
            }
            op = "group.file.download"
        else:
            params = {
                "user_id": chat_id,
                "file_id": file_id,
                "file_hash": str(
                    data.get("file_10m_md5") or data.get("md5") or ""
                ),
            }
            op = "private.file.download_url"
        try:
            result = await self._directory.send(client, op, params)
        except MessageSendError:
            if fallback:
                return fallback
            raise
        url = str(result.get("url") or "").strip()
        if not url:
            if fallback:
                return fallback
            raise MessageSendError("file did not resolve to a URL")
        return url

    async def _url(
        self,
        client: Any,
        element: Mapping[str, Any],
        chat_type: str,
        chat_id: int,
    ) -> str:
        data = element.get("data")
        data = data if isinstance(data, Mapping) else {}
        element_type = str(element.get("type") or "")
        if element_type == "image":
            return await self._image_url(client, data, chat_type)
        if element_type in ("record", "video"):
            return await self._ntv2_url(
                client, data, chat_type, chat_id, element_type
            )
        if element_type == "file":
            return await self._file_url(client, data, chat_type, chat_id)
        raise MessageSendError(
            f"media.download cannot resolve element type {element_type!r}"
        )

    # ---------------------------------------------------------- download
    @staticmethod
    def _default_path(
        requested: str, url: str, file_name: str
    ) -> tuple[Path, bool]:
        if requested:
            if "\x00" in requested:
                raise MessageSendError("media.download file_path contains NUL")
            return Path(requested).expanduser(), False
        suffix = ""
        for name in (file_name, Path(urlsplit(url).path).name):
            if name:
                suffix = Path(name).suffix
                if suffix:
                    break
        if not suffix or len(suffix) > 12 or "\x00" in suffix:
            suffix = ".bin"
        handle = tempfile.NamedTemporaryFile(
            prefix="qsick-media-", suffix=suffix, delete=False
        )
        handle.close()
        return Path(handle.name), True

    async def _download(self, url: str, path: Path, *, temporary: bool) -> int:
        if not url.startswith(("http://", "https://")):
            if temporary:
                path.unlink(missing_ok=True)
            raise MessageSendError("media download URL must be http(s)")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            if temporary:
                path.unlink(missing_ok=True)
            raise MessageSendError(
                f"cannot create media download directory: {exc}"
            ) from exc
        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(300.0, connect=10.0),
            "follow_redirects": True,
            "trust_env": False,
        }
        if self.http_transport is not None:
            client_kwargs["transport"] = self.http_transport
        size = 0
        try:
            async with httpx.AsyncClient(**client_kwargs) as http:
                async with http.stream(
                    "GET",
                    url,
                    headers={"User-Agent": DOWNLOAD_USER_AGENT},
                ) as response:
                    response.raise_for_status()
                    declared = int(response.headers.get("content-length") or 0)
                    if declared < 0 or declared > MAX_MEDIA_DOWNLOAD_BYTES:
                        raise MessageSendError(
                            "media download is larger than the limit"
                        )
                    with path.open("wb") as output:
                        async for chunk in response.aiter_bytes(1024 * 1024):
                            size += len(chunk)
                            if size > MAX_MEDIA_DOWNLOAD_BYTES:
                                raise MessageSendError(
                                    "media download is larger than the limit"
                                )
                            output.write(chunk)
                    if not size:
                        raise MessageSendError("media download was empty")
                    if declared and size != declared:
                        raise MessageSendError(
                            "media download was incomplete"
                        )
            return size
        except Exception:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    async def download(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise MessageSendError("media.download parameters must be an object")
        element, chat_type, chat_id = self._resolve_element(params)
        url = await self._url(client, element, chat_type, chat_id)
        data = element.get("data")
        data = data if isinstance(data, Mapping) else {}
        file_name = str(data.get("file_name") or data.get("name") or "")
        file_path, temporary = self._default_path(
            str(params.get("file_path") or ""), url, file_name
        )
        try:
            size = await self._download(url, file_path, temporary=temporary)
        except MessageSendError:
            raise
        except (httpx.HTTPError, OSError) as exc:
            raise MessageSendError(
                f"media download failed: {type(exc).__name__}: {exc}"
            ) from exc
        return {"file_path": str(file_path), "file_size": int(size)}


__all__ = ["SignatureMediaDownloader", "DOWNLOADABLE"]
