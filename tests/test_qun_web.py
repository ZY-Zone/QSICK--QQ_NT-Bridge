"""qun.qq.com 群公告/荣誉/精华的映射测试（离线）。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from qsick.onebot import models
from qsick.onebot.actions.group import _qun_web
from qsick.onebot.registry import ActionError

JAR = {"skey": "skey", "p_skey": "pskey", "uin": "o123"}


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(account="123")


def _with_cookie(monkeypatch) -> None:
    async def cookies(_ctx, _domain):
        return JAR

    monkeypatch.setattr(_qun_web, "domain_cookies", cookies)


def test_group_notice_maps_feeds_and_inst(monkeypatch):
    _with_cookie(monkeypatch)

    async def request(url, *, method="GET", body=None, jar, referer=""):
        assert method == "POST"
        assert "bkn=" in url
        assert b"qid=456" in body
        return {
            "ec": 0,
            "feeds": [{
                "fid": "f1", "u": 321, "pubt": 1700000000,
                "msg": {"text": "hello", "pics": [{"id": "pic1", "w": 10, "h": 20}]},
                "settings": {"pinned": 1}, "read_num": 7,
            }],
            "inst": [{
                "fid": "i1", "u": 322, "pubt": 1700000001,
                "msg": {"text": "welcome"},
                "settings": {"inst_no_pinned": 0},
            }],
        }

    monkeypatch.setattr(_qun_web, "_request_json", request)
    rows = asyncio.run(_qun_web.get_group_notices(_ctx(), 456))
    assert [row["notice_id"] for row in rows] == ["f1", "i1"]
    assert rows[0]["message"]["text"] == "hello"
    assert rows[0]["message"]["images"] == [{"id": "pic1", "height": 20, "width": 10}]
    assert rows[0]["send_to_new_member"] is False
    assert rows[1]["send_to_new_member"] is True
    assert rows[1]["pinned"] is True


def test_group_notice_rejects_web_error(monkeypatch):
    _with_cookie(monkeypatch)

    async def request(*_args, **_kwargs):
        return {"ec": 100, "em": "no permission"}

    monkeypatch.setattr(_qun_web, "_request_json", request)
    with pytest.raises(ActionError) as caught:
        asyncio.run(_qun_web.get_group_notices(_ctx(), 456))
    assert caught.value.retcode == models.UPSTREAM
    assert "no permission" in str(caught.value)


def test_group_honor_maps_state_and_all(monkeypatch):
    _with_cookie(monkeypatch)
    calls: list[str] = []

    async def request(url, *, jar):
        calls.append(url)
        number = int(url.rsplit("type=", 1)[1])
        state = {"talkativeList": [{"uin": 1, "name": "A", "avatar": "a", "desc": "d"}]} \
            if number == 1 else {"actorList": [{"uin": 2, "name": "B", "avatar": "b", "desc": "e"}]}
        return f"<script>window.__INITIAL_STATE__={json.dumps(state)};</script>"

    monkeypatch.setattr(_qun_web, "_request_text", request)
    result = asyncio.run(_qun_web.get_group_honor_info(_ctx(), 456, "all"))
    assert len(calls) == 4
    assert result["current_talkative"]["user_id"] == 1
    assert result["talkative_list"][0]["nickname"] == "A"
    assert result["performer_list"][0]["user_id"] == 2
    assert result["strong_newbie_list"] == []


def test_group_honor_unknown_type_is_a_bad_request(monkeypatch):
    _with_cookie(monkeypatch)
    with pytest.raises(ActionError) as caught:
        asyncio.run(_qun_web.get_group_honor_info(_ctx(), 456, "bogus"))
    assert caught.value.retcode == models.BAD_REQUEST


def test_essence_maps_content_and_stops_at_is_end(monkeypatch):
    _with_cookie(monkeypatch)
    pages: list[int] = []

    async def request(url, *, jar):
        page = int(url.split("page_start=", 1)[1].split("&", 1)[0])
        pages.append(page)
        return {
            "retcode": 0,
            "data": {
                "is_end": page == 1,
                "msg_list": [{
                    "group_code": "456", "msg_seq": 12, "msg_random": 34,
                    "sender_uin": "5", "sender_nick": "S", "sender_time": 1700000000,
                    "add_digest_uin": "6", "add_digest_nick": "O",
                    "add_digest_time": 1700000001,
                    "msg_content": [
                        {"msg_type": 1, "text": "hi"},
                        {"msg_type": 3, "image_url": "https://img"},
                    ],
                }],
            },
        }

    monkeypatch.setattr(_qun_web, "_request_json", request)
    rows = asyncio.run(_qun_web.get_essence_list(_ctx(), 456))
    assert pages == [0, 1]
    assert len(rows) == 1
    assert rows[0]["msg_seq"] == 12
    assert rows[0]["sender_id"] == 5
    assert rows[0]["content"][0] == {"type": "text", "data": {"text": "hi"}}
    assert rows[0]["content"][1]["data"]["url"] == "https://img"
    assert rows[0]["message_id"] > 0


def test_essence_treats_end_of_list_with_null_msg_list_as_empty(monkeypatch):
    _with_cookie(monkeypatch)

    async def request(*_args, **_kwargs):
        return {"retcode": 0, "data": {"is_end": True, "msg_list": None}}

    monkeypatch.setattr(_qun_web, "_request_json", request)
    assert asyncio.run(_qun_web.get_essence_list(_ctx(), 456)) == []


def test_essence_rejects_missing_message_list_before_end(monkeypatch):
    _with_cookie(monkeypatch)

    async def request(*_args, **_kwargs):
        return {"retcode": 0, "data": {"is_end": False}}

    monkeypatch.setattr(_qun_web, "_request_json", request)
    with pytest.raises(ActionError) as caught:
        asyncio.run(_qun_web.get_essence_list(_ctx(), 456))
    assert caught.value.retcode == models.UPSTREAM
    assert "msg_list" in str(caught.value)


def test_send_group_notice_posts_the_text_notice(monkeypatch):
    _with_cookie(monkeypatch)
    seen = {}

    async def request(url, *, method="GET", body=None, jar, referer=""):
        seen.update(url=url, method=method)
        return {"ec": 0, "new_fid": "n42", "ltsm": 1}

    monkeypatch.setattr(_qun_web, "_request_json", request)
    out = asyncio.run(_qun_web.send_group_notice(_ctx(), 456, "hello", pinned=1))
    assert seen["method"] == "POST"
    assert "qid=456" in seen["url"]
    assert "text=hello" in seen["url"]
    assert "pinned=1" in seen["url"]
    assert out["notice_id"] == "n42"


def test_send_group_notice_rejects_an_image_instead_of_silently_dropping_it(monkeypatch):
    _with_cookie(monkeypatch)
    with pytest.raises(ActionError) as caught:
        asyncio.run(_qun_web.send_group_notice(_ctx(), 456, "hello", image="C:/a.png"))
    assert caught.value.retcode == models.UPSTREAM
