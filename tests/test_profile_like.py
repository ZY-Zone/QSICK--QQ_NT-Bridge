"""资料点赞：528/39 的 ProfileLikeTip 解码与事件映射。

为什么放在 OLPush 这条通道、而不是监听：NapCat 的 `parseLikeEvent` 就是从
`SysMessage.body.msgContent` 解得，`ProfileLikeService` 的 listener 只有声明、全仓没有调用。

字段号（NapCat `helper/adaptDecoder.ts`）：

    ProfileLikeTip    { 1 msgType, 2 subType, 203 content }
    ProfileLikeSubTip { 14 msg }
    LikeMsg           { 1 times, 2 time, 3 detail }
    LikeDetail        { 1 txt, 3 uin, 5 nickname }
"""

from __future__ import annotations

import struct

import pytest

from qsick.olpush import (
    SUB_PROFILE_LIKE,
    PushEventMapper,
    decode_profile_like_tip,
)


# ---------------------------------------------------------------- protobuf 构造


def varint(value: int) -> bytes:
    out = bytearray()
    while value > 0x7F:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def field(number: int, value: bytes) -> bytes:
    return varint(number << 3 | 2) + varint(len(value)) + value


def number(number: int, value: int) -> bytes:
    return varint(number << 3) + varint(value)


def like_tip(*, msg_type: int = 0, sub_type: int = 203, times: int = 0, time: int = 0,
             text: str = "赞了我 3 次", uin: int = 1929958668, nickname: str = "点赞的人") -> bytes:
    detail = field(1, text.encode()) + number(3, uin) + field(5, nickname.encode())
    like = number(1, times) + number(2, time) + field(3, detail)
    content = field(14, like)
    return number(1, msg_type) + number(2, sub_type) + field(203, content)


def frame_bytes(*, sub_type: int = SUB_PROFILE_LIKE, body: bytes, type_: int = 528) -> bytes:
    """一个够用的 OLPush 帧。

    形状与 `olpush.decode_push` 一致：

        PushMsg       { 1: PushMsgBody }
        PushMsgBody   { 2: ContentHead, 3: MessageBody }
        ContentHead   { 1 type, 2 subType }
        MessageBody   { 2 msgContent }
    """
    head = number(1, type_) + number(2, sub_type)
    message_body = field(2, body)
    push_body = field(2, head) + field(3, message_body)
    return field(1, push_body)


# ------------------------------------------------------------------- 纯解码


def test_the_decoder_reads_the_like_tip():
    tip = decode_profile_like_tip(like_tip(time=1796264241, uin=123456, nickname="阿蓝"))
    assert (tip.msg_type, tip.sub_type) == (0, 203)
    assert tip.operator_uin == 123456
    assert tip.operator_nick == "阿蓝"
    assert tip.time == 1796264241
    # 次数优先取文案里的数字："赞了我 3 次" → 3
    assert tip.times == 3


def test_a_tip_without_a_number_in_the_text_falls_back_to_the_field():
    tip = decode_profile_like_tip(like_tip(times=7, text="赞了你"))
    assert tip.times == 7


def test_garbage_is_rejected_by_the_mapper_not_silently_mapped():
    """解码器与其他 `decode_*` 一致：坏数据抛 `DecodeError`，由映射层丢弃。"""
    from qsick.olpush import DecodeError

    with pytest.raises(DecodeError):
        decode_profile_like_tip(b"\xff\xff\xff")


# ------------------------------------------------------------------- 事件映射


def _mapper():
    return PushEventMapper(lambda uid: "", self_uin="3905548034", now=lambda: 1796264000)


def test_a_like_becomes_a_profile_like_notice():
    events = _mapper().map_bytes(frame_bytes(body=like_tip(time=1796264241, uin=123456,
                                                          nickname="阿蓝", text="赞了我 3 次")))
    assert len(events) == 1
    event = events[0]
    assert event["post_type"] == "notice"
    assert event["notice_type"] == "notify"
    assert event["sub_type"] == "profile_like"
    assert event["operator_id"] == 123456
    assert event["operator_nick"] == "阿蓝"
    assert event["times"] == 3
    # 时间取点赞时间，不是到达时间
    assert event["time"] == 1796264241


def test_a_wrong_tip_type_is_not_reported_as_a_like():
    """同一 subType 下别的"题型"不是点赞：NapCat 也是先判 (0, 203)。"""
    assert _mapper().map_bytes(frame_bytes(body=like_tip(msg_type=1))) == []
    assert _mapper().map_bytes(frame_bytes(body=like_tip(sub_type=204))) == []


def test_a_like_without_an_operator_is_not_reported():
    """没有赞的人的号，报出去也没法用——不猜。"""
    assert _mapper().map_bytes(frame_bytes(body=like_tip(uin=0))) == []


def test_a_truncated_frame_is_dropped_rather_than_misread():
    assert _mapper().map_bytes(b"\x0a\x02\x08\x01") == []


# ------------------------------------------------------- 实抓形状：正文多包一层

#: 2026-12-03 在本客户端（9.9.33-52230）实抓到的 528/39 正文片段：
#: 真实帧里 `frame.body` 的 field 1 才是 `ProfileLikeTip`。这里按同样的嵌套构造，
#: 字段值取自那次抓包的观测（文案"赞了我的资料卡8次"、uin 2208948865、昵称"星辰宿念"）。
def wrapped_like_tip(**kwargs) -> bytes:
    return field(1, like_tip(**kwargs))


def test_the_real_wrapped_shape_is_understood():
    tip = decode_profile_like_tip(wrapped_like_tip(
        time=1796300972, uin=2208948865, nickname="星辰宿念", text="赞了我的资料卡8次"))
    assert (tip.msg_type, tip.sub_type) == (0, 203)
    assert tip.operator_uin == 2208948865
    assert tip.operator_nick == "星辰宿念"
    assert tip.times == 8


def test_the_wrapped_shape_maps_to_an_event():
    events = _mapper().map_bytes(frame_bytes(body=wrapped_like_tip(
        time=1796300972, uin=2208948865, nickname="星辰宿念", text="赞了我的资料卡8次")))
    assert len(events) == 1
    assert events[0]["sub_type"] == "profile_like"
    assert events[0]["operator_id"] == 2208948865
    assert events[0]["operator_nick"] == "星辰宿念"
    assert events[0]["times"] == 8
