"""按标识符解析媒体地址：图片 / 文件 / 闪传不再一律撞 `media.url handles voice only`。

这三条以前都是「动作注册了、参数也校验了，但只给 file/file_id 时必然失败」——和本轮
record 那个 bug 同一类。真正缺的从来不是取址逻辑（事件路径一直在用），而是没接到动作上。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from qsick.onebot import models
from qsick.onebot.actions.base import ActionError
from qsick.onebot.actions.media_resolve import resolve_identifier
from qsick.onebot.actions.system.get_file import _handle as get_file
from qsick.onebot.actions.system.get_image import _handle as get_image
from qsick.protocol.elements import Element

ACCOUNT = "3905548034"
GROUP = 2169010946
PEER = 2208948865


class _Resolver:
    """MediaResolver 的替身：记下收到的元素与会话，返回一个可辨识的地址。"""

    def __init__(self, url: str | None = "https://cdn.invalid/x.png") -> None:
        self.url = url
        self.calls: list[tuple[Element, str, Any]] = []

    async def url_for(self, element, *, scope="group", account="", peer=None):
        self.calls.append((element, scope, peer))
        return self.url


class _Store:
    """只有反查能力的库替身。"""

    def __init__(self, owner: dict | None = None, message=None) -> None:
        self.owner = owner
        self.message = message

    def __len__(self) -> int:
        return 1 if self.owner else 0

    def find_media_owner(self, identifier, *, limit=50):
        return self.owner

    def get(self, message_id):
        return self.message


def _ctx(resolver: _Resolver, store: _Store | None = None) -> SimpleNamespace:
    return SimpleNamespace(media=resolver, account=ACCOUNT, store=store or _Store(), runtime=None)


def test_an_image_identifier_is_resolved_with_the_conversation_from_the_cache():
    element = Element(type="image", data={"file_id": "EhQ-image", "url": "https://old/x"})
    message = SimpleNamespace(elements=[element])
    store = _Store({"message_id": 7, "chat_type": "group", "chat_id": GROUP,
                    "element_id": "", "element_type": "image"}, message)
    resolver = _Resolver()

    data = asyncio.run(resolve_identifier(_ctx(resolver, store), "image", "EhQ-image"))

    assert data["url"] == "https://cdn.invalid/x.png"
    assert data["chat_type"] == "group"
    assert data["chat_id"] == GROUP
    assert data["message_id"] == 7
    # 用的是缓存里那个元素（带原始 url），不是拿 id 现造的
    element_used, scope, peer = resolver.calls[0]
    assert element_used.data["url"] == "https://old/x"
    assert (scope, peer) == ("group", GROUP)


def test_a_private_file_uses_the_element_it_found_so_the_hash_travels_along():
    """私聊取址要 `file10MMd5`，所以必须把元素读回来，而不只是拿 id。"""
    element = Element(type="file", data={"file_id": "81e2_x", "file_name": "a.png",
                                        "file_10m_md5": "abc123"})
    message = SimpleNamespace(elements=[element])
    store = _Store({"message_id": 8, "chat_type": "private", "chat_id": PEER,
                    "element_id": "", "element_type": "file"}, message)
    resolver = _Resolver("http://h/p")

    data = asyncio.run(resolve_identifier(_ctx(resolver, store), "file", "81e2_x"))

    assert data["chat_type"] == "private" and data["chat_id"] == PEER
    element_used = resolver.calls[0][0]
    assert element_used.data["file_10m_md5"] == "abc123"


def test_an_unknown_identifier_needs_the_conversation_and_says_so():
    resolver = _Resolver()
    with pytest.raises(LookupError) as caught:
        asyncio.run(resolve_identifier(_ctx(resolver), "image", "not-in-cache"))
    assert "chat_type and chat_id" in str(caught.value)
    assert resolver.calls == [], "说不清会话就不该去猜一个"


def test_an_unknown_identifier_still_resolves_when_the_caller_names_the_chat():
    resolver = _Resolver()
    data = asyncio.run(resolve_identifier(_ctx(resolver), "image", "not-in-cache",
                                          chat_type="group", chat_id=GROUP))
    assert data["url"] == "https://cdn.invalid/x.png"
    element_used, scope, peer = resolver.calls[0]
    assert element_used.data["file_id"] == "not-in-cache"
    assert (scope, peer) == ("group", GROUP)


def test_a_bad_chat_type_is_refused_by_name():
    with pytest.raises(LookupError) as caught:
        asyncio.run(resolve_identifier(_ctx(_Resolver()), "file", "x",
                                       chat_type="channel", chat_id=1))
    assert "channel" in str(caught.value)


def test_no_url_from_the_resolver_is_an_error_not_an_empty_field():
    with pytest.raises(LookupError) as caught:
        asyncio.run(resolve_identifier(_ctx(_Resolver(url=None)), "file", "x",
                                       chat_type="group", chat_id=GROUP))
    assert "no URL could be built" in str(caught.value)


def test_get_image_turns_the_lookup_failure_into_an_action_error():
    with pytest.raises(ActionError) as caught:
        asyncio.run(get_image(_ctx(_Resolver()), file_id="not-in-cache"))
    assert caught.value.retcode == models.BAD_REQUEST
    assert "chat_type and chat_id" in str(caught.value)


def test_get_file_resolves_a_group_file_without_media_url():
    resolver = _Resolver("https://gzc-download.invalid/x?fname=a.zip")
    data = asyncio.run(get_file(_ctx(resolver), file_id="/62bf9517-e946",
                                chat_type="group", chat_id=GROUP))
    assert data["url"].startswith("https://gzc-download.invalid/")
    assert data["kind"] == "file"
    assert data["chat_type"] == "group"


def test_get_file_requires_an_identifier():
    with pytest.raises(ActionError) as caught:
        asyncio.run(get_file(_ctx(_Resolver())))
    assert "requires file or file_id" in str(caught.value)


def test_the_transport_wraps_the_recent_contacts_alias_too():
    """`get_recent_contact` 送的是 `recent.contacts`（载荷的别名），传输层也得认这个键。

    否则载荷回裸数组时不包装，动作恒定 1502 invalid payload——而 `get_recent_contact_list`
    送的 `recent.list` 在表里，所以同一个能力两个名字一个能用一个不能用。
    """
    source = (pathlib_path()).read_text(encoding="utf-8")
    assert '"recent.contacts": "contacts"' in source
    assert '"recent.list": "contacts"' in source


def test_the_transport_wraps_the_unidirectional_friend_list():
    """`friend.unidirectional` 回裸数组；不登记就会在传输层变成 1502 invalid payload。"""
    source = pathlib_path().read_text(encoding="utf-8")
    assert '"friend.unidirectional": "friends"' in source


def pathlib_path():
    from pathlib import Path

    return Path(__file__).resolve().parents[1] / "src" / "qsick" / "transport" / "headless.py"
