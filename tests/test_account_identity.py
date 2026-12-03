"""Identity must follow the request's account, not the runtime's primary one.

Found by live testing: with two accounts logged in (220***8865 and 390***8034), every Milky
`get_login_info` reported 220***8865 -- even when the request body pinned 390***8034 and the
network profile was owned by 390***8034. `ActionContext.login` is a runtime-wide view
("at least one instance is logged in"), so `self_id` was the primary account no matter which
account the request named.
"""
from __future__ import annotations

from identities import ACCOUNTS

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from qsick.transport.base import LoginState  # noqa: E402


def context(account: str, logins: dict, primary: str):
    """A real ActionContext over a runtime that has two accounts logged in."""
    from qsick.onebot.context import ActionContext

    runtime = SimpleNamespace(_logins=logins, self_id=int(primary) if primary.isdigit() else 0)
    return ActionContext(
        runtime=runtime,
        transport=SimpleNamespace(),
        config=SimpleNamespace(),
        store=SimpleNamespace(),
        rkey=None,
        media=None,
        login=SimpleNamespace(logged_in=True, online=True, uin=primary, nickname="primary",
                              kicked=False, security_kicked=False, kick_reason=""),
        account=account,
    )


def two_accounts():
    return {
        ACCOUNTS.other: LoginState(logged_in=True, uin=ACCOUNTS.other, nickname="owner", online=True),
        ACCOUNTS.account: LoginState(logged_in=True, uin=ACCOUNTS.account, nickname="member", online=True),
    }


def test_self_id_follows_the_requested_account():
    logins = two_accounts()
    assert context(ACCOUNTS.account, logins, ACCOUNTS.other).self_id == int(ACCOUNTS.account)
    assert context(ACCOUNTS.other, logins, ACCOUNTS.other).self_id == int(ACCOUNTS.other)


def test_self_id_falls_back_when_no_account_is_pinned():
    """An instance name is not a uin; the runtime view is still the right answer there."""
    logins = two_accounts()
    assert context("", logins, ACCOUNTS.account).self_id == int(ACCOUNTS.account)
    assert context("C0", logins, ACCOUNTS.account).self_id == int(ACCOUNTS.account)


def test_login_state_is_matched_by_uin_not_by_key():
    """Headless instances key the map by instance id; pipe sessions key it by uin."""
    logins = {"C0": LoginState(logged_in=True, uin="111111", nickname="headless", online=True)}
    state = context("111111", logins, "111111").login_state_for()
    assert state is not None and state.nickname == "headless"
    assert context("999999", logins, "111111").login_state_for() is None


def test_get_login_info_answers_for_the_requested_account():
    from qsick.onebot.actions.system.get_login_info import _handle

    logins = two_accounts()
    owner = asyncio.run(_handle(context(ACCOUNTS.other, logins, ACCOUNTS.other)))
    member = asyncio.run(_handle(context(ACCOUNTS.account, logins, ACCOUNTS.other)))
    assert owner == {"user_id": int(ACCOUNTS.other), "nickname": "owner"}
    assert member == {"user_id": int(ACCOUNTS.account), "nickname": "member"}


def test_get_status_reports_the_requested_account():
    from qsick.onebot.actions.system.get_status import _handle

    logins = two_accounts()
    result = asyncio.run(_handle(context(ACCOUNTS.account, logins, ACCOUNTS.other)))
    assert result["user_id"] == int(ACCOUNTS.account)


def runtime_with_rows(rows, logins, primary):
    """A runtime whose session rows are the WebUI's own snapshot.

    `account_status` is bound to the real implementation on purpose: `get_status` and the heartbeat
    both go through it, so the tests must exercise that one function rather than a stub.
    """
    from qsick.runtime import Runtime

    runtime = SimpleNamespace(_logins=logins, self_id=int(primary), session_rows=lambda: rows)
    runtime.account_status = lambda uin: Runtime.account_status(runtime, uin)
    return runtime


def context_with_rows(account, rows, logins, primary):
    from qsick.onebot.context import ActionContext

    return ActionContext(
        runtime=runtime_with_rows(rows, logins, primary),
        transport=SimpleNamespace(), config=SimpleNamespace(), store=SimpleNamespace(),
        rkey=None, media=None,
        login=SimpleNamespace(logged_in=True, online=True, uin=primary, nickname="primary",
                              kicked=False, security_kicked=False, kick_reason=""),
        account=account,
    )


def test_get_status_reads_the_same_snapshot_the_webui_renders():
    """`get_status` 与账号页必须同一口径：都读 `session_rows()`。

    以前它读 `ctx.login`（运行时级视图），于是 online/good 是"至少有一个号在线"、
    nickname 取主实例 —— 两个号分别请求会得到除 user_id 外完全相同的三个字段。
    """
    from qsick.onebot.actions.system.get_status import _handle

    rows = [
        {"tmp_id": "a", "running": True, "logged_in": True, "phase": "ready",
         "account": {"uin": ACCOUNTS.other, "nickname": "owner"}},
        {"tmp_id": "b", "running": True, "logged_in": True, "phase": "ready",
         "account": {"uin": ACCOUNTS.account, "nickname": "member"}},
    ]
    logins = two_accounts()
    owner = asyncio.run(_handle(context_with_rows(ACCOUNTS.other, rows, logins, ACCOUNTS.other)))
    member = asyncio.run(_handle(context_with_rows(ACCOUNTS.account, rows, logins, ACCOUNTS.other)))
    assert owner == {"online": True, "good": True,
                     "user_id": int(ACCOUNTS.other), "nickname": "owner"}
    assert member == {"online": True, "good": True,
                      "user_id": int(ACCOUNTS.account), "nickname": "member"}


def test_get_status_reports_one_account_offline_while_another_is_up():
    """正是旧实现的破绽：另一个号在线时，这个号也必须报离线。"""
    from qsick.onebot.actions.system.get_status import _handle

    rows = [
        {"tmp_id": "a", "running": True, "logged_in": True, "phase": "ready",
         "account": {"uin": ACCOUNTS.other, "nickname": "owner"}},
        # 停掉的会话仍带着原账号（`as_row()` 特意保留），否则这一行没法归给任何号。
        {"tmp_id": "b", "running": False, "logged_in": False, "phase": "unstarted",
         "account": {"uin": ACCOUNTS.account, "nickname": "member"}},
    ]
    logins = two_accounts()
    down = asyncio.run(_handle(context_with_rows(ACCOUNTS.account, rows, logins, ACCOUNTS.other)))
    up = asyncio.run(_handle(context_with_rows(ACCOUNTS.other, rows, logins, ACCOUNTS.other)))
    assert down["online"] is False and down["good"] is False
    assert up["online"] is True and up["good"] is True


def test_get_status_falls_back_when_the_account_has_no_session_row():
    """非 pipe 部署没有会话行，仍要按请求账号回答。"""
    from qsick.onebot.actions.system.get_status import _handle

    logins = two_accounts()
    result = asyncio.run(_handle(context_with_rows(ACCOUNTS.account, [], logins, ACCOUNTS.other)))
    assert result["user_id"] == int(ACCOUNTS.account)
    assert result["nickname"] == "member"
    assert result["online"] is True


def test_active_accounts_comes_from_the_session_rows():
    """概览页的账号列表与账号页同源，否则两处会各说一套。"""
    from qsick.runtime import Runtime

    up = {"tmp_id": "a", "running": True, "logged_in": True,
          "account": {"uin": ACCOUNTS.other, "nickname": "owner"}}
    down = {"tmp_id": "b", "running": False, "logged_in": False, "account": {}}
    runtime = SimpleNamespace(_logins=two_accounts(), session_rows=lambda: [up, down])
    assert Runtime._active_accounts(runtime) == [ACCOUNTS.other]


def test_active_accounts_falls_back_to_the_login_map_without_rows():
    from qsick.runtime import Runtime

    runtime = SimpleNamespace(_logins=two_accounts(), session_rows=lambda: [])
    assert Runtime._active_accounts(runtime) == sorted([ACCOUNTS.other, ACCOUNTS.account])


def test_a_stopped_session_still_names_its_account():
    """停掉的会话必须还能归给它的号，否则 `get_status` 与账号页都说不清"谁离线了"。"""
    from qsick.transport.session_link import SessionState

    state = SessionState(uin=ACCOUNTS.account, nickname="member", connected=False,
                         closing=True, ready=False)
    row = state.as_row()
    assert row["logged_in"] is False
    assert row["account"] == {"uin": ACCOUNTS.account, "nickname": "member"}


def test_a_state_frame_without_a_nickname_does_not_erase_the_one_we_have():
    """昵称是"补"出来的：会话只在解析到之后才报，空值覆盖会把已有的名字冲掉。"""
    from qsick.transport.session_link import SessionLink

    link = SessionLink(port=1, token="")
    link._consume('{"type":"state","uin":"' + ACCOUNTS.account + '","nickname":"member"}')
    assert link.state.nickname == "member"
    link._consume('{"type":"state","uin":"' + ACCOUNTS.account + '"}')
    assert link.state.nickname == "member"
    assert link.state.as_row()["account"]["nickname"] == "member"


def test_a_state_frame_rejects_another_sessions_id():
    """端口会被复用，别人的帧不能被当成本会话的状态。"""
    from qsick.transport.session_link import SessionLink

    link = SessionLink(port=1, token="", name="mine")
    link._consume('{"type":"state","sessionid":"other","uin":"' + ACCOUNTS.account + '"}')
    assert link.state.uin == ""


def test_the_heartbeat_reports_the_same_status_as_get_status():
    """心跳里的 status 与 get_status 必须同源，否则同一个号会两种说法。"""
    from qsick.onebot.events import EventMapper

    rows = [
        {"tmp_id": "a", "running": True, "logged_in": True,
         "account": {"uin": ACCOUNTS.other, "nickname": "owner"}},
        {"tmp_id": "b", "running": False, "logged_in": False,
         "account": {"uin": ACCOUNTS.account, "nickname": "member"}},
    ]
    logins = two_accounts()
    runtime = SimpleNamespace(_logins=logins, self_id=int(ACCOUNTS.other), session_rows=lambda: rows)

    mapper = EventMapper(SimpleNamespace(), SimpleNamespace(), None, self_id=int(ACCOUNTS.account))
    mapper.account_status = lambda uin: _runtime_account_status(runtime, uin)
    heartbeat = mapper._heartbeat()
    assert heartbeat["self_id"] == int(ACCOUNTS.account)
    # 这个号停着，另一个号在线 —— 心跳必须跟着这个号说离线。
    assert heartbeat["status"] == {"online": False, "good": False}

    mapper_up = EventMapper(SimpleNamespace(), SimpleNamespace(), None, self_id=int(ACCOUNTS.other))
    mapper_up.account_status = lambda uin: _runtime_account_status(runtime, uin)
    assert mapper_up._heartbeat()["status"] == {"online": True, "good": True}


def test_the_heartbeat_falls_back_to_the_runtime_wide_view_without_a_resolver():
    """没有按账号的来源时也要发心跳，宁可粗一点。"""
    from qsick.onebot.events import EventMapper

    mapper = EventMapper(SimpleNamespace(), SimpleNamespace(), None, self_id=int(ACCOUNTS.account))
    mapper.login = SimpleNamespace(logged_in=True)
    assert mapper._heartbeat()["status"] == {"online": True, "good": True}
    mapper.login = SimpleNamespace(logged_in=False)
    assert mapper._heartbeat()["status"] == {"online": False, "good": False}


def _runtime_account_status(runtime, account):
    from qsick.runtime import Runtime

    return Runtime.account_status(runtime, account)


def test_get_msg_finds_the_message_in_the_accounts_own_store():
    """`ctx.store` 是主实例的空库；真实消息在账号自己的实例库里。

    原先只查 `ctx.store`，于是每条消息都"不在缓存里"，转问载荷的 `messageRefs`（会话一重启
    就空），最后报"这条消息本会话没见过"——像消息不存在，其实是查错了库。
    """
    from qsick.onebot.actions.message.get_msg import _handle
    from qsick.protocol.elements import Element
    from qsick.protocol.message import Message
    from qsick.storage import MemoryStore

    primary = MemoryStore()          # 主实例库：空
    account_store = MemoryStore()    # 请求账号自己的实例库：有消息
    message = Message(7001, 11, 1700000000, "group", 22, 33, account=ACCOUNTS.account,
                      elements=[Element("text", {"text": "found"})])
    account_store.put(message)

    hub = SimpleNamespace(names=lambda: ["C1"],
                          get=lambda _: SimpleNamespace(account=ACCOUNTS.account, store=account_store))
    runtime = SimpleNamespace(_logins=two_accounts(), store=primary, cache_store=primary, instances=hub)
    from qsick.onebot.context import ActionContext

    ctx = ActionContext(runtime=runtime, transport=SimpleNamespace(), config=SimpleNamespace(),
                        store=primary, rkey=None, media=None,
                        login=SimpleNamespace(logged_in=True, online=True, uin=ACCOUNTS.account,
                                              nickname="member", kicked=False,
                                              security_kicked=False, kick_reason=""),
                        account=ACCOUNTS.account)
    out = asyncio.run(_handle(ctx, message_id=7001))
    assert out["message_id"] == 7001
    assert "found" in str(out)


def test_get_msg_falls_back_to_the_payload_when_no_store_has_it():
    from qsick.onebot.actions.message.get_msg import _handle
    from qsick.storage import MemoryStore

    calls = []

    async def fake_call(ctx, op, params, where=""):
        calls.append((op, params))
        return {"message_id": 7002, "time": 1, "chat": {"type": "group", "id": 22},
                "sender": {"uin": 33, "nickname": "x"}, "elements": []}

    import qsick.onebot.actions.message.get_msg as module

    original = module.call
    module.call = fake_call
    try:
        runtime = SimpleNamespace(_logins=two_accounts(), store=MemoryStore(),
                                  cache_store=MemoryStore(), instances=None)
        from qsick.onebot.context import ActionContext

        ctx = ActionContext(runtime=runtime, transport=SimpleNamespace(), config=SimpleNamespace(),
                            store=runtime.store, rkey=None, media=None,
                            login=SimpleNamespace(logged_in=True, online=True, uin=ACCOUNTS.account,
                                                  nickname="member", kicked=False,
                                                  security_kicked=False, kick_reason=""),
                            account=ACCOUNTS.account)
        asyncio.run(_handle(ctx, message_id=7002))
    finally:
        module.call = original
    assert calls and calls[0][0] == "message.get"
