"""内部事件（OneBot v11 形状）-> Milky 事件。

## 为什么从 v11 转而不是两套并行

内部事件的规范形状就是 v11 的（`post_type` / `message_type` / `sender` / `message` 段数组）。
再造一套内部的"中立事件"意味着要同时改事件生成、插件钩子和 WebUI，而收益只是让转换看起来
对称。所以 Milky 走"从 v11 转"：共用事件源，只在必要处保留源已有的额外字段。

代价要说清楚：v11 事件里没有的信息，转出来也不会有。包推送和灰条共用这层转换，
但转换成功不等于字段完整或真实客户端验收通过。消息实体的空串/0 是兼容占位，
不代表已获取群名、好友分组等详情；temp 仅在源提供明确场景时可识别。

撤回仅使用 message_seq/msg_seq，不把 message_id 当序号；缺序号时的 0 不能定位消息。
管理员通知未提供的操作者、请求未提供的审批序号仍是源缺口，不能由主体或包信封序号猜测。
好友申请 UID 由 OLPush 保留；群邀请与入群申请使用各自明确提供的序号，不互相替代。
"""

from __future__ import annotations

import json
from typing import Any

from . import codec

#: Milky 的事件信封字段名。v11 用 `self_id`，Milky 用 `self_id`；时间两边都是 `time`（秒）。
_ENVELOPE_KEYS = ("event_type", "time", "self_id")

#: 没有对应 Milky 事件时怎么转发（用户 2026-12-03 的要求：不要直接丢掉）。
#:
#: ``"extension"`` —— 包成 ``event_type = "qsick_extension"`` 的扩展事件，字段见
#: ``_extension_event()``。不伪造聊天消息，客户端不认识时按未知类型忽略即可。
#: ``"message"`` —— 包成一条 ``message_receive``，里面只有一个 ``qsick_extension`` 段
#: （用户说的"按消息型转发 / 标记拓展段"）。会进入消息流，谨慎使用。
#: ``"off"`` —— 旧行为，直接丢弃。留作回退。
UNMAPPED_FORWARD = "extension"

#: QSICK 在 Milky 下会发出的 `event_type`（转换器实际产出的那些）。
#:
#: `qsick_extension` 是 QSICK 自己的扩展事件（源事件没有对应 Milky 类型时用它，
#: 客户端按未知类型忽略即可）。
EVENT_TYPES: tuple[str, ...] = (
    "message_receive",
    "message_recall",
    "bot_offline",
    "friend_file_upload",
    "friend_nudge",
    "friend_request",
    "group_admin_change",
    "group_disband",
    "group_essence_message_change",
    "group_file_upload",
    "group_invitation",
    "group_invited_join_request",
    "group_join_request",
    "group_member_decrease",
    "group_member_increase",
    "group_message_reaction",
    "group_mute",
    "group_name_change",
    "group_nudge",
    "group_whole_mute",
    "peer_pin_change",
    "qsick_extension",
)

#: 扩展事件的 `event_type`。Milky 的 21 个判别值里没有它，所以客户端按未知类型忽略，
#: 但事件本身没有丢：来源和原载荷都在。
EXTENSION_EVENT = "qsick_extension"

#: 扩展段的段名（只在 ``UNMAPPED_FORWARD == "message"`` 时用到）。
EXTENSION_SEGMENT = "qsick_extension"



def _envelope(event_type: str, event: dict[str, Any]) -> dict[str, Any]:
    return {
        "event_type": event_type,
        "time": int(event.get("time") or 0),
        "self_id": _uin(event.get("self_id")),
    }


def _uin_or_zero(value: Any) -> int:
    """A required int64 field when the value may be absent: 0 is the spec's "nobody"."""
    resolved = _uin(value)
    return resolved if isinstance(resolved, int) else 0


def _uin(value: Any) -> int | str:
    text = str(value if value is not None else "").strip()
    if text.isdigit():
        number = int(text)
        # uin 是 64 位，但 QQ 号实际不超过 10 位；超出安全整数范围说明这不是号，原样给字符串。
        return number if number < 2 ** 53 else text
    return text


def _segments(message: Any) -> list[dict[str, Any]]:
    """v11 的段数组 -> Milky 段数组。

    消息可能是数组也可能的 CQ 字符串（v11 两种都允许），但内部事件永远是数组
    （`events.py` 里 `message_format: "array"`），所以这里只处理数组；万一拿到别的形状，
    当成空数组而不是抛异常——一条消息转不出来不该让整条连接断掉。
    """
    if not isinstance(message, list):
        return []
    return codec.parts_to_segments(_to_parts(message))


def _to_parts(message: list[Any]) -> list[dict[str, Any]]:
    """v11 段 -> 内部部件（借道 v11 的 codec，不重写一遍解析）。"""
    from protocols.onebotv11 import codec as v11codec

    return v11codec.segments_to_parts(message)


# --------------------------------------------------------------- 未建模事件的转发


def _source_of(event: dict[str, Any]) -> str:
    """`notice.group_card` 这样的来源串：post_type + 判别字段。"""
    parts = [str(event.get("post_type") or "event")]
    for key in ("notice_type", "message_type", "request_type", "sub_type"):
        value = event.get(key)
        if value not in (None, ""):
            parts.append(str(value))
    return ".".join(parts)


def _readable(event: dict[str, Any]) -> str:
    """给日志/人看的一行摘要。取不到具体字段时退回紧凑 JSON。"""
    notice = str(event.get("notice_type") or "")
    sub = str(event.get("sub_type") or "")
    if notice == "group_card":
        return (f"群名片变更：群 {event.get('group_id')} 成员 {event.get('user_id')} "
                f"{event.get('card_old')!r} -> {event.get('card_new')!r}")
    if notice == "notify" and sub == "profile_like":
        return (f"资料点赞：{event.get('operator_nick') or event.get('operator_id')} "
                f"赞了 {event.get('times', 1)} 次")
    if notice == "notify" and sub == "gray_tip":
        return f"灰条：{event.get('content') or event.get('raw_info') or ''}"
    if notice == "notify" and sub == "input_status":
        return f"输入状态：{event.get('status_text') or event.get('event_type')}"
    if notice == "friend_add":
        return f"好友添加：{event.get('user_id')}"
    if notice == "group_title":
        return (f"群头衔变更：群 {event.get('group_id')} 成员 {event.get('user_id')} "
                f"{event.get('title')!r}")
    try:
        return json.dumps(event, ensure_ascii=False)[:240]
    except (TypeError, ValueError):
        return str(event)[:240]


def _extension_event(event: dict[str, Any], source: str) -> dict[str, Any]:
    out = _envelope(EXTENSION_EVENT, event)
    out["data"] = {
        "source": source,
        "text": _readable(event),
        "event": event,
    }
    return out


def _extension_message(event: dict[str, Any], source: str) -> dict[str, Any]:
    """消息型转发：一条 `message_receive`，内容只有一个标记过的扩展段。

    场景与对端都从事件里能拿到的东西推：有 group_id 就是群，否则按私聊（user_id）。
    拿不到的字段留空/0，不编造。
    """
    group_id = event.get("group_id")
    user_id = event.get("user_id") or event.get("operator_id")
    if group_id not in (None, "", 0):
        scene, peer_id = "group", group_id
    else:
        scene, peer_id = "friend", user_id
    out = _envelope("message_receive", event)
    out["data"] = {
        "message_scene": scene,
        "peer_id": _uin_or_zero(peer_id),
        "message_seq": 0,
        "sender_id": _uin_or_zero(event.get("operator_id") or event.get("user_id")),
        "time": int(event.get("time") or 0),
        "segments": [{
            "type": EXTENSION_SEGMENT,
            "data": {"source": source, "text": _readable(event), "event": event},
        }],
        "message_id": 0,
    }
    return out


def _unmapped(event: dict[str, Any]) -> dict[str, Any] | None:
    """Unknown-to-Milky 的事件：按配置转发，实在不要就返回 None。"""
    if UNMAPPED_FORWARD == "off":
        return None
    source = _source_of(event)
    if UNMAPPED_FORWARD == "message":
        return _extension_message(event, source)
    return _extension_event(event, source)


def convert(event: dict[str, Any]) -> dict[str, Any] | None:
    """一个内部事件 -> 一个 Milky 事件；表达不了时返回 ``None``（调用方跳过这条连接）。"""
    kind = str(event.get("post_type") or "")

    if kind in ("message", "message_sent"):
        return _message(event)
    if kind == "notice":
        # 已知事件按规范转；规范里没有的交给 `_unmapped` 转发而不是丢掉
        # （用户 2026-12-03 的要求：OneBot 实现了的事件不允许静默消失）。
        return _notice(event) or _unmapped(event)
    if kind == "request":
        return _request(event) or _unmapped(event)
    if kind == "meta_event":
        # 元事件（心跳/生命周期）是连接层的，不转发成扩展事件：心跳每 15 秒一条，
        # 把它们伪装成业务事件只会淹掉真正的事件。
        return _meta(event)
    # 其它 post_type（例如 v11 之外的内部类型）同样不丢。
    return _unmapped(event)


def friend_file_upload(event: dict[str, Any]) -> dict[str, Any] | None:
    """A private message carrying a file, reported as Milky's `friend_file_upload`.

    The spec defines this as its own event, but QQ NT only reports a friend's file as a file
    element inside the message that delivered it -- there is no separate notice. So it is derived
    from that message instead of being invented: nothing is emitted when no file element is present,
    when the scene is not a friend chat, or when the element lacks the IDs the spec requires.

    `file_hash` is the file's TriSHA1. When the client did not report one the field is an empty
    string rather than a substitute: an MD5 in a field the consumer reads as TriSHA1 is a wrong
    value, and a wrong value is worse than a visibly absent one.
    """
    if str(event.get("post_type") or "") not in ("message", "message_sent"):
        return None
    if _message_scene(event) != "friend":
        return None
    segments = event.get("message")
    if not isinstance(segments, list):
        return None
    for segment in segments:
        if not isinstance(segment, dict) or str(segment.get("type") or "") != "file":
            continue
        data = segment.get("data") if isinstance(segment.get("data"), dict) else {}
        file_id = str(data.get("file_id") or data.get("file") or "")
        file_name = str(data.get("file_name") or data.get("name") or "")
        if not file_id or not file_name:
            # Without both IDs the event cannot be acted on; emitting it would only look useful.
            continue
        out = _envelope("friend_file_upload", event)
        out["data"] = {
            "user_id": _uin_or_zero(event.get("user_id")),
            "file_id": file_id,
            "file_name": file_name,
            "file_size": int(data.get("file_size") or data.get("size") or 0),
            "file_hash": str(data.get("file_hash") or data.get("sha") or data.get("trisba") or ""),
            "is_self": str(event.get("post_type") or "") == "message_sent",
        }
        return out
    return None


# --------------------------------------------------------------------- 消息


def _message(event: dict[str, Any]) -> dict[str, Any] | None:
    scene = _message_scene(event)
    is_group = scene == "group"
    out = _envelope("message_receive", event)
    out["data"] = {
        "message_scene": scene,
        "peer_id": _uin(event.get("group_id") if is_group else
                        (event.get("peer_id") or event.get("target_id") or event.get("user_id"))),
        "message_seq": int(event.get("message_seq") or 0),
        "sender_id": _uin(event.get("user_id")),
        "time": int(event.get("time") or 0),
        "segments": _segments(event.get("message")),
        # Milky 的 message_id 是 int64。v11 侧超出 JS 安全范围时会退化成字符串
        # （`events.py` 里那段注释），这里照实传，不做数字化。
        "message_id": event.get("message_id"),
        "group": _group(event) if is_group or (scene == "temp" and event.get("group_id")) else None,
        "friend": _friend(event) if scene == "friend" else None,
    }
    if is_group:
        out["data"]["group_member"] = _sender(event)
    return out


def _message_scene(event: dict[str, Any]) -> str:
    explicit = event.get("message_scene")
    if explicit in ("friend", "group", "temp"):
        return explicit
    if event.get("message_type") == "group" or event.get("notice_type") == "group_recall":
        return "group"
    # OneBot private/group means a temporary session, not a group message.
    if event.get("message_type") == "temp" or event.get("sub_type") in ("group", "temp"):
        return "temp"
    return "friend"


def _sender(event: dict[str, Any]) -> dict[str, Any]:
    sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
    member = event.get("group_member") if isinstance(event.get("group_member"), dict) else {}
    source = sender | member
    return {
        "user_id": _uin(source.get("user_id") or event.get("user_id")),
        "nickname": str(source.get("nickname") or ""),
        "sex": source.get("sex") if source.get("sex") in ("male", "female") else "unknown",
        "group_id": _uin(source.get("group_id") or event.get("group_id")),
        "card": str(source.get("card") or ""),
        "title": str(source.get("title") or ""),
        "level": int(source.get("level") or 0),
        "role": str(source.get("role") or "member"),
        "join_time": int(source.get("join_time") or 0),
        "last_sent_time": int(source.get("last_sent_time") or 0),
        "shut_up_end_time": source.get("shut_up_end_time"),
    }


def _group(event: dict[str, Any]) -> dict[str, Any]:
    source = event.get("group") if isinstance(event.get("group"), dict) else {}
    # Empty/zero metadata are compatibility placeholders, not fetched entity details.
    out = {"group_id": _uin(source.get("group_id") or event.get("group_id"))}
    for key in ("group_name", "remark", "description", "question", "announcement"):
        out[key] = str(source.get(key) or (event.get("group_name") if key == "group_name" else "") or "")
    for key in ("member_count", "max_member_count", "created_time"):
        out[key] = int(source.get(key) or 0)
    return out


def _friend(event: dict[str, Any]) -> dict[str, Any]:
    sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
    friend = event.get("friend") if isinstance(event.get("friend"), dict) else {}
    peer = event.get("peer_id") or event.get("target_id") or event.get("user_id")
    # Sent-message sender metadata describes the bot, not the friend entity.
    if _uin(sender.get("user_id") or event.get("user_id")) != _uin(peer):
        sender = {}
    source = sender | friend
    category = source.get("category") if isinstance(source.get("category"), dict) else {}
    return {
        "user_id": _uin(friend.get("user_id") or event.get("peer_id") or event.get("target_id")
                        or source.get("user_id") or event.get("user_id")),
        "nickname": str(source.get("nickname") or ""),
        "sex": source.get("sex") if source.get("sex") in ("male", "female") else "unknown",
        "qid": str(source.get("qid") or ""),
        "remark": str(source.get("remark") or ""),
        "category": {"category_id": int(category.get("category_id") or 0),
                     "category_name": str(category.get("category_name") or "")},
    }


# ------------------------------------------------------------------- 通知


def _notice(event: dict[str, Any]) -> dict[str, Any] | None:
    notice_type = str(event.get("notice_type") or "")

    if notice_type.endswith("recall"):
        out = _envelope("message_recall", event)
        out["data"] = {
            "message_scene": _message_scene(event),
            "peer_id": _uin_or_zero(event.get("group_id") if _message_scene(event) == "group" else
                                    event.get("peer_id", event.get("target_id", event.get("user_id")))),
            # Missing sequence remains partial support: 0 cannot identify the recalled message.
            # A message_id is NOT a sequence, even when it happens to fit in an integer.
            "message_seq": _uin_or_zero(event.get("message_seq") if event.get("message_seq") is not None
                                        else event.get("msg_seq")),
            "sender_id": _uin_or_zero(event.get("sender_id") or event.get("user_id")),
            "operator_id": _uin_or_zero(event.get("operator_id")),
            "display_suffix": str(event.get("display_suffix") or ""),
        }
        return out

    if notice_type == "bot_offline":
        # Milky 规范里这个事件是定义过的（data.reason = disconnect / heartbeat），
        # 此前 `_notice` 没有映射它，于是被当成"表达不了"丢掉。
        # 我们这条来自被踢下线的内核回调，语义最接近 disconnect；tips 另放扩展字段，
        # 不改 reason 的取值域。
        out = _envelope("bot_offline", event)
        out["data"] = {
            "reason": "disconnect",
            "tag": str(event.get("tag") or ""),
            "message": str(event.get("message") or ""),
        }
        return out

    # 戳一戳在 OneBot 里是 `notice.notify` + `sub_type=poke`，Milky 把它分成好友与群两个事件。
    # 分开的依据就是有没有 group_id —— 与 OneBot 的约定一致。
    #
    # `notify` 现在承载三种 sub_type，必须分开看：poke 有 Milky 事件，group_name 有（名字不同），
    # title 没有。合并处理会把改名当成戳一戳。
    if notice_type == "notify":
        sub_type = str(event.get("sub_type") or "")
        if sub_type == "group_name":
            return _name_change(event)
        # `title` 没有对应的 Milky 事件（规范的 21 个判别值里没有头衔变更）。
        # `poke` 与 `input_status` 继续走下面的分派。
        if sub_type == "poke":
            return _nudge(event)
        return None
    if notice_type in ("peer_pin", "peer_pin_change"):
        return _peer_pin_change(event)
    if notice_type == "group_disband":
        # 兼容旧内部分类：解散现在按 OneBot 规范归到 `group_decrease`+`sub_type=disband`，
        # 见 `_member_decrease`。这条分支留着是因为旧的事件队列里可能还有这个值。
        return _member_decrease({**event, "sub_type": "disband"})

    builders = {
        "group_increase": _member_increase,
        "group_decrease": _member_decrease,
        "group_admin": _admin_change,
        "group_ban": _member_mute,
        # 这不是 OneBot v11 标准里的 notice_type，是本程序对"全员禁言"的内部分类：标准没有
        # 对应通知形态。Milky 恰好有 `group_whole_mute`，所以这里继续接；OB11 侧是否对外发
        # 见 `onebot/events.py`。
        "group_whole_ban": _whole_mute,
        # `group_name` 走 `notify` + `sub_type`，`group_disband` 在表外单独处理，都不在这张表里。
        "group_upload": _file_upload,
        "group_title": _title_change,
        "group_essence": _essence_change,
        "group_msg_emoji_like": _reaction,
    }
    build = builders.get(notice_type)
    if build is None:
        # group_card / group_upload 等：Milky 没有对应事件。跳过而不是硬塞进邻近的类型——
        # 一个 catch-all 会把禁言当成入群，客户端只能看见错的东西。
        return None
    return build(event)


#: 字段名一律以 Milky 规范为准（见规范的事件表），不从 OneBot 的名字照搬：
#: OneBot 说 `group_name`，Milky 说 `new_group_name`；OneBot 说 `duration` 的正负，
#: Milky 用显式的 `is_mute`。照搬的结果是客户端读到一个不存在的字段，然后显示空白。


def _member_increase(event: dict[str, Any]) -> dict[str, Any]:
    out = _envelope("group_member_increase", event)
    operator = _uin_or_zero(event.get("operator_id"))
    invitor = _uin_or_zero(event.get("invitor_id"))
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "user_id": _uin(event.get("user_id")),
    }
    # Both are optional in the spec. A zero is not a QQ number and must not be
    # presented as one.
    if operator:
        out["data"]["operator_id"] = operator
    if invitor:
        out["data"]["invitor_id"] = invitor
    return out


def _member_decrease(event: dict[str, Any]) -> dict[str, Any]:
    # OneBot 把"整群解散"归在 `group_decrease` 的 `sub_type=disband` 里（NapCat 的
    # `OB11GroupDecreaseEvent` 用 129 映射到它）。Milky 则把它单独算一个事件，所以这里分流。
    if str(event.get("sub_type") or "") == "disband":
        out = _envelope("group_disband", event)
        out["data"] = {
            "group_id": _uin(event.get("group_id")),
            "operator_id": _uin_or_zero(event.get("operator_id")),
        }
        return out
    out = _envelope("group_member_decrease", event)
    # 规范里 `operator_id` 的含义是"管理员 QQ 号，如果是管理员踢出"，所以主动退群时必须缺省。
    # 内部（OneBot）的惯例相反：退群时把 operator 填成退群者本人。直接透传会让每个主动退群
    # 都看起来像"被他自己踢出"，客户端无法区分——这正是"退群/被踢分不出来"的根源。
    sub_type = str(event.get("sub_type") or "")
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "user_id": _uin(event.get("user_id")),
    }
    # `operator_id` is optional: it exists only when an administrator removed
    # the member, not when the member left voluntarily.
    operator = _uin_or_zero(event.get("operator_id"))
    if sub_type != "leave" and operator:
        out["data"]["operator_id"] = operator
    return out


def _admin_change(event: dict[str, Any]) -> dict[str, Any]:
    out = _envelope("group_admin_change", event)
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "user_id": _uin(event.get("user_id")),
        "operator_id": _uin_or_zero(event.get("operator_id")),
        "is_set": (event["sub_type"] == "set" if event.get("sub_type") in ("set", "unset")
                   else bool(event.get("is_set", event.get("set")))),
    }
    return out


def _member_mute(event: dict[str, Any]) -> dict[str, Any]:
    out = _envelope("group_mute", event)
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "user_id": _uin(event.get("user_id")),
        "operator_id": _uin_or_zero(event.get("operator_id")),
        # 规范里是「秒」，解除禁言就是 0；没有单独的 is_mute 字段。
        "duration": int(event.get("duration") or 0),
    }
    return out


def _whole_mute(event: dict[str, Any]) -> dict[str, Any]:
    out = _envelope("group_whole_mute", event)
    duration = int(event.get("duration") or 0)
    is_mute = event.get("is_mute")
    if is_mute is None:
        # OneBot 用两种方式表达开关：`sub_type` 是 ban/lift_ban，或者 duration 为正。
        # 两者都在时以 sub_type 为准 —— 它是专门表达开关的那个字段。
        sub = str(event.get("sub_type") or "")
        if sub in ("ban", "lift_ban"):
            is_mute = sub == "ban"
        else:
            is_mute = duration > 0
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "operator_id": _uin_or_zero(event.get("operator_id")),
        "is_mute": bool(is_mute),
    }
    return out


def _name_change(event: dict[str, Any]) -> dict[str, Any]:
    """OneBot 的 `notice.notify`(group_name) -> Milky `group_name_change`。

    OneBot 的字段叫 `name_new`（NapCat 的 `OB11GroupNameEvent` 就是这么发的），Milky 叫
    `new_group_name`。两者都只在这里出现一次，映射关系写在一处。
    """
    out = _envelope("group_name_change", event)
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "new_group_name": str(event.get("name_new") or event.get("group_name") or ""),
        "operator_id": _uin_or_zero(event.get("operator_id") or event.get("user_id")),
    }
    return out


def _file_upload(event: dict[str, Any]) -> dict[str, Any]:
    """OneBot `notice.group_upload` -> Milky `group_file_upload`。

    OneBot 的文件是一个 `{id, name, size, busid}` 对象；Milky 摊平成四个字段，且**没有**
    busid —— 那是 QQ 自己的业务类型，规范里不表达。
    """
    file = event.get("file") if isinstance(event.get("file"), dict) else {}
    out = _envelope("group_file_upload", event)
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "user_id": _uin(event.get("user_id")),
        "file_id": str(file.get("id") or ""),
        "file_name": str(file.get("name") or ""),
        "file_size": int(file.get("size") or 0),
    }
    return out


def _title_change(event: dict[str, Any]) -> dict[str, Any] | None:
    """群成员专属头衔变更 —— Milky **没有**这个事件。

    规范 `04-数据结构.md` 列出的 21 个 `event_type` 判别值里没有头衔变更，NapCat 的
    `OB11GroupTitleEvent` 也只是 OneBot 侧的形态。以前这里自己编了一个
    `group_member_special_title_change`，客户端拿到不认识的 event_type 只能丢弃或报错——
    那比不发更糟，因为它看起来像发了。

    与 `peer_pin_change` 同样处理：返回 None，让分流点跳过这条事件。
    """
    return None


def _essence_change(event: dict[str, Any]) -> dict[str, Any]:
    """群精华消息变更。Milky 只有 `message_seq`，没有 OneBot 的 `message_id`。

    OneBot 的精华事件靠 `sub_type=add/delete` 表示方向；Milky 用 `is_set` 布尔。
    """
    out = _envelope("group_essence_message_change", event)
    sub = str(event.get("sub_type") or "add")
    seq = event.get("message_seq")
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "message_seq": _uin_or_zero(seq),
        "operator_id": _uin_or_zero(event.get("operator_id")),
        "is_set": sub != "delete",
    }
    return out


def _reaction(event: dict[str, Any]) -> dict[str, Any] | None:
    """表情回应。OneBot 给 `likes: [{emoji_id, count}]`，Milky 只要一个 `face_id` 与 `count`。

    多项时取第一项：Milky 的事件是一条回应，而 OneBot 的 likes 是一组汇总。取第一而不求和，
    因为求和会造出一个"若干人同时回应了同一个表情"的假象。
    """
    likes = event.get("likes") if isinstance(event.get("likes"), list) else []
    first = likes[0] if likes and isinstance(likes[0], dict) else {}
    reaction_type = str(event.get("reaction_type") or "face").strip().lower()
    if reaction_type not in ("face", "emoji"):
        reaction_type = "face"
    out = _envelope("group_message_reaction", event)
    out["data"] = {
        "group_id": _uin(event.get("group_id")),
        "user_id": _uin(event.get("user_id")),
        "message_seq": _uin_or_zero(event.get("message_seq")),
        "face_id": str(first.get("emoji_id") or ""),
        "reaction_type": reaction_type,
        "is_add": bool(event.get("is_add", True)),
    }
    return out


def _peer_pin_change(event: dict[str, Any]) -> dict[str, Any] | None:
    """Internal pin notice -> Milky `peer_pin_change`.

    This event is emitted by the `set_peer_pin` action after the kernel accepts the change.
    QQNT does not expose a top-change listener for every scene, so an external client changing
    the pin is not detected; API-driven changes are.
    """
    scene = str(event.get("message_scene") or event.get("scene") or "").strip()
    if scene not in ("friend", "group", "temp"):
        return None
    peer = _uin(event.get("peer_id") or event.get("group_id") or event.get("user_id"))
    if not peer:
        return None
    out = _envelope("peer_pin_change", event)
    out["data"] = {
        "message_scene": scene,
        "peer_id": peer,
        "is_pinned": bool(event.get("is_pinned")),
    }
    return out


def _nudge(event: dict[str, Any]) -> dict[str, Any] | None:
    """OneBot 的 `notice.notify`(poke) -> Milky 的 `friend_nudge` / `group_nudge`。"""
    if str(event.get("sub_type") or "") != "poke":
        return None
    sender = _uin(event.get("user_id"))
    receiver = _uin(event.get("target_id"))
    group = _uin(event.get("group_id"))
    self_id = _uin(event.get("self_id"))
    if group:
        out = _envelope("group_nudge", event)
        out["data"] = {
            "group_id": group,
            "sender_id": sender,
            "receiver_id": receiver,
            # 文案与图片来自包推送的模板参数；灰条路径没有它们，那时是空串。
            "display_action": str(event.get("display_action") or ""),
            "display_suffix": str(event.get("display_suffix") or ""),
            "display_action_img_url": str(event.get("display_action_img_url") or ""),
        }
        return out
    out = _envelope("friend_nudge", event)
    # Milky 的 `user_id` 是好友 QQ 号，不是发送者 QQ 号：
    # 自己戳对方时 sender 是自己，好友号在 target_id。
    friend_id = sender if not self_id or sender != self_id else receiver
    out["data"] = {
        "user_id": friend_id,
        "is_self_send": bool(self_id and sender == self_id),
        "is_self_receive": bool(self_id and receiver == self_id),
        "display_action": str(event.get("display_action") or ""),
        "display_suffix": str(event.get("display_suffix") or ""),
        "display_action_img_url": str(event.get("display_action_img_url") or ""),
    }
    return out


# ------------------------------------------------------------------- 请求


def _request(event: dict[str, Any]) -> dict[str, Any] | None:
    """OneBot 的 `request.*` -> Milky。

    这里的字段名按 Milky 规范，**不**保留 OneBot 的 `flag`：规范和本仓库的动作层用的是两套
    标识（`notification_seq` / `initiator_uid` 对 `flag`），照搬会把一个不透明字符串塞进
    int64 字段。转换不出的事件返回 ``None``，而不是发一个字段对不上的。
    """
    request_type = str(event.get("request_type") or "")
    if request_type == "friend":
        out = _envelope("friend_request", event)
        initiator = _uin(event.get("user_id"))
        out["data"] = {
            "initiator_id": initiator,
            "initiator_uid": str(event.get("user_id_uid") or ""),
            "comment": str(event.get("comment") or ""),
            "via": str(event.get("via") or ""),
        }
        return out
    if request_type == "group":
        sub = str(event.get("sub_type") or "")
        seq = event.get("notification_seq")
        if sub == "invite":
            target = _uin(event.get("target_user_id"))
            self_id = _uin(event.get("self_id"))
            if target and target != self_id:
                # A member invited another user. The sequence comes from the
                # pending GroupNotification row, correlated by the runtime.
                if seq in (None, "", 0, "0"):
                    return None
                out = _envelope("group_invited_join_request", event)
                out["data"] = {
                    "group_id": _uin(event.get("group_id")),
                    "notification_seq": _uin_or_zero(seq),
                    "initiator_id": _uin_or_zero(event.get("user_id")),
                    "target_user_id": target,
                }
                return out
            # 「他人邀请自身入群」——Milky 的 group_invitation 用自己的序号，不是群通知序号。
            out = _envelope("group_invitation", event)
            source_group = _uin_or_zero(event.get("source_group_id"))
            out["data"] = {
                "group_id": _uin(event.get("group_id")),
                "invitation_seq": _uin_or_zero(event.get("invitation_seq")),
                "initiator_id": _uin_or_zero(event.get("user_id")),
            }
            if source_group:
                out["data"]["source_group_id"] = source_group
            return out
        out = _envelope("group_join_request", event)
        out["data"] = {
            "group_id": _uin(event.get("group_id")),
            "notification_seq": _uin_or_zero(seq),
            "is_filtered": bool(event.get("is_filtered")),
            "initiator_id": _uin_or_zero(event.get("user_id")),
            "comment": str(event.get("comment") or ""),
        }
        return out
    return None


# ------------------------------------------------------------------- 元事件


def _meta(event: dict[str, Any]) -> dict[str, Any] | None:
    meta_type = str(event.get("meta_event_type") or "")
    if meta_type == "lifecycle":
        sub = str(event.get("sub_type") or "")
        if sub in ("connect", "enable"):
            # Milky 没有"上线"事件（连接本身就是），只报 `bot_offline`。
            return None
        return _envelope("bot_offline", event) | {"data": {"reason": sub or "disconnect"}}
    if meta_type == "heartbeat":
        status = event.get("status") if isinstance(event.get("status"), dict) else {}
        if status.get("online") is False:
            return _envelope("bot_offline", event) | {"data": {"reason": "heartbeat"}}
        return None
    return None
