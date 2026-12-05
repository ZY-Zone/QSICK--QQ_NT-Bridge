"""`action_list` / `event_list` 两个自描述动作。

两种协议都必须能回答：动作清单里包含这两个元动作自身，客户端拉一次即可知道
"这个协议端能做什么"。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from qsick.onebot.actions import build_registry
from qsick.onebot.meta import ONEBOT_EVENTS


def _dispatch(registry, name: str):
    ctx = SimpleNamespace(runtime=SimpleNamespace(registry=registry))
    # 真实调用（runtime.invoke）会带上 account；元动作必须能容忍这类额外参数。
    return asyncio.run(registry.dispatch(name, {"account": "10001"}, ctx))


def test_onebot_action_list_includes_itself_and_events():
    registry = build_registry()
    reply = _dispatch(registry, "action_list")

    assert reply["status"] == "ok"
    data = reply["data"]
    names = data["actions"]
    assert data["count"] == len(names)
    assert "action_list" in names
    assert "event_list" in names
    # 常见的动作仍然在：清单不是只列元动作。
    assert "send_msg" in names
    assert "get_peer_pins" in names
    assert "set_peer_pin" in names
    assert len(names) > 200


def test_onebot_event_list_is_flat_and_complete():
    registry = build_registry()
    reply = _dispatch(registry, "event_list")

    assert reply["status"] == "ok"
    data = reply["data"]
    events = data["events"]
    assert data["count"] == len(events) == len(ONEBOT_EVENTS)
    for expected in (
        "message.private",
        "notice.group_recall",
        "notice.notify.poke",
        "notice.peer_pin",
        "request.friend",
        "meta_event.heartbeat",
    ):
        assert expected in events


def test_milky_action_list_covers_supported_apis():
    from protocols.milky.adapter import MilkyProtocol

    protocol = MilkyProtocol()
    reply = protocol.local_reply("action_list")
    assert reply is not None and reply["status"] == "ok"
    names = reply["data"]["actions"]
    assert reply["data"]["count"] == len(names)
    for expected in ("action_list", "event_list", "send_private_message", "get_group_list",
                     "get_peer_pins", "set_peer_pin"):
        assert expected in names


def test_milky_event_list_matches_converter():
    from protocols.milky.adapter import MilkyProtocol
    from protocols.milky import events

    protocol = MilkyProtocol()
    reply = protocol.local_reply("event_list")
    assert reply is not None
    assert reply["data"]["events"] == list(events.EVENT_TYPES)
    assert "message_receive" in reply["data"]["events"]
    assert "peer_pin_change" in reply["data"]["events"]
    assert "qsick_extension" in reply["data"]["events"]


def test_milky_impl_info_counts_meta_actions():
    from protocols.milky.adapter import MilkyProtocol
    from protocols.milky import actions

    caps = MilkyProtocol().capabilities()
    assert caps["apis_supported"] == (
        len(actions.SUPPORTED) + len(actions.DYNAMIC) + len(actions.META_APIS)
    )
