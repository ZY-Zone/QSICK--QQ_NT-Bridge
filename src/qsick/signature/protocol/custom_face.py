"""Custom-face (收藏表情) operations for the signature transport.

``modify_custom_face`` uses OIDB 0x902E_1 with opType=3.  The field layout
follows the captured 9.9.26-44343 schema; fetching the list uses the separate
Faceroam.OpReq custom service.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from . import oidb
from .errors import MessageSendError
from .proto import pb_fields, pb_message, pb_string, pb_varint

MODIFY_CUSTOM_FACE_COMMAND = (0x902E, 1)
FACEROAM_SERVICE = "Faceroam.OpReq"
_MD5_HEX = re.compile(r"^[0-9a-fA-F]{32}$")


def _face_platform_info(client: Any) -> tuple[str, str]:
    profile = getattr(client, "profile", None)
    os_version = str(getattr(profile, "os_version", "") or "")
    qq_version = str(getattr(profile, "qq_version", "") or "")
    return os_version, qq_version


async def modify_custom_face(
    client: Any, params: Mapping[str, Any]
) -> dict[str, Any]:
    """Change the remark of one saved custom face."""

    if not isinstance(params, Mapping):
        raise MessageSendError("modify_custom_face parameters must be an object")
    raw_emoji_id = params.get("emoji_id")
    try:
        emoji_id = int(raw_emoji_id)
    except (TypeError, ValueError) as exc:
        raise MessageSendError(
            "modify_custom_face requires an integer emoji_id"
        ) from exc
    if emoji_id < 0 or emoji_id > 0x7FFFFFFF:
        raise MessageSendError("modify_custom_face emoji_id is out of range")
    res_id = str(params.get("res_id") or "").strip()
    if not res_id:
        raise MessageSendError("modify_custom_face requires res_id")
    md5 = str(params.get("md5") or "").strip()
    if not _MD5_HEX.match(md5):
        raise MessageSendError(
            "modify_custom_face md5 must be 32 hexadecimal digits"
        )
    if "desc" not in params or params.get("desc") is None:
        raise MessageSendError(
            "modify_custom_face requires desc (an empty string clears it)"
        )
    desc = str(params.get("desc"))
    os_version, _qq_version = _face_platform_info(client)

    emoji = pb_string(1, res_id) + pb_string(2, md5.upper())
    entry = pb_message(1, emoji) + pb_string(2, desc)
    body = (
        pb_varint(1, 1)
        + pb_string(2, os_version)
        + pb_varint(3, 3)
        + pb_message(5, entry)
        + pb_varint(12, 1)
    )
    response = await oidb.call(
        client,
        *MODIFY_CUSTOM_FACE_COMMAND,
        body,
        reserved=0,
    )
    root = pb_fields(response)
    ret_code = oidb.field_int(root, 1)
    if ret_code != 0:
        detail = oidb.field_text(root, 2) or str(ret_code)
        raise MessageSendError(
            f"modify custom face error: {detail}",
            code=ret_code,
        )
    return {
        "emoji_id": emoji_id,
        "res_id": res_id,
        "md5": md5.lower(),
        "desc": desc,
    }


def _face_url(bid: str, uin: str, face_id: str) -> str:
    return (
        f"https://p.qpic.cn/{bid or 'qq_expression'}/"
        f"{uin}/{face_id}/0"
    )


def _face_row(face_id: str, *, self_uin: int, bid: str) -> dict[str, Any]:
    """Build the QSICK hook-shaped face row from one Faceroam resource id."""

    parts = face_id.split("_")
    valid = len(parts) == 7
    face_uin = parts[0] if valid and parts[0] else str(self_uin)
    md5 = parts[4] if valid else ""
    is_market = valid and parts[3] == "1"
    package_id = parts[5] if is_market else ""
    emoji_component = parts[6] if valid else ""
    try:
        emo_id = int(emoji_component)
    except (TypeError, ValueError):
        emo_id = 0
    return {
        "uin": face_uin,
        "emoId": emo_id,
        "emoPath": "",
        "isExist": False,
        "resId": face_id,
        "url": _face_url(bid, face_uin, face_id),
        "md5": md5,
        "emoOriginalPath": "",
        "thumbPath": "",
        "RomaingType": "",
        "isAPNG": False,
        "isMarkFace": is_market,
        "eId": emoji_component if is_market else "",
        "epId": package_id,
        "ocrWord": "",
        "modifyWord": "",
        "exposeNum": 0,
        "clickNum": 0,
        "desc": "",
    }


async def fetch_custom_face(
    client: Any, params: Mapping[str, Any]
) -> dict[str, Any]:
    """Fetch the saved-face list (Faceroam.OpReq, unsigned)."""

    if not isinstance(params, Mapping):
        raise MessageSendError("fetch_custom_face parameters must be an object")
    uin = int(getattr(client, "uin", 0) or 0)
    if uin <= 0:
        raise MessageSendError(
            "fetch_custom_face requires a logged-in account identity"
        )
    raw_count = params.get("count")
    try:
        requested = int(raw_count) if raw_count not in (None, "") else 0
    except (TypeError, ValueError):
        requested = 0
    limit = requested if requested > 0 else 100
    os_version, qq_version = _face_platform_info(client)
    inner = (
        pb_varint(1, 1)
        + pb_string(2, os_version)
        + pb_string(3, qq_version)
    )
    body = (
        pb_message(1, inner)
        + pb_varint(2, uin)
        + pb_varint(3, 1)
        + pb_varint(6, 1)
    )
    response = await client.call(
        FACEROAM_SERVICE,
        body,
        encrypt_type="d2",
        sign=False,
    )
    if response.ret_code != 0:
        raise MessageSendError(
            "Faceroam.OpReq transport rejected: "
            f"{response.extra or response.ret_code}",
            code=response.ret_code,
        )
    raw = getattr(response, "payload", b"") or b""
    if isinstance(raw, str):
        raw = raw.encode("latin-1", "replace")
    try:
        root = pb_fields(bytes(raw))
    except Exception as exc:  # noqa: BLE001 - malformed upstream payload
        raise MessageSendError(
            "Faceroam.OpReq returned a malformed response"
        ) from exc
    ret_code = oidb.field_int(root, 1)
    if ret_code != 0:
        detail = oidb.field_text(root, 2) or str(ret_code)
        raise MessageSendError(
            f"fetch custom face error: {detail}",
            code=ret_code,
        )
    item = pb_fields(oidb.field_bytes(root, 4))
    face_ids = [
        raw_id.decode("utf-8", "replace") for raw_id in oidb.all_bytes(item, 1)
        if raw_id
    ]
    bid = oidb.field_text(item, 3) or "qq_expression"
    faces = [
        _face_row(face_id, self_uin=uin, bid=bid)
        for face_id in face_ids[:limit]
    ]
    return {"count": len(faces), "faces": faces}


async def fetch_custom_face_detail(
    client: Any, params: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Fetch saved-face descriptions through 0x902E_1 opType=2."""

    if not isinstance(params, Mapping):
        raise MessageSendError(
            "fetch_custom_face_detail parameters must be an object"
        )
    raw_count = params.get("count")
    try:
        count = int(raw_count) if raw_count not in (None, "") else 48
    except (TypeError, ValueError) as exc:
        raise MessageSendError(
            "fetch_custom_face_detail count must be an integer"
        ) from exc
    if count < 0:
        raise MessageSendError(
            "fetch_custom_face_detail count must not be negative"
        )
    if count == 0:
        return {"count": 0, "faces": []}

    listing = await fetch_custom_face(client, {"count": count})
    faces = listing.get("faces") if isinstance(listing, Mapping) else None
    if not isinstance(faces, list) or not faces:
        return {"count": 0, "faces": []}

    os_version, _qq_version = _face_platform_info(client)
    emoji_entries: list[bytes] = []
    for face in faces:
        if not isinstance(face, Mapping):
            continue
        res_id = str(face.get("resId") or "")
        md5 = str(face.get("md5") or "").upper()
        if not res_id:
            continue
        emoji_entries.append(
            pb_message(
                4, pb_string(1, res_id) + pb_string(2, md5)
            )
        )
    if not emoji_entries:
        return {"count": 0, "faces": []}

    body = (
        pb_varint(1, 1)
        + pb_string(2, os_version)
        + pb_varint(3, 2)
        + b"".join(emoji_entries)
    )
    response = await oidb.call(
        client,
        *MODIFY_CUSTOM_FACE_COMMAND,
        body,
        reserved=1,
    )
    root = pb_fields(response)
    ret_code = oidb.field_int(root, 1)
    if ret_code != 0:
        detail = oidb.field_text(root, 2) or str(ret_code)
        raise MessageSendError(
            f"fetch custom face detail error: {detail}",
            code=ret_code,
        )

    descriptions: dict[str, str] = {}
    seen: set[str] = set()
    for entry in oidb.all_messages(root, 4):
        emoji = pb_fields(oidb.field_bytes(entry, 1))
        emoji_id = oidb.field_text(emoji, 1)
        if not emoji_id:
            raise MessageSendError(
                "fetch custom face detail response entry has no emoji id"
            )
        if emoji_id in seen:
            raise MessageSendError(
                "fetch custom face detail response has duplicate emoji id"
            )
        seen.add(emoji_id)
        descriptions[emoji_id] = (
            oidb.field_text(entry, 3) or oidb.field_text(entry, 2)
        )

    rows: list[dict[str, Any]] = []
    for face in faces:
        if not isinstance(face, Mapping):
            continue
        res_id = str(face.get("resId") or "")
        if not res_id:
            continue
        rows.append(
            {
                "emoji_id": res_id,
                "resId": res_id,
                "url": str(face.get("url") or ""),
                "md5": str(face.get("md5") or ""),
                "desc": descriptions.get(res_id, ""),
            }
        )
    return {"count": len(rows), "faces": rows}


__all__ = [
    "FACEROAM_SERVICE",
    "MODIFY_CUSTOM_FACE_COMMAND",
    "fetch_custom_face",
    "fetch_custom_face_detail",
    "modify_custom_face",
]
