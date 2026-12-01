"""按域名获取登录凭证（`get_credentials`）。

与 `get_cookies` 共用同一张 cookie jar；token 按 NapCat 固定从 skey 派生，没有 skey 时为 0。
`csrf_token` 保留同一个值，给还在用旧字段名的调用方。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action

from ._cookies import cookie_string, domain_cookies, skey_token


class GetCredentialsAction(Action):
    async def run(self, ctx: Any, domain: str = "", **_ignored: Any) -> Any:
        jar = await domain_cookies(ctx, domain)
        token = skey_token(jar)
        return {"cookies": cookie_string(jar), "token": token, "csrf_token": token}
