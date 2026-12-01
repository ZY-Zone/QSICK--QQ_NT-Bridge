"""好友申请列表：`get_friend_requests` 与过滤箱的 `get_doubt_friends_add_request`。

内核对象的字段名要等真机探测才能定稿，所以这里只钉住"送到哪个 op、flag 从哪取、原样保留 raw"。
"""

from __future__ import annotations

from types import SimpleNamespace

from qsick.onebot.actions.friend.get_doubt_friends_add_request import GetDoubtFriendsAddRequestAction
from qsick.onebot.actions.friend.get_friend_requests import GetFriendRequestsAction


class Ctx:
    def __init__(self, data):
        self.data = data
        self.calls = []

    async def call(self, op, params, timeout=None):
        self.calls.append((op, params))
        return SimpleNamespace(ok=True, message="", data=self.data)


async def test_friend_requests_report_flag_as_req_time():
    ctx = Ctx({"count": 1, "requests": [{"friendUid": "u_1", "reqTime": 1700000000, "msg": "hi"}]})
    result = await GetFriendRequestsAction().run(ctx)
    assert ctx.calls[0][0] == "friend.requests"
    row = result["requests"][0]
    assert row["flag"] == "1700000000"
    assert row["user_id_uid"] == "u_1"
    assert row["raw"]["reqTime"] == 1700000000


async def test_doubt_requests_report_flag_as_uid_and_forward_count():
    ctx = Ctx({"count": 1, "requests": [{"uid": "u_2", "nick": "n", "msg": "m"}]})
    result = await GetDoubtFriendsAddRequestAction().run(ctx, count=5)
    assert ctx.calls[0] == ("friend.requests.doubt", {"count": 5})
    assert result["requests"][0]["flag"] == "u_2"
