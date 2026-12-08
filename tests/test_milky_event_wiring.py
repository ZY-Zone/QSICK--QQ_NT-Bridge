"""Pure event wiring tests: synthetic packets only, no runtime or QQ startup."""

import pytest

from protocols.milky.events import convert
from qsick.olpush import Frame, PushEventMapper


def _varint(value):
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _pb(**fields):
    out = b""
    for key, value in fields.items():
        number = int(key.removeprefix("f"))
        if isinstance(value, int):
            out += _varint(number << 3) + _varint(value)
        else:
            value = value.encode() if isinstance(value, str) else value
            out += _varint((number << 3) | 2) + _varint(len(value)) + value
    return out


def _message(**extra):
    return {"post_type": "message", "message_type": "private", "time": 12,
            "self_id": 1, "user_id": 2, "target_id": 2, "message_seq": 7,
            "message": [], **extra}


def test_group_member_is_top_level_and_entity_metadata_survives():
    data = convert(_message(message_type="group", group_id=3, group_name="known",
                            group={"member_count": 20, "remark": "team"},
                            sender={"nickname": "N", "role": "admin", "card": "C"},
                            group_member={"title": "T", "level": 5}))["data"]
    assert data["peer_id"] == 3
    assert "member" not in data["group"]
    assert data["group"]["group_name"] == "known"
    assert data["group"]["member_count"] == 20
    assert data["group"]["remark"] == "team"
    assert data["group_member"] == {
        "user_id": 2, "nickname": "N", "sex": "unknown", "group_id": 3,
        "card": "C", "title": "T", "level": 5, "role": "admin", "join_time": 0,
        "last_sent_time": 0, "shut_up_end_time": None,
    }


def test_friend_entity_keeps_details_and_peer_identity_for_sent_message():
    data = convert(_message(post_type="message_sent", user_id=1,
                            friend={"nickname": "Friend", "sex": "female", "qid": "abc",
                                    "remark": "R", "category": {"category_id": 4, "category_name": "Work"}}))["data"]
    assert data["sender_id"] == 1
    assert data["friend"] == {"user_id": 2, "nickname": "Friend", "sex": "female",
                              "qid": "abc", "remark": "R",
                              "category": {"category_id": 4, "category_name": "Work"}}


@pytest.mark.parametrize("marker", [{"message_scene": "temp"}, {"sub_type": "group"},
                                     {"message_type": "temp"}])
def test_explicit_temp_scene_is_not_misreported_as_friend(marker):
    data = convert(_message(group_id=3, **marker))["data"]
    assert data["message_scene"] == "temp"
    assert data["peer_id"] == 2
    assert data["friend"] is None
    assert data["group"]["group_id"] == 3
    assert "group_member" not in data


def test_temp_group_is_nullable_and_group_id_alone_does_not_infer_temp():
    assert convert(_message(message_scene="temp"))["data"]["group"] is None
    assert convert(_message(group_id=3))["data"]["message_scene"] == "friend"


@pytest.mark.parametrize("sequence", [{"message_seq": 17}, {"msg_seq": "17"},
                                      {"message_seq": 17, "msg_seq": "18"}])
def test_recall_uses_real_sequence_and_distinguishes_sender_operator(sequence):
    data = convert({"post_type": "notice", "notice_type": "group_recall", "group_id": 3,
                    "message_id": "999999999999999999", "user_id": 2,
                    "operator_id": 4, "display_suffix": "suffix", **sequence})["data"]
    assert data == {"message_scene": "group", "peer_id": 3, "message_seq": 17,
                    "sender_id": 2, "operator_id": 4, "display_suffix": "suffix"}


def test_recall_missing_sequence_never_uses_message_id_or_operator_as_sender():
    data = convert({"post_type": "notice", "notice_type": "group_recall", "group_id": 3,
                    "message_id": 123, "operator_id": 4})["data"]
    assert data["message_seq"] == 0  # Explicitly incomplete, not a fabricated locator.
    assert data["sender_id"] == 0
    assert data["operator_id"] == 4


def test_sent_friend_does_not_use_bot_metadata():
    data = convert(_message(post_type="message_sent", user_id=1,
                            sender={"user_id": 1, "nickname": "Bot"}))["data"]
    assert data["friend"]["user_id"] == 2
    assert data["friend"]["nickname"] == ""


def test_unknown_recall_peer_and_operator_are_not_replaced_with_sender():
    data = convert({"post_type": "notice", "notice_type": "friend_recall",
                    "peer_id": 0, "user_id": 1, "operator_id": 0, "msg_seq": "8"})["data"]
    assert data["peer_id"] == 0
    assert data["operator_id"] == 0
    assert data["sender_id"] == 1


def test_temp_recall_keeps_peer_and_explicit_sender():
    data = convert({"post_type": "notice", "notice_type": "friend_recall",
                    "message_scene": "temp", "group_id": 3, "target_id": 2,
                    "sender_id": 1, "operator_id": 1, "message_seq": 8})["data"]
    assert data["message_scene"] == "temp"
    assert data["peer_id"] == 2
    assert data["sender_id"] == 1


def test_friend_request_packet_preserves_initiator_uid():
    mapper = PushEventMapper(lambda uid: {"u_friend": 2}.get(uid), self_uin="1", now=lambda: 12)
    body = _pb(f1=_pb(f1="u_self", f2="u_friend", f10="hello", f11="search"))
    event, = mapper.map(Frame(type=528, sub_type=35, sequence=987, body=body))
    assert event["user_id_uid"] == "u_friend"
    assert "notification_seq" not in event
    assert convert(event)["data"] == {"initiator_id": 2, "initiator_uid": "u_friend",
                                       "comment": "hello", "via": "search"}


@pytest.mark.parametrize("enabled", [True, False])
def test_admin_packet_direction_is_preserved_without_fabricating_operator(enabled):
    mapper = PushEventMapper(lambda uid: 1 if uid == "u_self" else 2, self_uin="1", now=lambda: 12)
    extra = _pb(**{("f2" if enabled else "f1"): _pb(f1="u_admin")})
    event, = mapper.map(Frame(type=44, sub_type=0, sequence=55, body=_pb(f1=3, f4=extra)))
    assert "operator_id" not in event
    data = convert(event)["data"]
    assert data["is_set"] is enabled
    assert data["operator_id"] == 0  # Known source gap: 0 is the spec's "nobody", never the admin or bot.


@pytest.mark.parametrize("kind,body", [
    (84, _pb(f1=3, f2=1, f3="u_member", f5="join")),
    (87, _pb(f1=3, f5="u_member", f6="u_self")),
])
def test_packet_envelope_sequence_is_not_an_approval_sequence(kind, body):
    mapper = PushEventMapper(lambda uid: 1 if uid == "u_self" else 2, self_uin="1", now=lambda: 12)
    event, = mapper.map(Frame(type=kind, sub_type=0, sequence=999, body=body))
    assert "notification_seq" not in event and "invitation_seq" not in event
    data = convert(event)["data"]
    assert data["notification_seq" if kind == 84 else "invitation_seq"] == 0
    assert "target_user_id" not in data


def test_invitation_does_not_borrow_notification_sequence():
    event = {"post_type": "request", "request_type": "group", "sub_type": "invite",
             "group_id": 3, "user_id": 2, "notification_seq": 99}
    assert convert(event)["data"]["invitation_seq"] == 0
    assert convert(event | {"invitation_seq": 88})["data"]["invitation_seq"] == 88


def test_member_decrease_keeps_voluntary_leave_distinguishable_from_a_kick():
    """规范里 operator_id 只在"被管理员踢出"时才有；主动退群必须缺省。"""
    from protocols.milky.events import convert

    def build_event(notice, data):
        return convert({"post_type": "notice", "notice_type": notice, **data})

    leave = build_event("group_decrease", {"group_id": 1, "user_id": 7, "operator_id": 7, "sub_type": "leave"})
    assert "operator_id" not in leave["data"]

    kicked = build_event("group_decrease", {"group_id": 1, "user_id": 7, "operator_id": 9, "sub_type": "kick"})
    assert kicked["data"]["operator_id"] == 9


def test_member_decrease_keeps_voluntary_leave_distinguishable_from_a_kick():
    """规范里 operator_id 只在"被管理员踢出"时才有；主动退群必须缺省。"""
    from protocols.milky.events import convert

    def build_event(notice, data):
        return convert({"post_type": "notice", "notice_type": notice, **data})

    leave = build_event("group_decrease", {"group_id": 1, "user_id": 7, "operator_id": 7, "sub_type": "leave"})
    assert "operator_id" not in leave["data"]

    kicked = build_event("group_decrease", {"group_id": 1, "user_id": 7, "operator_id": 9, "sub_type": "kick"})
    assert kicked["data"]["operator_id"] == 9


# ------------------------------------------------- 未建模事件不丢：扩展事件 / 消息型


def test_a_notice_milky_has_no_spec_for_becomes_a_marked_extension():
    """群名片变更在 Milky 的 21 个事件里没有对应类型。

    以前 `_notice` 返回 None，`encode_event` 抛 PartError，这条事件在 Milky 连接上
    静默消失。现在默认转成 `qsick_extension`：来源、可读摘要、原事件全文都在。
    """
    event = {"post_type": "notice", "notice_type": "group_card", "time": 1796300000,
             "self_id": 3905548034, "group_id": 123456, "user_id": 2208948865,
             "card_old": "旧名", "card_new": "新名"}
    out = convert(event)
    assert out is not None
    assert out["event_type"] == "qsick_extension"
    assert out["time"] == 1796300000
    assert out["self_id"] == 3905548034
    data = out["data"]
    assert data["source"] == "notice.group_card"
    assert "群名片变更" in data["text"] and "旧名" in data["text"] and "新名" in data["text"]
    # 原事件一个字段都不丢
    assert data["event"] == event


def test_profile_like_and_gray_tips_are_forwarded_too():
    for event, needle in (
        ({"post_type": "notice", "notice_type": "notify", "sub_type": "profile_like",
          "time": 1, "self_id": 1, "operator_id": 2, "operator_nick": "喵喵", "times": 5},
         "资料点赞"),
        ({"post_type": "notice", "notice_type": "notify", "sub_type": "gray_tip",
          "time": 1, "self_id": 1, "content": "你们已成为好友"}, "灰条"),
        ({"post_type": "notice", "notice_type": "friend_add", "time": 1, "self_id": 1,
          "user_id": 2}, "好友添加"),
    ):
        out = convert(event)
        assert out is not None and out["event_type"] == "qsick_extension"
        assert needle in out["data"]["text"]


def test_bot_offline_is_a_real_milky_event_not_an_extension():
    """Milky 规范定义了 `bot_offline`（data.reason），此前 `_notice` 没映射它。"""
    event = {"post_type": "notice", "notice_type": "bot_offline", "time": 5,
             "self_id": 9, "tag": "下线通知", "message": "其他设备登录", "user_id": 9}
    out = convert(event)
    assert out is not None
    assert out["event_type"] == "bot_offline"
    assert out["data"]["reason"] == "disconnect"
    assert out["data"]["tag"] == "下线通知"
    assert out["data"]["message"] == "其他设备登录"


def test_heartbeats_are_not_forwarded_as_extensions(monkeypatch):
    """心跳每 15 秒一条；当成扩展事件会淹掉真正的事件。"""
    heartbeat = {"post_type": "meta_event", "meta_event_type": "heartbeat", "time": 1,
                 "self_id": 1, "status": {"online": True}}
    assert convert(heartbeat) is None


def test_message_mode_wraps_the_notice_in_a_marked_extension_segment(monkeypatch):
    from protocols.milky import events as milky_events

    monkeypatch.setattr(milky_events, "UNMAPPED_FORWARD", "message")
    event = {"post_type": "notice", "notice_type": "group_card", "time": 1796300000,
             "self_id": 3905548034, "group_id": 123456, "user_id": 2208948865,
             "card_old": "旧名", "card_new": "新名"}
    out = convert(event)
    assert out is not None
    assert out["event_type"] == "message_receive"
    data = out["data"]
    assert data["message_scene"] == "group"
    assert data["peer_id"] == 123456
    assert data["sender_id"] == 2208948865
    assert len(data["segments"]) == 1
    segment = data["segments"][0]
    assert segment["type"] == "qsick_extension"
    assert segment["data"]["source"] == "notice.group_card"
    assert segment["data"]["event"] == event


def test_the_fallback_can_still_be_switched_off(monkeypatch):
    from protocols.milky import events as milky_events

    monkeypatch.setattr(milky_events, "UNMAPPED_FORWARD", "off")
    assert convert({"post_type": "notice", "notice_type": "group_card", "time": 1,
                    "self_id": 1, "group_id": 2, "user_id": 3}) is None
