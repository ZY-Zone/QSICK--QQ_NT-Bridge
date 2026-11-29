"""说说列表（`get_qzone_msg_list`）。`msglist` 这个键名与 NapCat 一致。

这里**没有** `snowluma` 变体：SnowLuma 的 `get_qzone_msg_list` 只接受 `target_uin` / `pos` / `num`，
没有 `format`。此前这个动作在 `format != native` 时抛"not implemented yet"，读起来像是一个待补的
功能，实际上是对一个不存在的形状许了愿。现在改成明确指路：好友动态的 snowluma 路线属于
`get_qzone_feeds`。
"""
from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ._common import QzoneAction, client


class GetQzoneMsgListAction(QzoneAction):
    async def handle(self, ctx: Any, format: str = "native", target_uin: str = "", pos: Any = 0,
                     num: Any = 10, cursor: str = "", **_ignored: Any) -> Any:
        if str(format or "native").strip().lower() != "native":
            raise ActionError(
                "qzone: get_qzone_msg_list has no snowluma variant — it reads one account's own "
                "posts. The friend-feed snowluma route is get_qzone_feeds with format=snowluma.",
                models.BAD_REQUEST)
        return await client(ctx).shuoshuo_list(uin=str(target_uin or ""), count=int(num or 10) or 10,
                                               pos=int(pos or 0), cursor=str(cursor or ""))
