"""Offline tests for the signature transport's group/friend OIDB layer."""

from __future__ import annotations

import base64
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from qsick.signature.protocol import oidb
from qsick.signature.protocol.directory import (
    Directory,
    _friend_list_request,
    _group_list_request,
    _group_members_request,
    _parse_friend_page,
    _parse_friend_sns,
    _parse_groups,
    _parse_members,
    _stranger_info_request,
    _stranger_info_uid_request,
)
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.sso import AppProfile


def _oidb_reply(command: int, service: int, body: bytes, *, result: int = 0,
                message: str = "") -> bytes:
    return (
        pb_varint(1, command)
        + pb_varint(2, service)
        + pb_varint(3, result)
        + pb_bytes(4, body)
        + pb_string(5, message)
        + pb_varint(12, 0)
    )


def _oidb_request_body(payload: bytes) -> dict:
    return pb_fields(oidb.field_bytes(pb_fields(payload), 4))


def _group_body() -> bytes:
    info = (
        pb_varint(2, 1700000000)
        + pb_varint(3, 500)
        + pb_varint(4, 12)
        + pb_string(5, "Group A")
        + pb_message(1, pb_string(2, "u_owner"))
        + pb_string(18, "description")
        + pb_string(19, "question")
        + pb_string(30, "announcement")
    )
    custom = pb_string(3, "remark")
    group = pb_varint(3, 123456) + pb_message(4, info) + pb_message(5, custom)
    return pb_message(2, group)


def _member_body(*, cookie: bytes = b"", uin: int = 10001,
                 permission: int = 0, uid: str = "u_member",
                 shut_up_timestamp: int = 0) -> bytes:
    ident = pb_string(2, uid) + pb_varint(4, uin)
    member = (
        pb_message(1, ident)
        + pb_string(10, "Nickname")
        + pb_message(11, pb_string(2, "Card"))
        + pb_message(12, pb_varint(2, 3))
        + pb_string(17, "Title")
        + pb_varint(100, 1700000001)
        + pb_varint(101, 1700000002)
        + pb_varint(107, permission)
        + (pb_varint(102, shut_up_timestamp) if shut_up_timestamp else b"")
    )
    body = pb_varint(1, 123456) + pb_message(2, member)
    if cookie:
        body += pb_bytes(15, cookie)
    return body


def _friend_body() -> bytes:
    category = pb_string(2, "Friends") + pb_varint(3, 1)
    number_entry = (
        pb_message(1, pb_varint(1, 20009) + pb_varint(2, 1))
        + pb_message(1, pb_varint(1, 20037) + pb_varint(2, 1))
        + pb_message(1, pb_varint(1, 27372) + pb_varint(2, 1))
    )
    # The map entries in the real wire layout carry their keys as varints.
    text_entry = pb_varint(1, 20002) + pb_string(2, "Alice")
    sub_biz = number_entry + pb_message(2, text_entry)
    friend = (
        pb_string(1, "u_alice")
        + pb_varint(3, 10001)
        + pb_message(10001, pb_varint(1, 1) + pb_message(2, sub_biz))
    )
    return pb_message(101, friend) + pb_message(102, category)


def _friend_sns_body() -> bytes:
    category = pb_string(2, "Friends") + pb_varint(3, 2)
    number_entry = (
        pb_message(1, pb_varint(1, 20009) + pb_varint(2, 1))
        + pb_message(1, pb_varint(1, 20037) + pb_varint(2, 1))
        + pb_message(1, pb_varint(1, 27372) + pb_varint(2, 1))
    )
    text_entry = pb_varint(1, 20002) + pb_string(2, "Alice")
    sub_biz = number_entry + pb_message(2, text_entry)

    def sns(key: int, value: bytes) -> bytes:
        return pb_message(
            10002, pb_varint(1, key) + pb_bytes(2, value)
        )

    first = (
        pb_string(1, "u_alice")
        + pb_varint(3, 10001)
        + pb_message(10001, pb_varint(1, 1) + pb_message(2, sub_biz))
        + sns(13579, b"\x00\x00\x00\x01" + b"\xff" * 4)
        + sns(13573, b"1")
        + sns(13572, b"")
    )
    second = (
        pb_string(1, "u_bob")
        + pb_varint(3, 10002)
        + pb_message(10001, pb_varint(1, 1) + pb_message(2, sub_biz))
        + sns(13579, b"")
    )
    return (
        pb_message(101, first)
        + pb_message(101, second)
        + pb_message(102, category)
    )


def _stranger_body(uin: int = 10001) -> bytes:
    properties = (
        pb_message(1, pb_varint(1, 20009) + pb_varint(2, 2))
        + pb_message(1, pb_varint(1, 20037) + pb_varint(2, 24))
        + pb_message(2, pb_varint(1, 20002) + pb_string(2, "Alice"))
        + pb_message(2, pb_varint(1, 102) + pb_string(2, "bio"))
    )
    inner = pb_message(2, properties) + pb_varint(3, uin)
    return pb_message(1, inner)


def _group_detail_body(
    *,
    privilege_flag: int = 0,
    group_flag_ext4: int = 1,
    add_type: int = 4,
    question: str = "Q",
    answer: str = "A",
    no_finger_open: int = 0,
    no_code_finger_open: int = 1,
) -> bytes:
    results = (
        pb_string(1, "u_owner")
        + pb_varint(7, add_type)
        + pb_string(24, question)
        + pb_string(25, answer)
        + pb_varint(56, privilege_flag)
        + pb_varint(82, no_finger_open)
        + pb_varint(83, no_code_finger_open)
        + pb_varint(101, group_flag_ext4)
    )
    group_info = pb_varint(1, 123456) + pb_message(3, results)
    return pb_message(1, group_info)


def _group_ext_body(
    *,
    group_id: int = 123456,
    switch: int = 1,
    examine: int = 0,
) -> bytes:
    item = (
        pb_varint(1, group_id)
        + pb_varint(2, 0)
        + pb_message(3, pb_varint(29, switch) + pb_varint(30, examine))
    )
    return pb_message(1, item)


class FakeClient:
    def __init__(self, *responses: bytes, sign_mode: str = "auto") -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, bytes, str]] = []
        self.sign_calls: list[bool | None] = []
        self.sign_mode = sign_mode

    async def call(self, command: str, payload: bytes, *, encrypt_type: str = "d2",
                   timeout: float | None = None, sign: bool | None = None,
                   **_: Any) -> Any:
        self.calls.append((command, payload, encrypt_type))
        self.sign_calls.append(sign)
        return SimpleNamespace(ret_code=0, extra="", payload=self.responses.pop(0))


def test_oidb_envelope_and_command_styles() -> None:
    request = oidb.encode_request(0xFE5, 2, b"body", reserved=0)
    fields = pb_fields(request)
    assert oidb.field_int(fields, 1) == 0xFE5
    assert oidb.field_int(fields, 2) == 2
    assert oidb.field_bytes(fields, 4) == b"body"
    assert oidb.field_int(fields, 12) == 0
    assert oidb.service_name(0xFE5, 2) == "OidbSvcTrpcTcp.0xfe5_2"
    assert oidb.service_name(0xFE5, 2, style="trpc") == "OidbSvcTrpcTcp.0xFE5_2"
    assert oidb.service_name(0xFE5, 2, style="plain") == "OidbSvc.0xFE5_2"


def test_group_and_friend_request_shapes() -> None:
    groups = pb_fields(_group_list_request())
    config = pb_fields(oidb.field_bytes(groups, 1))
    assert set(config) == {1, 2, 3}
    config1 = pb_fields(oidb.field_bytes(config, 1))
    assert config1 and all(field.value == 1 for fields in config1.values() for field in fields)

    members = pb_fields(_group_members_request(123456, b"next"))
    assert oidb.field_int(members, 1) == 123456
    assert oidb.field_int(members, 2) == 5
    assert oidb.field_int(members, 3) == 2
    assert oidb.field_bytes(members, 15) == b"next"

    friends = pb_fields(_friend_list_request(b"page"))
    assert oidb.field_int(friends, 2) == 300
    assert oidb.field_int(friends, 4) == 13
    assert oidb.field_int(friends, 6) == 1
    assert oidb.field_int(friends, 7) == 0x7FFFFFFF
    assert oidb.field_bytes(friends, 5) == b"page"
    assert oidb.repeated_ints(friends, 10002) == [
        13578, 13579, 13573, 13572, 13568, 13580,
    ]
    assert oidb.repeated_ints(friends, 10003) == [4051]

    uin_request = pb_fields(_stranger_info_request(10001))
    assert oidb.field_int(uin_request, 1) == 10001
    uid_request = pb_fields(_stranger_info_uid_request("u_alice"))
    assert oidb.field_text(uid_request, 1) == "u_alice"


def test_group_and_member_response_parsing() -> None:
    groups = _parse_groups(_group_body())
    assert groups == [{
        "group_id": 123456,
        "group_name": "Group A",
        "member_count": 12,
        "max_member_count": 500,
        "create_time": 1700000000,
        "description": "description",
        "question": "question",
        "announcement": "announcement",
        "remark": "remark",
        "owner": "u_owner",
    }]
    members, cookie, count = _parse_members(_member_body(cookie=b"more"), 123456)
    assert cookie == b"more"
    assert count == 0
    member = members[0]
    assert member["user_id"] == 10001
    assert member["uid"] == "u_member"
    assert member["nickname"] == "Nickname"
    assert member["card"] == "Card"
    assert member["role"] == "member"
    assert member["level"] == 3
    assert member["special_title"] == "Title"

    admin, _, _ = _parse_members(_member_body(permission=2), 123456)
    owner, _, _ = _parse_members(_member_body(permission=1), 123456)
    assert admin[0]["role"] == "admin"
    assert owner[0]["role"] == "owner"


def test_group_members_preserve_uid_only_rows() -> None:
    members, _, _ = _parse_members(
        _member_body(uin=0, uid="u_uid_only"), 123456,
    )
    assert len(members) == 1
    assert members[0]["user_id"] == 0
    assert members[0]["uin"] == 0
    assert members[0]["uid"] == "u_uid_only"


async def test_directory_group_member_list_preserves_uid_only_rows() -> None:
    client = FakeClient(
        _oidb_reply(0xFE7, 3, _member_body(uin=0, uid="u_uid_only")),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "group.members", {"group_id": 123456},
    )
    assert len(result["members"]) == 1
    member = result["members"][0]
    assert member["user_id"] == 0
    assert member["uid"] == "u_uid_only"


def test_friend_map_decoding_and_zero_category_id() -> None:
    friends, categories, cookie, is_end = _parse_friend_page(_friend_body())
    assert cookie == b""
    assert is_end is False
    assert categories == [{
        "categoryId": 0,
        "categoryName": "Friends",
        "categoryMbCount": 1,
        "categorySortId": 0,
    }]
    assert friends[0]["uin"] == 10001
    assert friends[0]["nickname"] == "Alice"
    assert friends[0]["category_id"] == 0
    assert friends[0]["sex"] == "male"
    assert friends[0]["age"] == 1
    assert friends[0]["status"] == 10
    assert friends[0]["ext_status"] == 0


def test_friend_sns_flags_are_preserved_with_presence_semantics() -> None:
    friends, _categories, _cookie, _is_end = _parse_friend_page(
        _friend_sns_body()
    )
    assert friends[0]["_sns_flags"] == {
        "isMsgDisturb": True,
        "isSpecialCareOpen": True,
        "isSpecialCareZone": False,
    }
    assert friends[1]["_sns_flags"] == {
        "isMsgDisturb": False,
        "isSpecialCareOpen": False,
        "isSpecialCareZone": False,
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"\x00\x00\x00\x01\x00\xff\x00\x00", True),
        (b"\x00\x00\x00\x01\x00\x00\x00\x00", False),
        (b"\xff\xff\xff\xff", False),
    ],
)
def test_friend_sns_msg_disturb_uses_any_ff_after_offset_four(
    raw: bytes, expected: bool,
) -> None:
    entry = pb_fields(
        pb_message(10002, pb_varint(1, 13579) + pb_bytes(2, raw))
    )
    flags = _parse_friend_sns(entry)
    assert flags["isMsgDisturb"] is expected
    assert flags["isSpecialCareOpen"] is False
    assert flags["isSpecialCareZone"] is False


def test_friend_sns_missing_flags_default_false() -> None:
    assert _parse_friend_sns({}) == {
        "isMsgDisturb": False,
        "isSpecialCareOpen": False,
        "isSpecialCareZone": False,
    }


async def test_directory_group_cache_member_paging_and_admin_filter() -> None:
    client = FakeClient(
        _oidb_reply(0xFE5, 2, _group_body()),
        _oidb_reply(0xFE7, 3, _member_body(cookie=b"next", uin=10001, permission=2)),
        _oidb_reply(0xFE7, 3, _member_body(uin=10002, permission=0)),
    )
    directory = Directory(AppProfile.for_platform("linux"))
    groups = await directory.send(client, "group.list", {})
    assert groups["groups"][0]["group_id"] == 123456
    await directory.send(client, "group.list", {})
    assert len(client.calls) == 1
    info = await directory.send(client, "group.info", {"group_id": 123456})
    assert info["group_name"] == "Group A"
    assert len(client.calls) == 1

    members = await directory.send(client, "group.members", {"group_id": 123456})
    assert [item["user_id"] for item in members["members"]] == [10001, 10002]
    assert len(client.calls) == 3
    await directory.send(client, "group.members", {"group_id": 123456})
    assert len(client.calls) == 3
    member = await directory.send(client, "group.member", {
        "group_id": 123456, "user_id": 10002,
    })
    assert member["user_id"] == 10002
    admins = await directory.send(client, "group.admins", {"group_id": 123456})
    assert [item["user_id"] for item in admins["members"]] == [10001]
    count = await directory.send(client, "group.member_count", {"group_id": 123456})
    assert count == {"group_id": 123456, "member_count": 12}


async def test_group_shut_list_filters_currently_muted_members() -> None:
    future = int(time.time()) + 3600
    past = int(time.time()) - 10
    client = FakeClient(
        _oidb_reply(
            0xFE7, 3,
            _member_body(
                cookie=b"next",
                uin=10001,
                shut_up_timestamp=future,
            ),
        ),
        _oidb_reply(
            0xFE7, 3,
            _member_body(uin=10002, shut_up_timestamp=past),
        ),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "group.shut_list", {"group_id": 123456},
    )
    assert [item["user_id"] for item in result["members"]] == [10001]
    assert result["members"][0]["shut_up_timestamp"] == future
    assert result["members"][0]["shut_up_time"] == future


async def test_directory_friend_categories_and_stranger_uid_path() -> None:
    client = FakeClient(
        _oidb_reply(0xFD4, 1, _friend_body()),
        _oidb_reply(0xFE1, 2, _stranger_body()),
    )
    directory = Directory(AppProfile.for_platform("linux"), uid_lookup=lambda _uin: "u_alice")
    categories = await directory.send(client, "friend.categories", {})
    assert categories["categories"][0]["categoryId"] == 0
    assert categories["categories"][0]["categoryName"] == "Friends"
    assert categories["categories"][0]["buddyList"][0]["user_id"] == 10001
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0xfd4_1"
    statuses = await directory.send(client, "friend.statuses", {})
    assert statuses["friends"][0]["status"] == 10
    assert len(client.calls) == 1

    stranger = await directory.send(client, "friend.info", {"user_id": 10001})
    assert stranger["nickname"] == "Alice"
    assert stranger["uid"] == "u_alice"
    assert client.calls[1][0] == "OidbSvcTrpcTcp.0xfe1_2"
    assert oidb.field_text(pb_fields(oidb.field_bytes(pb_fields(client.calls[1][1]), 4)), 1) == "u_alice"


async def test_directory_friend_relations_reports_sns_facts_honestly() -> None:
    client = FakeClient(_oidb_reply(0xFD4, 1, _friend_sns_body()))
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(client, "friend.relations", {})
    rows = result["friends"]
    assert len(rows) == 2
    first = rows[0]
    assert first["user_id"] == 10001
    assert first["relation_flags"] == {
        "isBlock": None,
        "isBlocked": None,
        "isMsgDisturb": True,
        "isSpecialCareOpen": True,
        "isSpecialCareZone": False,
    }
    assert first["relation_flags_partial"] is True
    second = rows[1]
    assert second["relation_flags"] == {
        "isBlock": None,
        "isBlocked": None,
        "isMsgDisturb": False,
        "isSpecialCareOpen": False,
        "isSpecialCareZone": False,
    }
    # The private SNS carrier must not leak into normal friend-list rows.
    listed = await directory.send(client, "friend.list", {})
    assert all("_sns_flags" not in row for row in listed["friends"])


async def test_directory_surfaces_oidb_errors() -> None:
    client = FakeClient(_oidb_reply(0xFE5, 2, b"", result=69, message="invalid request"))
    directory = Directory(AppProfile.for_platform("linux"))
    with pytest.raises(MessageSendError) as error:
        await directory.send(client, "group.list", {})
    assert error.value.code == 69
    assert "OidbSvcTrpcTcp.0xfe5_2" in str(error.value)


async def test_group_at_all_remain_uses_live_identity() -> None:
    client = FakeClient(_oidb_reply(
        0x8A7, 0,
        pb_varint(1, 1) + pb_varint(2, 3) + pb_varint(3, 4),
    ))
    client.uin = 10001  # type: ignore[attr-defined]
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(client, "group.at_all_remain", {"group_id": 123456})
    assert result == {
        "can_at_all": True,
        "remain_at_all_count_for_uin": 3,
        "remain_at_all_count_for_group": 4,
    }
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    assert oidb.field_int(request, 4) == 10001
    assert oidb.field_int(request, 5) == 123456
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x8a7_0"


async def test_oidb_send_raw_returns_error_instead_of_raising() -> None:
    client = FakeClient(_oidb_reply(0xFE5, 2, b"body", result=69, message="nope"))
    result = await oidb.send_raw(
        client, 0xFE5, 2, b"request", reserved=0, style="lower",
    )
    assert result["error_code"] == 69
    assert result["error_message"] == "nope"
    assert result["body_hex"] == b"body".hex()
    assert result["resolved"] == "OidbSvcTrpcTcp.0xfe5_2"


async def test_group_notices_maps_oidb_event_type() -> None:
    group = pb_varint(1, 123456) + pb_string(2, "Group Name")
    target = pb_string(1, "u_target") + pb_string(2, "Target")
    inviter = pb_string(1, "u_inviter") + pb_string(2, "Inviter")
    notification = (
        pb_varint(1, 999)
        + pb_varint(2, 1)
        + pb_varint(3, 0)
        + pb_message(4, group)
        + pb_message(5, target)
        + pb_message(6, inviter)
        + pb_varint(8, 1700000000)
        + pb_string(10, "hello")
    )
    client = FakeClient(
        _oidb_reply(0x10C0, 1, pb_message(1, notification)),
    )
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(client, "group.notices", {"count": 10, "doubt": False})
    assert result == {
        "count": 1,
        "doubt": False,
        "notifies": [{
            "flag": "999",
            "seq": "999",
            "type": 7,
            "event_type": 1,
            "status": 0,
            "group_id": 123456,
            "group_name": "Group Name",
            "user_id_uid": "u_target",
            "nickname": "Target",
            "inviter_uid": "u_inviter",
            "inviter_nickname": "Inviter",
            "comment": "hello",
            "action_time": "1700000000",
            "doubt": False,
        }],
    }
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x10c0_1"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    assert oidb.field_int(request, 1) == 10
    assert oidb.field_int(request, 2) == 0


async def test_group_notices_follows_next_sequence_until_end() -> None:
    first = pb_varint(1, 999)
    second = pb_varint(1, 500)
    page_one = pb_message(1, first) + pb_varint(2, 500)
    page_two = pb_message(1, second) + pb_varint(4, 1)
    client = FakeClient(
        _oidb_reply(0x10C0, 1, page_one),
        _oidb_reply(0x10C0, 1, page_two),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "group.notices", {"count": 10, "doubt": False},
    )
    assert result["count"] == 2
    assert [row["flag"] for row in result["notifies"]] == ["999", "500"]
    assert len(client.calls) == 2
    first_request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    second_request = pb_fields(oidb.field_bytes(pb_fields(client.calls[1][1]), 4))
    assert oidb.field_int(first_request, 1) == 10
    assert oidb.field_int(first_request, 2) == 0
    assert oidb.field_int(second_request, 1) == 9
    assert oidb.field_int(second_request, 2) == 500


async def test_group_notices_stops_on_repeated_cursor() -> None:
    page_one = pb_message(1, pb_varint(1, 1)) + pb_varint(2, 100)
    page_two = pb_message(1, pb_varint(1, 2)) + pb_varint(2, 100)
    client = FakeClient(
        _oidb_reply(0x10C0, 1, page_one),
        _oidb_reply(0x10C0, 1, page_two),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "group.notices", {"count": 10, "doubt": False},
    )
    assert [row["flag"] for row in result["notifies"]] == ["1", "2"]
    assert len(client.calls) == 2


async def test_group_share_ark_returns_server_ark() -> None:
    ark = '{"app":"com.tencent.group","meta":{}}'
    client = FakeClient(
        _oidb_reply(0x8B7, 5, pb_varint(1, 0) + pb_string(5, ark)),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "group.share_ark", {"group_id": 123456},
    )
    assert result == {"ark_json": ark}
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x8b7_5"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    assert oidb.field_int(request, 1) == 1
    assert oidb.field_int(request, 2) == 123456
    assert oidb.field_int(request, 5) == 1


async def test_friend_requests_reads_pending_undecided_rows() -> None:
    undecided = (
        pb_varint(1, 10001)
        + pb_varint(2, 10002)
        + pb_varint(3, 77)
        + pb_varint(5, 4)
        + pb_varint(9, 1700000000)
        + pb_string(11, "hello")
        + pb_string(13, "search")
        + pb_varint(14, 123456)
    )
    all_entry = (
        pb_string(1, "u_self")
        + pb_string(2, "u_friend")
        + pb_varint(3, 0)
        + pb_varint(4, 1700000000)
        + pb_string(5, "hello")
        + pb_string(6, "search")
        + pb_varint(20, 1)
    )
    success = pb_message(4, undecided) + pb_message(7, all_entry)
    body = pb_varint(1, 1) + pb_varint(2, 0) + pb_message(3, success)
    client = FakeClient(_oidb_reply(0x5CF, 11, body))
    client.uid = "u_self"  # type: ignore[attr-defined]
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "friend.requests", {},
    )
    assert result["count"] == 1
    row = result["requests"][0]
    assert row["flag"] == "1700000000"
    assert row["user_id"] == 10002
    assert row["user_id_uid"] == "u_friend"
    assert row["friendUin"] == "10002"
    assert row["message"] == "hello"
    assert row["source"] == "search"
    assert row["initiator"] is True
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x5cf_11"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    assert oidb.field_text(request, 4) == "u_self"
    assert oidb.field_int(request, 6) == 80
    assert oidb.field_int(request, 8) == 2


async def test_doubt_friend_requests_parses_numeric_uin() -> None:
    item = (
        pb_varint(1, 10002)
        + pb_string(2, "Nick")
        + pb_varint(3, 24)
        + pb_varint(4, 1)
        + pb_string(5, "hello")
        + pb_string(6, "search")
        + pb_string(7, "reason")
        + pb_varint(8, 1700000000)
        + pb_varint(9, 123456)
        + pb_varint(10, 3)
    )
    body = pb_varint(1, 1) + pb_message(2, pb_message(1, item))
    client = FakeClient(_oidb_reply(0xD69, 0, body))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "friend.requests.doubt", {"count": 5},
    )
    assert result["count"] == 1
    row = result["requests"][0]
    assert row["uid"] == ""
    assert row["friendUin"] == "10002"
    assert row["nick"] == "Nick"
    assert row["msg"] == "hello"
    assert row["source"] == "search"
    assert row["reason"] == "reason"
    assert row["reqTime"] == 1700000000
    assert row["groupCode"] == "123456"
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0xd69_0"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    assert oidb.field_int(request, 1) == 1
    inner = pb_fields(oidb.field_bytes(request, 2))
    assert oidb.field_int(inner, 1) == 5


async def test_group_share_link_returns_server_url() -> None:
    body = pb_message(12, pb_string(1, "https://qm.qq.com/q/example"))
    client = FakeClient(_oidb_reply(0x9060, 3, body))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "get_group_share_link", {"group_id": 123456},
    )
    assert result == {"url": "https://qm.qq.com/q/example"}
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x9060_3"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    assert oidb.field_int(request, 1) == 2
    group = pb_fields(oidb.field_bytes(request, 12))
    assert oidb.field_int(group, 1) == 123456
    assert oidb.field_int(group, 4) == 1


async def test_group_file_download_builds_encoded_url() -> None:
    download = (
        pb_varint(1, 0)
        + pb_string(5, "gzc-download.ftn.qq.com")
        + pb_bytes(6, b"\x8f\x88")
        + pb_string(11, "server-name.txt")
    )
    body = pb_message(3, download)
    client = FakeClient(_oidb_reply(0x6D6, 2, body))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "group.file.download", {
            "group_id": 123456, "file_id": "/abc", "file_name": "my file.txt",
        },
    )
    assert result["url"] == (
        "https://gzc-download.ftn.qq.com/ftn_handler/8F88/?fname=my%20file.txt"
    )
    assert result["file_name"] == "server-name.txt"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    download_req = pb_fields(oidb.field_bytes(request, 3))
    assert oidb.field_int(download_req, 1) == 123456
    assert oidb.field_int(download_req, 2) == 7
    assert oidb.field_int(download_req, 3) == 102
    assert oidb.field_text(download_req, 4) == "/abc"


def _group_file_listing_body() -> bytes:
    file_info = (
        pb_string(1, "/file-1")
        + pb_string(2, "display.txt")
        + pb_varint(3, 12)
        + pb_varint(4, 102)
        + pb_varint(6, 1700000000)
        + pb_varint(7, 0)
        + pb_varint(8, 1700000001)
        + pb_varint(9, 3)
        + pb_string(14, "Alice")
        + pb_varint(15, 10001)
        + pb_string(16, "/")
    )
    folder_info = (
        pb_string(1, "/folder-1")
        + pb_string(2, "/")
        + pb_string(3, "Docs")
        + pb_varint(4, 1700000002)
        + pb_varint(5, 1700000003)
        + pb_varint(6, 10002)
        + pb_string(7, "Bob")
        + pb_varint(8, 4)
    )
    listing = (
        pb_varint(1, 0)
        + pb_varint(4, 1)
        + pb_message(5, pb_varint(1, 1) + pb_message(3, file_info))
        + pb_message(5, pb_varint(1, 2) + pb_message(2, folder_info))
        + pb_varint(7, 2)
        + pb_varint(13, 2)
    )
    return pb_message(2, listing)


async def test_group_file_list_returns_files_and_folders() -> None:
    client = FakeClient(_oidb_reply(0x6D8, 1, _group_file_listing_body()))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "group.file.list",
        {"group_id": 123456, "folder_id": "/"},
    )
    assert result["group_id"] == 123456
    assert result["folder_id"] == "/"
    assert result["is_end"] is True
    assert result["all_file_count"] == 2
    assert result["next_index"] == 2
    assert [entry["file_id"] for entry in result["files"]] == ["/file-1"]
    assert [entry["file_id"] for entry in result["folders"]] == ["/folder-1"]

    file_entry = result["files"][0]
    assert file_entry["is_folder"] is False
    assert file_entry["file_name"] == "display.txt"
    assert file_entry["parent_folder_id"] == "/"
    assert file_entry["file_size"] == 12
    assert file_entry["bus_id"] == 102
    assert file_entry["upload_time"] == 1700000000
    assert file_entry["dead_time"] == 0
    assert file_entry["download_times"] == 3
    assert file_entry["uploader"] == 10001
    assert file_entry["uploader_name"] == "Alice"

    folder_entry = result["folders"][0]
    assert folder_entry["is_folder"] is True
    assert folder_entry["file_name"] == "Docs"
    assert folder_entry["parent_folder_id"] == "/"
    assert folder_entry["upload_time"] == 1700000002
    assert folder_entry["modify_time"] == 1700000003
    assert folder_entry["uploader"] == 10002
    assert folder_entry["uploader_name"] == "Bob"
    assert folder_entry["total_file_count"] == 4

    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x6d8_1"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x6D8
    assert oidb.field_int(envelope, 2) == 1
    assert oidb.field_int(envelope, 12) == 1
    request = _oidb_request_body(payload)
    listing_req = pb_fields(oidb.field_bytes(request, 2))
    assert oidb.field_int(listing_req, 1) == 123456
    assert oidb.field_int(listing_req, 2) == 7
    assert oidb.field_text(listing_req, 3) == "/"
    assert oidb.field_int(listing_req, 5) == 50
    assert oidb.field_int(listing_req, 9) == 1
    assert oidb.field_int(listing_req, 13) == 0
    assert oidb.field_int(listing_req, 17) == 2
    assert oidb.field_int(listing_req, 18) == 0


async def test_get_group_files_keeps_folder_entries_in_files() -> None:
    client = FakeClient(_oidb_reply(0x6D8, 1, _group_file_listing_body()))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "get_group_files",
        {"group_id": 123456, "parent_folder_id": "/docs"},
    )
    assert [entry["file_id"] for entry in result["files"]] == [
        "/file-1", "/folder-1",
    ]
    assert result["files"][1]["is_folder"] is True
    assert [entry["file_id"] for entry in result["folders"]] == ["/folder-1"]
    request = _oidb_request_body(client.calls[0][1])
    listing_req = pb_fields(oidb.field_bytes(request, 2))
    assert oidb.field_text(listing_req, 3) == "/docs"


async def test_group_file_list_dispatches_by_item_type() -> None:
    file_info = pb_string(1, "/file-typed") + pb_string(2, "typed.txt")
    decoy_folder = pb_string(1, "/decoy-folder") + pb_string(3, "Decoy")
    decoy_file = pb_string(1, "/decoy-file") + pb_string(2, "decoy.txt")
    listing = (
        pb_varint(1, 0)
        + pb_varint(4, 1)
        # type=1 must win even when a folder submessage is also present.
        + pb_message(
            5,
            pb_varint(1, 1)
            + pb_message(2, decoy_folder)
            + pb_message(3, file_info),
        )
        # type=2 must remain a folder descriptor even if only file data came.
        + pb_message(5, pb_varint(1, 2) + pb_message(3, decoy_file))
    )
    client = FakeClient(_oidb_reply(0x6D8, 1, pb_message(2, listing)))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "group.file.list",
        {"group_id": 123456, "folder_id": "/"},
    )
    assert [entry["file_id"] for entry in result["files"]] == ["/file-typed"]
    assert result["folders"] == []


async def test_group_folder_create_uses_oidb_0x6d7_0() -> None:
    create_rsp = pb_message(1, pb_varint(1, 0))
    client = FakeClient(_oidb_reply(0x6D7, 0, create_rsp))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "group.folder.create",
        {"group_id": 123456, "folder_name": "Docs"},
    )
    assert result == {"group_id": 123456, "folder_name": "Docs"}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x6d7_0"
    request = _oidb_request_body(payload)
    create = pb_fields(oidb.field_bytes(request, 1))
    assert oidb.field_int(create, 1) == 123456
    assert 2 not in create
    assert oidb.field_text(create, 3) == "/"
    assert oidb.field_text(create, 4) == "Docs"


async def test_group_folder_delete_and_rename_use_0x6d7_subcommands() -> None:
    client = FakeClient(
        _oidb_reply(0x6D7, 1, pb_message(2, pb_varint(1, 0))),
        _oidb_reply(0x6D7, 2, pb_message(3, pb_varint(1, 0))),
    )
    directory = Directory(AppProfile.for_platform("linux"))

    deleted = await directory.send(
        client,
        "delete_group_file_folder",
        {"group_id": 123456, "folder_id": "/folder-1"},
    )
    assert deleted == {"group_id": 123456, "folder_id": "/folder-1"}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x6d7_1"
    delete_req = pb_fields(oidb.field_bytes(_oidb_request_body(payload), 2))
    assert oidb.field_int(delete_req, 1) == 123456
    assert 2 not in delete_req
    assert oidb.field_text(delete_req, 3) == "/folder-1"

    renamed = await directory.send(
        client,
        "rename_group_file_folder",
        {"group_id": 123456, "folder_id": "/folder-1", "new_name": "Docs2"},
    )
    assert renamed == {
        "group_id": 123456,
        "folder_id": "/folder-1",
        "folder_name": "Docs2",
    }
    command, payload, _ = client.calls[1]
    assert command == "OidbSvcTrpcTcp.0x6d7_2"
    rename_req = pb_fields(oidb.field_bytes(_oidb_request_body(payload), 3))
    assert oidb.field_int(rename_req, 1) == 123456
    assert 2 not in rename_req
    assert oidb.field_text(rename_req, 3) == "/folder-1"
    assert oidb.field_text(rename_req, 4) == "Docs2"


async def test_group_file_system_info_uses_count_and_space_subrequests() -> None:
    count_rsp = (
        pb_varint(1, 0)
        + pb_varint(4, 7)
        + pb_varint(5, 0)
        + pb_varint(6, 10000)
        + pb_varint(7, 0)
    )
    space_rsp = (
        pb_varint(1, 0)
        + pb_varint(4, 10_737_418_240)
        + pb_varint(5, 123456)
    )
    client = FakeClient(
        _oidb_reply(0x6D8, 2, pb_message(3, count_rsp)),
        _oidb_reply(0x6D8, 3, pb_message(4, space_rsp)),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "get_group_file_system_info", {"group_id": 123456},
    )
    assert result == {
        "group_id": 123456,
        "file_count": 7,
        "limit_count": 10000,
        "used_space": 123456,
        "total_space": 10_737_418_240,
    }
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0x6d8_2", "OidbSvcTrpcTcp.0x6d8_3",
    ]
    assert oidb.field_int(pb_fields(client.calls[0][1]), 12) == 0
    assert oidb.field_int(pb_fields(client.calls[1][1]), 12) == 0
    count_req = pb_fields(oidb.field_bytes(_oidb_request_body(client.calls[0][1]), 3))
    assert oidb.field_int(count_req, 1) == 123456
    assert oidb.field_int(count_req, 2) == 7
    assert oidb.field_int(count_req, 3) == 6
    space_req = pb_fields(oidb.field_bytes(_oidb_request_body(client.calls[1][1]), 4))
    assert oidb.field_int(space_req, 1) == 123456
    assert oidb.field_int(space_req, 2) == 7


async def test_group_file_trans_uses_0x6d9_0() -> None:
    trans_rsp = (
        pb_varint(1, 0)
        + pb_varint(4, 7)
        + pb_string(5, "/permanent/file-1")
    )
    client = FakeClient(_oidb_reply(0x6D9, 0, pb_message(1, trans_rsp)))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "trans_group_file",
        {"group_id": 123456, "file_id": "/file-1"},
    )
    assert result == {
        "group_id": 123456,
        "file_id": "/file-1",
        "ok": True,
        "save_bus_id": 7,
        "save_file_path": "/permanent/file-1",
    }
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x6d9_0"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x6D9
    assert oidb.field_int(envelope, 2) == 0
    assert oidb.field_int(envelope, 12) == 0
    request = pb_fields(oidb.field_bytes(_oidb_request_body(payload), 1))
    assert oidb.field_int(request, 1) == 123456
    assert oidb.field_int(request, 2) == 7
    assert oidb.field_int(request, 3) == 102
    assert oidb.field_text(request, 4) == "/file-1"


async def test_group_file_delete_rename_move_use_0x6d6_subcommands() -> None:
    client = FakeClient(
        _oidb_reply(0x6D6, 3, pb_message(4, pb_varint(1, 0))),
        _oidb_reply(0x6D6, 4, pb_message(5, pb_varint(1, 0))),
        _oidb_reply(0x6D6, 5, pb_message(6, pb_varint(1, 0))),
    )
    directory = Directory(AppProfile.for_platform("linux"))

    deleted = await directory.send(
        client,
        "delete_group_file",
        {"group_id": 123456, "file_id": "/file-1"},
    )
    assert deleted == {
        "group_id": 123456,
        "file_id": "/file-1",
        "ok": True,
        "via": "oidb",
    }
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x6d6_3"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 12) == 1
    delete_req = pb_fields(oidb.field_bytes(_oidb_request_body(payload), 4))
    assert oidb.field_int(delete_req, 1) == 123456
    assert oidb.field_int(delete_req, 3) == 102
    assert oidb.field_text(delete_req, 5) == "/file-1"
    assert 4 not in delete_req

    renamed = await directory.send(
        client,
        "rename_group_file",
        {
            "group_id": 123456,
            "file_id": "/file-1",
            "parent_folder_id": "/",
            "file_name": "new.txt",
        },
    )
    assert renamed == {
        "group_id": 123456,
        "file_id": "/file-1",
        "file_name": "new.txt",
        "ok": True,
        "via": "oidb",
    }
    command, payload, _ = client.calls[1]
    assert command == "OidbSvcTrpcTcp.0x6d6_4"
    rename_req = pb_fields(oidb.field_bytes(_oidb_request_body(payload), 5))
    assert oidb.field_int(rename_req, 1) == 123456
    assert oidb.field_int(rename_req, 3) == 102
    assert oidb.field_text(rename_req, 4) == "/file-1"
    assert oidb.field_text(rename_req, 5) == "/"
    assert oidb.field_text(rename_req, 6) == "new.txt"

    moved = await directory.send(
        client,
        "move_group_file",
        {
            "group_id": 123456,
            "file_id": "/file-1",
            "folder_id": "/",
            "target_folder_id": "/docs",
        },
    )
    assert moved == {
        "group_id": 123456,
        "file_id": "/file-1",
        "from_folder": "/",
        "to_folder": "/docs",
        "ok": True,
        "via": "oidb",
    }
    command, payload, _ = client.calls[2]
    assert command == "OidbSvcTrpcTcp.0x6d6_5"
    move_req = pb_fields(oidb.field_bytes(_oidb_request_body(payload), 6))
    assert oidb.field_int(move_req, 1) == 123456
    assert oidb.field_int(move_req, 2) == 5
    assert oidb.field_int(move_req, 3) == 102
    assert oidb.field_text(move_req, 4) == "/file-1"
    assert oidb.field_text(move_req, 5) == "/"
    assert oidb.field_text(move_req, 6) == "/docs"


async def test_friend_like_resolves_uid_and_clamps_count() -> None:
    client = FakeClient(_oidb_reply(0x7E5, 104, b""))
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda uin: "u_alice" if int(uin) == 10001 else "",
    )
    result = await directory.send(
        client,
        "friend.like",
        {"user_id": 10001, "times": 25},
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x7e5_104"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x7E5
    assert oidb.field_int(envelope, 2) == 104
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_text(request, 11) == "u_alice"
    assert oidb.field_int(request, 12) == 71
    assert oidb.field_int(request, 13) == 20


async def test_group_sign_uses_0xeb7_1_wrapper_body() -> None:
    client = FakeClient(_oidb_reply(0xEB7, 1, b""))
    client.uin = 3141592653
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_group_sign",
        {"group_id": 123456},
    )
    assert result == {"group_id": 123456, "signed": True}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0xeb7_1"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0xEB7
    assert oidb.field_int(envelope, 2) == 1
    assert oidb.field_int(envelope, 12) == 0
    wrapper = pb_fields(oidb.field_bytes(_oidb_request_body(payload), 2))
    assert oidb.field_text(wrapper, 1) == "3141592653"
    assert oidb.field_text(wrapper, 2) == "123456"
    assert oidb.field_text(wrapper, 3) == "9.0.90"


async def test_friend_unidirectional_uses_custom_sso_and_decodes_rows() -> None:
    json_body = json.dumps({
        "ActionStatus": "OK",
        "ErrorCode": 0,
        "rpt_block_list": [{
            "uint64_uin": 123,
            "str_uid": "u_oneway",
            "bytes_nick": base64.b64encode(b"OneWay").decode("ascii"),
            "uint32_age": 20,
            "bytes_source": base64.b64encode(b"search").decode("ascii"),
        }],
    }).encode("utf-8")
    client = FakeClient(pb_varint(3, 0) + pb_bytes(4, json_body))
    client.uin = 3141592653
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "friend.unidirectional",
        {},
    )
    assert result == {
        "friends": [{
            "uin": 123,
            "uid": "u_oneway",
            "nick_name": "OneWay",
            "age": 20,
            "source": "search",
        }],
    }
    command, payload, _ = client.calls[0]
    assert command == "MQUpdateSvc_com_qq_ti.web.OidbSvc.0xe17_0"
    fields = pb_fields(payload)
    assert oidb.field_int(fields, 2) == 0
    request = json.loads(oidb.field_text(fields, 3))
    assert request == {
        "uint64_uin": "3141592653",
        "uint64_top": 0,
        "uint32_req_num": 99,
        "bytes_cookies": "",
    }


async def test_message_reactions_uses_0x9083_1_for_group_messages() -> None:
    body = (
        pb_message(
            1,
            pb_varint(1, 111)
            + pb_string(2, "Alice")
            + pb_string(3, "https://example/a"),
        )
        + pb_message(
            1,
            pb_varint(1, 222)
            + pb_string(2, "Bob")
            + pb_string(3, ""),
        )
        + pb_string(2, "next-cookie")
        + pb_varint(3, 0)
        + pb_varint(4, 1)
    )
    client = FakeClient(_oidb_reply(0x9083, 1, body))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "message.reactions",
        {
            "group_id": 123456,
            "message_seq": 42,
            "emoji_id": "128077",
            "emoji_type": "2",
            "count": 50,
            "cookie": "prev",
        },
    )
    assert result == {
        "users": [
            {
                "tiny_id": "111",
                "nickname": "Alice",
                "head_url": "https://example/a",
            },
            {"tiny_id": "222", "nickname": "Bob", "head_url": ""},
        ],
        "cookie": "next-cookie",
        "is_last_page": False,
        "is_first_page": True,
    }
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x9083_1"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x9083
    assert oidb.field_int(envelope, 2) == 1
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_int(request, 2) == 123456
    assert oidb.field_int(request, 3) == 42
    assert oidb.field_int(request, 4) == 2
    assert oidb.field_text(request, 5) == "128077"
    assert oidb.field_text(request, 6) == "prev"
    assert 7 not in request
    assert oidb.field_int(request, 8) == 50


async def test_message_reactions_defaults_match_headless() -> None:
    client = FakeClient(_oidb_reply(0x9083, 1, b""))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "message.reactions",
        {"group_id": 123456, "message_seq": 42},
    )
    assert result == {
        "users": [],
        "cookie": "",
        "is_last_page": True,
        "is_first_page": False,
    }
    request = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(request, 4) == 2
    assert oidb.field_text(request, 5) == "128077"
    assert oidb.field_text(request, 6) == ""
    assert oidb.field_int(request, 8) == 20


@pytest.mark.parametrize("op", ["user.status", "nc_get_user_status"])
async def test_user_status_uses_0xfe1_2(op: str) -> None:
    body = pb_message(
        1,
        pb_message(
            2,
            pb_message(
                1,
                pb_varint(1, 27372) + pb_varint(2, 0x10100),
            ),
        ),
    )
    client = FakeClient(_oidb_reply(0xFE1, 2, body))
    result = await Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda _uin: "u_target",
    ).send(
        client,
        op,
        {"user_id": 12345},
    )
    assert result == {"status": 10, "ext_status": 257}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0xfe1_2"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0xFE1
    assert oidb.field_int(envelope, 2) == 2
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_text(request, 1) == "u_target"
    key = pb_fields(oidb.field_bytes(request, 3))
    assert oidb.field_int(key, 1) == 27372


async def test_user_status_falls_back_to_uin_form_without_uid() -> None:
    body = pb_message(
        1,
        pb_message(
            2,
            pb_message(
                1,
                pb_varint(1, 27372) + pb_varint(2, 0x10100),
            ),
        ),
    )
    client = FakeClient(_oidb_reply(0xFE1, 2, body))
    directory = Directory(AppProfile.for_platform("linux"))
    directory._friends = (time.monotonic(), [], [])
    result = await directory.send(
        client,
        "user.status",
        {"user_id": 12345},
    )
    assert result == {"status": 10, "ext_status": 257}
    envelope = pb_fields(client.calls[0][1])
    assert oidb.field_int(envelope, 12) == 1
    request = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(request, 1) == 12345
    key = pb_fields(oidb.field_bytes(request, 3))
    assert oidb.field_int(key, 1) == 27372


async def test_friend_share_ark_uses_0x12b6_0() -> None:
    ark = '{"app":"com.tencent.structmsg"}'
    client = FakeClient(_oidb_reply(0x12B6, 0, pb_string(1, ark)))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "friend.share_ark",
        {"user_id": 12345, "phone_number": "13800138000"},
    )
    assert result == {"ark_msg": ark}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x12b6_0"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x12B6
    assert oidb.field_int(envelope, 2) == 0
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_int(request, 1) == 12345
    assert oidb.field_text(request, 2) == "13800138000"
    assert oidb.field_text(request, 3) == (
        "mqqapi://card/show_pslcard?src_type=internal"
        "&source=sharecard&version=1&uin=12345"
    )


async def test_set_qq_profile_writes_supplied_profile_fields() -> None:
    client = FakeClient(_oidb_reply(0x112A, 2, b""))
    client.uin = 3141592653
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_qq_profile",
        {"nickname": "New", "personal_note": "Note", "sex": 2},
    )
    assert result == {
        "ok": True,
        "nickname": "New",
        "personal_note": "Note",
        "sex": 2,
    }
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x112a_2"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x112A
    assert oidb.field_int(envelope, 2) == 2
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_int(request, 1) == 3141592653
    string_profiles = [
        (oidb.field_int(entry, 1), oidb.field_text(entry, 2))
        for entry in oidb.all_messages(request, 2)
    ]
    assert string_profiles == [(20002, "New"), (102, "Note")]
    int_profiles = [
        (oidb.field_int(entry, 1), oidb.field_int(entry, 2))
        for entry in oidb.all_messages(request, 3)
    ]
    assert int_profiles == [(20009, 2)]


async def test_set_qq_profile_omits_caller_absent_fields() -> None:
    client = FakeClient(_oidb_reply(0x112A, 2, b""))
    client.uin = 3141592653
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_qq_profile",
        {"nickname": "Only"},
    )
    assert result == {"ok": True, "nickname": "Only"}
    request = _oidb_request_body(client.calls[0][1])
    string_profiles = [
        (oidb.field_int(entry, 1), oidb.field_text(entry, 2))
        for entry in oidb.all_messages(request, 2)
    ]
    assert string_profiles == [(20002, "Only")]
    assert not oidb.all_messages(request, 3)


@pytest.mark.parametrize("params", [
    {"longNick": "signature"},
    {"long_nick": "signature"},
])
async def test_set_self_longnick_uses_0x112a_2(params: dict[str, str]) -> None:
    client = FakeClient(_oidb_reply(0x112A, 2, b""))
    client.uin = 3141592653
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_self_longnick",
        params,
    )
    assert result == {"ok": True, "long_nick": "signature"}
    request = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(request, 1) == 3141592653
    profile = pb_fields(oidb.field_bytes(request, 2))
    assert oidb.field_int(profile, 1) == 102
    assert oidb.field_text(profile, 2) == "signature"


async def test_get_profile_like_self_reads_nested_stats_and_resolves_uins() -> None:
    self_user = (
        pb_string(1, "u_self")
        + pb_varint(2, 1)
        + pb_varint(3, 1700000000)
        + pb_varint(4, 2)
        + pb_varint(5, 3)
        + pb_varint(6, 4)
        + pb_varint(8, 5)
        + pb_varint(21, 6)
        + pb_varint(22, 7)
        + pb_string(101, "SelfNick")
        + pb_varint(102, 1)
        + pb_varint(103, 20)
        + pb_varint(104, 1)
        + pb_varint(105, 1)
        + pb_varint(106, 0)
    )
    friend_user = (
        pb_string(1, "u_friend")
        + pb_varint(3, 1710000000)
        + pb_string(101, "FriendNick")
    )
    favorite = (
        pb_varint(1, 10)
        + pb_varint(2, 1700000100)
        + pb_varint(3, 4)
        + pb_message(4, self_user)
    )
    vote = (
        pb_varint(1, 20)
        + pb_varint(2, 5)
        + pb_varint(3, 6)
        + pb_varint(4, 1700000200)
        + pb_message(5, friend_user)
    )
    like_info = (
        pb_string(1, "u_target")
        + pb_varint(2, 1700000300)
        + pb_message(3, favorite)
        + pb_message(4, vote)
    )
    client = FakeClient(_oidb_reply(0x7ED, 13, pb_message(1, like_info)))
    client.uin = 12345
    client.uid = "u_self"
    directory = Directory(AppProfile.for_platform("linux"))
    directory._friends = (
        time.monotonic(),
        [{"user_id": 10002, "uid": "u_friend"}],
        [],
    )
    result = await directory.send(
        client,
        "get_profile_like",
        {"start": 0, "count": 10},
    )
    assert result == {
        "uid": "u_target",
        "time": 1700000300,
        "favoriteInfo": {
            "total_count": 10,
            "last_time": 1700000100,
            "today_count": 4,
            "userInfos": [
                {
                    "uid": "u_self",
                    "uin": 12345,
                    "src": 1,
                    "latestTime": 1700000000,
                    "count": 2,
                    "giftCount": 3,
                    "customId": 4,
                    "lastCharged": 5,
                    "bAvailableCnt": 6,
                    "bTodayVotedCnt": 7,
                    "nick": "SelfNick",
                    "gender": 1,
                    "age": 20,
                    "isFriend": True,
                    "isvip": True,
                    "isSvip": False,
                },
            ],
        },
        "voteInfo": {
            "total_count": 20,
            "new_count": 5,
            "new_nearby_count": 6,
            "last_visit_time": 1700000200,
            "userInfos": [
                {
                    "uid": "u_friend",
                    "uin": 10002,
                    "src": 0,
                    "latestTime": 1710000000,
                    "count": 0,
                    "giftCount": 0,
                    "customId": 0,
                    "lastCharged": 0,
                    "bAvailableCnt": 0,
                    "bTodayVotedCnt": 0,
                    "nick": "FriendNick",
                    "gender": 0,
                    "age": 0,
                    "isFriend": False,
                    "isvip": False,
                    "isSvip": False,
                },
            ],
        },
    }
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x7ed_13"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x7ED
    assert oidb.field_int(envelope, 2) == 13
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    targets = [
        raw.decode("utf-8") for raw in oidb.all_bytes(request, 1)
    ]
    assert targets == ["u_self"]
    assert oidb.field_int(request, 2) == 1
    assert oidb.field_int(request, 3) == 1
    assert 4 in request
    assert oidb.field_int(request, 4) == 0
    assert oidb.field_int(request, 101) == 1
    assert oidb.field_int(request, 102) == 0
    assert oidb.field_int(request, 103) == 10
    assert client.sign_calls == [None]


async def test_get_profile_like_other_uses_0x7ed_12_and_paging() -> None:
    like_info = pb_string(1, "u_other") + pb_varint(2, 1700000400)
    client = FakeClient(_oidb_reply(0x7ED, 12, pb_message(1, like_info)))
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda _uin: "u_other",
    )
    result = await directory.send(
        client,
        "get_profile_like",
        {"user_id": 10002, "start": 5, "count": 20},
    )
    assert result == {
        "uid": "u_other",
        "time": 1700000400,
        "favoriteInfo": {
            "total_count": 0,
            "last_time": 0,
            "today_count": 0,
            "userInfos": [],
        },
        "voteInfo": {
            "total_count": 0,
            "new_count": 0,
            "new_nearby_count": 0,
            "last_visit_time": 0,
            "userInfos": [],
        },
    }
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x7ed_12"
    assert oidb.field_int(pb_fields(payload), 2) == 12
    request = _oidb_request_body(payload)
    targets = [
        raw.decode("utf-8") for raw in oidb.all_bytes(request, 1)
    ]
    assert targets == ["u_other"]
    assert oidb.field_int(request, 102) == 5
    assert oidb.field_int(request, 103) == 20
    assert client.sign_calls == [None]


async def test_friend_unidirectional_recovers_truncated_envelope_json() -> None:
    json_body = json.dumps({
        "ActionStatus": "OK",
        "rpt_block_list": [{
            "uint64_uin": 42,
            "str_uid": "u_x",
            "bytes_nick": "",
            "uint32_age": 1,
            "bytes_source": "",
        }],
    }).encode("utf-8")
    # Field 4 declares more bytes than the client returned; the complete JSON
    # object is still present.
    client = FakeClient(b"\x22\xfd\x02" + json_body)
    client.uin = 3141592653
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "friend.unidirectional",
        {},
    )
    assert result == {
        "friends": [{
            "uin": 42,
            "uid": "u_x",
            "nick_name": "",
            "age": 1,
            "source": "",
        }],
    }


async def test_private_file_download_uses_self_uid_and_absolute_url() -> None:
    biz = (
        pb_string(20, "ok")
        + pb_message(
            30,
            pb_string(20, "server.example")
            + pb_varint(40, 8080)
            + pb_string(50, "https://server.example/download?x=1"),
        )
    )
    body = pb_message(14, biz)
    client = FakeClient(_oidb_reply(0xE37, 1200, body))
    client.uid = "u_self"  # type: ignore[attr-defined]
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "private.file.download_url", {
            "user_id": 123456, "file_id": "fid", "file_hash": "abc123",
        },
    )
    assert result["url"] == "https://server.example/download?x=1&isthumb=0"
    assert result["via"] == "absolute"
    assert result["state"] == "ok"
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0xe37_1200"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    inner = pb_fields(oidb.field_bytes(request, 14))
    assert oidb.field_text(inner, 10) == "u_self"
    assert oidb.field_text(inner, 20) == "fid"
    assert oidb.field_int(inner, 30) == 2
    assert oidb.field_text(inner, 60) == "abc123"
    assert oidb.field_bytes(request, 99999) == b"\xc0\x85\x2c\x01"


async def test_flash_file_url_resolves_main_file() -> None:
    file_info = (
        pb_string(1, "fileset-uuid")
        + pb_string(2, "file-uuid")
        + pb_varint(6, 1)
        + pb_string(8, "report.docx")
        + pb_varint(11, 123)
        + pb_message(14, pb_string(1, "main-file-id"))
    )
    metadata = pb_message(1, pb_message(3, file_info))
    # The response contains the URL fragment in a binary protobuf body.
    download_body = pb_message(
        3,
        b"multimedia.qfile.qq.com/download?appid=14901&fileid=abc&fldc=xyz"
        b"\x00rkey=KEY123\x00",
    )
    client = FakeClient(
        _oidb_reply(0x93D4, 1, metadata),
        _oidb_reply(0x12A9, 200, download_body),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "flash.file_url", {"file_set_id": "fileset-uuid"},
    )
    assert result["url"] == (
        "https://multimedia.qfile.qq.com/download?appid=14901&fileid=abc"
        "&fldc=xyz&rkey=KEY123"
    )
    assert result["file_set_id"] == "fileset-uuid"
    assert result["file_name"] == "report.docx"
    assert result["file_index"] == 0
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x93d4_1"
    assert client.calls[1][0] == "OidbSvcTrpcTcp.0x12a9_200"
    download_request = pb_fields(oidb.field_bytes(pb_fields(client.calls[1][1]), 4))
    head = pb_fields(oidb.field_bytes(download_request, 1))
    config = pb_fields(oidb.field_bytes(head, 2))
    assert oidb.field_int(config, 103) == 22


async def test_flash_list_returns_file_metadata() -> None:
    file_info = (
        pb_string(1, "fileset-uuid")
        + pb_string(2, "file-uuid")
        + pb_varint(6, 1)
        + pb_string(8, "report.docx")
        + pb_varint(11, 123)
        + pb_message(14, pb_string(1, "main-file-id"))
    )
    metadata = pb_message(1, pb_message(3, file_info))
    client = FakeClient(_oidb_reply(0x93D4, 1, metadata))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "flash.list", {"file_set_id": "fileset-uuid"},
    )
    assert result == {
        "file_set_id": "fileset-uuid",
        "files": [{
            "name": "report.docx",
            "size": 123,
            "file_id": "main-file-id",
            "folder_id": "",
        }],
        "count": 1,
    }


async def test_flash_delete_uses_0x9407_1() -> None:
    client = FakeClient(_oidb_reply(0x9407, 1, b""))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "flash.delete",
        {"fileset_id": "fileset-uuid", "file_id": "ignored"},
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x9407_1"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x9407
    assert oidb.field_int(envelope, 2) == 1
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_text(request, 1) == "fileset-uuid"
    assert 2 in request
    assert oidb.field_text(request, 2) == ""
    assert oidb.field_int(request, 3) == 7
    assert client.sign_calls == [None]


@pytest.mark.parametrize("extra", [
    {"new_name": "New name"},
    {"name": "New name", "file_id": "ignored"},
])
async def test_flash_rename_uses_0x9427_0(
    extra: dict[str, str],
) -> None:
    client = FakeClient(_oidb_reply(0x9427, 0, b""))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "flash.rename",
        {"fileset_id": "fileset-uuid", **extra},
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x9427_0"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x9427
    assert oidb.field_int(envelope, 2) == 0
    assert oidb.field_int(envelope, 12) == 1
    request = _oidb_request_body(payload)
    assert oidb.field_text(request, 1) == "fileset-uuid"
    name = pb_fields(oidb.field_bytes(request, 2))
    assert oidb.field_text(name, 1) == "New name"
    assert oidb.field_text(name, 2) == "New name"
    flag = pb_fields(oidb.field_bytes(request, 3))
    assert oidb.field_int(flag, 1) == 0
    assert client.sign_calls == [None]


async def test_peer_pins_query_parses_uids_and_groups() -> None:
    body = (
        pb_message(1, pb_string(1, "u_one"))
        + pb_message(1, pb_string(1, "u_one"))
        + pb_message(1, pb_string(1, "u_two"))
        + pb_message(3, pb_varint(1, 321))
        + pb_message(3, pb_varint(1, 321))
    )
    client = FakeClient(_oidb_reply(0x12B3, 0, body))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "peer.pins", {},
    )
    assert result == {"friends": ["u_one", "u_two"], "groups": [321]}
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x12b3_0"
    envelope = pb_fields(client.calls[0][1])
    assert oidb.field_bytes(envelope, 4) == b""


async def test_download_rkeys_request_shape_and_response() -> None:
    entries = (
        pb_message(
            1,
            pb_string(1, "&rkey=PRIVATE")
            + pb_varint(2, 3600)
            + pb_varint(3, 1)
            + pb_varint(4, 1700000000)
            + pb_varint(5, 10),
        )
        + pb_message(
            1,
            pb_string(1, "GROUP")
            + pb_varint(2, 7200)
            + pb_varint(4, 1700000001)
            + pb_varint(5, 20),
        )
    )
    body = pb_message(1, pb_varint(2, 0)) + pb_message(4, entries)
    client = FakeClient(_oidb_reply(0x9067, 202, body))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "rkey", {},
    )
    assert result["rkeys"] == [
        {
            "rkey": "&rkey=PRIVATE",
            "ttl": 3600,
            "type": 10,
            "time": 1700000000,
            "store_id": 1,
        },
        {
            "rkey": "GROUP",
            "ttl": 7200,
            "type": 20,
            "time": 1700000001,
            "store_id": 0,
        },
    ]
    assert result["command"] == 0x9067
    assert result["sub_command"] == 202
    assert client.sign_calls == [False]
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x9067_202"
    envelope = pb_fields(client.calls[0][1])
    assert oidb.field_int(envelope, 1) == 0x9067
    assert oidb.field_int(envelope, 2) == 202
    assert oidb.field_int(envelope, 12) == 1
    request = pb_fields(oidb.field_bytes(envelope, 4))
    head = pb_fields(oidb.field_bytes(request, 1))
    common = pb_fields(oidb.field_bytes(head, 1))
    assert oidb.field_int(common, 1) == 1
    assert oidb.field_int(common, 2) == 202
    scene = pb_fields(oidb.field_bytes(head, 2))
    assert oidb.field_int(scene, 200) == 0
    types = pb_fields(oidb.field_bytes(request, 4))
    assert oidb.repeated_ints(types, 1) == [10, 20, 2]


async def test_download_rkeys_falls_back_to_plain_oidb_style() -> None:
    entries = pb_message(
        1,
        pb_string(1, "KEY")
        + pb_varint(2, 60)
        + pb_varint(4, 1700000000)
        + pb_varint(5, 20),
    )
    body = pb_message(4, entries)
    client = FakeClient(
        _oidb_reply(0x9067, 202, b"", result=236, message="not routed"),
        _oidb_reply(0x9067, 202, body),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client, "rkey", {},
    )
    assert result["rkeys"][0]["rkey"] == "KEY"
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0x9067_202",
        "OidbSvc.0x9067_202",
    ]


def _ntv2_media_body(
    *,
    result: int = 0,
    message: str = "",
    rkey: str = "?rkey=abc",
    ttl: int = 600,
    domain: str = "media.example",
    url_path: str = "/download",
) -> bytes:
    head = pb_message(1, pb_varint(2, result) + pb_string(3, message))
    download = pb_message(
        3,
        pb_string(1, rkey)
        + pb_varint(2, ttl)
        + pb_message(3, pb_string(1, domain) + pb_string(2, url_path)),
    )
    return head + download


async def test_media_url_requests_group_record_download() -> None:
    client = FakeClient(_oidb_reply(0x126E, 200, _ntv2_media_body()))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "media.url",
        {
            "kind": "record",
            "scope": "group",
            "group_id": 123456,
            "file_id": "voice-uuid",
        },
    )
    assert result == {
        "url": "https://media.example/download?rkey=abc",
        "expires_in": 600,
    }
    assert client.sign_calls == [False]
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x126e_200"
    envelope = pb_fields(client.calls[0][1])
    assert oidb.field_int(envelope, 1) == 0x126E
    assert oidb.field_int(envelope, 2) == 200
    assert oidb.field_int(envelope, 12) == 0
    request = pb_fields(oidb.field_bytes(envelope, 4))
    head = pb_fields(oidb.field_bytes(request, 1))
    common = pb_fields(oidb.field_bytes(head, 1))
    assert oidb.field_int(common, 1) == 1
    assert oidb.field_int(common, 2) == 200
    scene = pb_fields(oidb.field_bytes(head, 2))
    assert oidb.field_int(scene, 101) == 1
    assert oidb.field_int(scene, 102) == 3
    assert oidb.field_int(scene, 200) == 2
    group = pb_fields(oidb.field_bytes(scene, 202))
    assert oidb.field_int(group, 1) == 123456
    assert oidb.field_int(pb_fields(oidb.field_bytes(head, 3)), 1) == 2
    download = pb_fields(oidb.field_bytes(request, 3))
    node = pb_fields(oidb.field_bytes(download, 1))
    assert oidb.field_text(node, 2) == "voice-uuid"
    assert oidb.field_int(node, 3) == 1
    download_ext = pb_fields(oidb.field_bytes(download, 2))
    video_ext = pb_fields(oidb.field_bytes(download_ext, 2))
    assert oidb.field_int(video_ext, 1) == 0
    assert oidb.field_int(video_ext, 2) == 0


async def test_media_url_requests_private_video_download_with_self_uid() -> None:
    client = FakeClient(_oidb_reply(0x11E9, 200, _ntv2_media_body()))
    client.uid = "u_self"
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "media.url",
        {
            "kind": "video",
            "scope": "private",
            "user_id": 20001,
            "file_id": "video-uuid",
        },
    )
    assert result["url"] == "https://media.example/download?rkey=abc"
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x11e9_200"
    request = pb_fields(oidb.field_bytes(pb_fields(client.calls[0][1]), 4))
    scene = pb_fields(oidb.field_bytes(pb_fields(oidb.field_bytes(request, 1)), 2))
    assert oidb.field_int(scene, 101) == 2
    assert oidb.field_int(scene, 102) == 2
    assert oidb.field_int(scene, 200) == 1
    c2c = pb_fields(oidb.field_bytes(scene, 201))
    assert oidb.field_int(c2c, 1) == 2
    assert oidb.field_text(c2c, 2) == "u_self"


async def test_media_url_checks_the_inner_ntv2_retcode() -> None:
    client = FakeClient(
        _oidb_reply(0x126E, 200, _ntv2_media_body(result=404, message="expired"))
    )
    with pytest.raises(MessageSendError, match="expired"):
        await Directory(AppProfile.for_platform("linux")).send(
            client,
            "media.url",
            {
                "kind": "record",
                "scope": "group",
                "group_id": 123456,
                "file_id": "voice-uuid",
            },
        )


async def test_media_url_requires_the_private_account_uid() -> None:
    client = FakeClient(_oidb_reply(0x126D, 200, _ntv2_media_body()))
    with pytest.raises(MessageSendError, match="account UID"):
        await Directory(AppProfile.for_platform("linux")).send(
            client,
            "media.url",
            {
                "kind": "record",
                "scope": "private",
                "user_id": 20001,
                "file_id": "voice-uuid",
            },
        )


async def test_group_mute_request_shape_and_sign_policy() -> None:
    client = FakeClient(_oidb_reply(0x1253, 1, b""))
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda _uin: "u_target",
    )
    result = await directory.send(
        client,
        "group.mute",
        {"group_id": 123456, "user_id": 10001, "duration": 600},
    )
    assert result == {}
    assert client.sign_calls == [False]
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x1253_1"
    envelope = pb_fields(client.calls[0][1])
    assert oidb.field_int(envelope, 1) == 0x1253
    assert oidb.field_int(envelope, 2) == 1
    body = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(body, 1) == 123456
    assert oidb.field_int(body, 2) == 1
    target = pb_fields(oidb.field_bytes(body, 3))
    assert oidb.field_text(target, 1) == "u_target"
    assert oidb.field_int(target, 2) == 600

    with pytest.raises(MessageSendError, match="duration"):
        await directory.send(
            client,
            "group.mute",
            {"group_id": 123456, "user_id": 10001, "duration": -1},
        )


async def test_group_whole_ban_and_name_are_signed() -> None:
    client = FakeClient(
        _oidb_reply(0x89A, 0, b""),
        _oidb_reply(0x89A, 15, b""),
    )
    directory = Directory(AppProfile.for_platform("linux"))
    await directory.send(
        client, "group.whole_ban", {"group_id": 123456, "enable": False}
    )
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x89a_0"
    body = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(body, 1) == 123456
    mute = pb_fields(oidb.field_bytes(body, 2))
    assert oidb.field_int(mute, 17) == 0
    assert client.sign_calls[0] is None

    await directory.send(
        client,
        "group.name",
        {"group_id": 123456, "group_name": "New Name"},
    )
    assert client.calls[1][0] == "OidbSvcTrpcTcp.0x89a_15"
    body = _oidb_request_body(client.calls[1][1])
    assert oidb.field_int(body, 1) == 123456
    rename = pb_fields(oidb.field_bytes(body, 2))
    assert oidb.field_text(rename, 3) == "New Name"
    assert client.sign_calls[1] is None


async def test_group_admin_card_and_special_title_requests() -> None:
    client = FakeClient(
        _oidb_reply(0x1096, 1, b""),
        _oidb_reply(0x8FC, 3, b""),
        _oidb_reply(0x8FC, 2, b""),
    )
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda _uin: "u_target",
    )
    await directory.send(
        client,
        "group.admin",
        {"group_id": 123456, "user_id": 10001, "enable": True},
    )
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x1096_1"
    body = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(body, 1) == 123456
    assert oidb.field_text(body, 2) == "u_target"
    assert oidb.field_int(body, 3) == 1

    await directory.send(
        client,
        "group.card",
        {"group_id": 123456, "user_id": 10001, "card": ""},
    )
    assert client.calls[1][0] == "OidbSvcTrpcTcp.0x8fc_3"
    body = _oidb_request_body(client.calls[1][1])
    card = pb_fields(oidb.field_bytes(body, 3))
    assert oidb.field_text(card, 1) == "u_target"
    assert 8 in card
    assert oidb.field_text(card, 8) == ""

    await directory.send(
        client,
        "group.special_title",
        {
            "group_id": 123456,
            "user_id": 10001,
            "special_title": "Title",
            "duration": -1,
        },
    )
    assert client.calls[2][0] == "OidbSvcTrpcTcp.0x8fc_2"
    body = _oidb_request_body(client.calls[2][1])
    title = pb_fields(oidb.field_bytes(body, 3))
    assert oidb.field_text(title, 1) == "u_target"
    assert oidb.field_text(title, 5) == "Title"
    assert (oidb.field_int(title, 6) & 0xFFFFFFFF) == 0xFFFFFFFF
    assert oidb.field_text(title, 7) == "Title"
    assert client.sign_calls == [False, False, False]


async def test_group_kick_request_and_per_target_result_check() -> None:
    failure = _oidb_reply(
        0x8A0,
        1,
        pb_message(1, 123456)
        + pb_message(2, pb_varint(1, 7) + pb_string(2, "u_target")),
    )
    client = FakeClient(_oidb_reply(0x8A0, 1, b""), failure)
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda _uin: "u_target",
    )
    result = await directory.send(
        client,
        "group.kick",
        {
            "group_id": 123456,
            "user_id": 10001,
            "reject_add_request": True,
            "reason": "spam",
        },
    )
    assert result == {}
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x8a0_1"
    body = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(body, 1) == 123456
    assert oidb.field_text(body, 3) == "u_target"
    assert oidb.field_int(body, 4) == 1
    assert oidb.field_text(body, 5) == "spam"
    assert client.sign_calls == [False]

    with pytest.raises(MessageSendError, match="result=7"):
        await directory.send(
            client,
            "group.kick",
            {"group_id": 123456, "user_id": 10001},
        )


async def test_set_group_search_uses_0x89a_0_with_explicit_flags() -> None:
    client = FakeClient(_oidb_reply(0x89A, 0, b""))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_group_search",
        {
            "group_id": 123456,
            "no_finger_open": 0,
            "no_code_finger_open": 1,
        },
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x89a_0"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x89A
    assert oidb.field_int(envelope, 2) == 0
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_int(request, 1) == 123456
    assert oidb.field_int(request, 12) == 0
    settings = pb_fields(oidb.field_bytes(request, 2))
    assert 35 in settings
    assert oidb.field_int(settings, 35) == 0
    assert 36 in settings
    assert oidb.field_int(settings, 36) == 1
    assert client.sign_calls == [None]


@pytest.mark.parametrize(
    ("params", "wire_type", "question", "answer"),
    [
        (
            {
                "add_type": 4,
                "group_question": "Why?",
                "group_answer": "Because",
            },
            4,
            "Why?",
            "Because",
        ),
        (
            {
                "add_type": 55,
                "group_question": "Why?",
                "group_answer": "must be cleared",
            },
            5,
            "Why?",
            "",
        ),
    ],
)
async def test_set_group_add_option_uses_0x89a_0_question_modes(
    params: dict[str, object],
    wire_type: int,
    question: str,
    answer: str,
) -> None:
    client = FakeClient(_oidb_reply(0x89A, 0, b""))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_group_add_option",
        {"group_id": 123456, **params},
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x89a_0"
    assert oidb.field_int(pb_fields(payload), 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_int(request, 1) == 123456
    assert oidb.field_int(request, 12) == 0
    settings = pb_fields(oidb.field_bytes(request, 2))
    assert oidb.field_int(settings, 16) == wire_type
    assert oidb.field_text(settings, 30) == question
    assert oidb.field_text(settings, 31) == answer
    assert client.sign_calls == [None]


async def test_set_group_kick_members_uses_batch_0x8a0_1_body() -> None:
    client = FakeClient(_oidb_reply(0x8A0, 1, b""))
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda uin: {10001: "u_one", 10002: "u_two"}.get(
            int(uin), ""
        ),
    )
    result = await directory.send(
        client,
        "set_group_kick_members",
        {
            "group_id": 123456,
            "user_id": [10001, 10002],
            "reject_add_request": True,
        },
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x8a0_1"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x8A0
    assert oidb.field_int(envelope, 2) == 1
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_int(request, 1) == 123456
    targets = [
        raw.decode("utf-8") for raw in oidb.all_bytes(request, 3)
    ]
    assert targets == ["u_one", "u_two"]
    assert oidb.field_int(request, 4) == 1
    assert 5 in request
    assert oidb.field_bytes(request, 5) == b""
    assert oidb.field_int(request, 12) == 0
    assert client.sign_calls == [False]


async def test_set_group_robot_add_option_uses_0xf00_3_uin_form() -> None:
    success = _oidb_reply(
        0xF00,
        3,
        pb_varint(1, 123456) + pb_varint(2, 0),
    )
    failure = _oidb_reply(
        0xF00,
        3,
        pb_varint(1, 123456) + pb_varint(2, 9),
    )
    client = FakeClient(success, failure)
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(
        client,
        "set_group_robot_add_option",
        {
            "group_id": 123456,
            "robot_member_switch": 1,
            "robot_member_examine": 0,
        },
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0xf00_3"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0xF00
    assert oidb.field_int(envelope, 2) == 3
    assert oidb.field_int(envelope, 12) == 1
    request = _oidb_request_body(payload)
    assert oidb.field_int(request, 1) == 123456
    info = pb_fields(oidb.field_bytes(request, 2))
    assert oidb.field_int(info, 1) == 123456
    ext = pb_fields(oidb.field_bytes(info, 2))
    assert 29 in ext
    assert oidb.field_int(ext, 29) == 1
    assert 30 in ext
    assert oidb.field_int(ext, 30) == 0
    assert client.sign_calls == [False]

    with pytest.raises(MessageSendError, match="result=9"):
        await directory.send(
            client,
            "set_group_robot_add_option",
            {"group_id": 123456, "robot_member_switch": 1},
        )


async def test_input_status_uses_0xcd4_1_and_resolves_uid() -> None:
    client = FakeClient(_oidb_reply(0xCD4, 1, b""))
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda _uin: "u_target",
    )
    result = await directory.send(
        client,
        "input.status",
        {"user_id": 10002, "event_type": 2},
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0xcd4_1"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0xCD4
    assert oidb.field_int(envelope, 2) == 1
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    inner = pb_fields(oidb.field_bytes(request, 1))
    assert oidb.field_text(inner, 1) == "u_target"
    assert oidb.field_int(inner, 2) == 0
    assert oidb.field_int(inner, 3) == 2
    assert client.sign_calls == [False]


async def test_get_group_admin_settings_reads_detail_and_robot_options() -> None:
    client = FakeClient(
        _oidb_reply(
            0x88D,
            0,
            _group_detail_body(privilege_flag=0x00108001),
        ),
        _oidb_reply(0xEF0, 1, _group_ext_body()),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "get_group_admin_settings",
        {"group_id": 123456},
    )
    assert result == {
        "add_type": 4,
        "group_question": "Q",
        "group_answer": "A",
        "robot_member_switch": 1,
        "robot_member_examine": 0,
        "member_invite_policy": "no_approval",
        "allow_member_upload_album": False,
        "allow_member_temporary_session": True,
        "allow_member_create_group": False,
        "new_member_history_visible": True,
        "no_finger_open": 0,
        "no_code_finger_open": 1,
    }
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0x88d_0",
        "OidbSvcTrpcTcp.0xef0_1",
    ]
    detail_envelope = pb_fields(client.calls[0][1])
    assert oidb.field_int(detail_envelope, 1) == 0x88D
    assert oidb.field_int(detail_envelope, 2) == 0
    assert oidb.field_int(detail_envelope, 12) == 0
    detail_request = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(detail_request, 1) == 537099973
    config = pb_fields(oidb.field_bytes(detail_request, 2))
    assert oidb.field_int(config, 1) == 123456
    flags = pb_fields(oidb.field_bytes(config, 2))
    assert oidb.field_int(flags, 56) == 1
    assert oidb.field_int(flags, 101) == 1
    assert oidb.field_int(flags, 82) == 1
    assert oidb.field_int(flags, 83) == 1
    assert 24 in flags and oidb.field_text(flags, 24) == ""
    assert 25 in flags and oidb.field_text(flags, 25) == ""
    ext_envelope = pb_fields(client.calls[1][1])
    assert oidb.field_int(ext_envelope, 1) == 0xEF0
    assert oidb.field_int(ext_envelope, 2) == 1
    assert oidb.field_int(ext_envelope, 12) == 1
    ext_request = _oidb_request_body(client.calls[1][1])
    assert oidb.field_int(ext_request, 1) == 123456
    ext_filter = pb_fields(oidb.field_bytes(ext_request, 2))
    assert oidb.field_int(ext_filter, 29) == 1
    assert oidb.field_int(ext_filter, 30) == 1
    assert client.sign_calls == [None, None]


async def test_set_group_member_permissions_merges_current_flag_sequentially() -> None:
    client = FakeClient(
        _oidb_reply(0x88D, 0, _group_detail_body(privilege_flag=0)),
        _oidb_reply(0x89A, 0, b""),
        _oidb_reply(0x89A, 0, b""),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_group_member_permissions",
        {
            "group_id": 123456,
            "allow_member_upload_album": False,
            "allow_member_temporary_session": True,
        },
    )
    assert result == {}
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0x88d_0",
        "OidbSvcTrpcTcp.0x89a_0",
        "OidbSvcTrpcTcp.0x89a_0",
    ]
    first = pb_fields(
        oidb.field_bytes(_oidb_request_body(client.calls[1][1]), 2)
    )
    assert oidb.field_int(first, 23) == 0x1
    assert oidb.field_int(first, 24) == 0x1
    second = pb_fields(
        oidb.field_bytes(_oidb_request_body(client.calls[2][1]), 2)
    )
    assert oidb.field_int(second, 23) == 0x1
    assert oidb.field_int(second, 24) == 0x10000
    assert client.sign_calls == [None, None, None]


@pytest.mark.parametrize(
    ("policy", "expected_flag", "allow_member_invite"),
    [
        ("no_approval", 0x00100000, 1),
        ({"policy": "disabled"}, 0x04000000, 0),
    ],
)
async def test_set_group_member_invite_policy_uses_current_privilege_flag(
    policy: object,
    expected_flag: int,
    allow_member_invite: int,
) -> None:
    client = FakeClient(
        _oidb_reply(0x88D, 0, _group_detail_body(privilege_flag=0)),
        _oidb_reply(0x89A, 0, b""),
    )
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_group_member_invite_policy",
        {"group_id": 123456, "policy": policy},
    )
    assert result == {}
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0x88d_0",
        "OidbSvcTrpcTcp.0x89a_0",
    ]
    settings = pb_fields(
        oidb.field_bytes(_oidb_request_body(client.calls[1][1]), 2)
    )
    assert oidb.field_int(settings, 23) == expected_flag
    assert oidb.field_int(settings, 24) == 0x06100000
    assert oidb.field_int(settings, 29) == allow_member_invite
    assert client.sign_calls == [None, None]


@pytest.mark.parametrize(
    ("visible", "expected_flag"),
    [(True, 0x4), (False, 0)],
)
async def test_set_group_new_member_history_visibility_uses_masked_flag(
    visible: bool,
    expected_flag: int,
) -> None:
    client = FakeClient(_oidb_reply(0x89A, 0, b""))
    result = await Directory(AppProfile.for_platform("linux")).send(
        client,
        "set_group_new_member_history_visibility",
        {"group_id": 123456, "visible": visible},
    )
    assert result == {}
    command, payload, _ = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x89a_0"
    envelope = pb_fields(payload)
    assert oidb.field_int(envelope, 1) == 0x89A
    assert oidb.field_int(envelope, 2) == 0
    assert oidb.field_int(envelope, 12) == 0
    request = _oidb_request_body(payload)
    assert oidb.field_int(request, 1) == 123456
    settings = pb_fields(oidb.field_bytes(request, 2))
    assert 42 in settings
    assert oidb.field_int(settings, 42) == expected_flag
    assert oidb.field_int(settings, 43) == 0x4
    assert client.sign_calls == [None]


async def test_group_leave_and_remark_requests_and_checks() -> None:
    bad_remark = _oidb_reply(
        0xF16,
        1,
        pb_message(1, pb_varint(1, 123456) + pb_varint(3, 9)),
    )
    client = FakeClient(
        _oidb_reply(0x1097, 1, b""),
        _oidb_reply(0xF16, 1, b""),
        bad_remark,
    )
    directory = Directory(AppProfile.for_platform("linux"))
    await directory.send(client, "group.leave", {"group_id": 123456})
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x1097_1"
    body = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(body, 1) == 123456

    with pytest.raises(MessageSendError, match="is_dismiss"):
        await directory.send(
            client,
            "group.leave",
            {"group_id": 123456, "is_dismiss": True},
        )

    await directory.send(
        client,
        "group.remark",
        {"group_id": 123456, "remark": "label"},
    )
    assert client.calls[1][0] == "OidbSvcTrpcTcp.0xf16_1"
    body = _oidb_request_body(client.calls[1][1])
    inner = pb_fields(oidb.field_bytes(body, 1))
    assert oidb.field_int(inner, 1) == 123456
    assert oidb.field_text(inner, 3) == "label"

    with pytest.raises(MessageSendError, match="result=9"):
        await directory.send(
            client,
            "group.remark",
            {"group_id": 123456, "remark": "label"},
        )
    assert client.sign_calls == [False, False, False]


def _pending_friend_body(
    *,
    uin: int = 10002,
    uid: str = "u_friend",
    req_time: int = 1700000000,
    seq: int = 77,
) -> bytes:
    undecided = (
        pb_varint(1, 10001)
        + pb_varint(2, uin)
        + pb_varint(3, seq)
        + pb_varint(5, 4)
        + pb_varint(9, req_time)
        + pb_string(11, "hello")
        + pb_string(13, "search")
        + pb_varint(14, 123456)
    )
    all_entry = (
        pb_string(1, "u_self")
        + pb_string(2, uid)
        + pb_varint(3, 0)
        + pb_varint(4, req_time)
        + pb_string(5, "hello")
        + pb_string(6, "search")
        + pb_varint(20, 1)
    )
    success = pb_message(4, undecided) + pb_message(7, all_entry)
    return pb_varint(1, 1) + pb_varint(2, 0) + pb_message(3, success)


def _doubt_friend_body(
    *,
    uid: str = "u_target",
    nick: str = "Nick",
    req_time: int = 1700000000,
) -> bytes:
    item = (
        pb_string(1, uid)
        + pb_string(2, nick)
        + pb_varint(3, 24)
        + pb_varint(4, 1)
        + pb_string(5, "hello")
        + pb_string(6, "search")
        + pb_string(7, "reason")
        + pb_varint(8, req_time)
        + pb_varint(9, 123456)
        + pb_varint(10, 3)
    )
    return pb_varint(1, 1) + pb_message(2, pb_message(1, item))


def _friend_remark_reply(
    uid: str, remark: str, *, uin: int = 0
) -> bytes:
    target = pb_string(7, uid) + (
        pb_varint(3, uin) if uin else b""
    )
    return pb_message(
        1,
        pb_message(1, target) + pb_string(2, remark),
    )


def _group_notice_body(
    *,
    seq: int = 999,
    event_type: int = 1,
    status: int = 0,
    group_id: int = 123456,
    target_uid: str = "u_target",
    comment: str = "hello",
    trans: bytes = b"",
) -> bytes:
    group = pb_varint(1, group_id) + pb_string(2, "Group Name")
    target = pb_string(1, target_uid) + pb_string(2, "Target")
    inviter = pb_string(1, "u_inviter") + pb_string(2, "Inviter")
    notification = (
        pb_varint(1, seq)
        + pb_varint(2, event_type)
        + pb_varint(3, status)
        + pb_message(4, group)
        + pb_message(5, target)
        + pb_message(6, inviter)
        + pb_varint(8, 1700000000)
        + pb_string(10, comment)
    )
    if trans:
        notification += pb_bytes(14, trans)
    return pb_message(1, notification)


async def test_friend_approve_matches_pending_and_sets_remark() -> None:
    client = FakeClient(
        _oidb_reply(0x5CF, 11, _pending_friend_body()),
        _oidb_reply(0xB5D, 44, b""),
        _oidb_reply(
            0x912E, 0, _friend_remark_reply("u_friend", "Best", uin=10002)
        ),
    )
    client.uid = "u_self"
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(
        client,
        "friend.approve",
        {"flag": "1700000000", "approve": True, "remark": " Best "},
    )
    assert result == {
        "friendUid": "u_friend",
        "friendUin": "10002",
        "reqTime": "1700000000",
        "accept": True,
        "friendNick": "",
        "remark": "Best",
    }
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0x5cf_11",
        "OidbSvcTrpcTcp.0xb5d_44",
        "OidbSvcTrpcTcp.0x912e_0",
    ]
    assert client.sign_calls == [None, False, False]
    approve = _oidb_request_body(client.calls[1][1])
    assert oidb.field_int(approve, 1) == 3
    assert oidb.field_text(approve, 2) == "u_friend"
    change_body = _oidb_request_body(client.calls[2][1])
    change = pb_fields(oidb.field_bytes(change_body, 1))
    target_fields = pb_fields(oidb.field_bytes(change, 1))
    assert oidb.field_text(target_fields, 7) == "u_friend"
    assert oidb.field_text(change, 2) == "Best"
    assert oidb.field_int(change_body, 2) == 0


async def test_friend_approve_reject_skips_remark() -> None:
    client = FakeClient(
        _oidb_reply(0x5CF, 11, _pending_friend_body()),
        _oidb_reply(0xB5D, 44, b""),
    )
    client.uid = "u_self"
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(
        client,
        "friend.approve",
        {
            "approve": False,
            "user_id_uid": "u_friend",
            "remark": "ignored",
        },
    )
    assert result["accept"] is False
    assert result["remark"] == ""
    assert len(client.calls) == 2
    assert client.sign_calls == [None, False]
    approve = _oidb_request_body(client.calls[1][1])
    assert oidb.field_int(approve, 1) == 5


async def test_friend_approve_doubt_resolves_profile_and_approves() -> None:
    client = FakeClient(
        _oidb_reply(0xD69, 0, _doubt_friend_body()),
        _oidb_reply(0xFE1, 2, _stranger_body(10002)),
        _oidb_reply(0xD72, 0, b""),
    )
    client.uid = "u_self"
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(
        client,
        "friend.approve.doubt",
        {"flag": "u_target", "approve": True},
    )
    assert result == {
        "friendUid": "u_target",
        "friendUin": "10002",
        "reqTime": "1700000000",
        "accept": True,
        "nick": "Nick",
    }
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0xd69_0",
        "OidbSvcTrpcTcp.0xfe1_2",
        "OidbSvcTrpcTcp.0xd72_0",
    ]
    assert client.sign_calls == [None, None, False]
    approve = _oidb_request_body(client.calls[2][1])
    assert oidb.field_text(approve, 1) == "u_self"
    assert oidb.field_text(approve, 2) == "u_target"
    assert oidb.field_int(approve, 3) == 0
    assert oidb.field_text(approve, 4) == ""


async def test_friend_remark_set_and_clear_requests() -> None:
    client = FakeClient(
        _oidb_reply(
            0x912E, 0, _friend_remark_reply("u_friend", "Best", uin=10002)
        ),
        _oidb_reply(0x912F, 0, b""),
    )
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda uin: "u_friend" if uin == 10002 else "",
    )
    await directory.send(
        client,
        "friend.remark",
        {"user_id": 10002, "remark": "Best"},
    )
    await directory.send(
        client,
        "friend.remark",
        {"user_id": 10002, "remark": ""},
    )
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0x912e_0",
        "OidbSvcTrpcTcp.0x912f_0",
    ]
    assert client.sign_calls == [False, False]
    set_body = _oidb_request_body(client.calls[0][1])
    change = pb_fields(oidb.field_bytes(set_body, 1))
    target = pb_fields(oidb.field_bytes(change, 1))
    assert oidb.field_text(target, 7) == "u_friend"
    assert oidb.field_text(change, 2) == "Best"
    assert oidb.field_int(set_body, 2) == 0
    clear_body = _oidb_request_body(client.calls[1][1])
    clear_target = pb_fields(oidb.field_bytes(clear_body, 1))
    assert oidb.field_text(clear_target, 7) == "u_friend"


async def test_friend_remark_reports_inner_business_error() -> None:
    client = FakeClient(
        _oidb_reply(
            0x912E,
            0,
            pb_message(3, pb_varint(2, 120) + pb_string(3, "remark rejected")),
        )
    )
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda _uin: "u_friend",
    )
    with pytest.raises(MessageSendError, match="remark rejected"):
        await directory.send(
            client,
            "friend.remark",
            {"user_id": 10002, "remark": "Best"},
        )


async def test_group_request_operate_agree_and_filtered_refuse() -> None:
    client = FakeClient(
        _oidb_reply(
            0x10C0,
            1,
            _group_notice_body(
                seq=999, event_type=1, status=0, group_id=123456
            ),
        ),
        _oidb_reply(0x10C8, 1, b""),
        _oidb_reply(
            0x10C0,
            2,
            _group_notice_body(
                seq=1000,
                event_type=7,
                status=0,
                group_id=654321,
                trans=b"\x01\x02",
            ),
        ),
        _oidb_reply(0x10C8, 2, b""),
    )
    directory = Directory(AppProfile.for_platform("linux"))
    agree = await directory.send(
        client,
        "group.request.operate",
        {
            "seq": "999",
            "action": "agree",
            "doubt": False,
            "postscript": "welcome",
        },
    )
    refuse = await directory.send(
        client,
        "group.request.operate",
        {
            "seq": "1000",
            "action": "refuse",
            "doubt": True,
            "postscript": "",
        },
    )
    assert agree["action"] == "agree" and agree["operate_type"] == 1
    assert refuse["action"] == "refuse" and refuse["operate_type"] == 2
    assert [call[0] for call in client.calls] == [
        "OidbSvcTrpcTcp.0x10c0_1",
        "OidbSvcTrpcTcp.0x10c8_1",
        "OidbSvcTrpcTcp.0x10c0_2",
        "OidbSvcTrpcTcp.0x10c8_2",
    ]
    assert all(sign is None for sign in client.sign_calls)
    first_envelope = pb_fields(client.calls[1][1])
    assert oidb.field_int(first_envelope, 12) == 1
    first_body = _oidb_request_body(client.calls[1][1])
    assert oidb.field_int(first_body, 1) == 1
    first_inner = pb_fields(oidb.field_bytes(first_body, 2))
    assert oidb.field_int(first_inner, 1) == 999
    assert oidb.field_int(first_inner, 2) == 1
    assert oidb.field_int(first_inner, 3) == 123456
    assert oidb.field_text(first_inner, 4) == "welcome"
    assert 7 not in first_inner
    second_envelope = pb_fields(client.calls[3][1])
    assert oidb.field_int(second_envelope, 12) == 1
    second_body = _oidb_request_body(client.calls[3][1])
    assert oidb.field_int(second_body, 1) == 2
    second_inner = pb_fields(oidb.field_bytes(second_body, 2))
    assert oidb.field_int(second_inner, 1) == 1000
    assert oidb.field_int(second_inner, 2) == 7
    assert oidb.field_int(second_inner, 3) == 654321
    assert oidb.field_text(second_inner, 4) == " "
    assert oidb.field_bytes(second_inner, 7) == b"\x01\x02"


async def test_group_reaction_set_and_unset_requests() -> None:
    client = FakeClient(
        _oidb_reply(0x9082, 1, b""),
        _oidb_reply(0x9082, 2, b""),
    )
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(
        client,
        "message.emoji_like",
        {
            "message_id": "111",
            "group_id": 123456,
            "message_seq": "999",
            "emoji_id": "76",
            "set": True,
        },
    )
    assert result == {
        "message_id": "111",
        "emoji_id": "76",
        "set": True,
        "chat_type": "group",
    }
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x9082_1"
    body = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(body, 2) == 123456
    assert oidb.field_int(body, 3) == 999
    assert oidb.field_text(body, 4) == "76"
    assert oidb.field_int(body, 5) == 1
    assert oidb.field_int(body, 6) == 0
    assert oidb.field_int(body, 7) == 0

    result = await directory.send(
        client,
        "message.emoji_like",
        {
            "message_id": "111",
            "group_id": 123456,
            "message_seq": "999",
            "emoji_id": "128516",
            "set": False,
        },
    )
    assert result["set"] is False
    assert client.calls[1][0] == "OidbSvcTrpcTcp.0x9082_2"
    body = _oidb_request_body(client.calls[1][1])
    assert oidb.field_int(body, 5) == 2
    assert client.sign_calls == [None, None]


async def test_private_message_reaction_is_rejected() -> None:
    client = FakeClient()
    directory = Directory(AppProfile.for_platform("linux"))
    with pytest.raises(MessageSendError, match="private message reactions"):
        await directory.send(
            client,
            "message.emoji_like",
            {
                "message_id": "111",
                "user_id": 10002,
                "message_seq": "7",
                "emoji_id": "76",
                "set": True,
            },
        )
    assert client.calls == []


async def test_poke_group_fallback_and_private_shapes() -> None:
    client = FakeClient(
        _oidb_reply(0xED3, 1, b"", result=145, message="parse failed"),
        _oidb_reply(0xED3, 1, b""),
    )
    directory = Directory(AppProfile.for_platform("linux"))
    result = await directory.send(
        client,
        "poke.send",
        {"user_id": 10002, "group_id": 123456},
    )
    assert result == {
        "user_id": 10002,
        "group_id": 123456,
        "is_group": True,
    }
    assert len(client.calls) == 2
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0xed3_1"
    first_envelope = pb_fields(client.calls[0][1])
    assert oidb.field_int(first_envelope, 12) == 1
    first_body = _oidb_request_body(client.calls[0][1])
    assert oidb.field_int(first_body, 1) == 10002
    assert oidb.field_int(first_body, 2) == 123456
    assert 6 not in first_body
    second_body = _oidb_request_body(client.calls[1][1])
    assert oidb.field_int(second_body, 6) == 0
    assert client.sign_calls == [False, False]

    private_client = FakeClient(_oidb_reply(0xED3, 1, b""))
    result = await directory.send(
        private_client, "poke.send", {"user_id": 10002}
    )
    assert result["is_group"] is False
    body = _oidb_request_body(private_client.calls[0][1])
    assert oidb.field_int(body, 1) == 10002
    assert oidb.field_int(body, 5) == 10002
    assert 2 not in body
    assert private_client.sign_calls == [False]


async def test_friend_delete_oidb_request_shapes() -> None:
    client = FakeClient(
        _oidb_reply(0x126B, 0, b""),
        _oidb_reply(0x126B, 0, b""),
    )
    directory = Directory(
        AppProfile.for_platform("linux"),
        uid_lookup=lambda uin: "u_friend" if uin == 10002 else "",
    )
    result = await directory.send(
        client,
        "friend.delete",
        {"user_id": 10002},
    )
    assert result == {
        "user_id": 10002,
        "uid": "u_friend",
        "removed": True,
        "blocked": False,
        "via": "oidb-0x126b_0",
    }
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x126b_0"
    body = _oidb_request_body(client.calls[0][1])
    target = pb_fields(oidb.field_bytes(body, 1))
    assert oidb.field_text(target, 1) == "u_friend"
    discriminator = pb_fields(oidb.field_bytes(target, 2))
    assert oidb.field_int(discriminator, 1) == 130
    assert oidb.field_int(discriminator, 2) == 109
    inner = pb_fields(oidb.field_bytes(discriminator, 3))
    assert oidb.field_int(inner, 1) == 8
    assert oidb.field_int(inner, 2) == 8
    assert oidb.field_int(inner, 3) == 50
    assert oidb.field_int(target, 3) == 0
    assert oidb.field_int(target, 4) == 1
    assert client.sign_calls == [False]

    result = await directory.send(
        client,
        "friend.delete.oidb",
        {"user_id": 10002, "block": True},
    )
    assert result["blocked"] is True
    body = _oidb_request_body(client.calls[1][1])
    target = pb_fields(oidb.field_bytes(body, 1))
    assert oidb.field_int(target, 3) == 1
    assert client.sign_calls == [False, False]
