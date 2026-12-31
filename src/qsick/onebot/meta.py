"""自描述动作：`action_list` / `event_list`。

两个动作都不带参数，返回当前协议端"能做什么"的清单。它们自己也在清单里，客户端
可以用一次调用把能力集合拉全，不需要内置任何版本相关的名字表。
"""

from __future__ import annotations

from typing import Any

from .registry import ActionRegistry, ActionSpec

#: QSICK 在 OneBot v11 下会发出的事件名（`post_type` 加子类型，扁平命名）。
#:
#: 名字与文档「事件一览」一致：消息、通知、请求、元事件四类；notify 的子类型用第二层
#: 点号区分（`notice.notify.poke` 等），客户端按前缀匹配也能工作。
ONEBOT_EVENTS: tuple[str, ...] = (
    "message.private",
    "message.group",
    "message.temp",
    "message_sent.private",
    "message_sent.group",
    "notice.friend_add",
    "notice.friend_recall",
    "notice.group_upload",
    "notice.group_admin",
    "notice.group_ban",
    "notice.group_card",
    "notice.group_decrease",
    "notice.group_increase",
    "notice.group_recall",
    "notice.essence",
    "notice.group_msg_emoji_like",
    "notice.peer_pin",
    "notice.bot_offline",
    "notice.notify.poke",
    "notice.notify.lucky_king",
    "notice.notify.honor",
    "notice.notify.input_status",
    "notice.notify.title",
    "notice.notify.group_name",
    "notice.notify.profile_like",
    "notice.notify.gray_tip",
    "notice.group_name",
    "notice.group_disband",
    "notice.group_title",
    "notice.group_essence",
    "notice.online_file_receive",
    "notice.online_file_send",
    "notice.offline_file",
    "notice.client_status",
    "notice.guild_feed_comment",
    "notice.guild_feed_reply",
    "notice.guild_feed_like",
    "notice.guild_feed_comment_like",
    "request.friend",
    "request.group",
    "meta_event.lifecycle",
    "meta_event.heartbeat",
    "meta_event.signature_login",
    "meta_event.signature_push",
)

#: 本模块提供的两个元动作名。
META_ACTIONS: tuple[str, ...] = ("action_list", "event_list")


async def list_actions(ctx: Any, **_params: Any) -> dict[str, Any]:
    """列出当前运行时注册的全部动作名（含插件动作与这两个元动作）。"""
    names = sorted(set(ctx.runtime.registry.names()))
    return {"actions": names, "count": len(names)}


async def list_events(ctx: Any, **_params: Any) -> dict[str, Any]:
    """列出 OneBot v11 下 QSICK 会发出的事件名。"""
    return {"events": list(ONEBOT_EVENTS), "count": len(ONEBOT_EVENTS)}


def install_meta_actions(registry: ActionRegistry) -> None:
    """把两个元动作注册进动作表。

    放在 loader 里调用，确保 `/api/actions`、WebUI 动作测试器与 OneBot 端点看到的是
    同一份注册表。
    """
    registry.add(
        ActionSpec(
            name="action_list",
            summary="列出当前协议端可用的全部动作（含 action_list 与 event_list）",
            category="meta",
            handler=list_actions,
            read_only=True,
        ),
        replace=True,
    )
    registry.add(
        ActionSpec(
            name="event_list",
            summary="列出当前协议端会发出的全部事件",
            category="meta",
            handler=list_events,
            read_only=True,
        ),
        replace=True,
    )
