from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_plugin():
    spec = importlib.util.spec_from_file_location(
        "gitignore_plugin", ROOT / "plugins" / "gitignore" / "plugin.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.GitignorePlugin


class Log:
    def __getattr__(self, name):
        def write(*args, **kwargs):
            return None
        return write


class Ctx:
    def __init__(self, config: dict, target: dict | None = None):
        self.config = config
        self.target = target or {}
        self.calls: list[tuple[str, dict]] = []
        self.log = Log()

    def read_config(self, default):
        return dict(self.config)

    async def call(self, action, **params):
        self.calls.append((action, params))
        return {"status": "ok", "retcode": 0, "data": dict(self.target)}

    async def send_group_msg(self, group_id, message, *, account="", auto_escape=None):
        self.calls.append(("send_group_msg", {
            "group_id": group_id, "message": message, "account": account,
        }))
        return {"ok": True}

    async def send_private_msg(self, user_id, message, *, account="", auto_escape=None):
        self.calls.append(("send_private_msg", {
            "user_id": user_id, "message": message, "account": account,
        }))
        return {"ok": True}


class Element:
    def __init__(self, type, data=None, raw=None):
        self.type = type
        self.data = data or {}
        self.raw = raw or {}


class Message:
    def __init__(self, *, text="取", elements=None, raw=None, account="10001",
                 chat_type="group", chat_id=20001, sender_uin=30001,
                 message_id=42, seq=7):
        self.account = account
        self.chat_type = chat_type
        self.chat_id = chat_id
        self.sender_uin = sender_uin
        self.message_id = message_id
        self.seq = seq
        self.text = text
        self.raw = raw or {}
        self.elements = elements if elements is not None else [
            Element("text", {"text": text}),
        ]

    @property
    def is_group(self):
        return self.chat_type == "group"


TARGET = {
    "message_id": 99,
    "message_seq": 123,
    "message_type": "group",
    "group_id": 20001,
    "time": 1700000000,
    "sender": {"user_id": 30002, "nickname": "Alice", "card": ""},
    "message": [
        {"type": "text", "data": {"text": "hello "}},
        {"type": "image", "data": {"file_name": "a.jpg", "url": "https://img.test/a.jpg"}},
        {"type": "text", "data": {"text": " world"}},
    ],
}


def _reply_elements(text="取"):
    return [
        Element("reply", {"message_id": "99", "seq": "123"}),
        Element("text", {"text": text}),
    ]


def test_default_command_fetches_replied_message_and_quotes_command():
    Plugin = _load_plugin()
    plugin = Plugin()
    ctx = Ctx({"whitelist": []}, TARGET)
    asyncio.run(plugin.on_load(ctx))
    asyncio.run(plugin.on_message(
        Message(elements=_reply_elements("取"), text="取"), ctx))

    get = next(params for action, params in ctx.calls if action == "get_msg")
    assert get == {"message_id": "99", "account": "10001"}

    reply = next(params for action, params in ctx.calls if action == "send_group_msg")
    assert reply["group_id"] == 20001
    assert reply["account"] == "10001"
    assert reply["message"][0] == {"type": "reply", "data": {"id": "42"}}
    text = reply["message"][1]["data"]["text"]
    assert "OneBot v11" in text
    assert "Alice（30002）" in text
    assert "hello" in text and "world" in text
    assert "[图片] a.jpg" in text
    assert "https://img.test/a.jpg" in text


def test_protocol_aliases_are_case_insensitive_and_default_is_obv11():
    Plugin = _load_plugin()
    for command, expected in [
        ("取OBV11", "OneBot v11"),
        ("取Ob", "OneBot v11"),
        ("取ONEBOT", "OneBot v11"),
        ("取OneBotV11", "OneBot v11"),
        ("取MILKY", "Milky"),
    ]:
        plugin = Plugin()
        ctx = Ctx({"whitelist": []}, TARGET)
        asyncio.run(plugin.on_load(ctx))
        asyncio.run(plugin.on_message(
            Message(elements=_reply_elements(command), text=command), ctx))
        reply = next(params for action, params in ctx.calls if action == "send_group_msg")
        assert expected in reply["message"][1]["data"]["text"], command


def test_space_between_command_and_protocol_is_not_a_command():
    Plugin = _load_plugin()
    plugin = Plugin()
    ctx = Ctx({"whitelist": []}, TARGET)
    asyncio.run(plugin.on_load(ctx))
    asyncio.run(plugin.on_message(
        Message(elements=_reply_elements("取 onebotv11"), text="取 onebotv11"), ctx))
    assert ctx.calls == []


def test_no_reply_asks_for_a_message():
    Plugin = _load_plugin()
    plugin = Plugin()
    ctx = Ctx({"whitelist": []}, TARGET)
    asyncio.run(plugin.on_load(ctx))
    asyncio.run(plugin.on_message(Message(text="取", elements=[Element("text", {"text": "取"})]), ctx))
    assert not any(action == "get_msg" for action, _ in ctx.calls)
    reply = next(params for action, params in ctx.calls if action == "send_group_msg")
    assert reply["message"][1]["data"]["text"] == "请指定要取的消息"


def test_whitelist_empty_allows_and_nonempty_filters_silently():
    Plugin = _load_plugin()
    plugin = Plugin()
    ctx = Ctx({"whitelist": []}, TARGET)
    asyncio.run(plugin.on_load(ctx))
    asyncio.run(plugin.on_message(Message(elements=_reply_elements(), text="取"), ctx))
    assert any(action == "get_msg" for action, _ in ctx.calls)

    plugin = Plugin()
    blocked = Ctx({"whitelist": [99999]}, TARGET)
    asyncio.run(plugin.on_load(blocked))
    asyncio.run(plugin.on_message(Message(elements=_reply_elements(), text="取"), blocked))
    assert blocked.calls == []


def test_self_is_hardcoded_blacklisted_even_if_whitelisted():
    Plugin = _load_plugin()
    plugin = Plugin()
    ctx = Ctx({"whitelist": [30001]}, TARGET)
    asyncio.run(plugin.on_load(ctx))
    asyncio.run(plugin.on_message(
        Message(account="30001", sender_uin=30001, elements=_reply_elements(), text="取"), ctx))
    assert ctx.calls == []


def test_direct_objectmsg_avoids_get_msg():
    Plugin = _load_plugin()
    plugin = Plugin()
    target = {"message_type": "group", "group_id": 20001,
              "sender": {"user_id": 30002, "nickname": "Bob"},
              "message": [{"type": "text", "data": {"text": "direct"}}]}
    message = Message(elements=[
        Element("text", {"text": "取"}),
    ], raw={"reply": {"objectMsg": target}}, text="取")
    ctx = Ctx({"whitelist": []})
    asyncio.run(plugin.on_load(ctx))
    asyncio.run(plugin.on_message(message, ctx))
    assert not any(action == "get_msg" for action, _ in ctx.calls)
    reply = next(params for action, params in ctx.calls if action == "send_group_msg")
    assert "direct" in reply["message"][1]["data"]["text"]


def test_private_reply_targets_private_chat():
    Plugin = _load_plugin()
    plugin = Plugin()
    ctx = Ctx({"whitelist": []}, TARGET)
    asyncio.run(plugin.on_load(ctx))
    asyncio.run(plugin.on_message(
        Message(chat_type="private", chat_id=30001, elements=_reply_elements(), text="取"), ctx))
    reply = next(params for action, params in ctx.calls if action == "send_private_msg")
    assert reply["user_id"] == 30001
    assert reply["message"][0] == {"type": "reply", "data": {"id": "42"}}
