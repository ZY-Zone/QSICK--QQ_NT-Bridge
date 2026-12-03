"""处理好友请求（`set_friend_add_request`）。

同意/拒绝走内核 `approvalFriendRequest({friendUid, reqTime, accept})`，备注走 `setBuddyRemark`。
`flag` 就是内核对象上的 `reqTime`；`request/friend` 事件（OLPush 528/35）不带它，所以事件里发的是
自描述复合 flag `friend:<uid>`。下面三种输入都接受：

* `friend:<uid>` —— 事件里给的形式，按 uid 让载荷去待处理列表里匹配；
* `user_id` / `user_id_uid` —— 调用方自己给标识；
* 其它 —— 当作 `reqTime` 透传（老行为）。
"""

from __future__ import annotations

from typing import Any

from qsick.onebot.actions.base import Action, call
from ..friend._friend_added import announce_friend_add

_COMPOSITE_PREFIX = "friend:"


async def _handle(ctx: Any, flag: str = "", approve: Any = True, remark: str = "",
                  user_id: Any = None, user_id_uid: str = "", **_: Any) -> None:
    flag = "" if flag is None else str(flag)
    # 事件里的复合 flag 解出 uid：载荷按 uid 匹配（`approvalFriendRequest` 的 `friendUid`）。
    if flag.startswith(_COMPOSITE_PREFIX):
        uid = flag[len(_COMPOSITE_PREFIX):]
        if uid and not user_id_uid:
            user_id_uid = uid
        flag = ""
    payload: dict[str, Any] = {"approve": approve not in (False, "false", "0", 0, None)}
    if flag:
        payload["flag"] = flag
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
