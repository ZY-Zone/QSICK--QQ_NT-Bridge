"""通过过滤箱里的好友申请（`set_doubt_friends_add_request`）。

走内核 `approvalDoubtBuddyReq(friendUid, '', '')`；过滤箱的 `flag` 是 `uid`。内核方法没有"拒绝"
参数，所以这个动作只能同意。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call
from ._friend_added import announce_friend_add


async def _handle(ctx: Any, flag: str = "", user_id: Any = None, user_id_uid: str = "", **_: Any) -> None:
    payload: dict[str, Any] = {}
    if flag not in (None, ""):
        payload["flag"] = str(flag)
    if user_id not in (None, ""):
        payload["user_id"] = user_id
    if user_id_uid:
        payload["user_id_uid"] = str(user_id_uid)
    data = await call(ctx, "friend.approve.doubt", payload, "approve filtered friend request")
    await announce_friend_add(ctx, data)
    return None


class SetDoubtFriendsAddRequestAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
