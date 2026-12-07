"""获取群详细信息（NapCat 兼容动作）。

OneBot 的 ``get_group_info`` 只要求基础字段；NapCat/SnowLuma 的
``get_group_detail_info`` 还会返回备注、群介绍、群主等字段。QSICK 的
``group.info`` 载荷已经做过这些字段的归一化，因此这里直接复用同一份
数据，不再复制一套原生实现。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call


class GetGroupDetailInfoAction(Action):
    async def run(self, ctx: Any, group_id: int, no_cache: bool = False, **_: Any) -> Any:
        return await call(
            ctx,
            "group.info",
            {"group_id": group_id, "no_cache": no_cache},
            "get group detail",
        )
