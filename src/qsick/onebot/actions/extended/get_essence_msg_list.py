"""群精华消息列表（Go-CQHTTP `get_essence_msg_list`）。

QQNT 的 ``fetchGroupEssenceListV2`` 在本账号上稳定返回 errCode 5；NapCat 和
SnowLuma 都改走 qun.qq.com 的 group_digest/digest_list，这里采用同一接口。
"""

from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ..base import Action
from ..group._qun_web import get_essence_list


def _group_id(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ActionError("group_id must be a positive integer", models.BAD_REQUEST) from None
    if number <= 0:
        raise ActionError("group_id must be a positive integer", models.BAD_REQUEST)
    return number


class GetEssenceMsgListAction(Action):
    async def run(self, ctx: Any, group_id: Any = None, **_: Any) -> Any:
        return await get_essence_list(ctx, _group_id(group_id))
