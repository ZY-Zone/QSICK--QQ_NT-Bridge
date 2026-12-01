"""获取 CSRF token（`get_csrf_token`）。

NapCat 的 `get_csrf_token` 是"取 h5 域的 skey，再 hash33 成 bkn"。这里复用同一张 cookie jar：
先按 `h5.qzone.qq.com` 跳转，再对 `skey` 求 hash33——`p_skey` 只属于 QZone 域，不适合这里的
通用 bkn。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action

from ._cookies import domain_cookies, skey_token


class GetCsrfTokenAction(Action):
    async def run(self, ctx: Any, **_ignored: Any) -> Any:
        jar = await domain_cookies(ctx, "h5.qzone.qq.com")
        return {"token": skey_token(jar)}
