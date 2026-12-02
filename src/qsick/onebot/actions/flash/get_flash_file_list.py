"""获取闪传文件集里的文件列表.

`flash.list` 以前在载荷里根本不存在（恒定 `Unsupported operation`）。现在它和
`flash.file_url` 共用同一次 `getFileList`（内核服务，不是 OIDB），只是不调第二步取地址。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


class GetFlashFileListAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        fileset = str(params.get("file_set_id") or params.get("fileset_id") or "").strip()
        if not fileset:
            raise ActionError("get_flash_file_list: requires file_set_id", models.BAD_REQUEST)
        payload: dict[str, Any] = {"file_set_id": fileset}
        if params.get("count") not in (None, ""):
            payload["count"] = params["count"]
        data = await call(ctx, "flash.list", payload, "flash list")
        return {
            "file_set_id": str(data.get("file_set_id") or fileset),
            "files": data.get("files") or [],
            "count": data.get("count", 0),
        }
