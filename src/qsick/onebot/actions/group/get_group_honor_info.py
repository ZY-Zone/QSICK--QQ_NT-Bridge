"""群荣誉信息（Go-CQHTTP `get_group_honor_info`）。

荣誉列表在 qun.qq.com 的 interactive 页面里，没有内核接口。该页面现已改为 SPA，
数据由 `honor_talkative`/`honor_continuous`/`honor_emotion` 等 JSON 接口提供；
请求与字段映射在同目录的 `_qun_web.get_group_honor_info`。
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
