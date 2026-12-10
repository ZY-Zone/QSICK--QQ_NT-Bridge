"""获取私聊文件下载地址."""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


async def _handle(ctx: Any, user_id: int, file_id: str = "",
                  file_hash: str = "", is_self_send: bool = False,
                  **_: Any) -> dict[str, Any]:
    """Return the file's download URL.

    Two sources, in the order the payload tries them:

    1. the URL a received message element already carried (free and exact, but never observed
       populated on this build);
    2. OIDB 0xE37_**1200** -- the reference implementation's `DownloadPrivateFile`. The layout is known: the reference implementation's own
       proto file spells out every field number, and the request needs the element's
       `file10MMd5` as `fileHash` (`the reference implementation`). The old code asked
       0xE37_800, which never answers a download address, which is why this looked unmappable.

    `file_hash` therefore is `file10MMd5`, not `fileMd5`. Callers reading a cached segment should
    pass the segment's `file_10m_md5` field; without it the server cannot complete the request.
    """
    data = await call(ctx, "private.file.download_url", {
        "user_id": user_id,
        "file_id": file_id,
        "file_hash": file_hash,
        "is_self_send": bool(is_self_send),
    }, "private file url")
    return {
        "url": data.get("url", ""),
        "file_id": data.get("file_id", file_id),
        "via": data.get("via", ""),
    }


class GetPrivateFileUrlAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
