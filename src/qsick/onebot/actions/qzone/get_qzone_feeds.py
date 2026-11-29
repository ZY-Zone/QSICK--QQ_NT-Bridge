"""好友动态（`get_qzone_feeds`）。

两种格式，对应两条真实存在的路线：

* `native`   —— trpc `FeedsReader/GetFriendFeeds`，只用 pskey，返回 H5 feed 与 `feed_ref`。
                这是本仓库一直以来用的路线。
* `snowluma` —— `feeds3_html_more`，也就是 NapCat 的**默认**行为。它是 h5-only 端点，必须带
                ptlogin2 换来的 cookie jar；正文在 HTML 片段里，需要解析。已实现，见
                `QzoneClient.feeds_snowluma`。

`format` 传别的值会被明确拒绝，而不是悄悄退回 native——NapCat 的默认是 snowluma，静默换路线
会让调用方以为拿到的是它要的那一种。
"""

from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ._common import QzoneAction, client

_FORMATS = ("native", "snowluma")


class GetQzoneFeedsAction(QzoneAction):
    async def handle(self, ctx: Any, format: str = "native", count: Any = 10, page_num: Any = 1,
                     cursor: str = "", **_ignored: Any) -> Any:
        chosen = str(format or "native").strip().lower()
        if chosen not in _FORMATS:
            raise ActionError(
                f"qzone: format must be one of {'/'.join(_FORMATS)}, got {format!r}",
                models.BAD_REQUEST)
        try:
            size = int(count or 10) or 10
        except (TypeError, ValueError):
            raise ActionError("qzone: count must be a number", models.BAD_REQUEST) from None
        try:
            page = int(page_num or 1) or 1
        except (TypeError, ValueError):
            raise ActionError("qzone: page_num must be a number", models.BAD_REQUEST) from None
        if chosen == "snowluma":
            return await client(ctx).feeds_snowluma(count=size, page_num=page,
                                                    cursor=str(cursor or ""))
        return await client(ctx).friend_feeds(count=size, cursor=str(cursor or ""))
