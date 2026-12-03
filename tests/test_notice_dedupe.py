"""通知去重：同一件事从两条通道各来一次时只发一次。

灰条消息与包推送（olpush）是两条独立通道，会对同一件事各报一次 —— 例如本号入群（灰条
MEMBER_ADD 与包推送 85）、退群（灰条 QUIT 与 34）、好友申请。消息去重只对消息生效（键里有
message_id），所以通知必须自己挡一次，否则客户端会看到重复事件，去审批第二次还会失败。
"""

from __future__ import annotations

import asyncio


def _notice(kind: str, **fields):
    event = {"post_type": "notice", "notice_type": kind, "self_id": 3905548034,
             "time": 1796130000}
    event.update(fields)
    return event


async def test_a_group_increase_reported_twice_is_published_once(runtime):
    event = _notice("group_increase", group_id=2169010946, user_id=3905548034,
                    sub_type="approve", operator_id=1234)
    await runtime._publish(dict(event))
    await runtime._publish(dict(event))
    # 第二次被挡下，且计入"重复"统计——不是悄悄丢掉。
    assert runtime.events_duplicate >= 1


async def test_the_two_channels_may_disagree_on_sub_type_and_still_be_one_event(runtime):
    """灰条说 approve、包推送按类型码说 invite —— 同一件事，不能因为措辞不同就发两次。"""
    await runtime._publish(_notice("group_increase", group_id=2169010946,
                                   user_id=3905548034, sub_type="approve"))
    await runtime._publish(_notice("group_increase", group_id=2169010946,
                                   user_id=3905548034, sub_type="invite"))
    assert runtime.notice_deduper.duplicates == 1


async def test_pokes_are_not_deduped(runtime):
    """戳一戳本来就可以连续出现；去重会把真实事件吃掉。"""
    for _ in range(3):
        await runtime._publish(_notice("notify", sub_type="poke", group_id=2169010946,
                                       user_id=1, target_id=2))
    assert runtime.notice_deduper.duplicates == 0


async def test_a_ban_and_its_lift_within_the_window_are_two_events(runtime):
    await runtime._publish(_notice("group_ban", group_id=2169010946, user_id=5,
                                   sub_type="ban", duration=60, operator_id=1))
    await runtime._publish(_notice("group_ban", group_id=2169010946, user_id=5,
                                   sub_type="lift_ban", duration=0, operator_id=1))
    assert runtime.notice_deduper.duplicates == 0


async def test_a_second_recall_of_a_different_message_is_not_a_duplicate(runtime):
    await runtime._publish(_notice("group_recall", group_id=2169010946, user_id=5,
                                   message_id=1001, operator_id=1))
    await runtime._publish(_notice("group_recall", group_id=2169010946, user_id=5,
                                   message_id=1002, operator_id=1))
    assert runtime.notice_deduper.duplicates == 0


async def test_messages_are_left_to_the_message_deduper(runtime):
    """这条键只管通知：消息有自己的去重（键里有 message_id），不该被这里吃掉。"""
    key = runtime._notice_dedupe_key({"post_type": "message", "message_type": "group"})
    assert key is None


async def test_the_counter_is_visible_in_the_status_snapshot(runtime):
    """`events_duplicate` 混着消息重复；想确认通知去重生效，只看这一个专用计数。"""
    await runtime._publish(_notice("group_increase", group_id=2169010946, user_id=3905548034,
                                   sub_type="approve"))
    await runtime._publish(_notice("group_increase", group_id=2169010946, user_id=3905548034,
                                   sub_type="approve"))
    snapshot = runtime.info()
    assert snapshot["notice_duplicates"] == 1
