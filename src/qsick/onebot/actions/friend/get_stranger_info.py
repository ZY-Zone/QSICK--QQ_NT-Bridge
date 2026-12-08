"""获取陌生人信息."""

from __future__ import annotations

from typing import Any

from qsick.onebot import models
from qsick.protocol import pb
from qsick.onebot.actions.base import (
    Action,
    ActionError,
    call,
    public_entity_data,
    chat,
    forward_node_json,
    media_info,
    member_json,
    message_json,
    message_json_payload,
    message_to_elements,
    send_message,
)
from qsick.protocol import elements as E


_PROFILE_KEYS = (101, 102, 103, 104, 105, 107, 20002, 20003, 20004, 20006,
                 20009, 20011, 20016, 20020, 20021, 20026, 20031, 20037, 27394)


def _text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


async def _full_profile(ctx: Any, user_id: int) -> dict[str, Any]:
    """Fetch the extra stranger fields Lagrange gets from OIDB 0xFE1_2."""
    body = pb.message({
        1: pb.varint_field(1, int(user_id)),
        3: b"".join(pb.message_field(3, pb.message({1: pb.varint_field(1, key)}))
                    for key in _PROFILE_KEYS),
    })
    try:
        result = await call(ctx, "oidb.call", {
            "command": 0xFE1, "sub_command": 2, "body_hex": body.hex(), "reserved": 1,
        }, "stranger profile")
    except Exception:  # noqa: BLE001 - the basic profile remains usable
        return {}
    if not isinstance(result, dict) or int(result.get("error_code") or 0):
        return {}
    try:
        answer = pb.decode(bytes.fromhex(str(result.get("body_hex") or "")))
        outer = pb.decode((answer.get(1) or [b""])[0])
        props = pb.decode((outer.get(2) or [b""])[0])
    except Exception:  # noqa: BLE001
        return {}
    numbers: dict[int, int] = {}
    for raw in props.get(1) or []:
        try:
            item = pb.decode(raw)
            numbers[int(pb.as_text((item.get(1) or [0])[0]))] = int((item.get(2) or [0])[0])
        except Exception:  # noqa: BLE001
            continue
    strings: dict[int, str] = {}
    for raw in props.get(2) or []:
        try:
            item = pb.decode(raw)
            strings[int(pb.as_text((item.get(1) or [0])[0]))] = _text((item.get(2) or [b""])[0])
        except Exception:  # noqa: BLE001
            continue
    out: dict[str, Any] = {}
    for key, target in ((102, "bio"), (103, "remark"), (20003, "country"),
                        (20004, "city"), (20021, "school"), (27394, "qid"),
                        (20002, "nickname")):
        if strings.get(key):
            out[target] = strings[key]
    if numbers.get(105):
        out["level"] = numbers[105]
    if 20037 in numbers:
        out["age"] = numbers[20037]
    if numbers.get(20009) in (1, 2):
        out["sex"] = "male" if numbers[20009] == 1 else "female"
    return out


async def _friend_category(ctx: Any, user_id: int) -> dict[str, Any]:
    """Return the native category for one friend, or an empty mapping."""
    try:
        data = await call(ctx, "friend.categories", {}, "friend categories")
    except Exception:  # noqa: BLE001 - category is optional metadata
        return {}
    categories = data if isinstance(data, list) else data.get("categories", [])
    if not isinstance(categories, list):
        return {}
    for category in categories:
        if not isinstance(category, dict):
            continue
        for friend in category.get("buddyList") or []:
            if not isinstance(friend, dict):
                continue
            if int(friend.get("uin", friend.get("user_id", 0)) or 0) != int(user_id):
                continue
            out: dict[str, Any] = {}
            if category.get("categoryId") is not None:
                out["category_id"] = int(category["categoryId"])
            if isinstance(category.get("categoryName"), str):
                out["category_name"] = category["categoryName"]
            return out
    return {}


async def _handle(ctx: Any, user_id: int, no_cache: bool = False,
                  include_category: bool = False, full_profile: bool = False,
                  **_: Any) -> dict[str, Any]:
    data = await call(ctx, "friend.info", {"user_id": user_id, "no_cache": no_cache}, "get stranger info")
    out = {
        **public_entity_data(data),
        "user_id": int(data.get("uin", data.get("user_id", user_id))),
        "nickname": data.get("nickname", ""),
        "sex": data.get("sex", "unknown"),
        "age": data.get("age", 0),
    }
    if full_profile:
        out.update(await _full_profile(ctx, int(user_id)))
    if include_category:
        out.update(await _friend_category(ctx, int(user_id)))
    # `friend.info` exposes the profile's long nickname as `long_nick`; OneBot and
    # Milky call the same fact `bio` / `personal_note`. Keeping it only under the
    # internal name made `get_user_profile.bio` look present but always empty.
    long_nick = data.get("long_nick")
    if long_nick not in (None, ""):
        out.setdefault("bio", str(long_nick))
        out.setdefault("personal_note", str(long_nick))
    return out


class GetStrangerInfoAction(Action):
    async def run(self, ctx: Any, **params: Any) -> Any:
        return await _handle(ctx, **params)
