"""`notice.friend_add` 的动作侧来源。

QQ 客户端在**界面上**点通过时，会往会话里写一条"我们已成功添加为好友…"的文本，提取器从那条消息
派生 `friend_add`。但通过 API（`approvalFriendRequest` / `approvalDoubtBuddyReq`）建立的关系**没有
这条提示**——2026-12-01 实机：过滤箱通过后好友数 15→16，消息库里却没有那条文本。所以同意成功的
动作自己补发这条事件，两条路径的客户端看到的东西才一致。
"""

from __future__ import annotations

from typing import Any


async def announce_friend_add(ctx: Any, data: Any) -> dict[str, Any] | None:
    """同意成功后补发 `notice.friend_add`；uin 未知则返回 None（宁可少发，不可发 user_id=0）。"""
    uin = str((data or {}).get("friendUin") or "").strip() if isinstance(data, dict) else ""
    if not uin.isdigit():
        return None
    runtime = getattr(ctx, "runtime", None)
    publisher = getattr(runtime, "_publish", None)
    if not callable(publisher):
        return None
    # ctx.self_id 已经处理了「请求自带 account」优先、实例名不是 QQ 号、以及多实例下 login 视图
    # 指向别家账号的情况；广播按事件的 self_id 路由，这里不能自己从 account 再算一遍。
    self_id = getattr(ctx, "self_id", 0) or getattr(runtime, "self_id", 0)
    event = {
        "post_type": "notice",
        "notice_type": "friend_add",
        "user_id": int(uin),
        "time": int(runtime.now()),
        "self_id": int(self_id),
    }
    await publisher(event)
    return event
