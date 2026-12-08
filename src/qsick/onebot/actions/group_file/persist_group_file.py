"""Persist a group file (OIDB 0x6d9_0).

Acidify/Yogurt implements this through OIDB 0x6d9 sub-command 0 with
`{1: group_uin, 3: 102, 4: file_id}` inside request field 1.  The operation has
no output; this action returns `{}` only after the OIDB result is zero.
"""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.onebot.actions.base import Action, ActionError, call
from qsick.protocol import pb


class PersistGroupFileAction(Action):
    async def run(self, ctx: Any, group_id: Any = None, file_id: Any = None, **_: Any) -> Any:
        try:
            group = int(group_id)
        except (TypeError, ValueError):
            raise ActionError("persist_group_file: group_id must be a positive integer",
                              models.BAD_REQUEST) from None
        if group <= 0:
            raise ActionError("persist_group_file: group_id must be a positive integer",
                              models.BAD_REQUEST)
        file = str(file_id or "").strip()
        if not file:
            raise ActionError("persist_group_file: file_id is required", models.BAD_REQUEST)

        # Oidb0x6D9Req?1.persistBody = {1 groupUin, 3 busiType=102, 4 fileId}
        persist = pb.message({
            1: pb.varint_field(1, group),
            3: pb.varint_field(3, 102),
            4: pb.string_field(4, file),
        })
        body = pb.message_field(1, persist)
        result = await call(ctx, "oidb.call", {
            "command": 0x6D9,
            "sub_command": 0,
            "body_hex": body.hex(),
            "reserved": 1,
        }, "persist group file")
        error = int(result.get("error_code") or 0)
        if error:
            raise ActionError(
                f"persist_group_file failed: OIDB error_code={error} "
                f"{result.get('error_message') or ''}".strip(), models.UPSTREAM)
        return {}
