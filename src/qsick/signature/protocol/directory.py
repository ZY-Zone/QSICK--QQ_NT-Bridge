"""Directory lookups for the signature transport.

The first slice covers the group/friend/stranger reads used by OneBot's
``get_group_*``, ``get_friend_list`` and ``get_stranger_info`` actions.  The
wire layouts follow the OIDB service schemas; responses are normalized
into the field names the QSICK action layer already consumes.
"""

from __future__ import annotations

import base64
import json
import re
import time
from urllib.parse import quote
from collections.abc import Callable, Mapping
from typing import Any

from . import oidb
from .clock import ProtocolClock
from .avatar import SelfAvatarUploader
from .custom_face import (
    fetch_custom_face,
    fetch_custom_face_detail,
    modify_custom_face,
)
from .errors import MessageSendError
from .files import (
    DEFAULT_GROUP_FILE_BUS_ID,
    GROUP_FILE_COUNT_COMMAND,
    GROUP_FILE_DELETE_COMMAND,
    GROUP_FILE_LIST_COMMAND,
    GROUP_FILE_MOVE_COMMAND,
    GROUP_FILE_RENAME_COMMAND,
    GROUP_FILE_SPACE_COMMAND,
    GROUP_FILE_TRANS_COMMAND,
    GROUP_FOLDER_CREATE_COMMAND,
    GROUP_FOLDER_DELETE_COMMAND,
    GROUP_FOLDER_RENAME_COMMAND,
    GroupFileUploader,
    build_group_file_delete_request,
    build_group_file_count_request,
    build_group_file_list_request,
    build_group_file_move_request,
    build_group_file_rename_request,
    build_group_file_space_request,
    build_group_file_trans_request,
    build_group_folder_create_request,
    build_group_folder_delete_request,
    build_group_folder_rename_request,
    parse_group_file_delete_response,
    parse_group_file_count_response,
    parse_group_file_list_response,
    parse_group_file_move_response,
    parse_group_file_rename_response,
    parse_group_file_space_response,
    parse_group_file_trans_response,
    parse_group_folder_create_response,
    parse_group_folder_delete_response,
    parse_group_folder_rename_response,
)
from .proto import (
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)
from .sso import AppProfile

GROUP_LIST_COMMAND = (0xFE5, 2)
GROUP_MEMBERS_COMMAND = (0xFE7, 3)
FRIEND_LIST_COMMAND = (0xFD4, 1)
STRANGER_INFO_COMMAND = (0xFE1, 2)
GROUP_AT_ALL_COMMAND = (0x8A7, 0)
GROUP_NOTICES_COMMAND = (0x10C0, 1)
GROUP_SHARE_ARK_COMMAND = (0x8B7, 5)
GROUP_SHARE_LINK_COMMAND = (0x9060, 3)
FRIEND_REQUESTS_COMMAND = (0x5CF, 11)
DOUBT_REQUESTS_COMMAND = (0xD69, 0)
GROUP_FILE_URL_COMMAND = (0x6D6, 2)
PRIVATE_FILE_URL_COMMAND = (0xE37, 1200)
FLASH_FILE_META_COMMAND = (0x93D4, 1)
FLASH_FILE_DOWNLOAD_COMMAND = (0x12A9, 200)
FLASH_FILE_DELETE_COMMAND = (0x9407, 1)
FLASH_FILE_RENAME_COMMAND = (0x9427, 0)
PEER_PINS_COMMAND = (0x12B3, 0)
PEER_PIN_COMMAND = 0x5D6
PEER_PIN_GROUP_SERVICE = 1
PEER_PIN_FRIEND_SERVICE = 18
PEER_PIN_GROUP_TYPE = 13569
PEER_PIN_FRIEND_TYPE = 13578
FRIEND_LIKE_COMMAND = (0x7E5, 104)
GROUP_SIGN_COMMAND = (0xEB7, 1)
UNIDIRECTIONAL_FRIENDS_COMMAND = "MQUpdateSvc_com_qq_ti.web.OidbSvc.0xe17_0"
DOWNLOAD_RKEY_COMMAND = (0x9067, 202)
GROUP_RECORD_URL_COMMAND = (0x126E, 200)
PRIVATE_RECORD_URL_COMMAND = (0x126D, 200)
GROUP_VIDEO_URL_COMMAND = (0x11EA, 200)
PRIVATE_VIDEO_URL_COMMAND = (0x11E9, 200)
GROUP_MUTE_COMMAND = (0x1253, 1)
GROUP_MUTE_ALL_COMMAND = (0x89A, 0)
GROUP_OPTION_COMMAND = (0x89A, 0)
GROUP_NAME_COMMAND = (0x89A, 15)
GROUP_REMARK_COMMAND = (0xF16, 1)
GROUP_ADMIN_COMMAND = (0x1096, 1)
GROUP_CARD_COMMAND = (0x8FC, 3)
GROUP_SPECIAL_TITLE_COMMAND = (0x8FC, 2)
GROUP_KICK_COMMAND = (0x8A0, 1)
GROUP_LEAVE_COMMAND = (0x1097, 1)
GROUP_ROBOT_OPTION_COMMAND = (0xF00, 3)
INPUT_STATUS_COMMAND = (0xCD4, 1)
GROUP_DETAIL_COMMAND = (0x88D, 0)
GROUP_EXT_COMMAND = (0xEF0, 1)
GROUP_MEMBER_INVITE_MASK = 0x06100000
GROUP_MEMBER_PERMISSION_MASKS = {
    "allow_member_upload_album": 0x1,
    "allow_member_temporary_session": 0x10000,
    "allow_member_create_group": 0x8000,
}
GROUP_MEMBER_INVITE_BITS = {
    "disabled": 0x04000000,
    "require_approval": 0,
    "no_approval": 0x00100000,
    "no_approval_under_100": 0x02000000,
}
GROUP_HISTORY_VISIBILITY_MASK = 0x4
FRIEND_APPROVE_COMMAND = (0xB5D, 44)
FRIEND_DOUBT_APPROVE_COMMAND = (0xD72, 0)
FRIEND_DOUBT_REJECT_COMMAND = (0xD69, 0)
FRIEND_REMARK_COMMAND = (0x912E, 0)
FRIEND_REMARK_CLEAR_COMMAND = (0x912F, 0)
FRIEND_DELETE_COMMAND = (0x126B, 0)
GROUP_REQUEST_OPERATE_COMMAND = 0x10C8
POKE_COMMAND = (0xED3, 1)
GROUP_REACTION_COMMAND = 0x9082
GROUP_REACTION_LIST_COMMAND = (0x9083, 1)
STRANGER_STATUS_COMMAND = (0xFE1, 2)
FRIEND_SHARE_ARK_COMMAND = (0x12B6, 0)
PROFILE_WRITE_COMMAND = (0x112A, 2)
PROFILE_LIKE_COMMAND = 0x7ED
PROFILE_LIKE_SELF_SERVICE = 13
PROFILE_LIKE_USER_SERVICE = 12
GROUP_MUTATION_OPS = frozenset({
    "group.mute",
    "group.whole_ban",
    "group.name",
    "group.remark",
    "group.admin",
    "group.card",
    "group.special_title",
    "group.kick",
    "group.leave",
})

# OIDB event types use a different numbering from the client-facing notify
# types consumed by QSICK.  Keep the mapping from the reference client.
_GROUP_NOTICE_TYPES = {
    0: 0, 1: 7, 2: 1, 3: 8, 6: 9, 7: 10, 8: 16, 10: 2, 11: 3,
    12: 4, 13: 11, 15: 12, 16: 13, 17: 14, 19: 15, 22: 5, 35: 6, 100: 17,
}

# Group config requests cover every group detail the client knows about.
_GROUP_CONFIG_FIELDS_1 = (
    1, 2, 3, 4, 5, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20,
    22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 5001, 5002, 5003,
)
_GROUP_CONFIG_FIELDS_2 = (1, 2, 3, 4, 5, 6, 7, 8)
_GROUP_CONFIG_FIELDS_3 = (5, 6)

# All member facts that FetchGroupMembersRequestBody marks true by default.
_GROUP_MEMBER_FIELDS = (
    10, 11, 12, 13, 16, 17, 18, 20, 21,
    100, 101, 102, 103, 104, 105, 106, 107,
    200, 201,
)

_FRIEND_BIZ_DATA_1 = (103, 102, 20002, 27394, 20009, 20037, 27372)
_FRIEND_BIZ_DATA_4 = (100, 101, 102)
_FRIEND_SNS_KEYS = (13578, 13579, 13573, 13572, 13568, 13580)
_FRIEND_PRIVATE_KEYS = (4051,)

_STRANGER_KEYS = (
    101, 102, 103, 104, 105, 107, 20002, 20003, 20004, 20006, 20009,
    20011, 20016, 20020, 20021, 20026, 20031, 20037, 27394,
)


def _flags(numbers: tuple[int, ...]) -> bytes:
    return b"".join(pb_varint(number, 1) for number in numbers)


def _group_list_request() -> bytes:
    config = (
        pb_message(1, _flags(_GROUP_CONFIG_FIELDS_1))
        + pb_message(2, _flags(_GROUP_CONFIG_FIELDS_2))
        + pb_message(3, _flags(_GROUP_CONFIG_FIELDS_3))
    )
    return pb_message(1, config)


def _group_members_request(group_id: int, cookie: bytes) -> bytes:
    body = (
        pb_varint(1, int(group_id))
        + pb_varint(2, 5)
        + pb_varint(3, 2)
        + pb_message(4, _flags(_GROUP_MEMBER_FIELDS))
    )
    if cookie:
        body += pb_bytes(15, cookie)
    return body


def _friend_list_request(cookie: bytes) -> bytes:
    body = bytearray()
    body += pb_varint(2, 300)  # ReqCount
    body += pb_varint(3, 0)  # Time; the reference builder leaves it zero.
    body += pb_varint(4, 13)  # LocalSeq
    if cookie:
        body += pb_bytes(5, cookie)
    body += pb_varint(6, 1)  # Flag
    body += pb_varint(7, 0x7FFFFFFF)  # ProxySeq
    ext1 = b"".join(pb_varint(1, value) for value in _FRIEND_BIZ_DATA_1)
    ext4 = b"".join(pb_varint(1, value) for value in _FRIEND_BIZ_DATA_4)
    body += pb_message(10001, pb_varint(1, 1) + pb_message(2, ext1))
    body += pb_message(10001, pb_varint(1, 4) + pb_message(2, ext4))
    for value in _FRIEND_SNS_KEYS:
        body += pb_varint(10002, value)
    for value in _FRIEND_PRIVATE_KEYS:
        body += pb_varint(10003, value)
    return bytes(body)


def _stranger_info_request(user_id: int) -> bytes:
    keys = b"".join(pb_message(3, pb_varint(1, key)) for key in _STRANGER_KEYS)
    return pb_varint(1, int(user_id)) + keys


def _stranger_info_uid_request(uid: str) -> bytes:
    keys = b"".join(pb_message(3, pb_varint(1, key)) for key in _STRANGER_KEYS)
    return pb_string(1, uid) + keys


def _sex(value: int) -> str:
    return {1: "male", 2: "female"}.get(int(value or 0), "unknown")


def _unpack_status(raw: int) -> tuple[int, int]:
    raw = int(raw or 0)
    if raw <= 10:
        return raw * 10, 0
    status = (raw & 0xFF00) + ((raw >> 16) & 0xFF)
    return 10, status


def _optional_text(row: dict[str, Any], key: str, value: str) -> None:
    if value:
        row[key] = value


def _parse_groups(body: bytes) -> list[dict[str, Any]]:
    fields = pb_fields(body)
    groups: list[dict[str, Any]] = []
    for raw in oidb.all_bytes(fields, 2):
        entry = pb_fields(raw)
        group_uin = oidb.field_int(entry, 3)
        if not group_uin:
            continue
        info = pb_fields(oidb.field_bytes(entry, 4))
        custom = pb_fields(oidb.field_bytes(entry, 5))
        row: dict[str, Any] = {
            "group_id": group_uin,
            "group_name": oidb.field_text(info, 5),
            "member_count": oidb.field_int(info, 4),
            "max_member_count": oidb.field_int(info, 3),
        }
        created = oidb.field_int(info, 2)
        if created:
            row["create_time"] = created
        _optional_text(row, "description", oidb.field_text(info, 18))
        _optional_text(row, "question", oidb.field_text(info, 19))
        _optional_text(row, "announcement", oidb.field_text(info, 30))
        _optional_text(row, "remark", oidb.field_text(custom, 3))
        owner = pb_fields(oidb.field_bytes(info, 1))
        owner_uid = oidb.field_text(owner, 2)
        _optional_text(row, "owner", owner_uid)
        latest_seq = oidb.field_int(custom, 5)
        if latest_seq:
            row["latest_seq"] = latest_seq
        groups.append(row)
    return groups


def _parse_members(body: bytes, group_id: int) -> tuple[list[dict[str, Any]], bytes, int]:
    fields = pb_fields(body)
    members: list[dict[str, Any]] = []
    for raw in oidb.all_bytes(fields, 2):
        entry = pb_fields(raw)
        ident = pb_fields(oidb.field_bytes(entry, 1))
        uin = oidb.field_int(ident, 4)
        uid = oidb.field_text(ident, 2)
        if not uin and not uid:
            continue
        card = pb_fields(oidb.field_bytes(entry, 11))
        level = pb_fields(oidb.field_bytes(entry, 12))
        permission = oidb.field_int(entry, 107)
        role = {1: "owner", 2: "admin"}.get(permission, "member")
        row: dict[str, Any] = {
            "group_id": int(group_id),
            "uin": uin,
            "user_id": uin,
            "uid": uid,
            "nickname": oidb.field_text(entry, 10),
            "card": oidb.field_text(card, 2),
            "role": role,
            "join_time": oidb.field_int(entry, 100),
            "last_sent_time": oidb.field_int(entry, 101),
            "shut_up_timestamp": oidb.field_int(entry, 102),
            "level": oidb.field_int(level, 2) if level else 0,
        }
        _optional_text(row, "special_title", oidb.field_text(entry, 17))
        members.append(row)
    cookie = oidb.field_bytes(fields, 15)
    member_count = oidb.field_int(fields, 3)
    return members, cookie, member_count


def _parse_friend_sns(entry: dict[int, list[Any]]) -> dict[str, bool]:
    attributes: dict[int, bytes] = {}
    for item in oidb.all_messages(entry, 10002):
        key = oidb.field_int(item, 1)
        if key:
            attributes[key] = oidb.field_bytes(item, 2)
    disturb = attributes.get(13579)
    return {
        "isMsgDisturb": disturb is not None and any(
            byte == 0xFF for byte in disturb[4:]
        ),
        "isSpecialCareOpen": bool(attributes.get(13573)),
        "isSpecialCareZone": bool(attributes.get(13572)),
    }


def _parse_friend_page(body: bytes) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bytes, bool]:
    fields = pb_fields(body)
    categories: list[dict[str, Any]] = []
    for raw in oidb.all_bytes(fields, 102):
        entry = pb_fields(raw)
        category_id = oidb.field_int(entry, 1)
        categories.append({
            "categoryId": category_id,
            "categoryName": oidb.field_text(entry, 2),
            "categoryMbCount": oidb.field_int(entry, 3),
            "categorySortId": oidb.field_int(entry, 4),
        })
    friends: list[dict[str, Any]] = []
    for raw in oidb.all_bytes(fields, 101):
        entry = pb_fields(raw)
        uin = oidb.field_int(entry, 3)
        if not uin:
            continue
        sub_biz: dict[int, dict[int, list[Any]]] = {}
        for biz_entry in oidb.all_messages(entry, 10001):
            biz_type = oidb.field_int(biz_entry, 1)
            if biz_type:
                sub_biz[biz_type] = pb_fields(oidb.field_bytes(biz_entry, 2))
        biz = sub_biz.get(1, {})
        numbers = oidb.int_map(biz, 1)
        strings = oidb.text_map(biz, 2)
        row: dict[str, Any] = {
            "uin": uin,
            "user_id": uin,
            "uid": oidb.field_text(entry, 1),
            "nickname": strings.get(20002, ""),
            "remark": strings.get(103, ""),
            "sex": _sex(numbers.get(20009, 0)),
            "age": numbers.get(20037, 0),
            "category_id": oidb.field_int(entry, 2),
        }
        _optional_text(row, "qid", strings.get(27394, ""))
        # This OIDB business field is the profile signature (`longNick` in the
        # native profile cache), not the chat message text.
        _optional_text(row, "long_nick", strings.get(102, ""))
        _optional_text(row, "bio", strings.get(102, ""))
        if 27372 in numbers:
            row["status"], row["ext_status"] = _unpack_status(numbers[27372])
        row["_sns_flags"] = _parse_friend_sns(entry)
        friends.append(row)
    cookie = oidb.field_bytes(fields, 2)
    is_end = bool(oidb.field_int(fields, 3))
    return friends, categories, cookie, is_end


def _parse_stranger(body: bytes, user_id: int) -> dict[str, Any]:
    root = pb_fields(body)
    inner = pb_fields(oidb.field_bytes(root, 1))
    properties = pb_fields(oidb.field_bytes(inner, 2))
    numbers: dict[int, int] = {}
    for entry in oidb.all_messages(properties, 1):
        key = oidb.field_int(entry, 1)
        if key:
            numbers[key] = oidb.field_int(entry, 2)
    strings: dict[int, str] = {}
    for entry in oidb.all_messages(properties, 2):
        key = oidb.field_int(entry, 1)
        if key:
            strings[key] = oidb.field_text(entry, 2)
    uin = oidb.field_int(inner, 3, int(user_id)) or int(user_id)
    nickname = strings.get(20002, "")
    if not nickname:
        raise MessageSendError(f"QQ returned no profile for {uin}")
    row: dict[str, Any] = {
        "uin": uin,
        "user_id": uin,
        "nickname": nickname,
        "sex": _sex(numbers.get(20009, 0)),
        "age": numbers.get(20037, 0),
    }
    _optional_text(row, "qid", strings.get(27394, ""))
    _optional_text(row, "bio", strings.get(102, ""))
    _optional_text(row, "signature", strings.get(102, ""))
    _optional_text(row, "long_nick", strings.get(102, ""))
    _optional_text(row, "remark", strings.get(103, ""))
    _optional_text(row, "country", strings.get(20003, ""))
    _optional_text(row, "city", strings.get(20004, ""))
    _optional_text(row, "school", strings.get(20021, ""))
    if numbers.get(105):
        row["level"] = numbers[105]
    return row


class Directory:
    """Cached group/friend/stranger queries over a signed SSO client."""

    def __init__(
        self,
        profile: AppProfile,
        *,
        ttl: float = 30.0,
        uid_lookup: Callable[[int], str] | None = None,
        file_uploader: GroupFileUploader | None = None,
        avatar_uploader: SelfAvatarUploader | None = None,
        clock: ProtocolClock | None = None,
    ) -> None:
        self.profile = profile
        self.clock = clock or ProtocolClock()
        self._ttl = max(0.0, float(ttl))
        self._uid_lookup = uid_lookup
        self.file_uploader = file_uploader or GroupFileUploader()
        self.avatar_uploader = avatar_uploader or SelfAvatarUploader()
        self._groups: tuple[float, list[dict[str, Any]]] | None = None
        self._members: dict[int, tuple[float, list[dict[str, Any]]]] = {}
        self._friends: tuple[float, list[dict[str, Any]], list[dict[str, Any]]] | None = None
        self._friend_relations: dict[int, dict[str, bool | None]] = {}
        self._strangers: dict[int, tuple[float, dict[str, Any]]] = {}

    def clear(self) -> None:
        self._groups = None
        self._members.clear()
        self._friends = None
        self._friend_relations = {}
        self._strangers.clear()

    def _fresh(self, stamp: float) -> bool:
        return self._ttl > 0 and time.monotonic() - stamp < self._ttl

    async def send(self, client: Any, op: str, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        if op == "group.list":
            return {"groups": await self._group_list(client, bool(params.get("no_cache")))}
        if op == "group.info":
            group_id = _int_param(params, "group_id")
            return await self._group_info(client, group_id, bool(params.get("no_cache")))
        if op == "group.member_count":
            group_id = _int_param(params, "group_id")
            info = await self._group_info(client, group_id, bool(params.get("no_cache")))
            return {"group_id": group_id, "member_count": int(info.get("member_count", 0))}
        if op == "group.members":
            group_id = _int_param(params, "group_id")
            return {"members": await self._member_list(client, group_id, bool(params.get("no_cache")))}
        if op == "group.shut_list":
            group_id = _int_param(params, "group_id")
            members = await self._member_list(
                client, group_id, bool(params.get("no_cache"))
            )
            now = self.clock.now_int()
            return {
                "members": [
                    {
                        **member,
                        "shut_up_time": int(member.get("shut_up_timestamp") or 0),
                    }
                    for member in members
                    if int(member.get("shut_up_timestamp") or 0) > now
                ]
            }
        if op == "group.member":
            group_id = _int_param(params, "group_id")
            user_id = _int_param(params, "user_id")
            return await self._member_info(client, group_id, user_id, bool(params.get("no_cache")))
        if op == "group.admins":
            group_id = _int_param(params, "group_id")
            members = await self._member_list(client, group_id, bool(params.get("no_cache")))
            include_owner = bool(params.get("include_owner"))
            return {
                "members": [
                    member for member in members
                    if member.get("role") == "admin" or (include_owner and member.get("role") == "owner")
                ]
            }
        if op == "group.at_all_remain":
            return await self._group_at_all_remain(client, _int_param(params, "group_id"))
        if op in GROUP_MUTATION_OPS:
            return await self._group_mutation(client, op, params)
        if op == "input.status":
            return await self._input_status(client, params)
        if op == "set_group_search":
            return await self._group_search(client, params)
        if op == "set_group_add_option":
            return await self._group_add_option(client, params)
        if op == "set_group_kick_members":
            return await self._group_kick_members(client, params)
        if op == "set_group_robot_add_option":
            return await self._group_robot_add_option(client, params)
        if op == "get_group_admin_settings":
            return await self._get_group_admin_settings(client, params)
        if op == "set_group_member_invite_policy":
            return await self._set_group_member_invite_policy(client, params)
        if op == "set_group_member_permissions":
            return await self._set_group_member_permissions(client, params)
        if op == "set_group_new_member_history_visibility":
            return await self._set_group_new_member_history_visibility(
                client, params
            )
        if op == "group.request.operate":
            return await self._group_request_operate(client, params)
        if op == "message.emoji_like":
            return await self._message_emoji_like(client, params)
        if op == "message.reactions":
            return await self._message_reactions(client, params)
        if op == "poke.send":
            return await self._poke_send(client, params)
        if op == "group.notices":
            return await self._group_notices(client, params)
        if op == "group.share_ark":
            return await self._group_share_ark(client, _int_param(params, "group_id"))
        if op == "friend.share_ark":
            return await self._friend_share_ark(client, params)
        if op in ("group.share_link", "get_group_share_link"):
            return await self._group_share_link(client, params)
        if op == "set_group_sign":
            return await self._group_sign(client, params)
        if op in (
            "friend.list",
            "friend.categories",
            "friend.statuses",
            "friend.relations",
        ):
            friends, categories = await self._friend_data(
                client, force=bool(params.get("no_cache")),
            )
            if op == "friend.list":
                return {"friends": friends}
            if op == "friend.statuses":
                return {"friends": friends}
            if op == "friend.relations":
                rows: list[dict[str, Any]] = []
                for friend in friends:
                    row = dict(friend)
                    flags = self._friend_relations.get(
                        int(friend.get("user_id", 0)), {}
                    )
                    row["relation_flags"] = {
                        "isBlock": None,
                        "isBlocked": None,
                        "isMsgDisturb": flags.get("isMsgDisturb"),
                        "isSpecialCareOpen": flags.get(
                            "isSpecialCareOpen"
                        ),
                        "isSpecialCareZone": flags.get(
                            "isSpecialCareZone"
                        ),
                    }
                    # isBlock/isBlocked have no wire source in the inspected
                    # QQ protocol; the SNS flags are the only verified facts.
                    row["relation_flags_partial"] = True
                    rows.append(row)
                return {"friends": rows}
            return {"categories": categories}
        if op == "friend.info":
            return await self._friend_info(client, _int_param(params, "user_id"), bool(params.get("no_cache")))
        if op in ("user.status", "nc_get_user_status"):
            return await self._user_status(client, params)
        if op == "friend.unidirectional":
            return await self._friend_unidirectional(client)
        if op == "set_qq_profile":
            return await self._set_qq_profile(client, params)
        if op == "set_self_longnick":
            return await self._set_self_longnick(client, params)
        if op == "set_qq_avatar":
            return await self._set_qq_avatar(client, params)
        if op == "fetch_custom_face":
            return await fetch_custom_face(client, params)
        if op == "fetch_custom_face_detail":
            return await fetch_custom_face_detail(client, params)
        if op == "modify_custom_face":
            return await modify_custom_face(client, params)
        if op == "get_profile_like":
            return await self._get_profile_like(client, params)
        if op in ("friend.like", "send_like"):
            return await self._friend_like(client, params)
        if op == "friend.requests":
            return await self._friend_requests(client)
        if op == "friend.requests.doubt":
            return await self._friend_requests_doubt(client, params)
        if op == "friend.approve":
            return await self._friend_approve(client, params)
        if op == "friend.approve.doubt":
            return await self._friend_approve_doubt(client, params)
        if op == "friend.remark":
            return await self._friend_remark(client, params)
        if op in ("friend.delete", "friend.delete.oidb"):
            return await self._friend_delete(client, params)
        if op == "group.file.download":
            return await self._group_file_download_url(client, params)
        if op in ("group.file.list", "group.files.root", "group.files.folder", "get_group_files"):
            return await self._group_file_list(
                client, params, flat=op == "get_group_files"
            )
        if op in ("group.folder.create", "group.files.create_folder"):
            return await self._group_folder_create(client, params)
        if op in ("delete_group_file_folder", "delete_group_folder", "group.folder.delete"):
            return await self._group_folder_delete(client, params)
        if op in ("rename_group_file_folder", "group.folder.rename"):
            return await self._group_folder_rename(client, params)
        if op in ("get_group_file_system_info", "get_group_file_count", "group.file.count"):
            return await self._group_file_system_info(client, params)
        if op in ("trans_group_file", "transfer_group_file", "group.file.trans"):
            return await self._group_file_trans(client, params)
        if op in ("delete_group_file", "group.file.delete.oidb"):
            return await self._group_file_delete(client, params)
        if op in ("rename_group_file", "group.file.rename.oidb"):
            return await self._group_file_rename(client, params)
        if op in ("move_group_file", "group.file.move.oidb"):
            return await self._group_file_move(client, params)
        if op == "upload_group_file":
            return await self._upload_group_file(client, params)
        if op == "private.file.download_url":
            return await self._private_file_download_url(client, params)
        if op == "flash.file_url":
            return await self._flash_file_url(client, params)
        if op == "flash.list":
            return await self._flash_list(client, params)
        if op == "flash.delete":
            return await self._flash_delete(client, params)
        if op == "flash.rename":
            return await self._flash_rename(client, params)
        if op == "peer.pins":
            return await self._peer_pins(client)
        if op == "peer.pin":
            return await self._set_peer_pin(client, params)
        if op == "media.url":
            return await self._media_url(client, params)
        if op == "rkey":
            return await self._download_rkeys(client)
        raise MessageSendError(f"signature transport does not implement {op}")

    @staticmethod
    def _download_rkey_request() -> bytes:
        """Build the NTV2 ``DownloadRKeyReq`` for private/group/fallback images."""

        head = (
            pb_message(1, pb_varint(1, 1) + pb_varint(2, 202))
            + pb_message(
                2,
                pb_varint(101, 2) + pb_varint(102, 1) + pb_varint(200, 0),
            )
            + pb_message(3, pb_varint(1, 2))
        )
        # The native client encodes each requested type as its own field-1
        # varint rather than packing them.
        types = b"".join(pb_varint(1, value) for value in (10, 20, 2))
        return pb_message(1, head) + pb_message(4, types)

    @staticmethod
    def _parse_rkey_response(body: bytes) -> list[dict[str, Any]]:
        root = pb_fields(body)
        head = pb_fields(oidb.field_bytes(root, 1))
        ret = oidb.field_int(head, 2)
        if ret:
            raise MessageSendError(
                f"rkey fetch rejected: {oidb.field_text(head, 3) or ret}",
                code=ret,
            )
        download = pb_fields(oidb.field_bytes(root, 4))
        rkeys: list[dict[str, Any]] = []
        for entry_field in download.get(1, []):
            entry = pb_fields(entry_field.as_bytes())
            rkey = oidb.field_text(entry, 1)
            if not rkey:
                continue
            rkeys.append(
                {
                    "rkey": rkey,
                    "ttl": oidb.field_int(entry, 2),
                    "type": oidb.field_int(entry, 5),
                    "time": oidb.field_int(entry, 4),
                    "store_id": oidb.field_int(entry, 3),
                }
            )
        return rkeys

    async def _download_rkeys(self, client: Any) -> dict[str, Any]:
        request = self._download_rkey_request()
        mode = str(getattr(client, "sign_mode", "auto") or "auto").lower()
        # 0x9067_202 is not in the reference sign list.  A required signer
        # policy still wins, just like it does for the media upload commands.
        sign = mode == "required"
        attempts: list[str] = []
        for style in ("lower", "plain"):
            try:
                body = await oidb.call(
                    client,
                    *DOWNLOAD_RKEY_COMMAND,
                    request,
                    reserved=1,
                    style=style,
                    sign=sign,
                )
                entries = self._parse_rkey_response(body)
            except MessageSendError as exc:
                attempts.append(f"{style}: {exc}")
                continue
            if entries:
                return {
                    "rkeys": entries,
                    "command": DOWNLOAD_RKEY_COMMAND[0],
                    "sub_command": DOWNLOAD_RKEY_COMMAND[1],
                }
            attempts.append(f"{style}: empty")
        raise MessageSendError(
            "signature rkey fetch returned no rkeys"
            + (f" ({'; '.join(attempts)})" if attempts else "")
        )

    def _auto_signature_policy(self, client: Any, policy: str) -> bool:
        """Resolve an explicit ``required``/``off`` mode or a reference policy."""

        mode = str(getattr(client, "sign_mode", "auto") or "auto").lower()
        if mode == "required":
            return True
        if mode == "off":
            return False
        if policy == "all":
            return True
        if policy == "non-linux":
            return str(getattr(self.profile, "platform", "")).lower() != "linux"
        return False

    def _ntv2_download_needs_signature(self, client: Any) -> bool:
        """Follow the reference sign policy for NTV2 download OIDBs."""

        return self._auto_signature_policy(client, "non-linux")

    @staticmethod
    def _ntv2_download_request(
        *,
        kind: str,
        scope: str,
        file_id: str,
        group_id: int = 0,
        self_uid: str = "",
    ) -> bytes:
        request_type = 1 if kind == "record" else 2
        business_type = 3 if kind == "record" else 2
        common = pb_varint(1, 1) + pb_varint(2, 200)
        scene = (
            pb_varint(101, request_type)
            + pb_varint(102, business_type)
            + pb_varint(200, 2 if scope == "group" else 1)
        )
        if scope == "group":
            scene += pb_message(202, pb_varint(1, int(group_id)))
        else:
            scene += pb_message(
                201,
                pb_varint(1, 2) + pb_string(2, self_uid),
            )
        head = (
            pb_message(1, common)
            + pb_message(2, scene)
            + pb_message(3, pb_varint(1, 2))
        )
        # The minimal node (fileUuid + NT store id) is what QSICK's tested
        # injected media.url path sends; the server resolves the rest by token.
        node = (
            pb_string(2, file_id)
            + pb_varint(3, 1)
            + pb_varint(4, 0)
            + pb_varint(5, 0)
            + pb_varint(6, 0)
        )
        download_ext = pb_varint(1, 0) + pb_varint(2, 0)
        return (
            pb_message(1, head)
            + pb_message(
                3,
                pb_message(1, node) + pb_message(2, pb_message(2, download_ext)),
            )
        )

    @staticmethod
    def _parse_ntv2_download_url(body: bytes) -> tuple[str, int]:
        fields = pb_fields(body)
        head = pb_fields(oidb.field_bytes(fields, 1))
        result = oidb.field_int(head, 2)
        if result != 0:
            raise MessageSendError(
                f"NTV2 media download rejected: {oidb.field_text(head, 3) or result}",
                code=result,
            )
        download = pb_fields(oidb.field_bytes(fields, 3))
        if not download:
            raise MessageSendError("NTV2 media download returned no download section")
        info = pb_fields(oidb.field_bytes(download, 3))
        domain = oidb.field_text(info, 1)
        url_path = oidb.field_text(info, 2)
        if not domain or not url_path:
            raise MessageSendError("NTV2 media download returned no domain/urlPath")
        if not domain.startswith(("http://", "https://")):
            domain = "https://" + domain
        if not url_path.startswith("/"):
            url_path = "/" + url_path
        return (
            domain.rstrip("/") + url_path + oidb.field_text(download, 1),
            oidb.field_int(download, 2),
        )

    async def _media_url(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        kind = str(params.get("kind") or "").strip().lower()
        if kind not in ("record", "video"):
            raise MessageSendError(
                "signature media.url supports record and video only"
            )
        scope = str(params.get("scope") or "").strip().lower()
        if scope == "c2c":
            scope = "private"
        if not scope:
            if params.get("group_id") not in (None, "", 0, "0"):
                scope = "group"
            elif params.get("user_id") not in (None, "", 0, "0"):
                scope = "private"
        if scope not in ("group", "private"):
            raise MessageSendError(
                "signature media.url requires a group_id or user_id"
            )
        file_id = str(
            params.get("file_id")
            or params.get("file_uuid")
            or params.get("file")
            or ""
        ).strip()
        if not file_id:
            raise MessageSendError("signature media.url requires file_id")
        group_id = 0
        self_uid = ""
        if scope == "group":
            group_id = _int_param(params, "group_id")
            command = (
                GROUP_RECORD_URL_COMMAND
                if kind == "record"
                else GROUP_VIDEO_URL_COMMAND
            )
        else:
            # The private NTV2 download requests stand in the bot's own UID,
            # unlike the peer UID used for sending and privacy checks.
            self_uid = str(getattr(client, "uid", "") or "").strip()
            if not self_uid:
                raise MessageSendError(
                    "signature media.url needs the account UID for private media"
                )
            command = (
                PRIVATE_RECORD_URL_COMMAND
                if kind == "record"
                else PRIVATE_VIDEO_URL_COMMAND
            )
        body = self._ntv2_download_request(
            kind=kind,
            scope=scope,
            file_id=file_id,
            group_id=group_id,
            self_uid=self_uid,
        )
        response = await oidb.call(
            client,
            *command,
            body,
            reserved=0,
            sign=self._ntv2_download_needs_signature(client),
        )
        url, expires_in = self._parse_ntv2_download_url(response)
        result: dict[str, Any] = {"url": url}
        if expires_in:
            result["expires_in"] = expires_in
        return result

    async def _group_target_uid(
        self, client: Any, group_id: int, user_id: int
    ) -> str:
        uid = await self.resolve_uid(client, user_id)
        if uid:
            return uid
        member = await self._member_info(client, group_id, user_id)
        uid = str(member.get("uid") or "").strip()
        if not uid:
            raise MessageSendError(
                f"group member {user_id} in {group_id} has no usable UID"
            )
        return uid

    @staticmethod
    def _check_group_kick_result(body: bytes) -> None:
        fields = pb_fields(body)
        for raw in oidb.all_bytes(fields, 2):
            result = pb_fields(raw)
            code = oidb.field_int(result, 1)
            if code != 0:
                uid = oidb.field_text(result, 2)
                raise MessageSendError(
                    f"group kick failed for {uid or 'target'}: result={code}",
                    code=code,
                )

    @staticmethod
    def _check_group_remark_result(body: bytes, group_id: int) -> None:
        fields = pb_fields(body)
        info = pb_fields(oidb.field_bytes(fields, 1))
        if not info:
            return
        code = oidb.field_int(info, 3)
        if code != 0:
            raise MessageSendError(
                f"group remark failed: result={code}", code=code
            )
        returned_group = oidb.field_int(info, 1)
        if returned_group and int(returned_group) != int(group_id):
            raise MessageSendError(
                "group remark response carried a different group code"
            )

    async def _group_mutation(
        self, client: Any, op: str, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        policy = "none"
        if op == "group.mute":
            user_id = _int_param(params, "user_id")
            raw_duration = params.get("duration", 1800)
            try:
                duration = 1800 if raw_duration in (None, "") else int(raw_duration)
            except (TypeError, ValueError) as exc:
                raise MessageSendError("duration must be an integer") from exc
            if duration < 0 or duration > 2592000:
                raise MessageSendError(
                    "group.mute duration must be between 0 and 2592000 seconds"
                )
            target_uid = await self._group_target_uid(client, group_id, user_id)
            body = (
                pb_varint(1, group_id)
                + pb_varint(2, 1)
                + pb_message(
                    3,
                    pb_string(1, target_uid) + pb_varint(2, duration),
                )
            )
            command = GROUP_MUTE_COMMAND
        elif op == "group.whole_ban":
            enable = _bool_param(params, "enable", True)
            body = pb_varint(1, group_id) + pb_message(
                2, pb_varint(17, 0xFFFFFFFF if enable else 0)
            )
            command = GROUP_MUTE_ALL_COMMAND
            policy = "all"
        elif op == "group.name":
            group_name = str(params.get("group_name") or "")
            if not group_name.strip():
                raise MessageSendError("group.name requires a non-empty group_name")
            body = pb_varint(1, group_id) + pb_message(
                2, pb_string(3, group_name)
            )
            command = GROUP_NAME_COMMAND
            policy = "all"
        elif op == "group.remark":
            remark = str(params.get("remark") or "")
            body = pb_message(
                1,
                pb_varint(1, group_id) + pb_string(3, remark),
            )
            command = GROUP_REMARK_COMMAND
        elif op == "group.admin":
            user_id = _int_param(params, "user_id")
            enable = _bool_param(params, "enable", True)
            target_uid = await self._group_target_uid(client, group_id, user_id)
            body = (
                pb_varint(1, group_id)
                + pb_string(2, target_uid)
                + pb_varint(3, 1 if enable else 0)
            )
            command = GROUP_ADMIN_COMMAND
        elif op == "group.card":
            user_id = _int_param(params, "user_id")
            card = str(params.get("card") or "")
            target_uid = await self._group_target_uid(client, group_id, user_id)
            body = pb_varint(1, group_id) + pb_message(
                3,
                pb_string(1, target_uid) + pb_string(8, card),
            )
            command = GROUP_CARD_COMMAND
            policy = "non-linux"
        elif op == "group.special_title":
            user_id = _int_param(params, "user_id")
            title = str(params.get("special_title") or "")
            raw_duration = params.get("duration", -1)
            try:
                duration = (
                    -1 if raw_duration in (None, "") else int(raw_duration)
                )
            except (TypeError, ValueError) as exc:
                raise MessageSendError("duration must be an integer") from exc
            if duration < -1 or duration > 31536000:
                raise MessageSendError(
                    "group.special_title duration must be -1 or fit within 31536000"
                )
            target_uid = await self._group_target_uid(client, group_id, user_id)
            body = pb_varint(1, group_id) + pb_message(
                3,
                pb_string(1, target_uid)
                + pb_string(5, title)
                + pb_varint(6, duration)
                + pb_string(7, title),
            )
            command = GROUP_SPECIAL_TITLE_COMMAND
        elif op == "group.kick":
            user_id = _int_param(params, "user_id")
            reject = _bool_param(params, "reject_add_request", False)
            reason = str(params.get("reason") or "")
            target_uid = await self._group_target_uid(client, group_id, user_id)
            body = (
                pb_varint(1, group_id)
                + pb_string(3, target_uid)
                + pb_varint(4, 1 if reject else 0)
                + pb_string(5, reason)
            )
            command = GROUP_KICK_COMMAND
        elif op == "group.leave":
            if _bool_param(params, "is_dismiss", False):
                raise MessageSendError(
                    "group.leave does not support is_dismiss on the signature transport"
                )
            body = pb_varint(1, group_id)
            command = GROUP_LEAVE_COMMAND
        else:
            raise MessageSendError(f"signature transport does not implement {op}")
        response = await oidb.call(
            client,
            *command,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, policy),
        )
        if op == "group.kick":
            self._check_group_kick_result(response)
        elif op == "group.remark":
            self._check_group_remark_result(response, group_id)
        return {}

    async def _input_status(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        user_id = _int_param(params, "user_id")
        raw_event = params.get("event_type", 1)
        if raw_event in (None, ""):
            raw_event = 1
        try:
            event_type = int(raw_event)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("event_type must be an integer") from exc
        if event_type < 0 or event_type > 0xFFFFFFFF:
            raise MessageSendError("event_type must be an unsigned 32-bit integer")
        target_uid = await self.resolve_uid(client, user_id)
        if not target_uid:
            raise MessageSendError(
                f"input.status target {user_id} has no usable UID"
            )
        body = pb_message(
            1,
            pb_string(1, target_uid)
            + pb_varint(2, 0)
            + pb_varint(3, event_type),
        )
        await oidb.call(
            client,
            *INPUT_STATUS_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "none"),
        )
        return {}

    async def _group_search(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        settings = b""
        finger = _optional_uint32_param(params, "no_finger_open")
        code = _optional_uint32_param(params, "no_code_finger_open")
        if finger is not None:
            settings += pb_varint(35, finger)
        if code is not None:
            settings += pb_varint(36, code)
        body = (
            pb_varint(1, group_id)
            + pb_message(2, settings)
            + pb_varint(12, 0)
        )
        await oidb.call(
            client,
            *GROUP_OPTION_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "all"),
        )
        return {}

    async def _group_add_option(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        raw_add_type = params.get("add_type", 0)
        if raw_add_type in (None, ""):
            raw_add_type = 0
        try:
            add_type = int(raw_add_type)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("add_type must be an integer") from exc
        if add_type < 0 or add_type > 0xFFFFFFFF:
            raise MessageSendError("add_type must be an unsigned 32-bit integer")
        question_mode = add_type in (4, 5, 55)
        settings = pb_varint(16, 5 if add_type == 55 else add_type)
        if question_mode:
            question = params.get("group_question")
            question = "" if question is None else str(question)
            if add_type == 4:
                answer = params.get("group_answer")
                answer = "" if answer is None else str(answer)
            else:
                answer = ""
            settings += pb_string(30, question) + pb_string(31, answer)
        body = (
            pb_varint(1, group_id)
            + pb_message(2, settings)
            + pb_varint(12, 0)
        )
        await oidb.call(
            client,
            *GROUP_OPTION_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "all"),
        )
        return {}

    async def _group_kick_members(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        raw_users = params.get("user_id")
        if raw_users is None:
            raw_users = params.get("user_ids")
        if isinstance(raw_users, (list, tuple)):
            users = list(raw_users)
        elif raw_users is None:
            users = []
        else:
            users = [raw_users]
        if not users:
            raise MessageSendError(
                "set_group_kick_members requires a non-empty user_id list"
            )
        target_uids: list[str] = []
        for raw_user in users:
            try:
                user_id = int(raw_user)
            except (TypeError, ValueError) as exc:
                raise MessageSendError(
                    "set_group_kick_members user_id entries must be integers"
                ) from exc
            if user_id <= 0:
                raise MessageSendError(
                    "set_group_kick_members user_id entries must be positive"
                )
            target_uids.append(
                await self._group_target_uid(client, group_id, user_id)
            )
        reject = _bool_param(params, "reject_add_request", False)
        body = pb_varint(1, group_id)
        for target_uid in target_uids:
            body += pb_string(3, target_uid)
        body += (
            pb_varint(4, 1 if reject else 0)
            + pb_bytes(5, b"")
            + pb_varint(12, 0)
        )
        response = await oidb.call(
            client,
            *GROUP_KICK_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "none"),
        )
        self._check_group_kick_result(response)
        return {}

    async def _group_robot_add_option(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        switch = _optional_uint32_param(params, "robot_member_switch")
        examine = _optional_uint32_param(params, "robot_member_examine")
        if switch is None and examine is None:
            return {}
        ext = b""
        if switch is not None:
            ext += pb_varint(29, switch)
        if examine is not None:
            ext += pb_varint(30, examine)
        info = pb_varint(1, group_id) + pb_message(2, ext)
        body = pb_varint(1, group_id) + pb_message(2, info)
        response = await oidb.call(
            client,
            *GROUP_ROBOT_OPTION_COMMAND,
            body,
            reserved=1,
            sign=self._auto_signature_policy(client, "none"),
        )
        result = oidb.field_int(pb_fields(response), 2)
        if result:
            raise MessageSendError(
                f"set_group_robot_add_option rejected: result={result}",
                code=result,
            )
        return {}

    async def _fetch_group_detail(
        self,
        client: Any,
        group_id: int,
    ) -> dict[str, Any]:
        flags = (
            pb_varint(1, 1)
            + pb_varint(2, 1)
            + pb_varint(5, 1)
            + pb_varint(6, 1)
            + pb_varint(7, 1)
            + pb_varint(10, 1)
            + pb_string(15, "")
            + pb_string(16, "")
            + pb_varint(21, 1)
            + pb_varint(22, 1)
            + pb_varint(23, 1)
            + pb_string(24, "")
            + pb_string(25, "")
            + pb_string(29, "")
            + pb_varint(45, 1)
            + pb_varint(56, 1)
            + pb_varint(82, 1)
            + pb_varint(83, 1)
            + pb_varint(101, 1)
        )
        config = pb_varint(1, group_id) + pb_message(2, flags)
        body = pb_varint(1, 537099973) + pb_message(2, config)
        response = await oidb.call(
            client,
            *GROUP_DETAIL_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "all"),
        )
        root = pb_fields(response)
        group_info = pb_fields(oidb.field_bytes(root, 1))
        results = pb_fields(oidb.field_bytes(group_info, 3))
        if not results:
            raise MessageSendError(
                "group detail response has no results block"
            )
        return {
            "owner_uid": oidb.field_text(results, 1),
            "add_type": oidb.field_int(results, 7),
            "question": oidb.field_text(results, 24),
            "answer": oidb.field_text(results, 25),
            "privilege_flag": oidb.field_int(results, 56),
            "group_flag_ext4": oidb.field_int(results, 101),
            "no_finger_open": oidb.field_int(results, 82),
            "no_code_finger_open": oidb.field_int(results, 83),
        }

    async def _fetch_group_robot_option(
        self,
        client: Any,
        group_id: int,
    ) -> dict[str, int]:
        request = (
            pb_varint(1, group_id)
            + pb_message(2, pb_varint(29, 1) + pb_varint(30, 1))
        )
        response = await oidb.call(
            client,
            *GROUP_EXT_COMMAND,
            request,
            reserved=1,
            sign=self._auto_signature_policy(client, "all"),
        )
        items = oidb.all_messages(pb_fields(response), 1)
        if not items:
            raise MessageSendError(
                "group ext response has no robot-option item"
            )
        item = items[0]
        code = oidb.field_int(item, 2)
        if code:
            raise MessageSendError(
                f"group ext lookup rejected: result={code}",
                code=code,
            )
        ext = pb_fields(oidb.field_bytes(item, 3))
        return {
            "robot_member_switch": oidb.field_int(ext, 29),
            "robot_member_examine": oidb.field_int(ext, 30),
        }

    async def _get_group_admin_settings(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        detail = await self._fetch_group_detail(client, group_id)
        robot = await self._fetch_group_robot_option(client, group_id)
        privilege_flag = detail["privilege_flag"]
        permissions = {
            key: (privilege_flag & mask) == 0
            for key, mask in GROUP_MEMBER_PERMISSION_MASKS.items()
        }
        return {
            "add_type": detail["add_type"],
            "group_question": detail["question"],
            "group_answer": detail["answer"],
            "robot_member_switch": robot["robot_member_switch"],
            "robot_member_examine": robot["robot_member_examine"],
            "member_invite_policy": _group_member_invite_policy(
                privilege_flag
            ),
            **permissions,
            "new_member_history_visible": _group_history_visibility(
                detail["group_flag_ext4"]
            ),
            "no_finger_open": detail["no_finger_open"],
            "no_code_finger_open": detail["no_code_finger_open"],
        }

    async def _set_group_member_invite_policy(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        policy = _group_invite_policy_value(params.get("policy"))
        detail = await self._fetch_group_detail(client, group_id)
        current = detail["privilege_flag"]
        mask = GROUP_MEMBER_INVITE_MASK
        selected = GROUP_MEMBER_INVITE_BITS[policy]
        updated = (current & ~mask & 0xFFFFFFFF) | (selected & mask)
        settings = (
            pb_varint(23, updated)
            + pb_varint(24, mask)
            + pb_varint(29, 0 if policy == "disabled" else 1)
        )
        body = pb_varint(1, group_id) + pb_message(2, settings)
        await oidb.call(
            client,
            *GROUP_OPTION_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "all"),
        )
        return {}

    async def _set_group_member_permissions(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        updates: list[tuple[int, bool]] = []
        for key, mask in GROUP_MEMBER_PERMISSION_MASKS.items():
            if key not in params or params.get(key) is None:
                continue
            updates.append((mask, _bool_param(params, key, False)))
        if not updates:
            raise MessageSendError(
                "set_group_member_permissions requires at least one permission"
            )
        detail = await self._fetch_group_detail(client, group_id)
        current = detail["privilege_flag"]
        for mask, allow in updates:
            if allow:
                updated = current & ~mask & 0xFFFFFFFF
            else:
                updated = current | mask
            settings = pb_varint(23, updated) + pb_varint(24, mask)
            body = pb_varint(1, group_id) + pb_message(2, settings)
            await oidb.call(
                client,
                *GROUP_OPTION_COMMAND,
                body,
                reserved=0,
                sign=self._auto_signature_policy(client, "all"),
            )
            current = updated
        return {}

    async def _set_group_new_member_history_visibility(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        if "visible" not in params or params.get("visible") is None:
            raise MessageSendError(
                "set_group_new_member_history_visibility requires visible"
            )
        visible = _bool_param(params, "visible", False)
        settings = (
            pb_varint(
                42,
                GROUP_HISTORY_VISIBILITY_MASK if visible else 0,
            )
            + pb_varint(43, GROUP_HISTORY_VISIBILITY_MASK)
        )
        body = pb_varint(1, group_id) + pb_message(2, settings)
        await oidb.call(
            client,
            *GROUP_OPTION_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "all"),
        )
        return {}

    async def _group_list(self, client: Any, force: bool = False) -> list[dict[str, Any]]:
        if not force and self._groups is not None and self._fresh(self._groups[0]):
            return self._groups[1]
        body = await oidb.call(
            client, *GROUP_LIST_COMMAND, _group_list_request(),
            reserved=0,
        )
        groups = _parse_groups(body)
        self._groups = (time.monotonic(), groups)
        return groups

    async def _group_info(self, client: Any, group_id: int, force: bool = False) -> dict[str, Any]:
        groups = await self._group_list(client, force)
        for group in groups:
            if int(group.get("group_id", 0)) == int(group_id):
                return group
        if not force:
            groups = await self._group_list(client, True)
            for group in groups:
                if int(group.get("group_id", 0)) == int(group_id):
                    return group
        raise MessageSendError(f"group {group_id} not found")

    async def _member_list(self, client: Any, group_id: int, force: bool = False) -> list[dict[str, Any]]:
        cached = self._members.get(int(group_id))
        if not force and cached is not None and self._fresh(cached[0]):
            return cached[1]
        members: list[dict[str, Any]] = []
        seen: set[tuple[int, str]] = set()
        cookie = b""
        seen_cookies: set[bytes] = set()
        for _ in range(100):
            body = await oidb.call(
                client, *GROUP_MEMBERS_COMMAND, _group_members_request(group_id, cookie),
                reserved=0,
            )
            page, cookie, _count = _parse_members(body, group_id)
            for member in page:
                uin = int(member.get("user_id", 0))
                uid = str(member.get("uid") or "")
                if not uin and not uid:
                    continue
                key = (uin, "" if uin else uid)
                if key not in seen:
                    seen.add(key)
                    members.append(member)
            if not cookie or cookie in seen_cookies:
                break
            seen_cookies.add(cookie)
        self._members[int(group_id)] = (time.monotonic(), members)
        return members

    async def _member_info(self, client: Any, group_id: int, user_id: int, force: bool = False) -> dict[str, Any]:
        members = await self._member_list(client, group_id, force)
        for member in members:
            if int(member.get("user_id", 0)) == int(user_id):
                return member
        if not force:
            members = await self._member_list(client, group_id, True)
            for member in members:
                if int(member.get("user_id", 0)) == int(user_id):
                    return member
        raise MessageSendError(f"group member {user_id} not found in {group_id}")

    async def resolve_uid(self, client: Any, user_id: int) -> str:
        """Resolve a UIN to UID from message/friend/member caches."""

        uid = ""
        if self._uid_lookup is not None:
            try:
                uid = str(self._uid_lookup(int(user_id)) or "")
            except Exception:  # noqa: BLE001 - enrichment is best effort
                uid = ""
        if not uid and self._friends is not None:
            for friend in self._friends[1]:
                if int(friend.get("user_id", 0)) == int(user_id):
                    uid = str(friend.get("uid", "") or "")
                    break
        if not uid:
            if self._friends is None:
                try:
                    await self._friend_data(client)
                except MessageSendError:
                    pass
                if self._friends is not None:
                    for friend in self._friends[1]:
                        if int(friend.get("user_id", 0)) == int(user_id):
                            uid = str(friend.get("uid", "") or "")
                            break
        if not uid:
            for _, members in self._members.values():
                for member in members:
                    if int(member.get("user_id", 0)) == int(user_id):
                        uid = str(member.get("uid", "") or "")
                        if uid:
                            break
                if uid:
                    break
        return uid

    async def _group_at_all_remain(self, client: Any, group_id: int) -> dict[str, Any]:
        uin = int(getattr(client, "uin", 0) or 0)
        if uin <= 0:
            raise MessageSendError("signature account identity is not available")
        body = (
            pb_varint(1, 1)  # sub-command
            + pb_varint(2, 2)  # limit interval type for uin
            + pb_varint(3, 1)  # limit interval type for group
            + pb_varint(4, uin)
            + pb_varint(5, int(group_id))
        )
        response = await oidb.call(client, *GROUP_AT_ALL_COMMAND, body, reserved=0)
        fields = pb_fields(response)
        return {
            "can_at_all": bool(oidb.field_int(fields, 1)),
            "remain_at_all_count_for_uin": oidb.field_int(fields, 2),
            "remain_at_all_count_for_group": oidb.field_int(fields, 3),
        }

    async def _group_notices(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        try:
            count = int(params.get("count") or 50)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("group.notices count must be an integer") from exc
        count = max(1, min(200, count))
        raw_doubt = params.get("doubt")
        if raw_doubt in (None, ""):
            buckets = (False, True)
        elif isinstance(raw_doubt, str):
            buckets = (raw_doubt.strip().lower() in ("1", "true", "yes", "on"),)
        else:
            buckets = (bool(raw_doubt),)

        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for filtered in buckets:
            service = 2 if filtered else 1
            start_seq = 0
            seen_cursors: set[int] = set()
            bucket_added = 0
            for _page in range(max(1, count)):
                if bucket_added >= count:
                    break
                seen_cursors.add(start_seq)
                remaining = count - bucket_added
                body = pb_varint(1, remaining) + pb_varint(2, start_seq)
                response = await oidb.call(
                    client, GROUP_NOTICES_COMMAND[0], service, body, reserved=0,
                )
                fields = pb_fields(response)
                for entry in oidb.all_messages(fields, 1):
                    sequence = oidb.field_int(entry, 1)
                    flag = str(sequence)
                    if flag and flag in seen:
                        continue
                    if flag:
                        seen.add(flag)
                    group = pb_fields(oidb.field_bytes(entry, 4))
                    target = pb_fields(oidb.field_bytes(entry, 5))
                    inviter = pb_fields(oidb.field_bytes(entry, 6))
                    event_type = oidb.field_int(entry, 2)
                    row = {
                        "flag": flag,
                        "seq": flag,
                        "type": _GROUP_NOTICE_TYPES.get(event_type, event_type),
                        "event_type": event_type,
                        "status": oidb.field_int(entry, 3),
                        "group_id": oidb.field_int(group, 1),
                        "group_name": oidb.field_text(group, 2),
                        "user_id_uid": oidb.field_text(target, 1),
                        "nickname": oidb.field_text(target, 2),
                        "inviter_uid": oidb.field_text(inviter, 1),
                        "inviter_nickname": oidb.field_text(inviter, 2),
                        "comment": oidb.field_text(entry, 10),
                        "action_time": str(oidb.field_int(entry, 8)),
                        "doubt": filtered,
                    }
                    trans_info = oidb.field_bytes(entry, 14)
                    if trans_info:
                        row["operate_trans_info_hex"] = trans_info.hex()
                    rows.append(row)
                    bucket_added += 1
                next_seq = oidb.field_int(fields, 2)
                is_end = oidb.field_int(fields, 4)
                if is_end or next_seq <= 0 or next_seq in seen_cursors:
                    break
                start_seq = next_seq
        return {
            "count": len(rows),
            "doubt": any(row["doubt"] for row in rows),
            "notifies": rows,
        }

    async def _group_share_ark(self, client: Any, group_id: int) -> dict[str, Any]:
        body = (
            pb_varint(1, 1)  # reqType
            + pb_varint(2, group_id)
            + pb_varint(5, 1)  # flag
        )
        response = await oidb.call(
            client, *GROUP_SHARE_ARK_COMMAND, body, reserved=1,
        )
        fields = pb_fields(response)
        error = oidb.field_int(fields, 1)
        if error:
            raise MessageSendError(f"group share ark failed: {error}", code=error)
        ark = oidb.field_text(fields, 5)
        if not ark:
            raise MessageSendError("group share ark returned no ark_json")
        try:
            parsed = json.loads(ark)
        except json.JSONDecodeError as exc:
            raise MessageSendError("group share ark is not JSON") from exc
        if not isinstance(parsed, dict):
            raise MessageSendError("group share ark is not a JSON object")
        return {"ark_json": ark}

    async def _group_share_link(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        need_short = params.get(
            "need_short_url", params.get("needShortUrl", True),
        )
        additional = str(params.get("additional_param") or params.get("additionalParam") or "")
        group = (
            pb_varint(1, group_id)
            + (pb_string(3, additional) if additional else b"")
            + pb_varint(4, 1 if need_short else 0)
        )
        body = pb_varint(1, 2) + pb_message(12, group)
        response = await oidb.call(
            client, *GROUP_SHARE_LINK_COMMAND, body, reserved=1,
        )
        root = pb_fields(response)
        group_result = pb_fields(oidb.field_bytes(root, 12))
        url = oidb.field_text(group_result, 1).strip()
        if not url:
            raise MessageSendError("group share link response did not include a URL")
        if "\x00" in url:
            raise MessageSendError("group share link contains a NUL byte")
        return {"url": url}

    async def _group_sign(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        self_uin = int(getattr(client, "uin", 0) or 0)
        if self_uin <= 0:
            raise MessageSendError(
                "signature account identity is not available"
            )
        inner = (
            pb_string(1, str(self_uin))
            + pb_string(2, str(group_id))
            + pb_string(3, "9.0.90")
        )
        await oidb.call(
            client,
            *GROUP_SIGN_COMMAND,
            pb_message(2, inner),
            reserved=0,
        )
        return {"group_id": group_id, "signed": True}

    async def _friend_share_ark(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        user_id = _int_param(params, "user_id")
        phone = str(
            params.get("phone_number") or params.get("phone") or ""
        ).strip() or "-"
        jump_url = (
            "mqqapi://card/show_pslcard?src_type=internal&source=sharecard"
            f"&version=1&uin={user_id}"
        )
        body = (
            pb_varint(1, user_id)
            + pb_string(2, phone)
            + pb_string(3, jump_url)
        )
        response = await oidb.call(
            client, *FRIEND_SHARE_ARK_COMMAND, body, reserved=0,
        )
        ark = oidb.field_text(pb_fields(response), 1)
        if not ark:
            raise MessageSendError("friend share ark returned no ark_msg")
        return {"ark_msg": ark}

    async def _friend_data(
        self, client: Any, force: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        if not force and self._friends is not None and self._fresh(self._friends[0]):
            return self._friends[1], self._friends[2]
        friends_by_uin: dict[int, dict[str, Any]] = {}
        relations_by_uin: dict[int, dict[str, bool | None]] = {}
        categories_by_id: dict[int, dict[str, Any]] = {}
        cookie = b""
        seen_cookies: set[bytes] = set()
        for _ in range(100):
            body = await oidb.call(
                client, *FRIEND_LIST_COMMAND, _friend_list_request(cookie),
                reserved=0,
            )
            page, categories, cookie, is_end = _parse_friend_page(body)
            for friend in page:
                uin = int(friend.get("user_id", 0))
                if uin and uin not in friends_by_uin:
                    friends_by_uin[uin] = friend
                    flags = friend.pop("_sns_flags", None)
                    if isinstance(flags, dict) and flags:
                        relations_by_uin[uin] = flags
            for category in categories:
                categories_by_id[int(category["categoryId"])] = category
            if not cookie or cookie in seen_cookies:
                break
            seen_cookies.add(cookie)
        friends = list(friends_by_uin.values())
        for friend in friends:
            category_id = int(friend.get("category_id", 0))
            category = categories_by_id.setdefault(category_id, {
                "categoryId": category_id,
                "categoryName": "",
                "categoryMbCount": 0,
                "categorySortId": 0,
            })
            category.setdefault("buddyList", []).append(friend)
        categories = sorted(categories_by_id.values(), key=lambda item: int(item.get("categorySortId", 0)))
        for category in categories:
            category.setdefault("buddyList", [])
        self._friends = (time.monotonic(), friends, categories)
        self._friend_relations = relations_by_uin
        return friends, categories

    @staticmethod
    def _balanced_json_object(raw: bytes) -> str:
        start = raw.find(b"{")
        if start < 0:
            return ""
        depth = 0
        quoted = False
        escaped = False
        end = -1
        for index in range(start, len(raw)):
            byte = raw[index]
            if quoted:
                if escaped:
                    escaped = False
                elif byte == 0x5C:
                    escaped = True
                elif byte == 0x22:
                    quoted = False
            elif byte == 0x22:
                quoted = True
            elif byte == 0x7B:
                depth += 1
            elif byte == 0x7D:
                depth -= 1
                if depth == 0:
                    end = index + 1
                    break
        if end <= start:
            return ""
        return raw[start:end].decode("utf-8", "replace")

    async def _friend_unidirectional(
        self,
        client: Any,
    ) -> dict[str, Any]:
        self_uin = int(getattr(client, "uin", 0) or 0)
        if self_uin <= 0:
            raise MessageSendError(
                "signature account identity is not available"
            )
        request = {
            "uint64_uin": str(self_uin),
            "uint64_top": 0,
            "uint32_req_num": 99,
            "bytes_cookies": "",
        }
        payload = (
            pb_varint(2, 0)
            + pb_bytes(
                3,
                json.dumps(
                    request, separators=(",", ":"), ensure_ascii=False
                ).encode("utf-8"),
            )
        )
        response = await client.call(
            UNIDIRECTIONAL_FRIENDS_COMMAND,
            payload,
            encrypt_type="d2",
        )
        if response.ret_code != 0:
            raise MessageSendError(
                "unidirectional friend list transport rejected: "
                f"{response.extra or response.ret_code}",
                code=response.ret_code,
            )
        raw = getattr(response, "payload", b"") or b""
        if isinstance(raw, str):
            raw = raw.encode("latin-1", "replace")
        raw = bytes(raw)
        fields = None
        try:
            fields = pb_fields(raw)
        except Exception:  # noqa: BLE001 - malformed native envelope falls back
            fields = None
        json_text = ""
        if fields is not None:
            error_code = oidb.field_int(fields, 3)
            if error_code:
                wording = oidb.field_text(fields, 5)
                raise MessageSendError(
                    f"unidirectional friend list failed: "
                    f"{error_code} {wording}".strip(),
                    code=error_code,
                )
            encoded = oidb.field_bytes(fields, 4)
            if encoded:
                json_text = encoded.decode("utf-8", "replace")

        parsed: Any = None
        candidates = [json_text] if json_text else []
        fallback = self._balanced_json_object(raw)
        if fallback and fallback not in candidates:
            candidates.append(fallback)
        for candidate in candidates:
            try:
                value = json.loads(candidate)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                parsed = value
                break
        if parsed is None:
            raise MessageSendError(
                "unidirectional friend list has no complete JSON body"
            )
        if not isinstance(parsed.get("rpt_block_list"), list):
            raise MessageSendError(
                "unidirectional friend list is missing rpt_block_list"
            )
        status = parsed.get("ActionStatus")
        if status is not None and status != "OK":
            raise MessageSendError(
                "unidirectional friend list failed: "
                f"{status} {parsed.get('ErrorInfo', '')}".strip()
            )

        def _decode_field(value: Any) -> str:
            if not isinstance(value, str) or not value:
                return ""
            try:
                return base64.b64decode(value).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - malformed base64 field
                return ""

        rows: list[dict[str, Any]] = []
        for block in parsed["rpt_block_list"]:
            if not isinstance(block, dict):
                raise MessageSendError(
                    "unidirectional friend row is not an object"
                )
            raw_uin = block.get("uint64_uin")
            try:
                uin = int(raw_uin)
            except (TypeError, ValueError):
                uin = raw_uin
            if isinstance(uin, int) and not (
                -(2**53 - 1) <= uin <= 2**53 - 1
            ):
                uin = raw_uin
            try:
                age = int(block.get("uint32_age") or 0)
            except (TypeError, ValueError):
                age = 0
            rows.append({
                "uin": uin,
                "uid": str(block.get("str_uid") or ""),
                "nick_name": _decode_field(block.get("bytes_nick")),
                "age": age,
                "source": _decode_field(block.get("bytes_source")),
            })
        return {"friends": rows}

    async def _user_status(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        user_id = _int_param(params, "user_id")
        uid = await self.resolve_uid(client, user_id)
        if uid:
            # 0xFE1_2 is an either-UIN-or-UID command.  UIN-form was rejected
            # by the 3.2.36 account with "[oidb] one of uid/openid is invalid";
            # the UID-form body (reserved=0) is accepted.
            body = pb_string(1, uid) + pb_message(3, pb_varint(1, 27372))
            reserved = 0
        else:
            body = (
                pb_varint(1, user_id)
                + pb_message(3, pb_varint(1, 27372))
            )
            reserved = 1
        response = await oidb.call(
            client,
            *STRANGER_STATUS_COMMAND,
            body,
            reserved=reserved,
        )
        root = pb_fields(response)
        data = pb_fields(oidb.field_bytes(root, 1))
        properties = pb_fields(oidb.field_bytes(data, 2))
        raw: int | None = None
        for entry in oidb.all_messages(properties, 1):
            if oidb.field_int(entry, 1) == 27372:
                if 2 in entry:
                    raw = oidb.field_int(entry, 2)
                break
        if raw is None:
            raise MessageSendError(
                "No status property exists for this user"
            )
        status, ext_status = _unpack_status(raw)
        return {"status": status, "ext_status": ext_status}

    async def _set_qq_profile(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        self_uin = int(getattr(client, "uin", 0) or 0)
        if self_uin <= 0:
            raise MessageSendError(
                "signature account identity is not available"
            )
        nickname = params.get("nickname")
        note = params.get("personal_note")
        if note is None:
            note = params.get("long_nick")
        raw_sex = params.get("sex")
        if nickname is None and note is None and raw_sex is None:
            raise MessageSendError(
                "set_qq_profile requires nickname, personal_note or sex"
            )
        body = pb_varint(1, self_uin)
        result: dict[str, Any] = {"ok": True}
        if nickname is not None:
            nickname = str(nickname)
            if not nickname.strip():
                raise MessageSendError(
                    "set_qq_profile nickname must not be empty"
                )
            body += pb_message(
                2,
                pb_varint(1, 20002) + pb_string(2, nickname),
            )
            result["nickname"] = nickname
        if note is not None:
            note = str(note)
            body += pb_message(
                2,
                pb_varint(1, 102) + pb_string(2, note),
            )
            result["personal_note"] = note
        if raw_sex is not None:
            try:
                sex = int(raw_sex)
            except (TypeError, ValueError) as exc:
                raise MessageSendError(
                    "set_qq_profile sex must be 0, 1 or 2"
                ) from exc
            if sex not in (0, 1, 2):
                raise MessageSendError(
                    "set_qq_profile sex must be 0, 1 or 2"
                )
            body += pb_message(
                3,
                pb_varint(1, 20009) + pb_varint(2, sex),
            )
            result["sex"] = sex
        await oidb.call(
            client, *PROFILE_WRITE_COMMAND, body, reserved=0,
        )
        return result

    async def _set_qq_avatar(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        self_uin = int(getattr(client, "uin", 0) or 0)
        if self_uin <= 0:
            raise MessageSendError(
                "signature account identity is not available"
            )
        file_path = str(
            params.get("file_path")
            or params.get("file")
            or params.get("path")
            or ""
        ).strip()
        if not file_path:
            raise MessageSendError(
                "set_qq_avatar requires a local image path"
            )
        await self.avatar_uploader.upload_self_avatar(
            client,
            uin=self_uin,
            file_path=file_path,
            sign=self._auto_signature_policy(client, "non-linux"),
        )
        return {"ok": True, "file_path": file_path, "result": 0}

    async def _set_self_longnick(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        self_uin = int(getattr(client, "uin", 0) or 0)
        if self_uin <= 0:
            raise MessageSendError(
                "signature account identity is not available"
            )
        if "longNick" in params:
            value = params.get("longNick")
        else:
            value = params.get("long_nick")
        if value is None:
            raise MessageSendError(
                "set_self_longnick requires longNick or long_nick"
            )
        value = str(value)
        body = (
            pb_varint(1, self_uin)
            + pb_message(
                2,
                pb_varint(1, 102) + pb_string(2, value),
            )
        )
        await oidb.call(
            client, *PROFILE_WRITE_COMMAND, body, reserved=0,
        )
        return {"ok": True, "long_nick": value}

    def _uin_for_uid(self, client: Any, uid: str) -> int:
        if not uid:
            return 0
        self_uid = str(getattr(client, "uid", "") or "").strip()
        if self_uid and uid == self_uid:
            return int(getattr(client, "uin", 0) or 0)
        if self._friends is not None:
            for friend in self._friends[1]:
                if str(friend.get("uid") or "") == uid:
                    return int(friend.get("user_id", 0) or 0)
        for _, members in self._members.values():
            for member in members:
                if str(member.get("uid") or "") == uid:
                    return int(member.get("user_id", 0) or 0)
        for uin, (_, row) in self._strangers.items():
            if str(row.get("uid") or "") == uid:
                return int(uin)
        return 0

    def _profile_like_user(
        self,
        client: Any,
        entry: Mapping[str, Any],
    ) -> dict[str, Any]:
        uid = oidb.field_text(entry, 1)
        if not uid:
            raise MessageSendError(
                "get_profile_like user entry has no uid"
            )
        return {
            "uid": uid,
            "uin": self._uin_for_uid(client, uid),
            "src": oidb.field_int(entry, 2),
            "latestTime": oidb.field_int(entry, 3),
            "count": oidb.field_int(entry, 4),
            "giftCount": oidb.field_int(entry, 5),
            "customId": oidb.field_int(entry, 6),
            "lastCharged": oidb.field_int(entry, 8),
            "bAvailableCnt": oidb.field_int(entry, 21),
            "bTodayVotedCnt": oidb.field_int(entry, 22),
            "nick": oidb.field_text(entry, 101),
            "gender": oidb.field_int(entry, 102),
            "age": oidb.field_int(entry, 103),
            "isFriend": bool(oidb.field_int(entry, 104)),
            "isvip": bool(oidb.field_int(entry, 105)),
            "isSvip": bool(oidb.field_int(entry, 106)),
        }

    async def _get_profile_like(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        self_uin = int(getattr(client, "uin", 0) or 0)
        raw_user_id = params.get("user_id", 0)
        if raw_user_id in (None, ""):
            user_id = 0
        else:
            try:
                user_id = int(raw_user_id)
            except (TypeError, ValueError) as exc:
                raise MessageSendError("user_id must be an integer") from exc
            if user_id < 0:
                raise MessageSendError("user_id must not be negative")
        self_query = user_id == 0 or (self_uin > 0 and user_id == self_uin)
        if self_query:
            target_uid = str(getattr(client, "uid", "") or "").strip()
            service = PROFILE_LIKE_SELF_SERVICE
            if not target_uid:
                raise MessageSendError(
                    "get_profile_like self UID is not available"
                )
        else:
            target_uid = await self.resolve_uid(client, user_id)
            service = PROFILE_LIKE_USER_SERVICE
            if not target_uid:
                raise MessageSendError(
                    f"get_profile_like target {user_id} has no usable UID"
                )
        start = _optional_uint32_param(params, "start")
        if start is None:
            start = 0
        limit = _optional_uint32_param(params, "count")
        if limit is None:
            limit = 10
        body = (
            pb_string(1, target_uid)
            + pb_varint(2, 1)
            + pb_varint(3, 1)
            + pb_varint(4, 0)
            + pb_varint(101, 1)
            + pb_varint(102, start)
            + pb_varint(103, limit)
        )
        response = await oidb.call(
            client,
            PROFILE_LIKE_COMMAND,
            service,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "all"),
        )
        root = pb_fields(response)
        infos = oidb.all_messages(root, 1)
        if not infos:
            raise MessageSendError(
                "get_profile_like response has no userLikeInfos"
            )
        info = infos[0]
        favorite = pb_fields(oidb.field_bytes(info, 3))
        vote = pb_fields(oidb.field_bytes(info, 4))
        return {
            "uid": oidb.field_text(info, 1),
            "time": oidb.field_int(info, 2),
            "favoriteInfo": {
                "total_count": oidb.field_int(favorite, 1),
                "last_time": oidb.field_int(favorite, 2),
                "today_count": oidb.field_int(favorite, 3),
                "userInfos": [
                    self._profile_like_user(client, entry)
                    for entry in oidb.all_messages(favorite, 4)
                ],
            },
            "voteInfo": {
                "total_count": oidb.field_int(vote, 1),
                "new_count": oidb.field_int(vote, 2),
                "new_nearby_count": oidb.field_int(vote, 3),
                "last_visit_time": oidb.field_int(vote, 4),
                "userInfos": [
                    self._profile_like_user(client, entry)
                    for entry in oidb.all_messages(vote, 5)
                ],
            },
        }

    async def _friend_like(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        user_id = _int_param(params, "user_id")
        raw_count = params.get("times")
        if raw_count in (None, ""):
            raw_count = params.get("count", 1)
        if raw_count in (None, ""):
            raw_count = 1
        try:
            count = int(raw_count)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("friend.like times must be an integer") from exc
        count = max(1, min(20, count))
        uid = await self.resolve_uid(client, user_id)
        if not uid:
            raise MessageSendError(
                f"friend.like target {user_id} UID is unknown"
            )
        body = (
            pb_string(11, uid)
            + pb_varint(12, 71)
            + pb_varint(13, count)
        )
        await oidb.call(
            client, *FRIEND_LIKE_COMMAND, body, reserved=0,
        )
        return {}

    async def _friend_info(self, client: Any, user_id: int, force: bool = False) -> dict[str, Any]:
        cached = self._strangers.get(int(user_id))
        if not force and cached is not None and self._fresh(cached[0]):
            return cached[1]
        uid = ""
        if self._uid_lookup is not None:
            try:
                uid = str(self._uid_lookup(int(user_id)) or "")
            except Exception:  # noqa: BLE001 - UID enrichment is optional
                uid = ""
        if not uid and self._friends is not None:
            for friend in self._friends[1]:
                if int(friend.get("user_id", 0)) == int(user_id):
                    uid = str(friend.get("uid", "") or "")
                    break
        if not uid:
            # A UIN lookup needs a UID in this QQ version.  Resolve it from the
            # friend list (loaded once here) or from any complete member list
            # that is already cached.
            if self._friends is None:
                try:
                    await self._friend_data(client)
                except MessageSendError:
                    pass
                if self._friends is not None:
                    for friend in self._friends[1]:
                        if int(friend.get("user_id", 0)) == int(user_id):
                            uid = str(friend.get("uid", "") or "")
                            break
        if not uid:
            for _, members in self._members.values():
                for member in members:
                    if int(member.get("user_id", 0)) == int(user_id):
                        uid = str(member.get("uid", "") or "")
                        if uid:
                            break
                if uid:
                    break
        body: bytes | None = None
        failures: list[Exception] = []
        if uid:
            try:
                body = await oidb.call(
                    client, *STRANGER_INFO_COMMAND, _stranger_info_uid_request(uid),
                    reserved=0,
                )
            except MessageSendError as exc:
                failures.append(exc)
        if body is None:
            try:
                body = await oidb.call(
                    client, *STRANGER_INFO_COMMAND, _stranger_info_request(user_id),
                    reserved=1,
                )
            except MessageSendError as exc:
                failures.append(exc)
        if body is None:
            if failures:
                raise failures[-1]
            raise MessageSendError(f"QQ returned no profile for {user_id}")
        row = _parse_stranger(body, user_id)
        if uid:
            row["uid"] = uid
        self._strangers[int(user_id)] = (time.monotonic(), row)
        return row

    async def _friend_requests(self, client: Any) -> dict[str, Any]:
        self_uid = str(getattr(client, "uid", "") or "")
        if not self_uid:
            raise MessageSendError("friend request lookup needs the current UID")
        body = (
            pb_varint(1, 1)  # version
            + pb_varint(3, 6)  # type
            + pb_string(4, self_uid)
            + pb_varint(5, 0)  # start index
            + pb_varint(6, 80)  # request count
            + pb_varint(8, 2)  # get flag
            + pb_varint(9, 0)  # start time
            + pb_varint(12, 1)  # need common friend
            + pb_varint(22, 1)
        )
        response = await oidb.call(
            client, *FRIEND_REQUESTS_COMMAND, body, reserved=0,
        )
        root = pb_fields(response)
        result = oidb.field_int(root, 2)
        if result:
            raise MessageSendError(f"friend request lookup failed: {result}", code=result)
        success = pb_fields(oidb.field_bytes(root, 3))
        if not success:
            raise MessageSendError("friend request lookup returned no success payload")

        # The "all" list carries UIDs and decision state. Use it only to enrich
        # the pending (undecided) rows, which have UINs but no UID.
        all_by_time: dict[int, dict[int, Any]] = {}
        for raw in oidb.all_bytes(success, 7):
            entry = pb_fields(raw)
            stamp = oidb.field_int(entry, 4)
            if stamp:
                all_by_time[stamp] = entry

        requests: list[dict[str, Any]] = []
        for raw in oidb.all_bytes(success, 4):
            entry = pb_fields(raw)
            friend_uin = oidb.field_int(entry, 2)
            request_time = oidb.field_int(entry, 9)
            wording = [
                text.decode("utf-8", "replace")
                for text in oidb.all_bytes(entry, 11)
                if text
            ]
            matched = all_by_time.get(request_time, {})
            friend_uid = oidb.field_text(matched, 2) if matched else ""
            request_type = oidb.field_int(entry, 5)
            source = oidb.field_text(entry, 13)
            friend_uin_text = str(friend_uin) if friend_uin else ""
            row = {
                "flag": str(request_time),
                "seq": str(oidb.field_int(entry, 3)),
                "user_id": int(friend_uin),
                "req_time": str(request_time),
                "user_id_uid": friend_uid,
                "nick_name": "",
                "message": "\n".join(wording),
                "source": source,
                "decided": False,
                "agreed": False,
                "initiator": bool(oidb.field_int(matched, 20)) if matched else False,
                "doubt": False,
                "req_type": request_type,
                "friendUin": friend_uin_text,
                "friendUid": friend_uid,
                "friendNick": "",
                "extWords": "\n".join(wording),
                "addSource": source,
                "isDecide": False,
                "isAgreed": False,
                "isInitiator": bool(oidb.field_int(matched, 20)) if matched else False,
                "isDoubt": False,
                "reqType": request_type,
                "reqSubType": oidb.field_int(entry, 8),
                "sourceId": oidb.field_int(entry, 7),
                "groupCode": str(oidb.field_int(entry, 14)),
                "raw": {
                    "uin": oidb.field_int(entry, 1),
                    "friendUin": friend_uin,
                    "flag": oidb.field_int(entry, 3),
                    "requestType": request_type,
                    "time": request_time,
                    "wording": wording,
                    "addSource": source,
                    "groupCode": oidb.field_int(entry, 14),
                },
            }
            requests.append(row)
        return {"count": len(requests), "requests": requests}

    async def _profile_by_uid(self, client: Any, uid: str) -> dict[str, Any]:
        body = await oidb.call(
            client, *STRANGER_INFO_COMMAND, _stranger_info_uid_request(uid),
            reserved=0,
        )
        return _parse_stranger(body, 0)

    async def _friend_requests_doubt(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        try:
            count = int(params.get("count") or 20)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("friend.requests.doubt count must be an integer") from exc
        count = max(1, min(200, count))
        body = (
            pb_varint(1, 1)
            + pb_message(2, pb_varint(1, count) + pb_string(2, ""))
        )
        response = await oidb.call(
            client, *DOUBT_REQUESTS_COMMAND, body, reserved=1,
        )
        root = pb_fields(response)
        payload = pb_fields(oidb.field_bytes(root, 2))
        requests: list[dict[str, Any]] = []
        for raw in oidb.all_bytes(payload, 1):
            entry = pb_fields(raw)
            ident_field = pb_first(entry, 1)
            uid = ""
            uin = 0
            if ident_field is not None:
                if isinstance(ident_field.value, (bytes, bytearray)):
                    uid = bytes(ident_field.value).decode("utf-8", "replace")
                else:
                    uin = int(ident_field.value)
            request_time = oidb.field_int(entry, 8)
            nick = oidb.field_text(entry, 2)
            message = oidb.field_text(entry, 5)
            source = oidb.field_text(entry, 6)
            reason = oidb.field_text(entry, 7)
            group_code = oidb.field_int(entry, 9)
            if uid and not uin:
                try:
                    profile = await self._profile_by_uid(client, uid)
                except MessageSendError:
                    profile = {}
                if profile.get("uin"):
                    uin = int(profile["uin"])
                if not nick:
                    nick = str(profile.get("nickname") or "")
            requests.append({
                "uid": uid,
                "friendUin": str(uin) if uin else "",
                "reqTime": request_time,
                "nick": nick,
                "msg": message,
                "source": source,
                "reason": reason,
                "groupCode": str(group_code),
                "age": oidb.field_int(entry, 3),
                "sex": oidb.field_int(entry, 4),
                "commFriendNum": oidb.field_int(entry, 10),
                "raw": {
                    "uid": uid,
                    "uin": uin,
                    "nick": nick,
                    "msg": message,
                    "source": source,
                    "reason": reason,
                    "reqTime": request_time,
                    "groupCode": group_code,
                },
            })
        return {"count": len(requests), "requests": requests}

    async def _friend_approve(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        approve = _bool_param(params, "approve", True)
        wanted_uid = str(params.get("user_id_uid") or "").strip()
        wanted_flag = str(params.get("flag") or "").strip()
        if wanted_flag.startswith("friend:"):
            wanted_uid = wanted_uid or wanted_flag[len("friend:"):]
            wanted_flag = ""
        raw_user = params.get("user_id")
        wanted_uin = 0
        if raw_user not in (None, ""):
            try:
                wanted_uin = int(raw_user)
            except (TypeError, ValueError) as exc:
                raise MessageSendError("user_id must be an integer") from exc
            if wanted_uin <= 0:
                raise MessageSendError("user_id must be positive")
        if not (wanted_uid or wanted_flag or wanted_uin):
            raise MessageSendError(
                "friend.approve requires flag, user_id or user_id_uid"
            )
        pending = await self._friend_requests(client)
        row: dict[str, Any] | None = None
        for item in pending.get("requests", []):
            if not isinstance(item, dict):
                continue
            row_uid = str(
                item.get("user_id_uid") or item.get("friendUid") or ""
            ).strip()
            row_flag = str(
                item.get("flag") or item.get("req_time") or ""
            ).strip()
            try:
                row_uin = int(item.get("user_id") or 0)
            except (TypeError, ValueError):
                row_uin = 0
            if (
                (wanted_uid and row_uid == wanted_uid)
                or (wanted_flag and row_flag == wanted_flag)
                or (wanted_uin and row_uin == wanted_uin)
            ):
                row = item
                break
        if row is None:
            raise MessageSendError(
                "no pending friend request matches the supplied flag/user_id"
            )
        try:
            row_uin = int(row.get("user_id") or row.get("friendUin") or 0)
        except (TypeError, ValueError):
            row_uin = 0
        target_uid = str(
            row.get("user_id_uid") or row.get("friendUid") or wanted_uid
        ).strip()
        if not target_uid and row_uin:
            target_uid = await self.resolve_uid(client, row_uin)
        if not target_uid and wanted_uin:
            target_uid = await self.resolve_uid(client, wanted_uin)
        if not target_uid:
            raise MessageSendError(
                "the matched friend request has no applicant UID"
            )
        body = pb_varint(1, 3 if approve else 5) + pb_string(2, target_uid)
        await oidb.call(
            client,
            *FRIEND_APPROVE_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "none"),
        )
        remark = str(params.get("remark") or "").strip()
        if approve and remark:
            friend_uin = row_uin or wanted_uin
            await self._set_friend_remark(
                client, target_uid, remark, target_uin=friend_uin
            )
        friend_uin = row_uin or wanted_uin
        return {
            "friendUid": target_uid,
            "friendUin": str(friend_uin) if friend_uin else "",
            "reqTime": str(
                row.get("req_time") or row.get("flag") or wanted_flag or ""
            ),
            "accept": approve,
            "friendNick": str(
                row.get("friendNick") or row.get("nick_name") or ""
            ),
            "remark": remark if approve else "",
        }

    async def _friend_approve_doubt(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        approve = _bool_param(params, "approve", True)
        wanted_uid = str(params.get("user_id_uid") or "").strip()
        wanted_flag = str(params.get("flag") or "").strip()
        if wanted_flag.startswith("friend:"):
            wanted_uid = wanted_uid or wanted_flag[len("friend:"):]
            wanted_flag = ""
        raw_user = params.get("user_id")
        wanted_uin = 0
        if raw_user not in (None, ""):
            try:
                wanted_uin = int(raw_user)
            except (TypeError, ValueError) as exc:
                raise MessageSendError("user_id must be an integer") from exc
            if wanted_uin <= 0:
                raise MessageSendError("user_id must be positive")
        if not (wanted_uid or wanted_flag or wanted_uin):
            raise MessageSendError(
                "friend.approve.doubt requires flag, user_id or user_id_uid"
            )
        listing = await self._friend_requests_doubt(client, {"count": 200})
        row: dict[str, Any] | None = None
        for item in listing.get("requests", []):
            if not isinstance(item, dict):
                continue
            row_uid = str(item.get("uid") or "").strip()
            row_req = str(item.get("reqTime") or "").strip()
            row_uin = str(item.get("friendUin") or "").strip()
            if (
                (wanted_uid and row_uid == wanted_uid)
                or (wanted_flag and wanted_flag in {row_uid, row_req})
                or (wanted_uin and row_uin == str(wanted_uin))
            ):
                row = item
                break
        if row is None:
            raise MessageSendError(
                "no filtered friend request matches the supplied flag/user_id"
            )
        row_uid = str(row.get("uid") or "").strip()
        try:
            row_uin = int(row.get("friendUin") or 0)
        except (TypeError, ValueError):
            row_uin = 0
        target_uid = row_uid or wanted_uid
        if not target_uid and (wanted_uin or row_uin):
            target_uid = await self.resolve_uid(
                client, wanted_uin or row_uin
            )
        if not target_uid:
            raise MessageSendError(
                "the filtered friend request has no applicant UID"
            )
        if approve:
            self_uid = str(getattr(client, "uid", "") or "").strip()
            if not self_uid:
                raise MessageSendError(
                    "friend.approve.doubt needs the current account UID"
                )
            body = (
                pb_string(1, self_uid)
                + pb_string(2, target_uid)
                + pb_varint(3, 0)
                + pb_string(4, "")
            )
            command = FRIEND_DOUBT_APPROVE_COMMAND
            reserved = 0
        else:
            body = pb_varint(1, 3) + pb_message(
                3, pb_string(1, target_uid)
            )
            command = FRIEND_DOUBT_REJECT_COMMAND
            reserved = 1
        await oidb.call(
            client,
            *command,
            body,
            reserved=reserved,
            sign=self._auto_signature_policy(client, "none"),
        )
        friend_uin = row_uin or wanted_uin
        return {
            "friendUid": target_uid,
            "friendUin": str(friend_uin) if friend_uin else "",
            "reqTime": str(row.get("reqTime") or wanted_flag or ""),
            "accept": approve,
            "nick": str(row.get("nick") or ""),
        }

    async def _set_friend_remark(
        self,
        client: Any,
        uid: str,
        remark: str,
        *,
        target_uin: int = 0,
    ) -> None:
        body = (
            pb_message(
                1,
                pb_message(1, pb_string(7, uid)) + pb_string(2, remark),
            )
            + pb_varint(2, 0)
        )
        response = await oidb.call(
            client,
            *FRIEND_REMARK_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "none"),
        )
        self._check_friend_remark_result(
            response, uid, remark, target_uin=target_uin
        )

    async def _clear_friend_remark(
        self, client: Any, uid: str
    ) -> None:
        body = pb_message(1, pb_string(7, uid))
        response = await oidb.call(
            client,
            *FRIEND_REMARK_CLEAR_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "none"),
        )
        fields = pb_fields(response)
        if 3 in fields:
            error = pb_fields(oidb.field_bytes(fields, 3))
            code = oidb.field_int(error, 2)
            message = oidb.field_text(error, 3)
            raise MessageSendError(
                f"friend remark clear rejected: {message or code or 'error'}",
                code=code,
            )

    @staticmethod
    def _check_friend_remark_result(
        body: bytes,
        uid: str,
        remark: str,
        *,
        target_uin: int = 0,
    ) -> None:
        fields = pb_fields(body)
        if 3 in fields:
            error = pb_fields(oidb.field_bytes(fields, 3))
            code = oidb.field_int(error, 2)
            message = oidb.field_text(error, 3)
            raise MessageSendError(
                f"friend remark rejected: {message or code or 'error'}",
                code=code,
            )
        result = pb_fields(oidb.field_bytes(fields, 1))
        if not result:
            raise MessageSendError(
                "friend remark response carried no confirmation"
            )
        target = pb_fields(oidb.field_bytes(result, 1))
        returned_uid = oidb.field_text(target, 7)
        if returned_uid != uid:
            raise MessageSendError(
                "friend remark response target UID did not match"
            )
        returned_uin = oidb.field_int(target, 3)
        if target_uin and returned_uin and returned_uin != target_uin:
            raise MessageSendError(
                "friend remark response target UIN did not match"
            )
        if oidb.field_text(result, 2) != remark:
            raise MessageSendError(
                "friend remark response did not confirm the requested value"
            )

    async def _friend_remark(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        user_id = _int_param(params, "user_id")
        uid = await self.resolve_uid(client, user_id)
        if not uid:
            try:
                await self._friend_data(client, force=True)
            except MessageSendError:
                pass
            uid = await self.resolve_uid(client, user_id)
        if not uid:
            raise MessageSendError(f"friend {user_id} has no usable UID")
        remark = str(params.get("remark") or "")
        if remark:
            await self._set_friend_remark(
                client, uid, remark, target_uin=user_id
            )
        else:
            await self._clear_friend_remark(client, uid)
        return {}

    async def _friend_delete(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        user_id = _int_param(params, "user_id")
        uid = await self.resolve_uid(client, user_id)
        if not uid:
            try:
                await self._friend_data(client, force=True)
            except MessageSendError:
                pass
            uid = await self.resolve_uid(client, user_id)
        if not uid:
            raise MessageSendError(
                f"friend {user_id} has no usable UID for deletion"
            )
        block = _bool_param(params, "block", False)
        discriminator = (
            pb_varint(1, 130)
            + pb_varint(2, 109)
            + pb_message(
                3,
                pb_varint(1, 8) + pb_varint(2, 8) + pb_varint(3, 50),
            )
        )
        target = (
            pb_string(1, uid)
            + pb_message(2, discriminator)
            + pb_varint(3, 1 if block else 0)
            + pb_varint(4, 1)
        )
        await oidb.call(
            client,
            *FRIEND_DELETE_COMMAND,
            pb_message(1, target),
            reserved=0,
            sign=self._auto_signature_policy(client, "none"),
        )
        self._friends = None
        return {
            "user_id": user_id,
            "uid": uid,
            "removed": True,
            "blocked": block,
            "via": "oidb-0x126b_0",
        }

    async def _group_request_operate(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        try:
            seq = int(str(params.get("seq") or "").strip())
        except (TypeError, ValueError) as exc:
            raise MessageSendError(
                "group.request.operate requires a numeric seq"
            ) from exc
        if seq <= 0:
            raise MessageSendError("group.request.operate seq must be positive")
        raw_action = str(params.get("action") or "agree").strip().lower()
        if raw_action in ("agree", "approve"):
            action, accept = "agree", 1
        elif raw_action in ("refuse", "reject"):
            action, accept = "refuse", 2
        elif raw_action == "ignore":
            raise MessageSendError(
                "group.request.operate ignore is not supported by the signature transport"
            )
        else:
            raise MessageSendError(
                "group.request.operate action must be agree or refuse"
            )
        raw_doubt = params.get("doubt")
        lookup = {"doubt": raw_doubt} if raw_doubt not in (None, "") else {}
        notices = await self._group_notices(client, lookup)
        row = next(
            (
                item
                for item in notices.get("notifies", [])
                if str(item.get("seq") or item.get("flag") or "") == str(seq)
            ),
            None,
        )
        if row is None and lookup:
            notices = await self._group_notices(client, {})
            row = next(
                (
                    item
                    for item in notices.get("notifies", [])
                    if str(item.get("seq") or item.get("flag") or "")
                    == str(seq)
                ),
                None,
            )
        if row is None:
            raise MessageSendError(
                f"group request seq {seq} was not found in group.notices"
            )
        group_id = int(row.get("group_id") or 0)
        if group_id <= 0:
            try:
                group_id = int(params.get("group_code") or 0)
            except (TypeError, ValueError):
                group_id = 0
        if group_id <= 0:
            raise MessageSendError(
                "group.request.operate could not determine the group id"
            )
        event_type = int(row.get("event_type") or 0)
        if event_type <= 0:
            raise MessageSendError(
                "group.request.operate could not determine the request type"
            )
        filtered = bool(row.get("doubt"))
        raw_postscript = params.get("postscript", params.get("reason", ""))
        message = str(raw_postscript or "")
        if not message.strip():
            message = " "
        inner = (
            pb_varint(1, seq)
            + pb_varint(2, event_type)
            + pb_varint(3, group_id)
            + pb_string(4, message)
        )
        trans_hex = str(row.get("operate_trans_info_hex") or "")
        if trans_hex:
            try:
                trans_info = bytes.fromhex(trans_hex)
            except ValueError:
                trans_info = b""
            if trans_info:
                inner += pb_bytes(7, trans_info)
        body = pb_varint(1, accept) + pb_message(2, inner)
        service = 2 if filtered else 1
        await oidb.call(
            client,
            GROUP_REQUEST_OPERATE_COMMAND,
            service,
            body,
            reserved=1,
            sign=self._auto_signature_policy(client, "all"),
        )
        return {
            "seq": str(seq),
            "action": action,
            "operate_type": accept,
            "group_id": group_id,
            "doubt": filtered,
        }

    async def _message_reactions(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        raw_group = params.get("group_id")
        if raw_group in (None, "", 0, "0"):
            if params.get("user_id") not in (None, "", 0, "0"):
                raise MessageSendError(
                    "signature transport supports only group message reactions"
                )
            raise MessageSendError(
                "message.reactions requires group_id and message_seq"
            )
        group_id = _int_param(params, "group_id")
        raw_sequence = params.get("message_seq", params.get("msg_seq"))
        try:
            sequence = int(raw_sequence) if raw_sequence not in (None, "") else 0
        except (TypeError, ValueError) as exc:
            raise MessageSendError(
                "message.reactions message_seq must be an integer"
            ) from exc
        if sequence <= 0:
            raise MessageSendError(
                "message.reactions requires a positive message_seq"
            )
        emoji = str(
            params.get("emoji_id") or params.get("emojiId") or ""
        ).strip() or "128077"
        raw_type = params.get("emoji_type", params.get("emojiType"))
        if raw_type in (None, ""):
            emoji_type = 2 if len(emoji) > 3 else 1
        else:
            try:
                emoji_type = int(raw_type)
            except (TypeError, ValueError) as exc:
                raise MessageSendError(
                    "message.reactions emoji_type must be an integer"
                ) from exc
            if emoji_type < 0:
                raise MessageSendError(
                    "message.reactions emoji_type must not be negative"
                )
        raw_count = params.get("count")
        if raw_count in (None, ""):
            count = 20
        else:
            try:
                count = int(raw_count)
            except (TypeError, ValueError) as exc:
                raise MessageSendError(
                    "message.reactions count must be an integer"
                ) from exc
            if count < 1 or count > 100:
                raise MessageSendError(
                    "message.reactions count must be between 1 and 100"
                )
        cookie = str(params.get("cookie") or "")
        body = (
            pb_varint(2, group_id)
            + pb_varint(3, sequence)
            + pb_varint(4, emoji_type)
            + pb_string(5, emoji)
            + pb_string(6, cookie)
            + pb_varint(8, count)
        )
        response = await oidb.call(
            client, *GROUP_REACTION_LIST_COMMAND, body, reserved=0,
        )
        root = pb_fields(response)
        users: list[dict[str, str]] = []
        for row in oidb.all_messages(root, 1):
            uin = oidb.field_int(row, 1)
            if uin <= 0:
                continue
            users.append({
                "tiny_id": str(uin),
                "nickname": oidb.field_text(row, 2),
                "head_url": oidb.field_text(row, 3),
            })
        cookie = oidb.field_text(root, 2)
        is_last_page = (
            bool(oidb.field_int(root, 3)) if 3 in root else not cookie
        )
        return {
            "users": users,
            "cookie": cookie,
            "is_last_page": is_last_page,
            "is_first_page": bool(oidb.field_int(root, 4)),
        }

    async def _message_emoji_like(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        raw_group = params.get("group_id")
        if raw_group in (None, "", 0, "0"):
            if params.get("user_id") not in (None, "", 0, "0"):
                raise MessageSendError(
                    "signature transport does not support private message reactions"
                )
            raise MessageSendError(
                "message.emoji_like requires group_id and message_seq"
            )
        group_id = _int_param(params, "group_id")
        message_seq = _int_param(params, "message_seq")
        emoji = str(params.get("emoji_id") or "").strip()
        if not emoji:
            raise MessageSendError("message.emoji_like requires emoji_id")
        raw_set = params.get("set")
        is_set = raw_set is None or raw_set is True or (
            isinstance(raw_set, str) and raw_set.strip().lower() == "true"
        )
        body = (
            pb_varint(2, group_id)
            + pb_varint(3, message_seq)
            + pb_string(4, emoji)
            + pb_varint(5, 2 if len(emoji) > 3 else 1)
            + pb_varint(6, 0)
            + pb_varint(7, 0)
        )
        # The reference signs 0x9082 on Linux/Windows and does not on macOS;
        # QSICK's signature profiles are Linux/Windows only.
        await oidb.call(
            client,
            GROUP_REACTION_COMMAND,
            1 if is_set else 2,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "all"),
        )
        return {
            "message_id": str(params.get("message_id") or ""),
            "emoji_id": emoji,
            "set": is_set,
            "chat_type": "group",
        }

    async def _poke_send(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        target = _int_param(params, "user_id")
        raw_group = params.get("group_id")
        group_id = (
            _int_param(params, "group_id")
            if raw_group not in (None, "", 0, "0")
            else 0
        )
        body_prefix = pb_varint(1, target)
        if group_id:
            body_prefix += pb_varint(2, group_id)
        else:
            body_prefix += pb_varint(5, target)
        variants = (
            (body_prefix, 1),
            (body_prefix + pb_varint(6, 0), 1),
            (body_prefix, 0),
            (body_prefix + pb_varint(6, 0), 0),
        )
        sign = self._auto_signature_policy(client, "none")
        last_error: MessageSendError | None = None
        for body, reserved in variants:
            try:
                await oidb.call(
                    client,
                    *POKE_COMMAND,
                    body,
                    reserved=reserved,
                    sign=sign,
                )
                return {
                    "user_id": target,
                    "group_id": group_id,
                    "is_group": bool(group_id),
                }
            except MessageSendError as exc:
                last_error = exc
                code = getattr(exc, "code", None)
                text = str(exc).lower()
                if (
                    code != 145
                    and "145" not in text
                    and "parse failed" not in text
                    and "解析失败" not in text
                ):
                    raise
        raise last_error or MessageSendError("poke was not accepted")

    async def _group_file_list(
        self,
        client: Any,
        params: Mapping[str, Any],
        *,
        flat: bool = False,
    ) -> dict[str, Any]:
        """List one group folder via OIDB 0x6D8_1.

        The flat ``get_group_files`` spelling is the internal helper called by
        the upload/folder actions and historically carries folder entries in
        ``files`` with ``is_folder=True``.  The dotted OneBot/Milky spellings
        return a clean ``files``/``folders`` split.
        """

        group_id = _int_param(params, "group_id")
        folder_raw = params.get("folder_id")
        if folder_raw in (None, ""):
            folder_raw = params.get("parent_folder_id")
        if folder_raw in (None, ""):
            folder_raw = params.get("folder")
        folder = str(folder_raw).strip() if folder_raw not in (None, "") else "/"
        if not folder:
            folder = "/"

        raw_start = params.get("start_index")
        try:
            start_index = int(raw_start) if raw_start not in (None, "") else 0
        except (TypeError, ValueError) as exc:
            raise MessageSendError("start_index must be an integer") from exc
        if start_index < 0:
            raise MessageSendError("start_index must be >= 0")

        raw_count = params.get("file_count")
        if raw_count in (None, ""):
            raw_count = params.get("count")
        if raw_count in (None, ""):
            raw_count = 50
        try:
            file_count = int(raw_count)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("file_count must be an integer") from exc
        if file_count <= 0 or file_count > 200:
            raise MessageSendError("file_count must be 1..200")

        body = build_group_file_list_request(
            group_id,
            folder,
            start_index=start_index,
            file_count=file_count,
        )
        response = await oidb.call(
            client, *GROUP_FILE_LIST_COMMAND, body, reserved=1,
        )
        listing = parse_group_file_list_response(
            response, group_id=group_id, folder_id=folder,
        )
        return {
            "group_id": group_id,
            "folder_id": folder,
            "files": listing["items"] if flat else listing["files"],
            "folders": listing["folders"],
            "all_file_count": listing["all_file_count"],
            "next_index": listing["next_index"],
            "is_end": listing["is_end"],
        }

    async def _group_folder_create(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        raw_name = params.get("folder_name")
        if raw_name in (None, ""):
            raw_name = params.get("name")
        name = str(raw_name).strip() if raw_name not in (None, "") else ""
        if not name:
            raise MessageSendError("group folder create requires folder_name")
        parent_raw = params.get("parent_folder_id")
        if parent_raw in (None, ""):
            parent_raw = params.get("folder_id", "/")
        parent = str(parent_raw).strip() if parent_raw not in (None, "") else "/"
        if not parent:
            parent = "/"
        body = build_group_folder_create_request(
            group_id, name, parent_folder_id=parent,
        )
        response = await oidb.call(
            client, *GROUP_FOLDER_CREATE_COMMAND, body, reserved=1,
        )
        parse_group_folder_create_response(response)
        return {
            "group_id": group_id,
            "folder_name": name,
        }

    async def _group_folder_delete(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        folder_raw = params.get("folder_id")
        for key in ("folder", "folder_name", "id"):
            if folder_raw not in (None, ""):
                break
            folder_raw = params.get(key)
        folder_id = str(folder_raw).strip() if folder_raw not in (None, "") else ""
        if not folder_id:
            raise MessageSendError("delete_group_file_folder requires folder_id")
        body = build_group_folder_delete_request(group_id, folder_id)
        response = await oidb.call(
            client, *GROUP_FOLDER_DELETE_COMMAND, body, reserved=1,
        )
        parse_group_folder_delete_response(response)
        return {"group_id": group_id, "folder_id": folder_id}

    async def _group_folder_rename(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        folder_raw = params.get("folder_id")
        if folder_raw in (None, ""):
            folder_raw = params.get("folder")
        if folder_raw in (None, ""):
            folder_raw = params.get("id")
        folder_id = str(folder_raw).strip() if folder_raw not in (None, "") else ""
        if not folder_id:
            raise MessageSendError("rename_group_file_folder requires folder_id")
        raw_name = params.get("new_name")
        for key in ("new_folder_name", "folder_name", "name"):
            if raw_name not in (None, ""):
                break
            raw_name = params.get(key)
        name = str(raw_name).strip() if raw_name not in (None, "") else ""
        if not name:
            raise MessageSendError("rename_group_file_folder requires new_name")
        body = build_group_folder_rename_request(group_id, folder_id, name)
        response = await oidb.call(
            client, *GROUP_FOLDER_RENAME_COMMAND, body, reserved=1,
        )
        parse_group_folder_rename_response(response)
        return {
            "group_id": group_id,
            "folder_id": folder_id,
            "folder_name": name,
        }

    async def _group_file_system_info(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        count_response = await oidb.call(
            client,
            *GROUP_FILE_COUNT_COMMAND,
            build_group_file_count_request(group_id),
            reserved=0,
        )
        counts = parse_group_file_count_response(count_response)
        space_response = await oidb.call(
            client,
            *GROUP_FILE_SPACE_COMMAND,
            build_group_file_space_request(group_id),
            reserved=0,
        )
        spaces = parse_group_file_space_response(space_response)
        return {
            "group_id": group_id,
            "file_count": counts["file_count"],
            "limit_count": counts["limit_count"],
            "used_space": spaces["used_space"],
            "total_space": spaces["total_space"],
        }

    async def _group_file_trans(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        file_id = str(params.get("file_id") or "").strip()
        if not file_id:
            raise MessageSendError("trans_group_file requires file_id")
        response = await oidb.call(
            client,
            *GROUP_FILE_TRANS_COMMAND,
            build_group_file_trans_request(group_id, file_id),
            reserved=0,
        )
        result = parse_group_file_trans_response(response)
        return {
            "group_id": group_id,
            "file_id": file_id,
            "ok": True,
            "save_bus_id": result["save_bus_id"],
            "save_file_path": result["save_file_path"],
        }

    @staticmethod
    def _group_file_bus_id(params: Mapping[str, Any]) -> int:
        raw = params.get("bus_id")
        if raw in (None, ""):
            raw = params.get("busid")
        if raw in (None, ""):
            raw = DEFAULT_GROUP_FILE_BUS_ID
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("bus_id must be an integer") from exc
        if value <= 0:
            raise MessageSendError("bus_id must be positive")
        return value

    async def _group_file_delete(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        file_id = str(params.get("file_id") or "").strip()
        if not file_id:
            raise MessageSendError("delete_group_file requires file_id")
        parent_raw = params.get("parent_folder_id")
        if parent_raw in (None, ""):
            parent_raw = params.get("folder_id")
        if parent_raw in (None, ""):
            parent_raw = params.get("current_parent_directory")
        parent = str(parent_raw).strip() if parent_raw not in (None, "") else ""
        body = build_group_file_delete_request(
            group_id,
            file_id,
            bus_id=self._group_file_bus_id(params),
            parent_folder_id=parent,
        )
        response = await oidb.call(
            client, *GROUP_FILE_DELETE_COMMAND, body, reserved=1,
        )
        parse_group_file_delete_response(response)
        return {
            "group_id": group_id,
            "file_id": file_id,
            "ok": True,
            "via": "oidb",
        }

    async def _group_file_rename(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        file_id = str(params.get("file_id") or "").strip()
        if not file_id:
            raise MessageSendError("rename_group_file requires file_id")
        raw_name = params.get("file_name")
        for key in ("new_name", "name", "new_file_name"):
            if raw_name not in (None, ""):
                break
            raw_name = params.get(key)
        name = str(raw_name).strip() if raw_name not in (None, "") else ""
        if not name:
            raise MessageSendError("rename_group_file requires file_name")
        parent_raw = params.get("parent_folder_id")
        for key in ("folder_id", "current_parent_directory", "parent_directory", "folder"):
            if parent_raw not in (None, ""):
                break
            parent_raw = params.get(key)
        parent = str(parent_raw).strip() if parent_raw not in (None, "") else "/"
        if not parent:
            parent = "/"
        body = build_group_file_rename_request(
            group_id,
            file_id,
            name,
            parent_folder_id=parent,
            bus_id=self._group_file_bus_id(params),
        )
        response = await oidb.call(
            client, *GROUP_FILE_RENAME_COMMAND, body, reserved=1,
        )
        parse_group_file_rename_response(response)
        return {
            "group_id": group_id,
            "file_id": file_id,
            "file_name": name,
            "ok": True,
            "via": "oidb",
        }

    async def _group_file_move(
        self,
        client: Any,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        file_id = str(params.get("file_id") or "").strip()
        if not file_id:
            raise MessageSendError("move_group_file requires file_id")
        source_raw = params.get("folder_id")
        for key in (
            "current_parent_directory",
            "parent_directory",
            "from_folder",
            "parent_folder_id",
        ):
            if source_raw not in (None, ""):
                break
            source_raw = params.get(key)
        target_raw = params.get("target_folder_id")
        for key in (
            "target_parent_directory",
            "target_directory",
            "to_folder",
        ):
            if target_raw not in (None, ""):
                break
            target_raw = params.get(key)
        source = str(source_raw).strip() if source_raw not in (None, "") else "/"
        target = str(target_raw).strip() if target_raw not in (None, "") else "/"
        source = source or "/"
        target = target or "/"
        body = build_group_file_move_request(
            group_id,
            file_id,
            parent_folder_id=source,
            target_folder_id=target,
            bus_id=self._group_file_bus_id(params),
        )
        response = await oidb.call(
            client, *GROUP_FILE_MOVE_COMMAND, body, reserved=1,
        )
        parse_group_file_move_response(response)
        return {
            "group_id": group_id,
            "file_id": file_id,
            "from_folder": source,
            "to_folder": target,
            "ok": True,
            "via": "oidb",
        }

    async def _group_file_download_url(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        file_id = str(params.get("file_id") or "").strip()
        if not file_id:
            raise MessageSendError("group file download requires file_id")
        inner = (
            pb_varint(1, group_id)
            + pb_varint(2, 7)
            + pb_varint(3, 102)
            + pb_string(4, file_id)
        )
        thumbnail = params.get("thumbnail")
        if isinstance(thumbnail, str):
            thumbnail = thumbnail.strip().lower() in ("1", "true", "yes")
        if thumbnail:
            inner += pb_varint(5, 1)
        if params.get("url_type") not in (None, ""):
            inner += pb_varint(6, int(params["url_type"]))
        preview = params.get("preview")
        if isinstance(preview, str):
            preview = preview.strip().lower() in ("1", "true", "yes")
        if preview:
            inner += pb_varint(7, 1)
        if params.get("src") not in (None, ""):
            inner += pb_varint(8, int(params["src"]))
        response = await oidb.call(
            client, *GROUP_FILE_URL_COMMAND, pb_message(3, inner), reserved=1,
        )
        outer = pb_fields(response)
        result = pb_fields(oidb.field_bytes(outer, 3))
        code = oidb.field_int(result, 1)
        if code:
            raise MessageSendError(
                f"group file download failed: {oidb.field_text(result, 2) or code}",
                code=code,
            )
        host = (
            oidb.field_text(result, 13)
            or oidb.field_text(result, 5)
            or oidb.field_text(result, 4)
        )
        path = oidb.field_bytes(result, 6)
        if not host or not path:
            raise MessageSendError("group file download returned no URL")
        save_name = oidb.field_text(result, 11)
        name = str(params.get("file_name") or save_name or file_id)
        url = f"https://{host}/ftn_handler/{path.hex().upper()}/?fname={quote(name, safe='')}"
        return {
            "group_id": group_id,
            "file_id": file_id,
            "url": url,
            "file_name": save_name,
            "host": host,
            "md5": oidb.field_bytes(result, 9).hex(),
            "sha1": oidb.field_bytes(result, 7).hex(),
        }

    async def _upload_group_file(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        group_id = _int_param(params, "group_id")
        if group_id <= 0:
            raise MessageSendError("upload_group_file requires a positive group_id")
        file_path = str(
            params.get("file_path")
            or params.get("path")
            or params.get("file")
            or ""
        ).strip()
        if not file_path:
            raise MessageSendError("upload_group_file requires a local file path")
        file_name = str(params.get("name") or params.get("file_name") or "").strip()
        folder = str(
            params.get("folder_id")
            or params.get("parent_folder_id")
            or params.get("folder")
            or "/"
        ).strip() or "/"
        sender_uin = int(getattr(client, "uin", 0) or 0)
        if sender_uin <= 0:
            raise MessageSendError("upload_group_file needs the current account UIN")

        result = await self.file_uploader.upload_group_file(
            client,
            sender_uin=sender_uin,
            group_id=group_id,
            file_path=file_path,
            file_name=file_name,
            folder_id=folder,
            sign_upload=self._auto_signature_policy(client, "none"),
            sign_publish=self._auto_signature_policy(client, "all"),
            sign_http=self._auto_signature_policy(client, "non-linux"),
        )
        return {
            **result,
            "chat_type": "group",
            "ok": True,
            "file_id_pending": False,
            "msg_id": "",
            "note": "",
        }

    async def _private_file_download_url(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        _int_param(params, "user_id")
        file_id = str(params.get("file_id") or "").strip()
        if not file_id:
            raise MessageSendError("private file download requires file_id")
        self_uid = str(getattr(client, "uid", "") or "")
        if not self_uid:
            raise MessageSendError("private file download needs the current UID")
        file_hash = str(params.get("file_hash") or params.get("file_md5") or "").strip()
        inner = (
            pb_string(10, self_uid)
            + pb_string(20, file_id)
            + pb_varint(30, 2)
            + pb_string(60, file_hash)
            + pb_varint(601, 0)
        )
        body = (
            pb_varint(1, 1200)
            + pb_varint(2, 1)
            + pb_message(14, inner)
            + pb_varint(101, 3)
            + pb_varint(102, 103)
            + pb_varint(200, 1)
            + pb_bytes(99999, b"\xc0\x85\x2c\x01")
        )
        response = await oidb.call(
            client, *PRIVATE_FILE_URL_COMMAND, body, reserved=0,
        )
        outer = pb_fields(response)
        biz = pb_fields(oidb.field_bytes(outer, 14))
        state = oidb.field_text(biz, 20)
        result = pb_fields(oidb.field_bytes(biz, 30))
        server = oidb.field_text(result, 20)
        port = oidb.field_int(result, 40)
        raw_url = oidb.field_text(result, 50)
        if re.match(r"^https?://[^\s/]+", raw_url, re.IGNORECASE):
            joiner = "&" if "?" in raw_url else "?"
            url = (
                raw_url
                if re.search(r"(?:^|[?&])isthumb=", raw_url)
                else f"{raw_url}{joiner}isthumb=0"
            )
            via = "absolute"
        elif server and port and raw_url:
            url = f"http://{server}:{port}{raw_url[8:]}&isthumb=0"
            via = "napcat-expression"
        else:
            raise MessageSendError(
                f"private file download returned no URL ({state or 'no state'})"
            )
        return {
            "user_id": _int_param(params, "user_id"),
            "file_id": file_id,
            "url": url,
            "via": via,
            "state": state,
        }

    async def _flash_metadata(
        self, client: Any, file_set_id: str,
    ) -> list[dict[str, Any]]:
        meta_inner = (
            pb_string(1, "")
            + pb_varint(2, 1)
            + pb_varint(3, 18)
            + pb_string(4, "")
            + pb_message(5, pb_varint(1, 0))
            + pb_message(6, pb_varint(1, 0) + pb_varint(2, 0))
        )
        meta_request = (
            pb_string(1, file_set_id)
            + pb_message(2, meta_inner)
            + pb_varint(3, 7)
            + pb_varint(4, 1)
        )
        metadata = await oidb.call(
            client, *FLASH_FILE_META_COMMAND, meta_request, reserved=0,
        )
        meta_root = pb_fields(metadata)
        entry = pb_fields(oidb.field_bytes(meta_root, 1))
        files: list[dict[str, Any]] = []
        for raw in oidb.all_bytes(entry, 3):
            info = pb_fields(raw)
            main = pb_fields(oidb.field_bytes(info, 14))
            display_name = oidb.field_text(info, 8) or oidb.field_text(info, 9)
            files.append({
                "fileset_uuid": oidb.field_text(info, 1) or file_set_id,
                "file_uuid": oidb.field_text(info, 2),
                "index": oidb.field_int(info, 6),
                "file_name": display_name,
                "orig_name": oidb.field_text(info, 9),
                "file_size": oidb.field_int(info, 11),
                "file_id": oidb.field_text(main, 1),
            })
        if not files:
            raise MessageSendError(f"flash fileset {file_set_id} has no files")
        return files

    async def _flash_list(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        file_set_id = str(
            params.get("file_set_id") or params.get("fileset_id") or params.get("id") or ""
        ).strip()
        if not file_set_id:
            raise MessageSendError("flash.list requires file_set_id")
        files = await self._flash_metadata(client, file_set_id)
        return {
            "file_set_id": file_set_id,
            "files": [
                {
                    "name": item["file_name"],
                    "size": item["file_size"],
                    "file_id": item["file_id"],
                    "folder_id": "",
                }
                for item in files
            ],
            "count": len(files),
        }

    @staticmethod
    def _flash_fileset_id(params: Mapping[str, Any], op: str) -> str:
        fileset_id = str(
            params.get("fileset_id")
            or params.get("file_set_id")
            or params.get("id")
            or ""
        ).strip()
        if not fileset_id:
            raise MessageSendError(f"{op} requires fileset_id")
        return fileset_id

    async def _flash_delete(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        fileset_id = self._flash_fileset_id(params, "flash.delete")
        body = (
            pb_string(1, fileset_id)
            + pb_string(2, "")
            + pb_varint(3, 7)
        )
        await oidb.call(
            client,
            *FLASH_FILE_DELETE_COMMAND,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "all"),
        )
        return {}

    async def _flash_rename(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        fileset_id = self._flash_fileset_id(params, "flash.rename")
        name = params.get("new_name")
        if name is None:
            name = params.get("name")
        if name is None or str(name) == "":
            raise MessageSendError("flash.rename requires new_name")
        name = str(name)
        body = (
            pb_string(1, fileset_id)
            + pb_message(
                2,
                pb_string(1, name) + pb_string(2, name),
            )
            + pb_message(3, pb_varint(1, 0))
        )
        await oidb.call(
            client,
            *FLASH_FILE_RENAME_COMMAND,
            body,
            reserved=1,
            sign=self._auto_signature_policy(client, "all"),
        )
        return {}

    async def _flash_file_url(
        self, client: Any, params: Mapping[str, Any],
    ) -> dict[str, Any]:
        file_set_id = str(
            params.get("file_set_id") or params.get("fileset_id") or params.get("id") or ""
        ).strip()
        if not file_set_id:
            raise MessageSendError("flash.file_url requires file_set_id")
        files = await self._flash_metadata(client, file_set_id)

        raw_index = params.get("file_index")
        wanted_name = str(params.get("file_name") or "").strip()
        target: dict[str, Any] | None = None
        target_index = -1
        if raw_index not in (None, "") or wanted_name:
            wanted_index: int | None = None
            if raw_index not in (None, ""):
                try:
                    wanted_index = int(raw_index)
                except (TypeError, ValueError) as exc:
                    raise MessageSendError("flash file_index must be an integer") from exc
            for position, info in enumerate(files):
                if wanted_name and (
                    info["file_name"] == wanted_name or info["orig_name"] == wanted_name
                ):
                    target = info
                    target_index = position
                    break
                if wanted_index is not None and position == wanted_index:
                    target = info
                    target_index = position
                    break
            if target is None:
                raise MessageSendError(
                    f"No file in flash set {file_set_id} matches the requested file"
                )
        elif len(files) == 1:
            target = files[0]
            target_index = 0
        else:
            raise MessageSendError(
                f"flash set {file_set_id} holds {len(files)} files; specify file_name or file_index"
            )
        if not target.get("file_id"):
            raise MessageSendError("flash file metadata has no main file id")

        file_uuid = str(target["file_uuid"])
        fileset_uuid = str(target["fileset_uuid"])
        file_name = str(target["file_name"])
        main_file_id = str(target["file_id"])
        head = (
            pb_message(1, pb_varint(1, 300) + pb_varint(2, 200))
            + pb_message(
                2,
                pb_varint(101, 2)
                + pb_varint(102, 4)
                + pb_varint(103, 22)
                + pb_varint(200, 5),
            )
            + pb_message(3, pb_varint(1, 1))
        )
        file_info = (
            pb_varint(1, 0)
            + pb_string(4, file_name)
            + pb_message(
                5,
                pb_varint(1, 0)
                + pb_varint(2, 0)
                + pb_varint(3, 0)
                + pb_varint(4, 0),
            )
            + pb_varint(6, 0)
            + pb_varint(7, 0)
            + pb_varint(8, 0)
            + pb_varint(9, 0)
        )
        wrapper = (
            pb_message(1, file_info)
            + pb_string(2, main_file_id)
            + pb_varint(3, 0)
            + pb_varint(4, 0)
            + pb_varint(5, 0)
            + pb_varint(6, 0)
        )
        param = (
            pb_varint(1, 4294967294)
            + pb_varint(3, 4294967295)
            + pb_varint(5, 111)
            + pb_message(6, pb_varint(1, 3403722988))
        )
        payload2 = (
            pb_message(2, param)
            + pb_message(4, pb_varint(1, 0))
            + pb_message(
                10,
                pb_string(1, fileset_uuid)
                + pb_string(2, file_uuid)
                + pb_varint(3, 26)
                + pb_string(4, file_uuid),
            )
        )
        payload = (
            pb_message(1, wrapper)
            + pb_message(2, payload2)
            + pb_varint(3, 0)
        )
        request = pb_message(1, head) + pb_message(3, payload)
        response = await oidb.call(
            client, *FLASH_FILE_DOWNLOAD_COMMAND, request, reserved=1,
        )
        root = pb_fields(response)
        raw_body = oidb.field_bytes(root, 3)
        text = raw_body.decode("latin-1", "ignore")
        host = re.search(r"multimedia\.qfile\.qq\.com", text)
        path = re.search(r"/download\?appid=14901[\x20-\x7e]*", text)
        rkey = re.search(r"rkey=([A-Za-z0-9_-]+)", text)
        if not host or not path:
            raise MessageSendError("flash download response did not include a URL")
        url = f"https://multimedia.qfile.qq.com{path.group(0)}"
        if rkey and "rkey=" not in path.group(0):
            url += "&" + rkey.group(0)
        return {
            "file_set_id": file_set_id,
            "file_name": file_name,
            "file_index": target_index,
            "url": url,
        }

    async def _peer_pins(self, client: Any) -> dict[str, Any]:
        body = await oidb.call(
            client, *PEER_PINS_COMMAND, b"", reserved=0,
        )
        fields = pb_fields(body)
        friends: list[str] = []
        for raw in oidb.all_bytes(fields, 1):
            uid = oidb.field_text(pb_fields(raw), 1)
            if uid and uid not in friends:
                friends.append(uid)
        groups: list[int] = []
        for raw in oidb.all_bytes(fields, 3):
            group_id = oidb.field_int(pb_fields(raw), 1)
            if group_id and group_id not in groups:
                groups.append(group_id)
        return {"friends": friends, "groups": groups}

    async def _set_peer_pin(
        self, client: Any, params: Mapping[str, Any]
    ) -> dict[str, Any]:
        if not isinstance(params, Mapping):
            raise MessageSendError("peer.pin parameters must be an object")
        scene = str(
            params.get("message_scene", params.get("scene")) or ""
        ).strip().lower()
        if not scene:
            has_user = params.get("user_id") not in (None, "")
            has_group = params.get("group_id") not in (None, "")
            if has_user and not has_group:
                scene = "friend"
            elif has_group and not has_user:
                scene = "group"
        if scene not in ("friend", "group"):
            raise MessageSendError(
                "peer.pin message_scene must be friend or group"
            )
        raw_peer = params.get("peer_id")
        if raw_peer in (None, ""):
            raw_peer = (
                params.get("user_id")
                if scene == "friend"
                else params.get("group_id")
            )
        try:
            peer_id = int(raw_peer or 0)
        except (TypeError, ValueError) as exc:
            raise MessageSendError("peer.pin peer_id must be an integer") from exc
        if peer_id <= 0:
            raise MessageSendError("peer.pin peer_id must be positive")
        raw_timestamp = params.get("timestamp")
        if raw_timestamp in (None, ""):
            timestamp = self.clock.now_int()
        else:
            try:
                timestamp = int(raw_timestamp)
            except (TypeError, ValueError) as exc:
                raise MessageSendError(
                    "peer.pin timestamp must be an integer"
                ) from exc
            if timestamp < 0 or timestamp > 0xFFFFFFFF:
                raise MessageSendError(
                    "peer.pin timestamp must be an unsigned 32-bit integer"
                )
        if "is_pinned" in params:
            pinned = _bool_param(params, "is_pinned", True)
        else:
            pinned = _bool_param(params, "pinned", True)

        item = pb_varint(
            1,
            PEER_PIN_GROUP_TYPE if scene == "group" else PEER_PIN_FRIEND_TYPE,
        )
        if pinned:
            item += pb_bytes(2, int(timestamp).to_bytes(4, "big"))
        else:
            # Acidify's reference sends an explicit empty bytes value when
            # clearing a pin.
            item += pb_bytes(2, b"")
        if scene == "friend":
            uid = await self.resolve_uid(client, peer_id)
            if not uid:
                raise MessageSendError(
                    f"peer.pin has no UID mapping for friend {peer_id}"
                )
            target = pb_string(1, uid) + pb_message(400, item)
            service = PEER_PIN_FRIEND_SERVICE
            domain = 1
        else:
            target = pb_varint(2, peer_id) + pb_message(400, item)
            service = PEER_PIN_GROUP_SERVICE
            domain = 11
        body = (
            pb_varint(1, 0)
            + pb_message(2, target)
            + pb_varint(3, domain)
        )
        await oidb.call(
            client,
            PEER_PIN_COMMAND,
            service,
            body,
            reserved=0,
            sign=self._auto_signature_policy(client, "none"),
        )
        return {
            "message_scene": scene,
            "peer_id": peer_id,
            "is_pinned": pinned,
            "ok": True,
        }


def _bool_param(
    params: Mapping[str, Any], name: str, default: bool = False
) -> bool:
    value = params.get(name, default)
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


def _int_param(params: Mapping[str, Any], name: str) -> int:
    try:
        value = int(params.get(name) or 0)
    except (TypeError, ValueError) as exc:
        raise MessageSendError(f"{name} must be an integer") from exc
    if value <= 0:
        raise MessageSendError(f"{name} must be positive")
    return value


def _optional_uint32_param(
    params: Mapping[str, Any], name: str
) -> int | None:
    raw = params.get(name)
    if raw in (None, ""):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise MessageSendError(f"{name} must be an integer") from exc
    if value < 0 or value > 0xFFFFFFFF:
        raise MessageSendError(f"{name} must be an unsigned 32-bit integer")
    return value


def _group_member_invite_policy(privilege_flag: int) -> str:
    bits = privilege_flag & GROUP_MEMBER_INVITE_MASK
    if bits & 0x04000000:
        return "disabled"
    if bits & 0x02000000:
        return "no_approval_under_100"
    if bits & 0x00100000:
        return "no_approval"
    return "require_approval"


def _group_history_visibility(group_flag_ext4: int) -> bool:
    return (
        group_flag_ext4 == 1
        or (group_flag_ext4 & GROUP_HISTORY_VISIBILITY_MASK) != 0
    )


def _group_invite_policy_value(raw: Any) -> str:
    if isinstance(raw, Mapping):
        for key in ("policy", "mode", "type", "value"):
            if key in raw:
                raw = raw[key]
                break
        else:
            raise MessageSendError(
                "set_group_member_invite_policy requires a valid policy"
            )
    if raw is None:
        raise MessageSendError(
            "set_group_member_invite_policy requires policy"
        )
    policy = str(raw).strip().lower()
    if policy not in GROUP_MEMBER_INVITE_BITS:
        raise MessageSendError(
            "set_group_member_invite_policy policy must be one of "
            "disabled, require_approval, no_approval, no_approval_under_100"
        )
    return policy


__all__ = ["Directory"]
