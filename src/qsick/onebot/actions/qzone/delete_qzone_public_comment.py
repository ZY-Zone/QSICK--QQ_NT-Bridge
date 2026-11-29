"""空友爱看删评论（`delete_qzone_public_comment`）。

原本这里把 `comment_id` 平铺进 body 交给 `public_call("delete_comment", …)`，而那条路由
（`InteractionWriter/DeleteComment` 0x9989）要的是紧凑的 `comment: {id, user: {uin}}`——
平铺写法一律回 `retcode 10000 [backend] 遇到一点小问题`，也就是说这个动作此前从未真正可用。

现在直接复用 `delete_qzone_comment` 走的那条已验证路径。空友爱看的删除与普通评论的删除在
服务端是同一条命令，区别只在调用方的说法。

本账号各项 `public_qzone_*` 开关为 false、`GetPublicRecomFeeds` 回 total 0（白名单之外），
所以"公开动态上的评论"这一场景在这里没法构造；但给定一个真实存在的 comment_id，动作本身是通的。
"""
from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ._common import QzoneAction, client, resolve_ref


class DeleteQzonePublicCommentAction(QzoneAction):
    async def handle(self, ctx: Any, comment_id: Any = "", comment: Any = None,
                     **params: Any) -> Any:
        identifier = str(comment_id or "").strip()
        if not identifier and isinstance(comment, dict):
            identifier = str(comment.get("comment_id") or comment.get("id") or "")
        if not identifier:
            raise ActionError(
                "qzone: delete_qzone_public_comment needs the comment_id "
                "(or the `comment` object) of a comment that exists",
                models.BAD_REQUEST)
        return await client(ctx).delete_comment(
            await resolve_ref(ctx, params), identifier,
            uin=str(params.get("target_uin") or ""),
        )
