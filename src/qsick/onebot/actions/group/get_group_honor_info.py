"""群荣誉信息（Go-CQHTTP `get_group_honor_info`）。

荣誉列表在 qun.qq.com 的 honorlist 页面里，没有内核接口；解析
``window.__INITIAL_STATE__`` 的方式与 NapCat `WebApi.getGroupHonorInfo` 和
SnowLuma `group-honor.ts` 一致。
"""

from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ..base import Action
from ._qun_web import get_group_honor_info


def _group_id(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ActionError("group_id must be a positive integer", models.BAD_REQUEST) from None
    if number <= 0:
        raise ActionError("group_id must be a positive integer", models.BAD_REQUEST)
    return number


class GetGroupHonorInfoAction(Action):
    async def run(self, ctx: Any, group_id: Any = None, type: Any = "all", **_: Any) -> Any:
        return await get_group_honor_info(ctx, _group_id(group_id), str(type or "all"))
