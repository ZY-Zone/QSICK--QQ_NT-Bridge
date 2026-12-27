"""qun.qq.com 群公告/荣誉/精华的映射测试（离线）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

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


def test_group_honor_uses_current_spa_apis_for_all(monkeypatch):
    _with_cookie(monkeypatch)
    calls: list[tuple[str, dict[str, list[str]]]] = []

    async def request(url, *, jar, referer=""):
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        assert referer == _qun_web.HONOR_REFERER
        calls.append((parsed.path, query))
        if parsed.path.endswith("/honor_talkative"):
            return {
                "retcode": 0,
                "data": {
                    "current_talkative": None,
                    "talkative_list": [{
                        "uin": 1, "nick": "A", "avatar": "https://image/a?size=",
                        "avatar_size": 140, "day_count_history": 3, "day_count_max": 5,
                    }],
                },
            }
        if parsed.path.endswith("/honor_continuous"):
            number = int(query["continuous_type"][0])
            return {
                "retcode": 0,
                "data": {
                    "continuous_list": [{
                        "uin": number, "nick": f"N{number}",
                        "avatar": f"https://image/{number}?size=", "avatar_size": "100",
                        "day_count": number * 10,
                    }],
                },
            }
        if parsed.path.endswith("/honor_emotion"):
            return {
                "retcode": 0,
                "data": {
                    "emotion_list": [{
                        "uin": 6, "nick": "E", "avatar": "https://image/e?size=",
                        "avatar_size": 140, "day_count": 7,
                    }],
                },
            }
        raise AssertionError(parsed.path)

    monkeypatch.setattr(_qun_web, "_request_json", request)
    result = asyncio.run(_qun_web.get_group_honor_info(_ctx(), 456, "all"))
    assert len(calls) == 5
    assert [path.rsplit("/", 1)[-1] for path, _ in calls] == [
        "honor_talkative", "honor_continuous", "honor_continuous",
        "honor_continuous", "honor_emotion",
    ]
    assert [query["continuous_type"][0] for path, query in calls if path.endswith("/honor_continuous")] == [
        "2", "3", "5",
    ]
    for _path, query in calls:
        assert query["gc"] == ["456"]
        assert query["num"] == ["3000"]
        assert query["bkn"] == [str(_qun_web._bkn("skey"))]

    assert result["current_talkative"]["user_id"] == 1
    assert result["talkative_list"][0]["nickname"] == "A"
    assert result["talkative_list"][0]["avatar"] == "https://image/a?size=140"
    assert result["talkative_list"][0]["description"] == "3天，最长蝉联5天"
    assert result["performer_list"][0]["user_id"] == 2
    assert result["performer_list"][0]["avatar"] == "https://image/2?size=100"
    assert result["performer_list"][0]["description"] == "连续发消息20天"
    assert result["legend_list"][0]["description"] == "连续发消息30天"
    assert result["strong_newbie_list"][0]["description"] == "新入群并连续发消息50天"
    assert result["emotion_list"][0]["description"] == "已连续发送表情包7天"
    assert result["emotion_list"][0]["avatar"] == "https://image/e?size=140"


def test_group_honor_uses_current_talkative_from_new_api(monkeypatch):
    _with_cookie(monkeypatch)

    async def request(url, *, jar, referer=""):
        assert url.endswith("/honor_talkative") or "/honor_talkative?" in url
        return {
            "retcode": 0,
            "data": {
                "current_talkative": {
                    "uin": 7, "nick": "Z", "avatar": "https://image/z?size=",
                    "avatar_size": 140, "day_count": 4,
                },
                "talkative_list": [],
            },
        }

    monkeypatch.setattr(_qun_web, "_request_json", request)
    result = asyncio.run(_qun_web.get_group_honor_info(_ctx(), 456, "talkative"))
    assert result["current_talkative"] == {
        "user_id": 7, "nickname": "Z", "avatar": "https://image/z?size=140", "description": "",
    }
    assert result["talkative_list"] == []


def test_group_honor_supports_strong_newbie(monkeypatch):
    _with_cookie(monkeypatch)

    async def request(url, *, jar, referer=""):
        query = parse_qs(urlsplit(url).query)
        assert query["continuous_type"] == ["5"]
        return {
            "retcode": 0,
            "data": {"continuous_list": [{
                "uin": 8, "nick": "S", "avatar": "https://image/s?size=",
                "avatar_size": 140, "day_count": 2,
            }]},
        }

    monkeypatch.setattr(_qun_web, "_request_json", request)
    result = asyncio.run(_qun_web.get_group_honor_info(_ctx(), 456, "strong_newbie"))
    assert result["strong_newbie_list"] == [{
        "user_id": 8, "nickname": "S", "avatar": "https://image/s?size=140",
        "description": "新入群并连续发消息2天",
    }]


def test_group_honor_rejects_web_error(monkeypatch):
    _with_cookie(monkeypatch)

    async def request(*_args, **_kwargs):
        return {"retcode": 100, "msg": "no permission"}

    monkeypatch.setattr(_qun_web, "_request_json", request)
    with pytest.raises(ActionError) as caught:
        asyncio.run(_qun_web.get_group_honor_info(_ctx(), 456, "talkative"))
    assert caught.value.retcode == models.UPSTREAM
    assert "retcode=100" in str(caught.value)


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
