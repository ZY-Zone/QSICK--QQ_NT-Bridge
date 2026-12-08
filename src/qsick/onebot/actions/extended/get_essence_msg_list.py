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
    async def run(self, ctx: Any, group_id: Any = None, page_index: Any = None,
                  page_size: Any = None, _milky_page: bool = False, **_: Any) -> Any:
        rows = await get_essence_list(ctx, _group_id(group_id))
        if not _milky_page:
            # OneBot's action has always returned a bare list; preserve that.
            return rows
        try:
            start = max(0, int(page_index or 0))
            size = int(page_size or 20)
        except (TypeError, ValueError):
            raise ActionError("page_index/page_size must be integers",
                              models.BAD_REQUEST) from None
        if size <= 0:
            raise ActionError("page_size must be positive", models.BAD_REQUEST)
        offset = start * size
        page = rows[offset:offset + size]
        return {"messages": page, "is_end": offset + len(page) >= len(rows)}
