"""获取图片 (OneBot v11).

The standard returns a local file path. QSICK asks the host to download the
element, which confirms through QQ's own completion event; when the caller only
supplies a bare file identifier there is no element to download, so the response
falls back to a URL instead of a fabricated path.

那一步以前是调载荷的 `media.url`，而它只实现语音，于是"只给 file_id"必然失败
（`media.url handles voice only`）。图片的取址逻辑事件路径一直在用（按 appid/fileid
重铸 rkey），现在这里也走同一条：先跨库反查会话，再本地取址。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, ActionError, call
from qsick.onebot.actions.media_descriptor import cached_media_descriptor
from qsick.onebot.actions.media_resolve import resolve_identifier
from qsick.onebot.media_fetch import download_target

WHERE = "get image"
KIND = "image"


async def _handle(
    ctx: Any,
    file: str = "",
    file_id: str = "",
    message_id: Any = None,
    element_id: str = "",
    chat_type: str = "",
    chat_id: Any = None,
    **_: Any,
) -> dict[str, Any]:
    identifier = str(file_id or file or "").strip()
    if message_id not in (None, "") and element_id and chat_type in ("group", "private") and chat_id not in (None, ""):
        try:
            payload = {
                "message_id": str(message_id),
                "element_id": element_id,
                "chat": {"type": chat_type, "id": str(chat_id)},
                # 同 get_record：注入端要求非空路径，空串会被拒绝。
                "file_path": download_target("image-"),
            }
            descriptor = cached_media_descriptor(
                ctx, message_id, element_id
            )
            if descriptor is not None:
                payload["element"] = descriptor
            data = await call(ctx, "media.download", payload, WHERE)
            return {"file": data["file_path"], "file_path": data["file_path"], "file_size": data.get("file_size", 0)}
        except ActionError:
            # A failed download is reported honestly: no invented local path.
            raise
    if not identifier:
        raise ActionError(f"{WHERE}: requires file/file_id, or message_id+element_id+chat")
    try:
        return await resolve_identifier(ctx, KIND, identifier,
                                        chat_type=chat_type, chat_id=chat_id)
    except LookupError as exc:
        raise ActionError(f"{WHERE}: {exc}") from exc


class GetImageAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
