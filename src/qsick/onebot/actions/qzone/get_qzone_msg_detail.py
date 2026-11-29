"""单条说说 + 评论（`get_qzone_msg_detail`）。形状同 NapCat 的 `QzoneDetailReturnSchema`。

与 `get_qzone_msg_list` 同一个判断：这里**没有** `snowluma` 变体。SnowLuma 的
`get_qzone_msg_detail` 只接受 `tid` / `pos` / `num`，没有 `format`。此前的"not implemented yet"
是在为一个不存在的形状许诺，现在改成明确指路。
"""
from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ._common import QzoneAction, client, resolve_ref


class GetQzoneMsgDetailAction(QzoneAction):
    async def handle(self, ctx: Any, format: str = "native", cursor: str = "", **params: Any) -> Any:
        if str(format or "native").strip().lower() != "native":
            raise ActionError(
                "qzone: get_qzone_msg_detail has no snowluma variant — it reads one post's detail. "
                "The friend-feed snowluma route is get_qzone_feeds with format=snowluma.",
                models.BAD_REQUEST)
        return await client(ctx).feed_detail(await resolve_ref(ctx, params), cursor=str(cursor or ""))
