"""处理好友请求（`set_friend_add_request`）。

同意/拒绝走内核 `approvalFriendRequest({friendUid, reqTime, accept})`，备注走 `setBuddyRemark`。
`flag` 就是内核对象上的 `reqTime`；`request/friend` 事件（OLPush 528/35）不带它，所以这里也接受
`user_id`（QQ 号）或 `user_id_uid`，由载荷先拉待处理列表再匹配。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call
from ..friend._friend_added import announce_friend_add


async def _handle(ctx: Any, flag: str = "", approve: Any = True, remark: str = "",
                  user_id: Any = None, user_id_uid: str = "", **_: Any) -> None:
    payload: dict[str, Any] = {"approve": approve not in (False, "false", "0", 0, None)}
    if flag not in (None, ""):
        payload["flag"] = str(flag)
    if remark:
        payload["remark"] = str(remark)
    if user_id not in (None, ""):
        payload["user_id"] = user_id
    if user_id_uid:
        payload["user_id_uid"] = str(user_id_uid)
    approved = payload["approve"]
    data = await call(ctx, "friend.approve", payload, "handle friend request")
    if approved:
        await announce_friend_add(ctx, data)
    return None


class SetFriendAddRequestAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
