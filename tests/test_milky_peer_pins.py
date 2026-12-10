"""Milky 新增的置顶/头像/资料动作的离线接线测试。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from qsick.onebot.actions.friend.get_peer_pins import GetPeerPinsAction
from qsick.onebot.actions.friend.set_peer_pin import SetPeerPinAction


def _ctx(calls: list[tuple[str, dict]], published: list[dict] | None = None) -> SimpleNamespace:
    class Result:
        ok = True

        def __init__(self, data):
            self.data = data

    async def call(op: str, params: dict, *_args, **_kwargs):
        calls.append((op, params))
        if op == "recent.list":
            return Result({"contacts": [
                {"chat_type": "private", "peer_uin": "1", "is_top": True},
                {"chat_type": "group", "peer_uin": "3", "is_top": True},
            ]})
        if op == "get_friend_list":
            return Result({"friends": [
                {"user_id": 1, "is_top": True},
                {"user_id": 2, "is_top": False},
            ]})
        if op == "get_group_list":
            return Result({"groups": [
                {"group_id": 3, "is_top": True},
                {"group_id": 4},
            ]})
        return Result({"ok": True})

    async def publish(event):
        if published is not None:
            published.append(event)

    runtime = SimpleNamespace(_publish=publish)
    return SimpleNamespace(call=call, account="1", protocol="milky", self_id=1, runtime=runtime)


def test_get_peer_pins_filters_both_caches():
    calls: list[tuple[str, dict]] = []
    data = asyncio.run(GetPeerPinsAction().run(_ctx(calls)))
    assert [row["user_id"] for row in data["friends"]] == [1]
    assert [row["group_id"] for row in data["groups"]] == [3]
    assert [name for name, _ in calls] == ["recent.list", "get_friend_list", "get_group_list"]


def test_set_peer_pin_passes_the_scene_and_state():
    calls: list[tuple[str, dict]] = []
    published: list[dict] = []
    asyncio.run(SetPeerPinAction().run(_ctx(calls, published), message_scene="group",
                                       peer_id=3, is_pinned=False))
    assert calls == [("peer.pin", {
        "message_scene": "group", "peer_id": 3, "is_pinned": False, "account": "1",
    })]
    assert len(published) == 1
    assert published[0]["notice_type"] == "peer_pin"
    assert published[0]["message_scene"] == "group"
    assert published[0]["peer_id"] == 3
    assert published[0]["is_pinned"] is False


def test_set_peer_pin_accepts_ob11_user_id_and_pinned():
    calls: list[tuple[str, dict]] = []
    published: list[dict] = []
    asyncio.run(SetPeerPinAction().run(_ctx(calls, published), user_id=2, pinned=False))
    assert calls == [("peer.pin", {
        "message_scene": "friend", "peer_id": 2, "is_pinned": False, "account": "1",
    })]
    assert published[0]["message_scene"] == "friend"
    assert published[0]["peer_id"] == 2
    assert published[0]["is_pinned"] is False
