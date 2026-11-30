"""双协议实测暴露的缺陷，逐条钉住。

每条都来自 `milky实现/实测-能力矩阵.csv` 里的一行实测（外部研究目录，不入库），测试名里带上现象，
这样将来失败时不必回头翻报告。
"""

from __future__ import annotations

from identities import ACCOUNTS

import asyncio
import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "protocols")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

PAYLOAD = ROOT / "src" / "qsick" / "headless_actions.cjs"


# --------------------------------------------------------------- emoji like

class _Store:
    def __init__(self) -> None:
        self.items: dict[int, object] = {}

    def get(self, key):
        return self.items.get(key)


class _Ctx:
    def __init__(self) -> None:
        self.store = _Store()
        self.seen: list[tuple[str, dict]] = []


@pytest.fixture()
def ctx_with_recorder(monkeypatch):
    """Capture what the action hands to the payload instead of calling it."""
    from qsick.onebot.actions.interaction import set_msg_emoji_like as module

    calls: list[tuple[str, dict]] = []

    async def fake_call(_ctx, op, params, what, **kwargs):
        calls.append((op, dict(params)))
        return {"message_id": params.get("message_id", ""), "emoji_id": params.get("emoji_id", ""),
                "set": params.get("set", True), "chat_type": "group"}

    monkeypatch.setattr(module, "call", fake_call)
    context = _Ctx()
    context.seen = calls
    return context


def test_emoji_like_does_not_blow_up_on_the_set_parameter(ctx_with_recorder):
    """实测：任何参数组合都报 `'bool' object is not callable`。

    参数名 `set` 是 OneBot 的字段名，遮蔽了内建 `set()`；旧代码第 54 行 `set(payload)`
    调用的正是那个布尔值。`&` 两边都要先求值，所以与调用方式无关，必然抛错。
    """
    from qsick.onebot.actions.interaction.set_msg_emoji_like import _handle

    result = asyncio.run(_handle(ctx_with_recorder, message_id="123",
                                 emoji_id="1", set=True, group_id=ACCOUNTS.group))
    assert result["message_id"] == "123"
    op, params = ctx_with_recorder.seen[0]
    assert op == "message.emoji_like"
    assert params["set"] is True


def test_emoji_like_defaults_to_the_cache_when_no_chat_is_named(ctx_with_recorder):
    """显式给了会话就直接用；没给才查缓存——旧代码用一个恒真的表达式把这一步跳过了。"""
    from qsick.onebot.actions.interaction.set_msg_emoji_like import _handle

    asyncio.run(_handle(ctx_with_recorder, message_id="123", emoji_id="1",
                        set=True, group_id=ACCOUNTS.group))
    assert ctx_with_recorder.seen[0][1]["group_id"] == ACCOUNTS.group

    # 不给会话：缓存里也没有，于是不该凭空造一个 group_id 出来。
    ctx_with_recorder.seen.clear()
    asyncio.run(_handle(ctx_with_recorder, message_id="999", emoji_id="1", set=True))
    params = ctx_with_recorder.seen[0][1]
    assert "group_id" not in params and "user_id" not in params


# -------------------------------------------------------------------- poke

def test_poke_treats_zero_group_as_no_group():
    """实测：好友戳一戳报 `group_id must be a positive safe integer`。

    `friend_poke` 的 `group_id` 有数值默认值 0，旧代码把这个 0 送进 `id()` 校验，于是
    一次**好友**戳一戳死在它根本不该走到的群号检查上。
    """
    source = PAYLOAD.read_text(encoding="utf-8")
    start = source.index("if (op === 'poke.send')")
    body = source[start:start + 3000]
    code = "\n".join(line for line in body.splitlines()
                     if not line.strip().startswith("//"))
    assert "p.group_id === 0 || p.group_id === '0'" in code, "0 必须当作没有群"
    assert "const isGroup = hasGroup;" in code


def test_friend_poke_never_sends_a_group_id():
    from qsick.onebot.actions.interaction import friend_poke as module

    calls = []

    async def fake_call(_ctx, op, params, what, **kwargs):
        calls.append((op, dict(params)))
        return {}

    original = module.call
    module.call = fake_call
    try:
        asyncio.run(module._handle(object(), user_id=int(ACCOUNTS.other), group_id=0))
    finally:
        module.call = original
    assert calls[0][1] == {"user_id": int(ACCOUNTS.other)}, "好友戳一戳不该带 group_id"


def test_group_poke_requires_a_group():
    from qsick.onebot.actions.interaction import group_poke as module
    from qsick.onebot.actions.base import ActionError

    with pytest.raises(ActionError):
        asyncio.run(module._handle(object(), user_id=int(ACCOUNTS.other), group_id=0))


def test_send_poke_omits_the_group_when_there_is_none():
    from qsick.onebot.actions.interaction import send_poke as module

    calls = []

    async def fake_call(_ctx, op, params, what, **kwargs):
        calls.append(dict(params))
        return {}

    original = module.call
    module.call = fake_call
    try:
        asyncio.run(module._handle(object(), user_id=int(ACCOUNTS.other), group_id=0))
        asyncio.run(module._handle(object(), user_id=int(ACCOUNTS.other), group_id=ACCOUNTS.group))
    finally:
        module.call = original
    assert calls[0] == {"user_id": int(ACCOUNTS.other)}
    assert calls[1] == {"user_id": int(ACCOUNTS.other), "group_id": ACCOUNTS.group}


# --------------------------------------------------------- v11 account bind

def test_the_listener_carries_the_profile_account(tmp_path):
    """实测：v11 端点不传 account 时拒绝执行，传了之后才按配置的 instance 走。

    网络配置写了 instance=390***8034，但监听器对象上没有这个字段，于是 server 无从解析。
    """
    from qsick import network_profiles
    from qsick.config import RuntimeConfig

    config = RuntimeConfig(data_dir=str(tmp_path))
    network_profiles.save(config, [
        {"id": "p1", "kind": "http", "name": "v11", "protocol": "onebotv11",
         "instance": ACCOUNTS.account, "enabled": True, "host": "127.0.0.1", "port": 3098,
         "path": "/", "token": ""},
    ])
    listeners, _ = network_profiles.derive_listeners(
        config, network_profiles.load(config))
    assert listeners, "应至少派生出一个监听器"
    assert listeners[0].account == ACCOUNTS.account


def test_the_v11_server_injects_the_bound_account():
    source = (ROOT / "src" / "qsick" / "onebot" / "server.py").read_text(encoding="utf-8")
    start = source.index("async def _run_action(")
    body = source[start:start + 1600]
    assert "config.account" in body, "必须用监听器的 account 兜底"
    assert 'protocol != "milky"' in body, "Milky 有自己的解析与错误码，不能再注入"
    assert '"account" not in params' in body, "调用方显式给了就不能覆盖"


def test_an_explicit_account_still_wins():
    """调用方自己指定账号时，端点绑定的值不该把它盖掉。"""
    source = (ROOT / "src" / "qsick" / "onebot" / "server.py").read_text(encoding="utf-8")
    start = source.index("async def _run_action(")
    code = source[start:start + 1600]
    # 注入发生在一个显式的 not-in 判断里，顺序上早于 handlers；没有无条件覆盖的写法。
    assert 'params = {**params, "account": config.account}' in code
    unconditionally = re.search(r'params\["account"\]\s*=', code)
    assert unconditionally is None


# ---------------------------------------------------------------- reply 段

def test_milky_reply_accepts_the_spec_field():
    """实测：Milky 规范要 `message_seq`，旧实现只认 `message_id`/`id`。

    按规范写的客户端因此完全无法回复消息。
    """
    from protocols.milky import codec

    part = codec.segment_to_part({"type": "reply", "data": {"message_seq": 1515}})
    assert part == {"kind": "reply", "message_seq": "1515"}


def test_milky_reply_keeps_the_old_spellings_working():
    from protocols.milky import codec

    assert codec.segment_to_part({"type": "reply", "data": {"id": "7"}}) == {
        "kind": "reply", "id": "7"}
    assert codec.segment_to_part({"type": "reply", "data": {"message_id": "7"}}) == {
        "kind": "reply", "id": "7"}


def test_a_sequence_is_never_stored_as_a_message_id():
    """两者都是整数，这是最容易混的一处：混了会引用到**另一条**消息。"""
    from protocols.milky import codec

    part = codec.segment_to_part({"type": "reply", "data": {"message_seq": 1515}})
    assert "id" not in part


def test_milky_emits_message_seq_when_it_has_one():
    """出站方向同样按规范：有 seq 就写 message_seq。"""
    from protocols.milky import codec

    assert codec.part_to_segment({"kind": "reply", "id": "1", "seq": "1515"}) == {
        "type": "reply", "message_seq": 1515}


def test_an_incoming_reply_keeps_its_sequence():
    """载荷给了 message_id 和 seq；内部段以前只留 id，把 seq 丢了。"""
    source = (ROOT / "src" / "qsick" / "protocol" / "elements.py").read_text(encoding="utf-8")
    start = source.index('if t == "reply":')
    body = source[start:start + 900]
    assert 'data = {"id": str(ident)}' in body
    assert 'data["seq"] = str(d["seq"])' in body


def test_the_bridge_resolves_a_reply_sequence_before_sending():
    source = (ROOT / "src" / "qsick" / "onebot" / "milky_bridge.py").read_text(encoding="utf-8")
    assert "async def resolve_reply_seqs(" in source
    start = source.index("async def resolve_reply_seqs(")
    body = source[start:start + 2200]
    assert '"send_group_message"' in body and '"send_private_message"' in body
    assert "await self._resolve(" in body, "靠既有的 seq->id 查找，不另造一套"
    # 调用点必须在 prepare 之前，两条路径看到同一个已解析的 body。
    runner = source.index("async def run_milky(")
    calls = source[runner:runner + 1800]
    assert calls.index("resolve_reply_seqs") < calls.index("bridge.prepare")


# ------------------------------------------------------------- 精华参数补齐

def test_essence_fills_the_group_from_the_send_index():
    """只给 message_id 时，群号从本进程的发送索引里补。

    内核对精华操作的入参里没有 msgId，只有 `{groupCode, msgSeq, msgRandom}`；而
    `getMsgsIncludeSelf` 又必须先知道群号。本进程发出的消息不进消息缓存，所以发送索引是唯一
    记得它属于哪个群的地方——NapCat 用的是同样思路的双向索引（`message-unique`）。
    """
    from qsick.onebot.actions.extended._essence_params import essence_params
    from qsick.onebot.milky_bridge import remember_sent

    remember_sent(ACCOUNTS.account, "group", ACCOUNTS.group, 4321, 7787704765996392791)

    class Store:
        def get(self, _key):
            return None

    class Ctx:
        store = Store()
        account = ACCOUNTS.account

    params = essence_params("set_essence_msg", Ctx(), "7787704765996392791",
                            None, None, None)
    assert params["group_id"] == ACCOUNTS.group
    assert params["msg_seq"] == "4321"
    # 随机数不在这里编：交给载荷用 getMsgsIncludeSelf 查，比在 Python 侧猜可靠。
    assert "msg_random" not in params


def test_essence_refuses_when_the_group_cannot_be_determined():
    """群号补不出来就明确失败——它是载荷去查序号与随机数的前提，猜不得。"""
    from qsick.onebot.actions.base import ActionError
    from qsick.onebot.actions.extended._essence_params import essence_params

    class Store:
        def get(self, _key):
            return None

    class Ctx:
        store = Store()
        account = ACCOUNTS.account

    with pytest.raises(ActionError) as caught:
        essence_params("set_essence_msg", Ctx(), "1234567890", None, None, None)
    text = str(caught.value)
    assert "group_id" in text
    assert "neither in the send index nor in the message cache" in text


def test_essence_uses_explicit_values_verbatim():
    from qsick.onebot.actions.extended._essence_params import essence_params

    class Ctx:
        store = None

    params = essence_params("delete_essence_msg", Ctx(), "5", ACCOUNTS.group, 1493, 998877)
    assert params["group_id"] == ACCOUNTS.group
    assert params["msg_seq"] == "1493"
    assert params["msg_random"] == "998877"


def test_both_essence_actions_share_one_resolution_helper():
    """两个动作的内核参数集完全一样；分成两份实现只会让其中一份先漂。"""
    directory = ROOT / "src" / "qsick" / "onebot" / "actions" / "extended"
    for name in ("set_essence_msg.py", "delete_essence_msg.py"):
        text = (directory / name).read_text(encoding="utf-8")
        assert "from ._essence_params import essence_params" in text
        assert "_RANDOM_KEYS" not in text, "补齐规则只有一处"


def test_the_payload_looks_the_pair_up_the_way_napcat_does():
    """缓存里没有时，走内核 `getMsgsIncludeSelf` —— NapCat 就是这么做的。

    `addGroupEssence` / `removeGroupEssence` 的入参里根本没有 msgId，只有
    `{groupCode, msgSeq, msgRandom}`；NapCat 的 OneBot 动作先按 message_id 把这一对查出来
    （`apis/group.ts:396-409`）。只靠消息缓存补不出来，因为本进程发出的消息在没开自身消息上报时
    根本不进缓存。
    """
    source = PAYLOAD.read_text(encoding="utf-8")
    start = source.index("if (op === 'group.essence.set'")
    body = source[start:start + 2600]
    code = "\n".join(line for line in body.splitlines()
                     if not line.strip().startswith("//"))
    assert "getMsgsIncludeSelf" in code
    assert "String(groupId)" in code, "peerUid 用群号，与 NapCat 一致"
    assert "record.msgRandom" in code and "record.msgSeq" in code
    # 查不到时必须如实失败，不能拿 0 顶上（会把另一条消息设成精华）。
    assert "NOT_FOUND" in code


# ------------------------------------------------- Milky 表情回应与 seq 记录

def test_milky_reaction_resolves_the_sequence_to_a_message_id():
    """实测：`send_group_message_reaction` 报 `missing required parameter 'message_id'`。

    规范给的是 `message_seq`，而表情回应动作要 `message_id`，旧实现把序号整个丢掉了。
    """
    from qsick.onebot.milky_bridge import MilkyBridge, remember_sent

    class Runtime:
        store = None
        _logins = {}

        def _active_accounts(self):
            return {ACCOUNTS.account}

    remember_sent(ACCOUNTS.account, "group", ACCOUNTS.group, 9001, 7787708098679109786)
    bridge = MilkyBridge(Runtime())
    name, params = asyncio.run(bridge.prepare("send_group_message_reaction", {
        "account": ACCOUNTS.account, "group_id": ACCOUNTS.group, "message_seq": 9001,
        "reaction": "1", "is_add": True}))
    assert name == "set_msg_emoji_like"
    assert params["message_id"] == 7787708098679109786
    assert params["emoji_id"] == "1"
    assert params["set"] is True


def test_an_unknown_reaction_sequence_fails_closed():
    """解析不到就拒绝——猜一个 message_id 会给**另一条**消息加表情回应。"""
    from qsick.onebot.milky_bridge import BridgeError, MilkyBridge

    class Runtime:
        store = None
        _logins = {}

        def _active_accounts(self):
            return {ACCOUNTS.account}

        def store_recent(self, *_args, **_kwargs):
            return []

        @property
        def instances(self):
            return None

    bridge = MilkyBridge(Runtime())
    with pytest.raises(BridgeError):
        asyncio.run(bridge.prepare("send_group_message_reaction", {
            "account": ACCOUNTS.account, "group_id": ACCOUNTS.group, "message_seq": 987654,
            "reaction": "1"}))


def test_sending_records_the_sequence_for_both_protocols():
    """`remember_sent` 以前只在 Milky 的发送路径上调用。

    于是通过 OneBot v11 发出的消息记不下 (seq, id)，之后任何按序号解析的调用都找不到它——
    reply、表情回应、撤回都会失败。
    """
    source = (ROOT / "src" / "qsick" / "onebot" / "actions" / "base.py").read_text(encoding="utf-8")
    start = source.index("async def send_message(")
    body = source[start:start + 2200]
    assert "from ..milky_bridge import remember_sent" in body
    assert "remember_sent(ctx.account" in body
    # 记账失败不能让一次成功的发送变成失败。
    assert "except Exception:  # noqa: BLE001 - bookkeeping must never fail a successful send" in body


def test_the_recorded_pair_is_readable_by_the_resolver():
    from qsick.onebot.milky_bridge import recall_sent, remember_sent

    remember_sent(ACCOUNTS.account, "group", ACCOUNTS.group, 12345, 7787704765996392791)
    assert recall_sent(ACCOUNTS.account, "group", ACCOUNTS.group, 12345) == 7787704765996392791
