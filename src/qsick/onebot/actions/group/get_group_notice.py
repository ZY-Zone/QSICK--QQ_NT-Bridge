"""群公告列表（Go-CQHTTP `_get_group_notice`）。

QQNT 没有群公告列表的内核读取方法；这里复用 qun.qq.com 的登录态 Web 接口，
与 NapCat 的 `WebApi.getGroupNotice` / SnowLuma 的 `getGroupNoticeWebAPI` 对齐。
"""

from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ..base import Action
from ._qun_web import get_group_notices


def _group_id(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ActionError("group_id must be a positive integer", models.BAD_REQUEST) from None
    if number <= 0:
        raise ActionError("group_id must be a positive integer", models.BAD_REQUEST)
    return number


class GetGroupNoticeAction(Action):
    async def run(self, ctx: Any, group_id: Any = None, **_: Any) -> Any:
        return await get_group_notices(ctx, _group_id(group_id))
