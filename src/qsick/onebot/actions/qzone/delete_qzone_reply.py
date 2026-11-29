"""删除自己空间里的一条回复（`delete_qzone_reply`）。

与 `delete_qzone_comment` 同一族，只是路由换成 `InteractionWriter/DeleteReply`（0x998a）。
NapCat 同样没有这个动作。

body 的形状同样是实测的，而且"更完整"的写法是错的：

    父评论传完整对象           -> retcode 1 [backend] 服务器错误
    comment:{id,user} + reply:{id,user} -> retcode 0，回复真的消失

回复 id 就是 `comment_qzone` 以回复方式建楼时返回的 `comment_id`（服务端把它放在
`reply.id` 里），也可以在 `get_qzone_comment_list` 的 `replies[].reply_id` 读到。
"""

from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ._common import QzoneAction, client, resolve_ref


class DeleteQzoneReplyAction(QzoneAction):
    async def handle(self, ctx: Any, reply_id: Any = "", comment_id: Any = "",
                     comment: Any = None, **params: Any) -> Any:
        identifier = str(reply_id or params.get("id") or "").strip()
        if not identifier:
            raise ActionError(
                "qzone: delete_qzone_reply needs the reply_id (read it from the feed's replys)",
                models.BAD_REQUEST)
        parent = str(comment_id or "").strip()
        if not parent and isinstance(comment, dict):
            parent = str(comment.get("comment_id") or comment.get("id") or "")
        if not parent:
            raise ActionError(
                "qzone: delete_qzone_reply needs comment_id (or the parent `comment` object) "
                "to locate the reply",
                models.BAD_REQUEST)
        return await client(ctx).delete_reply(
            await resolve_ref(ctx, params), parent, identifier,
            uin=str(params.get("target_uin") or ""),
        )
