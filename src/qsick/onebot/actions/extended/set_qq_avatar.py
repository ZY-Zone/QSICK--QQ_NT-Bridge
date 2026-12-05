"""设置 QQ 头像."""

from __future__ import annotations

import asyncio
from typing import Any

from qsick.onebot import models
from qsick.onebot.actions import base
from qsick.onebot.registry import ActionError
from qsick.onebot.upload_source import resolve_upload_source


def _is_plain_path(reference: Any) -> bool:
    value = str(reference or "")
    return bool(value) and "://" not in value


class SetQqAvatarAction(base.Action):
    async def run(self, ctx: base.ActionContext, **params: Any) -> Any:
        reference = next((params[key] for key in ("file_path", "file", "uri")
                          if params.get(key) is not None), None)
        if not reference:
            raise ActionError("set_qq_avatar: file is required", models.BAD_REQUEST)
        try:
            source = await asyncio.to_thread(resolve_upload_source, reference)
        except (OSError, ValueError) as exc:
            if _is_plain_path(reference):
                return await base.call(ctx, "set_qq_avatar",
                                       {**params, "file_path": str(reference)},
                                       self.name or "set_qq_avatar")
            raise ActionError(f"set_qq_avatar: {exc}", models.BAD_REQUEST) from exc
        payload = {**params, "file_path": str(source.path)}
        payload.pop("file", None)
        payload.pop("uri", None)
        result = await base.call(ctx, "set_qq_avatar", payload, self.name or "set_qq_avatar")
        if result.get("ok"):
            source.cleanup()
        return result
