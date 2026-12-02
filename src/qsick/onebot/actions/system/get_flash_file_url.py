"""获取闪传下载地址.

以前调载荷的 `media.url`（`kind=flash_file`），而那个 op 只实现语音，于是恒定失败。闪传有
自己的两步链路，两步都是**内核服务方法**：

    getFileList({fileSetId, reqInfos:[...]})  ->  { rsp: { result, fileLists: [{fileList}] } }
    startFileTransferUrl(<file 对象>)          ->  { url }

注意第二步收的是**文件对象**，不是 fileset id——实测传字符串会一直挂着不返回。所以必须先把
文件列出来挑出那一条：只有一个文件时自动选中，多个时用 `file_name` / `file_index` 指定。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call

WHERE = "flash file url"


async def _handle(ctx: Any, file_set_id: str = "", file_name: str = "",
                  file_index: Any = None, **_: Any) -> dict[str, Any]:
    fileset = str(file_set_id or "").strip()
    if not fileset:
        raise ActionError(f"{WHERE}: requires file_set_id", models.BAD_REQUEST)
    payload: dict[str, Any] = {"file_set_id": fileset}
    if file_name not in (None, ""):
        payload["file_name"] = str(file_name)
    if file_index not in (None, ""):
        try:
            payload["file_index"] = int(file_index)
        except (TypeError, ValueError):
            raise ActionError(f"{WHERE}: file_index must be an integer", models.BAD_REQUEST) from None
    data = await call(ctx, "flash.file_url", payload, WHERE)
    return {
        "url": str(data.get("url") or ""),
        "file_set_id": str(data.get("file_set_id") or fileset),
        "file_name": str(data.get("file_name") or ""),
    }


class GetFlashFileUrlAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
