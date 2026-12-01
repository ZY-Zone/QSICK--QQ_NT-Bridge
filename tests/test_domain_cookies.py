"""按域取 cookie（`get_cookies` / `get_credentials`）的 NapCat 兼容性。

核心点不是 cookie 值，而是 **domain 真的生效**：此前这两个动作把参数丢进 `**_`，请求
`user.qzone.qq.com` 和 `qun.qq.com` 拿到的是同一份东西。这里用假的跳转函数把 domain 钉住，
真实网络跳转由 `tests/test_qzone_client.py` 的 cookie jar 用例覆盖。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from identities import ACCOUNTS
from qsick.onebot import models
from qsick.onebot.actions.system import _cookies
from qsick.onebot.actions.system.get_cookies import GetCookiesAction
from qsick.onebot.actions.system.get_csrf_token import GetCsrfTokenAction
from qsick.onebot.actions.system.get_credentials import GetCredentialsAction
from qsick.onebot.registry import ActionError
from qsick.protocol.qzone import hash33


class Ctx:
    def __init__(self, payload):
        self.account = ACCOUNTS.account
        self.payload = payload
        self.calls = []

    async def call(self, op, params, timeout=None):
        self.calls.append((op, params))
        return SimpleNamespace(ok=True, message="", data=self.payload)


def ctx(**overrides):
    payload = {"pskey": "PSKEY", "uin": ACCOUNTS.account, "client_key": "CLIENTKEY", "key_index": 19}
    payload.update(overrides)
    return Ctx(payload)


@pytest.fixture()
def jump(monkeypatch):
    """替换 ptlogin2 跳转，只记录它收到的目标域名。"""
    calls = []

    async def fake(client_key, key_index, uin, domain="qzone.qq.com"):
        calls.append({"client_key": client_key, "key_index": key_index, "uin": uin, "domain": domain})
        return {"skey": "@SKEY", "p_skey": "@PSKEY_JAR", "uin": f"o{ACCOUNTS.account}"}

    monkeypatch.setattr(_cookies, "cookie_jar", fake)
    return calls


async def test_domain_reaches_the_jump_and_qzone_bkn_uses_pskey(jump):
    result = await GetCookiesAction().run(ctx(), domain="user.qzone.qq.com")
    assert jump[0]["domain"] == "user.qzone.qq.com"
    assert jump[0]["client_key"] == "CLIENTKEY"
    assert result["bkn"] == str(hash33("@PSKEY_JAR"))
    assert "skey=@SKEY" in result["cookies"]
    assert result["cookies"].count("; ") == 2


async def test_empty_domain_defaults_to_qzone(jump):
    await GetCookiesAction().run(ctx(), domain="")
    assert jump[0]["domain"] == "user.qzone.qq.com"


async def test_non_qzone_domain_derives_bkn_from_skey(jump):
    result = await GetCookiesAction().run(ctx(), domain="qun.qq.com")
    assert jump[0]["domain"] == "qun.qq.com"
    assert result["bkn"] == str(hash33("@SKEY"))


async def test_credentials_token_is_numeric_and_from_skey(jump):
    result = await GetCredentialsAction().run(ctx(), domain="qun.qq.com")
    assert result["token"] == hash33("@SKEY")
    assert result["csrf_token"] == result["token"]
    assert "cookies" in result


async def test_missing_pskey_in_jar_is_filled_from_credentials(monkeypatch):
    async def empty_pskey(*_args, **_kwargs):
        return {"skey": "@SKEY"}

    monkeypatch.setattr(_cookies, "cookie_jar", empty_pskey)
    jar = await _cookies.domain_cookies(ctx(), "user.qzone.qq.com")
    assert jar["p_skey"] == "PSKEY"


async def test_no_pskey_is_an_error_not_an_empty_cookie(jump):
    with pytest.raises(ActionError) as error:
        await GetCookiesAction().run(ctx(pskey=""), domain="user.qzone.qq.com")
    assert error.value.retcode == models.UPSTREAM
    assert not jump


async def test_empty_jar_is_an_error_not_a_success(monkeypatch):
    async def nothing(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(_cookies, "cookie_jar", nothing)
    with pytest.raises(ActionError) as error:
        await GetCookiesAction().run(ctx(), domain="qun.qq.com")
    assert error.value.retcode == models.UPSTREAM


async def test_account_is_stamped_on_the_credentials_call(jump):
    context = ctx()
    await GetCookiesAction().run(context, domain="qun.qq.com")
    assert context.calls[0][0] == "qzone.credentials"
    assert context.calls[0][1]["account"] == ACCOUNTS.account


async def test_csrf_token_uses_h5_domain_and_skey(jump):
    result = await GetCsrfTokenAction().run(ctx())
    assert jump[0]["domain"] == "h5.qzone.qq.com"
    assert result["token"] == hash33("@SKEY")


async def test_pskey_fallback_is_qzone_only(monkeypatch):
    async def no_pskey(*_args, **_kwargs):
        return {"skey": "@SKEY"}

    monkeypatch.setattr(_cookies, "cookie_jar", no_pskey)
    jar = await _cookies.domain_cookies(ctx(), "qun.qq.com")
    assert "p_skey" not in jar
