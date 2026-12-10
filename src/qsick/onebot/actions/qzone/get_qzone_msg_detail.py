"""单条说说 + 评论（`get_qzone_msg_detail`）。形状同参考实现的 `QzoneDetailReturnSchema`。

与 `get_qzone_msg_list` 同一个判断：这里**没有** `兼容实现` 变体。另一参考实现的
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
                "qzone: get_qzone_msg_detail only supports format=native — it reads one post's detail. "
                "For friend feeds use get_qzone_feeds with format=h5.",
                models.BAD_REQUEST)
        return await client(ctx).feed_detail(await resolve_ref(ctx, params), cursor=str(cursor or ""))
