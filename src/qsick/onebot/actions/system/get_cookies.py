"""按域名获取 cookies（`get_cookies`）。

NapCat 语义：`domain` 决定 ptlogin2 跳转的目标域名，而不是被忽略——此前这个动作把参数丢进 `**_`，
无论请求 `user.qzone.qq.com` 还是 `qun.qq.com` 都返回同一份固定 cookie。返回 `k=v; k=v` 的串与
bkn；bkn 的取值见 `_cookies.bkn`：qzone 域从 p_skey 派生，其它域从 skey 派生。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action

from ._cookies import bkn, cookie_string, domain_cookies


class GetCookiesAction(Action):
    async def run(self, ctx: Any, domain: str = "", **_ignored: Any) -> Any:
        jar = await domain_cookies(ctx, domain)
        value = bkn(jar, domain)
        return {"cookies": cookie_string(jar), "bkn": str(value) if value else ""}
