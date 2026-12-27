"""消息事件的 sender 补 nickname/card/role 与 sex/age/level/title，取不到就不编造。

这些成员资料只出现在群成员列表/成员详情里。做法是：任何人查过一次成员列表/成员详情，
运行时就记下这些字段；之后同一个人的群消息事件带上它们。

为什么不补 sex/age 就完事、也不给默认值：OneBot 的 sender 里这些是可选项，写一个 `0` / `""`
会让消费者以为"查到了、就是 0 岁 / 没有头衔"，比缺失更容易误用。
"""

from __future__ import annotations

from types import SimpleNamespace

from identities import ACCOUNTS

from qsick.onebot.events import EventMapper
from qsick.protocol.elements import Element
from qsick.protocol.message import Message


def _message(**overrides):
    fields = dict(
        message_id=7714930187391568100, seq=254737, time=1796264241,
        chat_type="group", chat_id=int(ACCOUNTS.group), sender_uin=1929958668,
        sender_name="L-ZY沂沨", card="沂沨", role="member", account=ACCOUNTS.account,
        elements=[Element("text", {"text": "hi"})],
    )
    fields.update(overrides)
    return Message(**fields)


def _mapper(facts=None):
    mapper = EventMapper(SimpleNamespace(), SimpleNamespace(put=lambda *_: None), None,
                         self_id=int(ACCOUNTS.account))
    mapper.member_facts = (lambda account, group, uin: facts) if facts is not None else None
    return mapper


async def test_member_facts_reach_the_sender_block():
    facts = {"sex": "female", "age": 21, "level": "42", "title": "摸鱼冠军"}
    event = await _mapper(facts).message(_message())
    sender = event["sender"]
    assert sender["sex"] == "female"
    assert sender["age"] == 21
    assert sender["level"] == "42"
    assert sender["title"] == "摸鱼冠军"
    # 原有字段不受影响
    assert sender["nickname"] == "L-ZY沂沨"
    assert sender["card"] == "沂沨"


async def test_without_facts_the_four_keys_are_absent_not_empty():
    event = await _mapper(None).message(_message())
    for key in ("sex", "age", "level", "title"):
        assert key not in event["sender"], key


async def test_partial_facts_only_fill_what_is_known():
    event = await _mapper({"level": "7", "title": "", "sex": None, "age": 0}).message(_message())
    assert event["sender"]["level"] == "7"
    for key in ("title", "sex", "age"):
        assert key not in event["sender"], key


async def test_member_facts_fill_missing_sender_identity():
    facts = {"nickname": "CachedNick", "card": "CachedCard", "role": "admin"}
    event = await _mapper(facts).message(
        _message(sender_name="", card="", role="member")
    )
    assert event["sender"]["nickname"] == "CachedNick"
    assert event["sender"]["card"] == "CachedCard"
    assert event["sender"]["role"] == "admin"


async def test_member_facts_keep_explicit_identity_and_replace_card_fallback():
    facts = {"nickname": "CachedNick", "card": "CachedCard", "role": "owner"}
    explicit = await _mapper(facts).message(
        _message(sender_name="Explicit", card="ExplicitCard", role="admin")
    )
    assert explicit["sender"]["nickname"] == "Explicit"
    assert explicit["sender"]["card"] == "ExplicitCard"
    assert explicit["sender"]["role"] == "admin"

    fallback = await _mapper(facts).message(
        _message(sender_name="CardName", card="CardName", role="member")
    )
    assert fallback["sender"]["nickname"] == "CachedNick"
    assert fallback["sender"]["card"] == "CardName"
    assert fallback["sender"]["role"] == "owner"


async def test_a_private_message_never_gets_group_member_facts():
    """这四项是群成员数据；私聊消息里没有"群成员"这回事。"""
    facts = {"sex": "female", "age": 21, "level": "42", "title": "x"}
    event = await _mapper(facts).message(_message(chat_type="private", chat_id=12345))
    for key in ("sex", "age", "level", "title"):
        assert key not in event["sender"], key


def test_the_cache_is_bounded_and_scoped_per_account():
    from qsick.runtime import Runtime

    runtime = SimpleNamespace(_member_facts={}, MEMBER_FACTS_MAX=2)
    members = [
        {
            "user_id": 11, "sex": "male", "age": 20, "level": "3", "title": "",
            "nickname": "Nick", "role": "admin",
        },
        {"user_id": 12, "sex": "female", "age": 21, "level": "4", "title": "t"},
    ]
    assert Runtime.note_members(runtime, ACCOUNTS.account, 2169010946, members) == 2
    assert Runtime.member_facts(runtime, ACCOUNTS.account, 2169010946, 11)["level"] == "3"
    assert Runtime.member_facts(runtime, ACCOUNTS.account, 2169010946, 11)["nickname"] == "Nick"
    assert Runtime.member_facts(runtime, ACCOUNTS.account, 2169010946, 11)["role"] == "admin"
    # 另一个号看到的是另一份事实，不会串台
    assert Runtime.member_facts(runtime, ACCOUNTS.other, 2169010946, 11) is None
    # 上限生效：再记一个就淘汰最早的
    Runtime.note_members(runtime, ACCOUNTS.account, 2169010946, [
        {"user_id": 13, "level": "5"}])
    assert len(runtime._member_facts) == 2
    assert Runtime.member_facts(runtime, ACCOUNTS.account, 2169010946, 11) is None


def test_members_without_any_fact_are_not_cached():
    from qsick.runtime import Runtime

    runtime = SimpleNamespace(_member_facts={}, MEMBER_FACTS_MAX=100)
    assert Runtime.note_members(runtime, ACCOUNTS.account, 2169010946,
                                [{"user_id": 11}]) == 0
    assert Runtime.member_facts(runtime, ACCOUNTS.account, 2169010946, 11) is None


def test_a_card_change_is_detected_only_against_a_known_old_value():
    """群名片变更只能从"消息自带的当前名片"与缓存旧值比较出来；没有旧值就不算变更。"""
    from qsick.runtime import Runtime

    runtime = SimpleNamespace(_member_facts={}, MEMBER_FACTS_MAX=100)
    # 第一次见到：记下来，但不产生事件（没有旧值可比）
    assert Runtime.observe_card(runtime, ACCOUNTS.account, 2169010946, 1929958668, "旧名片") is None
    # 没变：不产生事件
    assert Runtime.observe_card(runtime, ACCOUNTS.account, 2169010946, 1929958668, "旧名片") is None
    # 变了：返回旧值
    assert Runtime.observe_card(runtime, ACCOUNTS.account, 2169010946, 1929958668, "新名片") == "旧名片"


def test_an_empty_old_card_is_not_a_rename():
    """从"没设过名片"到"设了名片"在客户端看来不是改名事件，不该报 group_card。"""
    from qsick.runtime import Runtime

    runtime = SimpleNamespace(_member_facts={}, MEMBER_FACTS_MAX=100)
    Runtime.observe_card(runtime, ACCOUNTS.account, 2169010946, 42, "")
    assert Runtime.observe_card(runtime, ACCOUNTS.account, 2169010946, 42, "第一个名片") is None


def test_the_member_list_card_seeds_the_comparison():
    """成员列表里带的名片是旧值；之后消息里的名片不同才算变更。"""
    from qsick.runtime import Runtime

    runtime = SimpleNamespace(_member_facts={}, MEMBER_FACTS_MAX=100)
    Runtime.note_members(runtime, ACCOUNTS.account, 2169010946,
                         [{"user_id": 42, "card": "列表里的名片", "level": "7"}])
    assert Runtime.observe_card(runtime, ACCOUNTS.account, 2169010946, 42, "列表里的名片") is None
    assert Runtime.observe_card(runtime, ACCOUNTS.account, 2169010946, 42, "改过的") == "列表里的名片"
