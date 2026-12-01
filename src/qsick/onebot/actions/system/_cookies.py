"""NapCat 兼容的按域取 cookie，`get_cookies` / `get_credentials` 共用。

NapCat 的 `UserApi.getCookies(domain)` 不是内核调用，而是一次带登录态的 HTTPS 请求：

    forceFetchClientKey() → clientKey
    → ssl.ptlogin2.qq.com/jump?...&u1=https://<domain>/<uin>/infocenter&keyindex=19
    → 跟随 301/302 收集重定向链上的 Set-Cookie
    → p_skey 缺失时用 TipOff.getPskey(domain) 兜底

这套凭据本仓库已经有了：`qzone.credentials` 就是 `TipOff.getPskey` + `0x102A_1`（clientKey /
keyIndex），Python 侧的 `cookie_jar()` 负责跳转。因此这里只是把两者接起来对外，而不是再造一条
取 cookie 的通道。
"""

from __future__ import annotations

from typing import Any

from ... import models
from ...registry import ActionError
from ....protocol.qzone import cookie_jar, hash33
from ..base import call

DEFAULT_DOMAIN = "user.qzone.qq.com"


async def domain_cookies(ctx: Any, domain: str) -> dict[str, str]:
    """按 NapCat 的语义取某个域名的 cookie。

    空域名按 QZone 处理：QZone 是本仓库唯一有真实取票链路的域，静默给别的域编造 cookie
    会让调用方以为拿到了能用的东西。
    """
    requested = str(domain or "").strip() or DEFAULT_DOMAIN
    payload = await call(ctx, "qzone.credentials", {}, "qzone.credentials")
    uin = str(payload.get("uin") or getattr(ctx, "account", "") or "")
    pskey = str(payload.get("pskey") or "")
    if not pskey:
        raise ActionError(
            "cookies: qzone.credentials returned no p_skey, so this session cannot mint cookies",
            models.UPSTREAM)

    jar = await cookie_jar(str(payload.get("client_key") or ""),
                           int(payload.get("key_index") or 19), uin, requested)
    if not jar:
        raise ActionError(
            f"cookies: the ptlogin2 jump for {requested} returned no cookies "
            "(clientKey may have expired; log in again)", models.UPSTREAM)
    if not jar.get("p_skey") and "qzone.qq.com" in requested:
        # NapCat 的兜底：跳转链偶尔不发 p_skey，用 TipOff.getPskey 的那份补上。只对 qzone 域补，
        # 因为 `qzone.credentials` 的票就是 qzone.qq.com 的；把它塞进 qun.qq.com 是另一个域的票。
        jar["p_skey"] = pskey
    return jar


def cookie_string(jar: dict[str, str]) -> str:
    """`k=v; k=v`，与 NapCat 的 `Object.entries(...).join("; ")` 一致。"""
    return "; ".join(f"{key}={value}" for key, value in jar.items())


def bkn(jar: dict[str, str], domain: str) -> int:
    """NapCat 的 bkn：qzone 域优先从 p_skey 派生，其它域从 skey 派生。"""
    if "qzone.qq.com" in str(domain or DEFAULT_DOMAIN) and jar.get("p_skey"):
        return hash33(str(jar["p_skey"]))
    skey = str(jar.get("skey") or "")
    return hash33(skey) if skey else 0


def skey_token(jar: dict[str, str]) -> int:
    """`get_credentials` 的 token，NapCat 固定从 skey 派生；没有 skey 时是 0。"""
    skey = str(jar.get("skey") or "")
    return hash33(skey) if skey else 0
