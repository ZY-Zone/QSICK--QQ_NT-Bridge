"""Milky 新增的置顶/头像/资料动作的离线接线测试。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from qsick.onebot.actions.friend.get_peer_pins import GetPeerPinsAction
from qsick.onebot.actions.friend.set_peer_pin import SetPeerPinAction
from qsick.onebot.actions.loader import build_registry, load_catalog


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
        if op == "friend.list":
            return Result({"friends": [
                {"user_id": 1, "is_top": True},
                {"user_id": 2, "is_top": False},
            ]})
        if op == "group.list":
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
    assert [name for name, _ in calls] == ["recent.list", "friend.list", "group.list"]


def test_get_peer_pins_uses_signature_pin_query_without_recent_snapshot():
    calls: list[tuple[str, dict]] = []

    class Result:
        def __init__(self, data=None, *, ok=True, message=""):
            self.ok = ok
            self.data = data
            self.message = message

    async def call(op: str, params: dict, *_args, **_kwargs):
        calls.append((op, params))
        if op == "recent.list":
            return Result(ok=False, message=(
                "signature transport does not implement recent.list"
            ))
        if op == "peer.pins":
            return Result({"friends": ["u_pinned"], "groups": [3]})
        if op == "friend.list":
            return Result({"friends": [
                {"user_id": 1, "uid": "u_pinned"},
                {"user_id": 2, "uid": "u_other"},
            ]})
        if op == "group.list":
            return Result({"groups": [
                {"group_id": 3},
                {"group_id": 4},
            ]})
        return Result({"ok": True})

    ctx = SimpleNamespace(call=call, account="1", protocol="milky", self_id=1)
    data = asyncio.run(GetPeerPinsAction().run(ctx))
    assert [row["user_id"] for row in data["friends"]] == [1]
    assert [row["group_id"] for row in data["groups"]] == [3]
    assert [name for name, _ in calls] == [
        "recent.list", "peer.pins", "friend.list", "group.list",
    ]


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


def test_set_peer_pin_registry_does_not_override_is_pinned_false_with_default_alias():
    catalog = load_catalog()
    registry = build_registry({
        "actions": [
            entry for entry in catalog["actions"]
            if entry["name"] == "set_peer_pin"
        ],
    })
    calls: list[tuple[str, dict]] = []
    reply = asyncio.run(registry.dispatch(
        "set_peer_pin",
        {"message_scene": "group", "peer_id": 3, "is_pinned": False},
        _ctx(calls),
    ))
    assert reply["status"] == "ok"
    assert calls[-1][1]["is_pinned"] is False
