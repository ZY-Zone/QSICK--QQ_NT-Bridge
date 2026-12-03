"""好友申请：列表、过滤箱列表、同意/拒绝。

内核对象的字段名来自 2026-12-01 的真机探测（QQ 9.9.33-52230），这里只钉住"送到哪个 op、
flag 从哪取、哪些字段原样保留"。
"""

from __future__ import annotations

from types import SimpleNamespace

from qsick.onebot.actions.friend.get_doubt_friends_add_request import GetDoubtFriendsAddRequestAction
from qsick.onebot.actions.friend.get_friend_requests import GetFriendRequestsAction
from qsick.onebot.actions.friend.set_doubt_friends_add_request import SetDoubtFriendsAddRequestAction
from qsick.onebot.actions.request.set_friend_add_request import SetFriendAddRequestAction

PENDING = {
    "friendUid": "u_mU9tDR38T6lPzQYaUCR8Aw", "friendNick": "喵喵", "reqTime": "1796127509",
    "extWords": "问题1:你是谁？", "isDecide": True, "isAgreed": True, "isInitiator": False,
    "isDoubt": False, "reqType": 3, "addSource": "单向好友", "flag": 0,
    "friendUin": "3660169217",
}
DOUBT = {
    "uid": "u_2", "nick": "小贤", "reqTime": "1778908269", "msg": "\x00\x00hi\x00",
    "reason": "对方加好友过于频繁，请谨慎同意", "source": "QQ群",
    "friendUin": "3660169217",
}


class Runtime:
    """动作只用到 runtime 的三样：self_id、now()、_publish()。"""

    def __init__(self):
        self.self_id = 3905548034
        self.published = []

    def now(self):
        return 1796130000

    async def _publish(self, event, message=None):
        self.published.append(event)


class Ctx:
    def __init__(self, data):
        self.data = data
        self.calls = []
        self.runtime = Runtime()
        self.account = "3905548034"
        self.self_id = 3905548034

    async def call(self, op, params, timeout=None):
        self.calls.append((op, params))
        return SimpleNamespace(ok=True, message="", data=self.data)


async def test_pending_flag_is_req_time_not_the_kernel_flag_field():
    ctx = Ctx({"count": 1, "requests": [PENDING]})
    result = await GetFriendRequestsAction().run(ctx)
    row = result["requests"][0]
    assert ctx.calls[0][0] == "friend.requests"
    # 内核对象里的 `flag` 恒为 0；OneBot 的 flag 是 reqTime。
    assert row["flag"] == "1796127509"
    assert row["user_id"] == 3660169217
    assert row["user_id_uid"] == "u_mU9tDR38T6lPzQYaUCR8Aw"
    assert row["nick_name"] == "喵喵"
    assert row["message"] == "问题1:你是谁？"
    assert row["agreed"] is True and row["initiator"] is False
    assert row["raw"]["reqTime"] == "1796127509"


async def test_doubt_flag_is_uid_and_null_bytes_are_stripped():
    ctx = Ctx({"count": 1, "requests": [DOUBT]})
    result = await GetDoubtFriendsAddRequestAction().run(ctx, count=5)
    assert ctx.calls[0][0] == "friend.requests.doubt"
    assert {k: v for k, v in ctx.calls[0][1].items() if k != "account"} == {"count": 5}
    row = result["requests"][0]
    assert row["flag"] == "u_2"
    assert row["user_id"] == 3660169217
    assert row["message"] == "hi"
    assert "谨慎同意" in row["reason"]


async def test_approve_passes_flag_or_user_id_through():
    ctx = Ctx({})
    assert await SetFriendAddRequestAction().run(ctx, flag="1796127509", approve=True, remark="r") is None
    def sent(ctx):
        return ctx.calls[0][0], {k: v for k, v in ctx.calls[0][1].items() if k != "account"}

    assert sent(ctx) == ("friend.approve", {"approve": True, "flag": "1796127509", "remark": "r"})

    ctx = Ctx({})
    await SetFriendAddRequestAction().run(ctx, user_id=3660169217, approve=False)
    assert sent(ctx) == ("friend.approve", {"approve": False, "user_id": 3660169217})

    ctx = Ctx({})
    await SetFriendAddRequestAction().run(ctx, approve="false")
    assert sent(ctx) == ("friend.approve", {"approve": False})


async def test_doubt_approve_addresses_by_uid():
    ctx = Ctx({})
    assert await SetDoubtFriendsAddRequestAction().run(ctx, flag="u_2") is None
    assert ctx.calls[0][0] == "friend.approve.doubt"
    assert {k: v for k, v in ctx.calls[0][1].items() if k != "account"} == {"flag": "u_2"}


async def test_an_approved_request_raises_friend_add():
    ctx = Ctx({"friendUid": "u_1", "friendUin": "3660169217", "reqTime": "1", "accept": True})
    await SetFriendAddRequestAction().run(ctx, flag="1", approve=True)
    assert ctx.runtime.published == [{
        "post_type": "notice", "notice_type": "friend_add",
        "user_id": 3660169217, "time": 1796130000, "self_id": 3905548034,
    }]


async def test_a_rejected_request_raises_nothing():
    ctx = Ctx({"friendUid": "u_1", "friendUin": "3660169217"})
    await SetFriendAddRequestAction().run(ctx, flag="1", approve=False)
    assert ctx.runtime.published == []


async def test_an_unknown_uin_raises_nothing_rather_than_a_zero():
    ctx = Ctx({"friendUid": "u_1", "friendUin": ""})
    await SetFriendAddRequestAction().run(ctx, flag="1", approve=True)
    assert ctx.runtime.published == []


async def test_a_filtered_approval_raises_friend_add_too():
    ctx = Ctx({"friendUid": "u_2", "friendUin": "3660169217"})
    await SetDoubtFriendsAddRequestAction().run(ctx, flag="u_2")
    assert [e["notice_type"] for e in ctx.runtime.published] == ["friend_add"]


async def test_the_composite_flag_from_the_event_addresses_the_request_by_uid():
    """`request/friend` 事件里发的是 `friend:<uid>`；审批时按 uid 让载荷去列表里匹配。

    帧里没有 `reqTime`（内核的 flag），所以事件只能给 uid。载荷的 `friend.approve` 本来就认
    `friendUid`，这条路径因此不需要额外查询。
    """
    ctx = Ctx({"friendUid": "u_mU9tDR38T6lPzQYaUCR8Aw"})
    await SetFriendAddRequestAction().run(ctx, flag="friend:u_mU9tDR38T6lPzQYaUCR8Aw", approve=True)
    op, params = ctx.calls[0]
    assert op == "friend.approve"
    assert {k: v for k, v in params.items() if k != "account"} == {
        "approve": True, "user_id_uid": "u_mU9tDR38T6lPzQYaUCR8Aw"}


async def test_an_explicit_identifier_beats_the_composite_flag():
    ctx = Ctx({})
    await SetFriendAddRequestAction().run(
        ctx, flag="friend:u_from_event", user_id_uid="u_from_caller", approve=True)
    params = ctx.calls[0][1]
    assert params["user_id_uid"] == "u_from_caller"
    # 复合 flag 已经解成 uid 了，不能再把原始字符串当 reqTime 传下去。
    assert "flag" not in params
