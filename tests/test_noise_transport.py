"""输入状态这类 `noise.*` 事件的传输层放行。

注入脚本把内核 `onInputStatusPush` 的回调写成 `{"type":"noise","cmd":"noise.input_status"}`；
`HeadlessTransport.push` 的 kind 白名单此前只认 notice / request / runtime，于是这类事件在
传输层就被拒（日志 `unsupported headless event kind`），映射层的 `_noise` 根本收不到。
"""

from __future__ import annotations

import asyncio

import pytest

from qsick.onebot.events import EventMapper
from qsick.transport.headless import HeadlessTransport


async def test_noise_events_pass_the_kind_whitelist():
    transport = HeadlessTransport()
    transport.push({
        "kind": "noise",
        "cmd": "noise.input_status",
        "instance": "C0",
        "payload": {"user_id": 2208948865, "user_uid": "u_test", "event_type": 1,
                    "status_text": "对方正在输入...", "chat_type": 1, "timestamp": 1796300000},
    })
    event = await asyncio.wait_for(transport._queue.get(), timeout=2)
    assert event.kind == "noise"
    assert event.cmd == "noise.input_status"
    assert event.json()["user_uid"] == "u_test"


async def test_a_noise_cmd_must_still_match_its_kind():
    """`noise` 放行不等于什么都能塞：cmd 前缀仍要跟 kind 一致。"""
    transport = HeadlessTransport()
    with pytest.raises(ValueError):
        transport.push({"kind": "noise", "cmd": "notice.group_card", "instance": "C0",
                        "payload": {}})


async def test_an_unknown_kind_is_still_rejected():
    transport = HeadlessTransport()
    with pytest.raises(ValueError):
        transport.push({"kind": "telemetry", "cmd": "telemetry.ping", "instance": "C0",
                        "payload": {}})


async def test_the_mapper_turns_a_noise_event_into_an_input_status_notice():
    """传输层放行之后，映射层照旧按 forward_noise 决定是否成事件。"""
    transport = HeadlessTransport()
    transport.push({
        "kind": "noise",
        "cmd": "noise.input_status",
        "instance": "C0",
        "payload": {"user_id": 2208948865, "user_uid": "u_test", "event_type": 3,
                    "status_text": "对方正在说话...", "chat_type": 1, "timestamp": 1796300000},
    })
    event = await asyncio.wait_for(transport._queue.get(), timeout=2)

    from types import SimpleNamespace

    mapper = EventMapper(SimpleNamespace(forward_noise=True), SimpleNamespace(put=lambda *_: None),
                         None, self_id=3905548034)
    mapper.uid_to_uin = lambda uid: 2208948865
    produced = await mapper.map(event)
    assert len(produced) == 1
    assert produced[0]["notice_type"] == "notify"
    assert produced[0]["sub_type"] == "input_status"
    assert produced[0]["user_id"] == 2208948865
    assert produced[0]["event_type"] == 3

    quiet = EventMapper(SimpleNamespace(forward_noise=False), SimpleNamespace(put=lambda *_: None),
                        None, self_id=3905548034)
    assert await quiet.map(event) == []
