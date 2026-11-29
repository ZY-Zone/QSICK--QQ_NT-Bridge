"""空友爱看关注/取关（`set_qzone_public_follow`）。

走同一条 trpc 网关，只是路由与 body 不同。本账号各项 `public_qzone_*` 开关为 false、
`GetPublicRecomFeeds` 回 total 0 —— 即在白名单之外，所以这些调用可达但没有对象可操作，
返回什么就如实给出什么。

一个实测细节：目标账号的字段名是 **`target_uin`**，不是 `uin`。发 `uin` 时服务端一律回
`10003 [backend] target uin is 0 or not found in request`，看起来像"没有权限"，实际上是
根本没读到参数——这类错误只有对着两种写法各发一次才分得清。
"""
from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ._common import QzoneAction, client


class SetQzonePublicFollowAction(QzoneAction):
    async def handle(self, ctx: Any, feed_ref: Any = None, follow: Any = None,
                     target_uin: Any = None, **_ignored: Any) -> Any:
        qzone = client(ctx)
        on = True if follow is None else bool(follow)
        target = str(target_uin or "").strip()
        if not target.isdigit():
            raise ActionError("qzone: set_qzone_public_follow needs a numeric target_uin",
                              models.BAD_REQUEST)
        # `target_uin` as a number: the server reads that field, and only that one.
        return await qzone.public_call(
            "public_follow" if on else "public_unfollow",
            extra={"target_uin": int(target)},
        )
