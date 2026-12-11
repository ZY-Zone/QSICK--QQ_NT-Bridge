from __future__ import annotations

import asyncio

from qsick.onebot.actions.guild import channel_http_actions


def test_get_guild_cookies_uses_domain_bridge(monkeypatch) -> None:
    async def fake_domain_cookies(ctx, domain):
        assert domain == "pd.qq.com"
        return {
            "uin": "o1234",
            "p_uin": "o1234",
            "p_skey": "abc",
        }

    monkeypatch.setattr(channel_http_actions, "domain_cookies", fake_domain_cookies)

    class Ctx:
        account = "3905548034"

    result = asyncio.run(channel_http_actions.GetGuildCookiesAction().run(Ctx()))
    assert result["uin"] == "o1234"
    assert result["p_skey"] == "abc"
    assert result["bkn"]
