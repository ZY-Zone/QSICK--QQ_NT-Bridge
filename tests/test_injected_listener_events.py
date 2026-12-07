"""注入脚本新补的三类内核回调，落到协议层时的形状。

DLL 侧（`ipc_probe.cpp` 的 `kBridge`）新增：
  onKickedOffLine      → events.jsonl: {type:'notice', cmd:'notice.bot_offline', payload:{…}}
  onInputStatusPush    → events.jsonl: {type:'noise',  cmd:'noise.input_status', payload:{chat,user_id,…}}
  onRecvOnlineFileMsg  → 交给既有消息管线（type:'message'）

这里钉住 Python 侧会把这些 cmd 变成什么事件：C++ 那边的字符串没法单测，但"信封 → 事件"这一层
必须可回归，否则下一次改注入脚本又要靠实机撞。
"""

from __future__ import annotations

from types import SimpleNamespace

import json

from qsick.onebot.events import EventMapper
from qsick.protocol.message import Message
from qsick.storage import MemoryStore
from qsick.transport.base import PacketEvent

SELF = 3905548034


def _mapper(*, forward_noise: bool = False) -> EventMapper:
    config = SimpleNamespace(forward_noise=forward_noise)
    mapper = EventMapper(config, SimpleNamespace(put=lambda *_: None), None, self_id=SELF)
    return mapper


def _event(type_: str, cmd: str, payload: dict) -> PacketEvent:
    return PacketEvent(cmd=cmd, body=json.dumps(payload).encode(), kind=type_,
                       instance=str(SELF), account=str(SELF))


async def test_a_kicked_notice_becomes_bot_offline():
    """被踢下线：形状与 NapCat 的 BotOfflineEvent 对齐。

    NapCat 是 `new BotOfflineEvent(core, kick.tipsTitle, kick.tipsDesc)`，而那个类的构造参数
    就叫 tag / message —— 所以报文里 `tag` 是**标题**、`message` 是**描述**，不是 "kicked"。
    """
    payload = {"user_id": SELF, "tag": "你已被移出登录", "message": "其他设备登录"}
    events = await _mapper().map(_event("notice", "notice.bot_offline", payload))
    assert len(events) == 1
    event = events[0]
    assert event["post_type"] == "notice"
    assert event["notice_type"] == "bot_offline"
    assert event["user_id"] == SELF
    assert event["tag"] == "你已被移出登录"
    assert event["message"] == "其他设备登录"


async def test_input_status_is_dropped_unless_noise_is_forwarded():
    """默认不转发输入状态；打开 forward_noise 才成为事件（与既有开关语义一致）。"""
    payload = {"chat": {"type": "private", "id": 3660169217}, "user_id": 3660169217,
               "event_type": 1}
    assert await _mapper().map(_event("noise", "noise.input_status", payload)) == []

    events = await _mapper(forward_noise=True).map(_event("noise", "noise.input_status", payload))
    assert len(events) == 1
    assert events[0]["notice_type"] == "notify"
    assert events[0]["sub_type"] == "input_status"
    assert events[0]["chat"] == payload["chat"]
    assert events[0]["user_id"] == 3660169217


async def test_input_status_resolves_the_uid_in_python():
    """内核回调只给 uid（实抓：fromUin 是 u_...），载荷侧的映射表常常不够，由 Python 解析。"""
    payload = {"chat": {"type": "private", "id": 3660169217}, "user_id": 0,
               "user_uid": "u_DufmRtOqBTIx91zx2sEoNg", "event_type": 2, "status_text": "",
               "chat_type": 1, "timestamp": 1796301883}
    mapper = _mapper(forward_noise=True)
    mapper.uid_to_uin = lambda uid: 3660169217 if uid == "u_DufmRtOqBTIx91zx2sEoNg" else ""
    events = await mapper.map(_event("noise", "noise.input_status", payload))
    assert len(events) == 1
    assert events[0]["user_id"] == 3660169217
    assert events[0]["event_type"] == 2
    assert events[0]["sub_type"] == "input_status"


async def test_input_status_is_dropped_when_the_uid_cannot_be_resolved():
    """解析不出号码就丢弃——发一条 user_id=0 的"有人在输入"没有意义。"""
    payload = {"user_id": 0, "user_uid": "u_unknown", "event_type": 2, "chat_type": 1}
    mapper = _mapper(forward_noise=True)
    mapper.uid_to_uin = lambda uid: ""
    assert await mapper.map(_event("noise", "noise.input_status", payload)) == []


async def test_essence_and_reaction_notices_resolve_message_id_from_seq():
    """A gray tip names the target only by seq; consumers need the real id."""
    store = MemoryStore()
    store.put(Message(
        message_id=9001, seq=77, time=1, chat_type="group", chat_id=456,
        sender_uin=321, sender_name="sender",
    ))
    mapper = EventMapper(SimpleNamespace(forward_noise=False), store, None, self_id=SELF)

    essence = await mapper.map(_event("notice", "notice.essence", {
        "group_id": 456, "message_id": 0, "message_seq": "77",
        "operator_id": 654, "sub_type": "add",
    }))
    assert essence[0]["message_id"] == 9001
    assert essence[0]["message_seq"] == "77"
    assert essence[0]["sender_id"] == 321

    reaction = await mapper.map(_event("notice", "notice.group_msg_emoji_like", {
        "group_id": 456, "user_id": 654, "message_seq": "77",
        "is_add": True, "likes": [{"emoji_id": "128", "count": 1}],
    }))
    assert reaction[0]["message_id"] == 9001
    assert reaction[0]["message_seq"] == "77"
