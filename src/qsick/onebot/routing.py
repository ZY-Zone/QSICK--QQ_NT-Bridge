"""一条事件该投递给哪条连接。

**为什么单独一个模块**：这个判断原本只写在反向 WS 里（`reverse.py` 的 `broadcast`），正向的
`EventHub.broadcast` 没有，于是同一个运行时对"账号"这件事有两套行为——反向连接会拒绝别的账号
的事件，正向连接照单全收。实测：绑到 3905548034 的 3098 端口同时吐出了 2208948865 的群消息。

两份实现各自演化正是分叉的来源，所以判断只留一处，两边都调这里。

判据只有一条：**事件自带的 `self_id` 与连接的 `account` 不一致时不投递**。任一侧为空时放行——
空意味着"无从判断"（老配置没写 instance、或事件里没有 self_id），此时丢事件比多送一条更糟：
多送一条是可见的杂音，丢一条是静默的功能缺失。
"""

from __future__ import annotations

from typing import Any


def event_account(payload: dict[str, Any]) -> str:
    """事件属于哪个账号；取不到返回空串。

    `self_id` 是 OneBot 的事件级字段，也是 Milky 编码后仍然保留的那一个——所以这里读它，
    而不是读某个协议私有的字段。
    """
    if not isinstance(payload, dict):
        return ""
    return str(payload.get("self_id") or "").strip()


def owner_of(connection: Any) -> str:
    """一条连接绑定的账号；没绑定返回空串。

    优先 `account`，回落到 `instance`：两者在正常配置下是同一个值，但历史配置可能只填了
    其中一个。取不到就返回空串，交给 :func:`delivers` 放行。
    """
    for name in ("account", "instance"):
        value = str(getattr(connection, name, "") or "").strip()
        if value:
            return value
    return ""


def delivers(owner: Any, wanted: Any) -> bool:
    """按账号判断这条连接该不该收到这条事件。

    ``owner`` 为空（连接没绑定账号）或 ``wanted`` 为空（事件没有 self_id）时返回 True。
    """
    owner_text = str(owner or "").strip()
    wanted_text = str(wanted or "").strip()
    if not owner_text or not wanted_text:
        return True
    return owner_text == wanted_text


def is_self_sent_to_others(payload: dict[str, Any]) -> bool:
    """这条事件是不是「本账号发给别人」的消息。

    这正是 `report_self_message` 管的那一类。和本账号自己的私聊不算：那是普通会话，
    把它藏起来会让一个正常工作的登录看起来像坏的。

    两种形状都算：自己发出的消息通常以 `message_sent` 到达；也可能以 `message` 回来、
    且 `user_id` 等于本账号。
    """
    kind = str(payload.get("post_type") or "")
    if kind not in ("message", "message_sent"):
        return False
    self_id = str(payload.get("self_id") or "").strip()
    if not self_id:
        return False
    private = str(payload.get("message_type") or "") == "private"
    target = str(payload.get("target_id") or "").strip()
    same_account = str(payload.get("user_id") or "").strip() == self_id
    if kind == "message_sent":
        # `target_id` 是私聊的对方。认不出的形状一律当成自发消息——这样一个没预料到的载荷
        # 不会从「已关闭上报」的配置下溜过去。
        return not (private and target and target == self_id)
    if not same_account:
        return False
    return not private


def delivers_event(connection: Any, payload: dict[str, Any]) -> bool:
    """这条事件该不该投递给这条连接——账号与「自发消息」两条判断合在一处。

    正向 EventHub 与反向 WS 都调它。分开写的时候，反向有 `report_self_message` 而正向没有，
    于是同一个配置项在两条路上给出相反的结果。
    """
    if not delivers(owner_of(connection), event_account(payload)):
        return False
    if not bool(getattr(connection, "report_self", True)):
        return not is_self_sent_to_others(payload)
    return True
