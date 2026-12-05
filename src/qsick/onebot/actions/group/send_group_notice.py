"""群公告发布（Go-CQHTTP `_send_group_notice`）。"""

from __future__ import annotations

import asyncio
from typing import Any

from qsick.onebot import models
from qsick.onebot.registry import ActionError
from qsick.onebot.actions.base import Action, call
from qsick.onebot.upload_source import resolve_upload_source
from ._qun_web import send_group_notice


class SendGroupNoticeAction(Action):
    async def run(self, ctx: Any, group_id: Any = None, content: Any = "",
                  image: Any = "", pinned: Any = 0, type: Any = 1,
                  confirm_required: Any = 1, is_show_edit_card: Any = 0,
                  tip_window_type: Any = 0, **_: Any) -> Any:
        if group_id in (None, ""):
            raise ActionError("_send_group_notice: group_id is required", models.BAD_REQUEST)
        try:
            number = int(group_id)
        except (TypeError, ValueError):
            raise ActionError("_send_group_notice: group_id must be a positive integer",
                              models.BAD_REQUEST) from None
        if number <= 0:
            raise ActionError("_send_group_notice: group_id must be a positive integer",
                              models.BAD_REQUEST)
        pic_id = ""
        img_width = 0
        img_height = 0
        reference = str(image or "")
        if reference:
            try:
                source = await asyncio.to_thread(resolve_upload_source, reference)
                file_path = str(source.path)
            except (OSError, ValueError):
                # Let the injected process resolve a bare client-side path, as the file upload
                # actions do; HTTP/base64 references must still be materialised here.
                if "://" in reference:
                    raise ActionError(f"_send_group_notice: cannot read image {reference}",
                                      models.BAD_REQUEST) from None
                file_path = reference
                source = None
            uploaded = await call(ctx, "_upload_group_notice_image", {
                "group_id": number, "file_path": file_path,
            }, "_send_group_notice: image")
            if source is not None:
                source.cleanup()
            pic_id = str(uploaded.get("pic_id") or "")
            img_width = int(uploaded.get("width") or 0)
            img_height = int(uploaded.get("height") or 0)
            if not pic_id:
                raise ActionError("_send_group_notice: image upload returned no picture id",
                                  models.UPSTREAM)
        return await send_group_notice(
            ctx, number, str(content or ""),
            image=reference,
            pinned=int(pinned or 0),
            notice_type=int(type or 1),
            confirm_required=int(confirm_required if confirm_required is not None else 1),
            is_show_edit_card=int(is_show_edit_card or 0),
            tip_window_type=int(tip_window_type or 0),
            pic_id=pic_id,
            img_width=img_width,
            img_height=img_height,
        )
