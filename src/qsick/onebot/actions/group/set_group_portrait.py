"""设置群头像."""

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


class SetGroupPortraitAction(base.Action):
    async def run(self, ctx: base.ActionContext, group_id: Any = None, **params: Any) -> Any:
        if group_id in (None, ""):
            raise ActionError("set_group_portrait: group_id is required", models.BAD_REQUEST)
        reference = next((params[key] for key in ("file_path", "file", "image_uri", "uri")
                          if params.get(key) is not None), None)
        if not reference:
            raise ActionError("set_group_portrait: file is required", models.BAD_REQUEST)
        try:
            source = await asyncio.to_thread(resolve_upload_source, reference)
        except (OSError, ValueError) as exc:
            if _is_plain_path(reference):
                return await base.call(ctx, "set_group_portrait",
                                       {**params, "group_id": group_id, "file_path": str(reference)},
                                       self.name or "set_group_portrait")
            raise ActionError(f"set_group_portrait: {exc}", models.BAD_REQUEST) from exc
        payload = {**params, "group_id": group_id, "file_path": str(source.path)}
        payload.pop("file", None)
        payload.pop("uri", None)
        payload.pop("image_uri", None)
        result = await base.call(ctx, "set_group_portrait", payload, self.name or "set_group_portrait")
        if result.get("ok"):
            source.cleanup()
        return result
