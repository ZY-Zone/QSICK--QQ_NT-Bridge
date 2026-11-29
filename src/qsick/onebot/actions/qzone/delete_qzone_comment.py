"""删除自己空间里的一条评论（`delete_qzone_comment`）。

NapCat 4.18.42 没有这个动作——它的 `delete_qzone_msg` 删的是**说说**，所以此前没有任何办法
删掉自己空间的一条评论，只能整条说说一起删。这里补上，走
`InteractionWriter/DeleteComment`（0x9989）。

body 的形状是实测出来的，而且"看起来更完整"的写法反而是错的：
    传完整 comment 对象 -> retcode 1 [backend] 服务器错误
    {id, user:{uin}}    -> retcode 0，评论真的消失
"""

from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ._common import QzoneAction, client, resolve_ref


class DeleteQzoneCommentAction(QzoneAction):
    async def handle(self, ctx: Any, comment_id: Any = "", **params: Any) -> Any:
        identifier = str(comment_id or params.get("id") or "").strip()
        if not identifier:
            raise ActionError(
                "qzone: delete_qzone_comment needs the comment_id (read it from get_qzone_comment_list)",
                models.BAD_REQUEST)
        return await client(ctx).delete_comment(
            await resolve_ref(ctx, params),
            identifier,
            uin=str(params.get("target_uin") or ""),
        )
