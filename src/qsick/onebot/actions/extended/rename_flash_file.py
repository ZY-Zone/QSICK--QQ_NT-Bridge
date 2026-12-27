"""重命名闪传文件"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call


class RenameFlashFileAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        new_name = params.get("new_name")
        if new_name is None:
            new_name = params.get("name")
        if not isinstance(new_name, str) or not new_name:
            raise ActionError(
                "rename_flash_file: new_name is required",
                models.BAD_REQUEST,
            )
        payload = {
            "fileset_id": params["fileset_id"],
            "name": new_name,
        }
        if params.get("file_id"):
            payload["file_id"] = params["file_id"]
        await call(ctx, "flash.rename", payload, "flash rename")
        return None
