"""事件按账号分流。

实测暴露的现象：绑到 390***8034 的 3098 端口同时吐出了 220***8865 的群消息，`self_id` 跟着
事件来源跳。反向 WS 早就有这条判断，正向 EventHub 没有——两份实现各自演化就会这样。
"""

from __future__ import annotations

from identities import ACCOUNTS

import asyncio
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "protocols")):
    if entry not in sys.path:
        sys.path.insert(0, entry)


# ------------------------------------------------------------------ 判断本身

def test_delivers_matches_the_same_account():
    from qsick.onebot.routing import delivers

    assert delivers(ACCOUNTS.account, ACCOUNTS.account) is True


def test_delivers_rejects_another_account():
    """这就是实测里那条串号：连接绑 390***8034，事件属于 220***8865。"""
    from qsick.onebot.routing import delivers

    assert delivers(ACCOUNTS.account, ACCOUNTS.other) is False


@pytest.mark.parametrize("owner,wanted", [
    ("", ACCOUNTS.account),          # 连接没绑定账号：老配置或单账号，放行
    (ACCOUNTS.account, ""),          # 事件没有 self_id：无从判断，放行
    ("", ""),
])
def test_delivers_lets_unknown_through(owner, wanted):
    """任一侧为空时放行。

    多送一条是可见的杂音，丢一条是静默的功能缺失——所以"不知道"不该当成"不匹配"。
    """
    from qsick.onebot.routing import delivers

    assert delivers(owner, wanted) is True


def test_event_account_reads_self_id():
    from qsick.onebot.routing import event_account

    assert event_account({"self_id": int(ACCOUNTS.other)}) == ACCOUNTS.other
    assert event_account({"self_id": ACCOUNTS.account}) == ACCOUNTS.account
    assert event_account({}) == ""
    assert event_account({"self_id": None}) == ""


def test_owner_of_prefers_account_then_instance():
    from qsick.onebot.pipeline import Connection
    from qsick.onebot.routing import owner_of

    assert owner_of(Connection(key="k", kind="sse", protocol="onebotv11",
                               account=ACCOUNTS.account)) == ACCOUNTS.account
    # 历史配置可能只填了 instance。
    assert owner_of(Connection(key="k", kind="sse", protocol="onebotv11",
                               instance=ACCOUNTS.other)) == ACCOUNTS.other
    assert owner_of(Connection(key="k", kind="sse", protocol="onebotv11")) == ""


# ------------------------------------------------------- 正向 EventHub 的分流

class _Queue:
    def __init__(self) -> None:
        self.items: list[str] = []

    def put_nowait(self, item: str) -> None:
        self.items.append(item)


class _Pipelines:
    """原样返回事件，让帧按连接自己的协议名入表。"""

    def encode_events(self, protocol: str, event: dict) -> list[dict]:
        return [event]


def _hub_with(connections):
    from qsick.onebot.server import EventHub

    hub = EventHub(pipelines=_Pipelines())
    queues = []
    for connection in connections:
        queue = _Queue()
        hub._sse[queue] = connection
        queues.append(queue)
    return hub, queues


def test_forward_broadcast_skips_other_accounts():
    """实测复现：一个端点只该收到自己账号的事件。"""
    from qsick.onebot.pipeline import Connection

    mine = Connection(key="a", kind="sse", protocol="onebotv11", account=ACCOUNTS.account)
    other = Connection(key="b", kind="sse", protocol="onebotv11", account=ACCOUNTS.other)
    hub, (mine_q, other_q) = _hub_with([mine, other])

    asyncio.run(hub.broadcast({"post_type": "message", "self_id": int(ACCOUNTS.account),
                               "message_type": "group", "group_id": 1}))
    assert mine_q.items, "本账号的事件应当送到"
    assert not other_q.items, "另一个账号的连接不该收到"


def test_forward_broadcast_still_works_for_an_unbound_connection():
    """没绑定账号的连接（单账号部署、老配置）行为不变。"""
    from qsick.onebot.pipeline import Connection

    loose = Connection(key="a", kind="sse", protocol="onebotv11")
    hub, (queue,) = _hub_with([loose])

    asyncio.run(hub.broadcast({"post_type": "message", "self_id": int(ACCOUNTS.other)}))
    assert queue.items


# ------------------------------------------------------------- 连接注册带账号

def test_every_forward_registration_carries_the_account():
    """四处注册点都必须带上账号，否则 broadcast 无从判断。"""
    onebot = (ROOT / "src" / "qsick" / "onebot")
    for name in ("server.py", "milky_server.py"):
        text = (onebot / name).read_text(encoding="utf-8")
        calls = re.findall(r"hub\.connection\((?:[^()]|\([^()]*\))*\)", text)
        assert calls, f"{name}: 找不到 hub.connection 调用"
        for call in calls:
            assert "account=" in call, f"{name}: 这个注册点没带账号 -> {call}"


def test_the_v11_listener_passes_its_profile_account():
    text = (ROOT / "src" / "qsick" / "onebot" / "server.py").read_text(encoding="utf-8")
    assert text.count("account=config.account") >= 2, "v11 的 WS 与 SSE 都要带"
    # Milky 的注册调用在文件末尾；取最后一次出现在调用里的位置。
    call = text.rindex("register_milky_routes(")
    assert "account=config.account" in text[call:], "Milky 的注册也要把账号传下去"


def test_milky_registration_accepts_and_uses_the_account():
    import inspect

    from qsick.onebot import milky_server

    signature = inspect.signature(milky_server.register_milky_routes)
    assert "account" in signature.parameters
    # 两个传输都要把它放到 Connection 上。
    source = inspect.getsource(milky_server.register_milky_routes)
    assert source.count("account=account") >= 2


# ------------------------------------------------------------------- 心跳

def test_heartbeat_is_emitted_per_account():
    """单个心跳带的是主实例账号；按账号分流后，别的账号的监听器会一条都收不到。

    所以心跳改成每个已登录账号各发一份——每个连接拿到与自己配置一致的 `self_id`。
    """
    text = (ROOT / "src" / "qsick" / "runtime.py").read_text(encoding="utf-8")
    start = text.index("async def _heartbeat(")
    body = text[start:start + 1600]
    assert "_active_accounts()" in body
    assert "for account in accounts:" in body
    # 在线状态要按账号取，不能拿主实例的顶替所有号。
    assert "state.logged_in" in body


def test_lifecycle_uses_the_connection_account():
    text = (ROOT / "src" / "qsick" / "onebot" / "server.py").read_text(encoding="utf-8")
    start = text.index('"meta_event_type": "lifecycle"')
    body = text[start - 200:start + 900]
    assert "connection.account" in body, "连接建立时的 self_id 必须是本连接的账号"


# ------------------------------------------------------------------ /api/status

def test_status_lists_every_account():
    """`uin` 是"主实例"单值视图；两账号时它只报其中一个，看起来像在服务另一个号。

    这里扫源码而不是构造一个双账号运行时：要断言的是"`info()` 里有这一项"，
    而方法头现在带一段说明和几步前置计算，窗口要够宽才能覆盖到字典本体。
    """
    text = (ROOT / "src" / "qsick" / "runtime.py").read_text(encoding="utf-8")
    start = text.index("def info(self)")
    # 下一个同类缩进的方法（`\n    def `）就是 `info()` 的结尾；方法体里还有 8 空格缩进的嵌套函数，
    # 用 "def " 直接找会停在那上面。
    end = text.find("\n    def ", start + 20)
    body = text[start:end if end > 0 else len(text)]
    assert '"accounts": self._active_accounts()' in body
    assert '"primary_account": self.primary_account' in body
    # 原字段保留：已有消费者读它。
    assert '"uin": login.uin' in body


# --------------------------------------------------- report_self_message 正向生效

def _self_sent_event(account: str = ACCOUNTS.account) -> dict:
    """本账号发给群里的消息——`report_self_message` 管的就是这一类。"""
    return {"post_type": "message_sent", "message_type": "group", "self_id": int(account),
            "group_id": ACCOUNTS.group, "user_id": int(account)}


def _incoming_event(account: str = ACCOUNTS.account) -> dict:
    """别人发到群里的消息：即使 `user_id` 与账号不同，也不该被这个开关影响。"""
    return {"post_type": "message", "message_type": "group", "self_id": int(account),
            "group_id": ACCOUNTS.group, "user_id": int(ACCOUNTS.other)}


def test_report_self_off_hides_own_outgoing_on_the_forward_path():
    """实测过的缺陷：这个开关在界面里对每种配置都显示、也都保存，但正向 HTTP/SSE/WS 上不生效。"""
    from qsick.onebot.pipeline import Connection
    from qsick.onebot.routing import delivers_event

    quiet = Connection(key="a", kind="sse", protocol="onebotv11",
                       account=ACCOUNTS.account, report_self=False)
    assert delivers_event(quiet, _self_sent_event()) is False


def test_report_self_off_still_delivers_other_peoples_messages():
    """关掉的是「自己发的」，不是「群里的消息」——挡住后者就是把过滤做成了封禁。"""
    from qsick.onebot.pipeline import Connection
    from qsick.onebot.routing import delivers_event

    quiet = Connection(key="a", kind="sse", protocol="onebotv11",
                       account=ACCOUNTS.account, report_self=False)
    assert delivers_event(quiet, _incoming_event()) is True


def test_report_self_on_keeps_own_outgoing():
    from qsick.onebot.pipeline import Connection
    from qsick.onebot.routing import delivers_event

    chatty = Connection(key="a", kind="sse", protocol="onebotv11",
                        account=ACCOUNTS.account, report_self=True)
    assert delivers_event(chatty, _self_sent_event()) is True


def test_a_private_chat_with_yourself_is_not_hidden():
    """给自己发消息是普通会话；把它当成自发消息藏掉会让一个正常的登录看起来像坏的。"""
    from qsick.onebot.routing import is_self_sent_to_others

    assert is_self_sent_to_others({
        "post_type": "message_sent", "message_type": "private",
        "self_id": int(ACCOUNTS.account), "user_id": int(ACCOUNTS.account), "target_id": ACCOUNTS.account}) is False


def test_the_forward_broadcast_honours_the_switch():
    from qsick.onebot.pipeline import Connection

    quiet = Connection(key="a", kind="sse", protocol="onebotv11",
                       account=ACCOUNTS.account, report_self=False)
    hub, (queue,) = _hub_with([quiet])

    asyncio.run(hub.broadcast(_self_sent_event()))
    assert not queue.items, "关掉上报后不该收到自己的 message_sent"

    asyncio.run(hub.broadcast(_incoming_event()))
    assert queue.items, "别人的消息仍要送到"


def test_the_listener_carries_report_self_from_its_profile(tmp_path):
    """取值来自 profile，与 account 同源——两处都从同一条 profile 投影。"""
    from qsick import network_profiles
    from qsick.config import RuntimeConfig

    config = RuntimeConfig(data_dir=str(tmp_path))
    network_profiles.save(config, [
        {"id": "p1", "kind": "http", "name": "v11", "protocol": "onebotv11",
         "instance": ACCOUNTS.account, "enabled": True, "host": "127.0.0.1", "port": 3098,
         "path": "/", "token": "", "report_self_message": True},
        {"id": "p2", "kind": "http", "name": "quiet", "protocol": "onebotv11",
         "instance": ACCOUNTS.account, "enabled": True, "host": "127.0.0.1", "port": 3099,
         "path": "/", "token": "", "report_self_message": False},
    ])
    listeners, _ = network_profiles.derive_listeners(config, network_profiles.load(config))
    by_port = {item.port: item for item in listeners}
    assert by_port[3098].report_self_message is True
    assert by_port[3099].report_self_message is False


def test_every_forward_registration_passes_report_self():
    """四处注册点都要带上，否则那个配置项在某条传输上仍然静默不生效。"""
    onebot = ROOT / "src" / "qsick" / "onebot"
    for name in ("server.py", "milky_server.py"):
        text = (onebot / name).read_text(encoding="utf-8")
        calls = re.findall(r"hub\.connection\((?:[^()]|\([^()]*\))*\)", text)
        for call in calls:
            assert "report_self=" in call, f"{name}: 这个注册点没带 report_self -> {call}"


def test_an_unkeyworded_connection_keeps_reporting():
    """没有 profile 支撑的连接（测试、内部调用）不能因为默认值变化而丢掉自发消息。"""
    from qsick.onebot.pipeline import Connection

    assert Connection(key="a", kind="sse", protocol="onebotv11").report_self is True
