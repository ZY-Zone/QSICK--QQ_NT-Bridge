"""Isolated identity wiring tests; never start QQ or a transport."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from qsick.onebot.milky_bridge import BridgeError, MilkyBridge
from qsick.onebot.milky_server import register_milky_routes
from qsick.protocol.message import Message
from qsick.storage import MemoryStore


def runtime(*messages, accounts=("11",)):
    store = MemoryStore()
    for m in messages:
        store.put(m)
    calls = []
    async def invoke(name, params):
        calls.append((name, params))
        return {"status": "ok", "retcode": 0, "data": {"messages": []}}
    return SimpleNamespace(store=store, _active_accounts=lambda: accounts, invoke=invoke, calls=calls)


def msg(mid=9001, seq=7, account="11", peer=22, kind="group", native=None):
    return Message(mid, seq, 1234, kind, peer, 11, account=account, native=native or {})


def test_reverse_milky_call_uses_connection_account_not_body():
    import json
    from unittest.mock import AsyncMock, patch
    from qsick.onebot.reverse import ReverseWebSocketClient
    rt = runtime()
    rt.pipelines = object()
    client = ReverseWebSocketClient(rt, [("ws://example.invalid", "11", True, "milky", "p")])
    client._protocol_of = lambda account: "milky"
    client._send = AsyncMock()
    execute = AsyncMock(return_value={"status": "ok", "data": {}})
    with patch("qsick.onebot.milky_bridge.run_milky", execute):
        asyncio.run(client._on_message(object(), json.dumps({"action": "get_login_info",
            "params": {"account": "33"}, "echo": "e"}), "11"))
    assert execute.await_args.args[3]["account"] == "11"
    assert execute.await_args.args[4] == "e"


def test_sequence_is_resolved_not_used_as_id():
    rt = runtime(msg())
    action, params = asyncio.run(MilkyBridge(rt).prepare("recall_group_message", {"account": "11", "group_id": 22, "message_seq": 7}))
    assert action == "delete_msg"
    assert params == {"account": "11", "message_id": 9001}


def test_scope_and_account_miss_calls_history_not_mutation():
    rt = runtime(msg(account="33"), msg(mid=9002, peer=44))
    with pytest.raises(BridgeError, match="not found"):
        asyncio.run(MilkyBridge(rt).prepare("recall_group_message", {"account": "11", "group_id": 22, "message_seq": 7}))
    assert rt.calls == [("get_group_msg_history", {"account": "11", "group_id": 22, "message_seq": 7, "count": 20})]


def test_accounts_fail_closed_and_unique_profile_can_bind():
    rt = runtime(accounts=("11", "33"))
    bridge = MilkyBridge(rt)
    with pytest.raises(BridgeError, match="ambiguous"):
        bridge.account({})
    assert bridge.account({"account": "33"}) == "33"
    rt._network_profiles_for = lambda _: [{"protocol": "milky", "enabled": True, "kind": "http", "account": "11"}]
    assert bridge.account({}) == "11"


def test_essence_requires_real_random():
    rt = runtime(msg(native={"msgRandom": 314}))
    action, params = asyncio.run(MilkyBridge(rt).prepare("set_group_essence_message", {"account": "11", "group_id": 22, "message_seq": 7, "is_set": False}))
    assert action == "delete_essence_msg"
    assert params["msg_seq"] == 7 and params["msg_random"] == 314
    default_action, _ = asyncio.run(MilkyBridge(rt).prepare("set_group_essence_message", {"account": "11", "group_id": 22, "message_seq": 7}))
    assert default_action == "set_essence_msg"
    rt.store.put(msg())
    with pytest.raises(BridgeError, match="msg_random"):
        asyncio.run(MilkyBridge(rt).prepare("set_group_essence_message", {"account": "11", "group_id": 22, "message_seq": 7, "is_set": True}))


def test_forward_without_context_uses_longmsg_resource():
    action, params = asyncio.run(MilkyBridge(runtime()).prepare(
        "get_forwarded_messages", {"account": "11", "forward_id": "resource"}))
    assert action == "get_forward_msg"
    assert params == {"account": "11", "id": "resource"}


def test_forward_context_from_account_scoped_cache():
    from qsick.protocol.elements import Element
    message = msg()
    message.elements = [Element("forward", {"id": "resource"})]
    rt = runtime(message)
    action, params = asyncio.run(MilkyBridge(rt).prepare("get_forwarded_messages", {"account": "11", "forward_id": "resource"}))
    assert action == "get_forward_msg"
    assert params == {"account": "11", "id": "resource", "chat_type": "group",
                      "chat_id": 22, "root_msg_id": "9001"}


def test_account_instance_store_is_consulted():
    rt = runtime()
    instance_store = MemoryStore()
    instance_store.put(msg())
    rt.instances = SimpleNamespace(names=lambda: ["C1"], get=lambda _: SimpleNamespace(account="11", store=instance_store))
    action, params = asyncio.run(MilkyBridge(rt).prepare("recall_group_message", {"account": "11", "group_id": 22, "message_seq": 7}))
    assert action == "delete_msg" and params["message_id"] == 9001


def test_primary_cache_collision_fails_closed():
    rt = runtime(msg(account="33"))
    rt.cache_store = MemoryStore()
    rt.cache_store.put(msg())
    with pytest.raises(BridgeError, match="different conversation/account"):
        asyncio.run(MilkyBridge(rt).prepare("get_message", {"account": "11", "message_scene": "group", "peer_id": 22, "message_seq": 7}))
    assert not rt.calls


def test_native_history_resolution_still_invokes_actions():
    rt = runtime()
    async def invoke(name, params):
        rt.calls.append((name, params))
        return {"status": "ok", "data": {"messages": [{"message_id": 999, "message_seq": 7, "message_type": "private", "user_id": 22}]}}
    rt.invoke = invoke
    action, params = asyncio.run(MilkyBridge(rt).prepare("get_message", {"account": "11", "message_scene": "friend", "peer_id": 22, "message_seq": 7}))
    assert action == "get_msg" and params["message_id"] == 999
    assert rt.calls[0][0] == "get_friend_msg_history"


def test_send_enrich_uses_actual_receipt():
    rt = runtime(msg())
    async def invoke(name, params):
        rt.calls.append((name, params))
        return {"status": "ok", "data": {"message_id": 9001, "message_type": "group", "group_id": 22, "message_seq": 7, "time": 1234}}
    rt.invoke = invoke
    result = asyncio.run(MilkyBridge(rt).enrich("send_group_message", {"account": "11", "group_id": 22}, {"status": "ok", "data": {"message_id": 9001}}))
    assert result["data"]["message_seq"] == 7
    assert result["data"]["time"] == 1234
    assert rt.calls[0][0] == "get_msg"


def test_server_predecode_and_api_formatter_and_auth():
    rt = runtime(msg())
    seen = []
    adapter = SimpleNamespace(format_api_reply=lambda api, result: {"api": api, "result": result})
    def decode(*args):
        seen.append(args)
        raise AssertionError("resolved message APIs must precede decode")
    pipelines = SimpleNamespace(protocol=lambda _: adapter, decode_action=decode)
    app = FastAPI()
    # Paths are supplied explicitly: the router mounts only the transports a listener selected,
    # so a call without them would mount nothing at all.
    register_milky_routes(app, rt, SimpleNamespace(pipelines=pipelines),
                          lambda req: req.headers.get("authorization") == "Bearer test",
                          api_path="/api/{api}", sse_path="/event", ws_path="/event")
    with TestClient(app) as client:
        assert client.post("/api/recall_group_message", json={}).status_code == 401
        response = client.post("/api/recall_group_message", headers={"authorization": "Bearer test"}, json={"group_id": 22, "message_seq": 7})
    assert response.json()["api"] == "recall_group_message"
    assert rt.calls == [("delete_msg", {"account": "11", "message_id": 9001})]
    assert not seen


def test_forward_with_empty_res_id_falls_back_to_the_message_id():
    """本客户端的转发元素 `res_id` 是空的，所以 forward_id 只能按"这条消息自己的 id"解释。

    实测形状：`{"res_id": "", "summary": "查看3条转发消息", "content": [], "data": "<json>"}`。
    底层 `get_forward_msg` 接受消息 id + 会话上下文（实机验证过能取回真实节点）。
    """
    from qsick.protocol.elements import Element

    message = msg()
    message.elements = [Element("forward", {"res_id": "", "summary": "查看3条转发消息"})]
    action, params = asyncio.run(MilkyBridge(runtime(message)).prepare(
        "get_forwarded_messages", {"account": "11", "forward_id": str(message.message_id)}))
    assert action == "get_forward_msg"
    assert params == {"account": "11", "id": str(message.message_id),
                      "chat_type": "group", "chat_id": 22,
                      "root_msg_id": str(message.message_id)}


def test_forward_id_without_context_also_uses_longmsg_resource():
    from qsick.protocol.elements import Element

    message = msg()
    message.elements = [Element("forward", {"res_id": "", "summary": "查看3条转发消息"})]
    action, params = asyncio.run(MilkyBridge(runtime(message)).prepare(
        "get_forwarded_messages", {"account": "11", "forward_id": "404404"}))
    assert action == "get_forward_msg"
    assert params == {"account": "11", "id": "404404"}


def test_a_duplicate_sequence_prefers_the_real_message():
    """同一 seq 有两条：QQ 把灰条（原生元素类型 8）当独立事件再发一次，复用了原消息的 seq。

    实测 1.6–2.7% 的缓存消息是这样，于是按 seq 定位一律报 ambiguous——哪怕其中只有一条是真消息。
    """
    from qsick.protocol.elements import Element

    # 独立的 account/群/seq：`_sent_seqs` 是模块级缓存，复用别的用例的键会走"自己刚发的"捷径，
    # 那样测不到重复判定。
    real = Message(9101, 5, 1234, "group", 88, 77, account="77",
                   elements=[Element("text", {"text": "hi"}), Element("at", {"qq": "1"}),
                             Element("text", {"text": " there"})])
    grey = Message(9102, 5, 1250, "group", 88, 0, account="77",
                   elements=[Element("unknown", {"native": {"elementType": 8}})])
    action, params = asyncio.run(MilkyBridge(runtime(real, grey, accounts=("77",))).prepare(
        "recall_group_message", {"account": "77", "group_id": 88, "message_seq": 5}))
    assert action == "delete_msg" and params["message_id"] == 9101


def test_indistinguishable_duplicates_still_fail_closed():
    """两条都"像消息"时不能挑一个：撤错消息比拒绝更糟。"""
    from qsick.protocol.elements import Element

    first = Message(9201, 6, 1234, "group", 99, 77, account="77",
                    elements=[Element("text", {"text": "a"})])
    second = Message(9202, 6, 1234, "group", 99, 77, account="77",
                     elements=[Element("text", {"text": "b"})])
    with pytest.raises(BridgeError, match="ambiguous"):
        asyncio.run(MilkyBridge(runtime(first, second, accounts=("77",))).prepare(
            "recall_group_message", {"account": "77", "group_id": 99, "message_seq": 6}))


def test_store_scan_asks_for_the_accounts_own_window():
    """`_stored` 必须按账号要窗口，不能"取最新 N 条再筛"。

    替身只实现旧签名 `recent(limit)`：那也要能用（退回旧调用），只是窗口可能被别的号挤占。
    """
    from qsick.protocol.elements import Element

    class OldStyleStore:
        def __init__(self, rows):
            self.rows = rows
            self.asked = []

        def recent(self, limit):          # 旧签名：不接受 account
            self.asked.append(limit)
            return self.rows[:limit]

    store = OldStyleStore([msg(mid=9101, seq=5)])
    rt = SimpleNamespace(store=store, _active_accounts=lambda: ("11",))
    bridge = MilkyBridge(rt)
    stored = bridge._stored("11")
    assert [m.message_id for m in stored] == [9101]
    assert store.asked == [2000], "旧实现应退回 recent(limit)"


def test_custom_face_urls_are_projected_from_the_face_records():
    """规范要 `{urls}`，底层给 `{count, faces}`；收藏表情项自带 http(s) 的 url。"""

    class Result(dict):
        pass

    rt = SimpleNamespace(_active_accounts=lambda: ("11",))
    bridge = MilkyBridge(rt)
    result = {"status": "ok", "data": {"count": 3, "faces": [
        {"url": "https://p.qpic.cn/qq_expression/11/a/0", "emoPath": "D:\\x.jpg"},
        {"url": "https://p.qpic.cn/qq_expression/11/b/0"},
        {"url": "https://p.qpic.cn/qq_expression/11/a/0"},          # 重复的不重复给
        {"url": "D:\\local\\only.jpg"},                              # 本机路径不是 URL
        {"emoPath": "D:\\no\\url.jpg"},
    ]}}
    out = asyncio.run(bridge.enrich("get_custom_face_url_list", {"account": "11"}, result))
    assert out["data"] == {"urls": ["https://p.qpic.cn/qq_expression/11/a/0",
                                   "https://p.qpic.cn/qq_expression/11/b/0"]}


def test_custom_face_urls_leave_a_failed_result_alone():
    rt = SimpleNamespace(_active_accounts=lambda: ("11",))
    bridge = MilkyBridge(rt)
    failed = {"status": "failed", "retcode": 1502, "data": None, "message": "boom"}
    assert asyncio.run(bridge.enrich("get_custom_face_url_list", {}, failed)) is failed


def test_forward_nodes_are_unwrapped_from_the_onebot_envelope():
    """底层回 OneBot 的 `{message: [{type:'node', data:…}]}`，Milky 要 `{messages: [{…}]}`。

    这一层不转换的话，`_forward` 拿到的是外层包装，于是报"缺 message_seq/avatar_url"——
    而载荷其实已经给了这两个字段。
    """
    rt = SimpleNamespace(_active_accounts=lambda: ("11",))
    bridge = MilkyBridge(rt)
    node = {"message_seq": 273, "sender_name": "x", "avatar_url": "https://q.qlogo.cn/x",
            "time": 1700000000, "segments": []}
    result = {"status": "ok", "data": {"message": [{"type": "node", "data": node}]}}
    out = asyncio.run(bridge.enrich("get_forwarded_messages", {}, result))
    assert out["data"] == {"messages": [node]}


def test_forward_result_without_nodes_is_left_alone():
    rt = SimpleNamespace(_active_accounts=lambda: ("11",))
    bridge = MilkyBridge(rt)
    failed = {"status": "failed", "retcode": 1502, "data": None, "message": "boom"}
    assert asyncio.run(bridge.enrich("get_forwarded_messages", {}, failed)) is failed


def test_the_earlier_of_two_duplicates_wins_when_both_look_like_messages():
    """序列表决：真实消息先到，重存的行/灰条后到，所以并列时取更早的那条。"""
    from qsick.protocol.elements import Element

    original = Message(9301, 8, 1000, "group", 44, 77, account="77",
                       elements=[Element("text", {"text": "a"})])
    restamped = Message(9302, 8, 1300, "group", 44, 77, account="77",
                        elements=[Element("text", {"text": "b"})])
    chosen = MilkyBridge._preferred([restamped, original])
    assert chosen is not None and chosen.message_id == 9301


def test_forward_context_is_read_from_persistent_index():
    class Store:
        def recent(self, *args, **kwargs):
            return []

        def forward_contexts(self, forward_id, *, account=""):
            assert forward_id == "persisted-resource"
            assert account == "11"
            return [{"chat_type": "group", "chat_id": 22, "message_id": "321",
                     "seen_at": 2, "context_kind": "forward"}]

    rt = runtime()
    rt.store = Store()
    action, params = asyncio.run(MilkyBridge(rt).prepare(
        "get_forwarded_messages", {"account": "11", "forward_id": "persisted-resource"}))
    assert action == "get_forward_msg"
    assert params == {"account": "11", "id": "persisted-resource",
                      "chat_type": "group", "chat_id": 22,
                      "root_msg_id": "321"}
