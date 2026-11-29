"""空友爱看删回复（`delete_qzone_public_reply`）。

与 `delete_qzone_public_comment` 同一处问题的同一处修法：原本把 `comment_id`/`reply_id`
平铺进 body 交给 `InteractionWriter/DeleteReply`（0x998a），而那条路由要的是
`comment: {id, user}` + `reply: {id, user}` 的紧凑形状——平铺写法回
`retcode 10000 [backend] 遇到一点小问题`，这个动作此前同样从未真正可用。

现在复用 `delete_qzone_reply` 已验证的路径。
"""
from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ._common import QzoneAction, client, resolve_ref


class DeleteQzonePublicReplyAction(QzoneAction):
    async def handle(self, ctx: Any, reply_id: Any = "", comment_id: Any = "",
                     comment: Any = None, **params: Any) -> Any:
        identifier = str(reply_id or "").strip()
        if not identifier:
            raise ActionError(
                "qzone: delete_qzone_public_reply needs the reply_id",
                models.BAD_REQUEST)
        parent = str(comment_id or "").strip()
        if not parent and isinstance(comment, dict):
            parent = str(comment.get("comment_id") or comment.get("id") or "")
        if not parent:
            raise ActionError(
                "qzone: delete_qzone_public_reply needs comment_id (or the parent `comment` object)",
                models.BAD_REQUEST)
        return await client(ctx).delete_reply(
            await resolve_ref(ctx, params), parent, identifier,
            uin=str(params.get("target_uin") or ""),
        )
