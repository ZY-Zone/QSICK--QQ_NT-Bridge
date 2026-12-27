"""qun.qq.com 的只读 Web 接口。

群公告、群荣誉和群精华在 QQNT 里没有可用的内核读取方法；两类参考实现都走
qun.qq.com 的登录态 HTTP 接口。群荣誉页面已改为 interactive SPA，当前数据由
`honor_talkative`/`honor_continuous`/`honor_emotion` JSON 接口提供。这里复用
QSICK 已有的 cookie 链：

    qzone.credentials -> clientKey/keyIndex -> ptlogin2 -> qun.qq.com cookie

只实现读取。所有请求都显式带 cookie，并且不信任环境代理；cookie 或页面格式不完整时
抛出带原因的错误，而不是返回一个空列表让调用方误以为"没有公告/荣誉/精华"。
"""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from typing import Any

import httpx

from ... import models
from ...registry import ActionError
from ..system._cookies import cookie_string, domain_cookies

QUN_DOMAIN = "qun.qq.com"
REQUEST_TIMEOUT = 20.0
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
HONOR_REFERER = "https://qun.qq.com/interactive/honorlist"
HONOR_LIMIT = 3000

__all__ = [
    "get_essence_list",
    "get_group_honor_info",
    "get_group_notices",
    "send_group_notice",
]

_HONOR_TYPES = {
    "talkative": 1,
    "performer": 2,
    "legend": 3,
    "strong_newbie": 5,
    "emotion": 6,
}


def _bkn(key: str) -> int:
    """qun.qq.com 的 bkn：hash33(skey)，与 两类参考实现一致。"""
    value = 5381
    for char in str(key or ""):
        value += (value << 5) + ord(char)
    return value & 0x7FFFFFFF


def _positive(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _non_negative(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _text(value: Any) -> str:
    return str(value) if value is not None else ""


async def _jar(ctx: Any) -> tuple[dict[str, str], int, int]:
    jar = await domain_cookies(ctx, QUN_DOMAIN)
    skey = str(jar.get("skey") or "")
    pskey = str(jar.get("p_skey") or skey)
    if not skey and not pskey:
        raise ActionError(
            "qun.qq.com cookie has neither skey nor p_skey; log in again",
            models.UPSTREAM,
        )
    return jar, _bkn(skey or pskey), _bkn(pskey or skey)


def _headers(jar: dict[str, str], *, referer: str = "") -> dict[str, str]:
    headers = {"Cookie": cookie_string(jar), "User-Agent": BROWSER_UA}
    if referer:
        headers["Referer"] = referer
    return headers


async def _request_json(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    jar: dict[str, str],
    referer: str = "",
) -> Any:
    headers = _headers(jar, referer=referer)
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, follow_redirects=True) as client:
            response = await client.request(method, url, headers=headers, content=body)
    except httpx.HTTPError as exc:
        raise ActionError(f"qun.qq.com request failed: {exc}", models.UPSTREAM) from None
    if response.status_code != 200:
        raise ActionError(
            f"qun.qq.com returned HTTP {response.status_code} for {url.split('?', 1)[0]}",
            models.UPSTREAM,
        )
    try:
        return response.json()
    except ValueError:
        raise ActionError(
            f"qun.qq.com returned non-JSON for {url.split('?', 1)[0]}",
            models.UPSTREAM,
        ) from None


async def send_group_notice(
    ctx: Any,
    group_id: int,
    content: str,
    *,
    image: str = "",
    pinned: int = 0,
    notice_type: int = 1,
    confirm_required: int = 1,
    is_show_edit_card: int = 0,
    tip_window_type: int = 0,
    pic_id: str = "",
    img_width: int = 0,
    img_height: int = 0,
) -> dict[str, Any]:
    """发布群公告（_send_group_notice）。

    文本公告直接走 qun.qq.com 的 add_qun_notice。图片公告由动作层先调用原生
    `uploadGroupBulletinPic` 上传，再以 pic_id 的形式传进来；这个 helper 不负责读文件。
    """
    if image and not pic_id:
        raise ActionError(
            "send_group_notice: image was not uploaded before publishing",
            models.UPSTREAM,
        )
    if not str(content or ""):
        raise ActionError("send_group_notice: content is required", models.BAD_REQUEST)
    jar, skey_bkn, _ = await _jar(ctx)
    settings = json.dumps({
        "is_show_edit_card": int(is_show_edit_card),
        "tip_window_type": int(tip_window_type),
        "confirm_required": int(confirm_required),
    }, separators=(",", ":"))
    query = {
        "bkn": skey_bkn,
        "qid": str(group_id),
        "text": str(content),
        "pinned": str(int(pinned)),
        "type": str(int(notice_type)),
        "settings": settings,
    }
    if pic_id:
        query.update({
            "pic": str(pic_id),
            "imgWidth": str(int(img_width or 540)),
            "imgHeight": str(int(img_height or 300)),
        })
    payload = await _request_json(
        "https://web.qun.qq.com/cgi-bin/announce/add_qun_notice?"
        + urllib.parse.urlencode(query),
        method="POST",
        jar=jar,
    )
    if not isinstance(payload, dict):
        raise ActionError("qun.qq.com group notice publish response is not an object", models.UPSTREAM)
    if "ec" in payload and _non_negative(payload.get("ec")) != 0:
        raise ActionError(
            f"qun.qq.com group notice publish failed: ec={payload.get('ec')} {payload.get('em') or ''}".strip(),
            models.UPSTREAM,
        )
    return {
        "notice_id": str(payload.get("new_fid") or payload.get("fid") or ""),
        "pinned": bool(pinned),
        "ec": _non_negative(payload.get("ec")),
    }


def _collection(value: Any) -> list[dict[str, Any]]:
    """feeds/inst 既可能是数组，也可能是以 id 为键的对象。"""
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        return [row for row in value.values() if isinstance(row, dict)]
    return []


def _notice(row: dict[str, Any], *, send_to_new_member: bool) -> dict[str, Any] | None:
    notice_id = _text(row.get("fid")).strip()
    if not notice_id:
        return None
    message = row.get("msg") if isinstance(row.get("msg"), dict) else {}
    pictures = message.get("pics") if isinstance(message.get("pics"), list) else []
    images = [
        {
            "id": _text(pic.get("id")),
            "height": _non_negative(pic.get("h")),
            "width": _non_negative(pic.get("w")),
        }
        for pic in pictures
        if isinstance(pic, dict) and _text(pic.get("id")).strip()
    ]
    settings = row.get("settings") if isinstance(row.get("settings"), dict) else {}
    result: dict[str, Any] = {
        "notice_id": notice_id,
        "sender_id": _non_negative(row.get("u")),
        "publish_time": _non_negative(row.get("pubt")),
        "message": {
            "text": _text(message.get("text")),
            "image": images,
            "images": images,
        },
        "settings": settings,
        "send_to_new_member": send_to_new_member,
    }
    if "read_num" in row:
        result["read_num"] = _non_negative(row.get("read_num"))
    if send_to_new_member and isinstance(settings, dict) and "inst_no_pinned" in settings:
        result["pinned"] = _non_negative(settings.get("inst_no_pinned")) == 0
    return result


async def get_group_notices(ctx: Any, group_id: int) -> list[dict[str, Any]]:
    """群公告列表（_get_group_notice）。"""
    jar, skey_bkn, pskey_bkn = await _jar(ctx)
    query = urllib.parse.urlencode({"bkn": pskey_bkn})
    body = urllib.parse.urlencode({
        "qid": str(group_id),
        "bkn": skey_bkn,
        "ft": "23",
        "s": "-1",
        "n": "20",
        "i": "1",
        "ni": "1",
    }).encode("utf-8")
    payload = await _request_json(
        f"https://web.qun.qq.com/cgi-bin/announce/list_announce?{query}",
        method="POST",
        body=body,
        jar=jar,
        referer="https://web.qun.qq.com/mannounce/index.html?_wv=1031&_bid=148",
    )
    if not isinstance(payload, dict):
        raise ActionError("qun.qq.com group notice response is not an object", models.UPSTREAM)
    if "ec" in payload and _non_negative(payload.get("ec")) != 0:
        raise ActionError(
            f"qun.qq.com group notice failed: ec={payload.get('ec')} {payload.get('em') or ''}".strip(),
            models.UPSTREAM,
        )
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for source, new_members in ((payload.get("feeds"), False), (payload.get("inst"), True)):
        for entry in _collection(source):
            notice = _notice(entry, send_to_new_member=new_members)
            if notice is None or notice["notice_id"] in seen:
                continue
            seen.add(notice["notice_id"])
            rows.append(notice)
    return rows


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _honor_avatar(row: dict[str, Any]) -> str:
    avatar = _text(row.get("avatar"))
    if not avatar:
        return ""
    size = row.get("avatar_size")
    return avatar + (str(size) if size else "140")


def _honor_description(row: dict[str, Any], kind: int) -> str:
    text = _text(row.get("desc") or row.get("description"))
    if text:
        return text
    if kind == 1:
        history = row.get("day_count_history")
        if history is None:
            return ""
        result = f"{history}天"
        maximum = row.get("day_count_max")
        if maximum:
            result += f"，最长蝉联{maximum}天"
        return result
    day = row.get("day_count")
    if day is None:
        return ""
    if kind in (2, 3):
        return f"连续发消息{day}天"
    if kind in (4, 5):
        return f"新入群并连续发消息{day}天"
    if kind == 6:
        return f"已连续发送表情包{day}天"
    return ""


def _honor_row(row: dict[str, Any], kind: int) -> dict[str, Any]:
    uin = row.get("uin", row.get("user_id"))
    user_id: Any = _positive(uin)
    if user_id is None and uin is not None:
        user_id = _text(uin)
    return {
        "user_id": user_id,
        "nickname": _text(row.get("nick") or row.get("nickname") or row.get("name")),
        "avatar": _honor_avatar(row),
        "description": _honor_description(row, kind),
    }


async def _honor_request(
    jar: dict[str, str],
    bkn: int,
    path: str,
    params: dict[str, Any],
) -> dict[str, Any]:
    query = dict(params)
    query["bkn"] = bkn
    payload = await _request_json(
        f"https://qun.qq.com{path}?{urllib.parse.urlencode(query)}",
        jar=jar,
        referer=HONOR_REFERER,
    )
    if not isinstance(payload, dict):
        raise ActionError("qun.qq.com honor response is not an object", models.UPSTREAM)
    retcode = payload.get("retcode")
    if str(retcode) != "0":
        message = _text(payload.get("msg"))
        raise ActionError(
            f"qun.qq.com honor failed: retcode={retcode} {message}".strip(),
            models.UPSTREAM,
        )
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def _honor_list(data: dict[str, Any], key: str, kind: int) -> list[dict[str, Any]]:
    return [_honor_row(row, kind) for row in _rows(data.get(key))]


async def get_group_honor_info(ctx: Any, group_id: int, type: str = "all") -> dict[str, Any]:
    """群荣誉信息；适配当前 qun.qq.com interactive SPA 的 JSON API。"""
    requested = str(type or "all").strip().lower()
    if requested != "all" and requested not in _HONOR_TYPES:
        allowed = ", ".join(["all", *_HONOR_TYPES])
        raise ActionError(f"type must be one of {allowed}", models.BAD_REQUEST)
    jar, bkn, _ = await _jar(ctx)
    selected = list(_HONOR_TYPES.items()) if requested == "all" else [(requested, _HONOR_TYPES[requested])]
    result: dict[str, Any] = {
        "group_id": group_id,
        "current_talkative": {},
        "talkative_list": [],
        "performer_list": [],
        "legend_list": [],
        "emotion_list": [],
        "strong_newbie_list": [],
    }
    for name, number in selected:
        if number == 1:
            data = await _honor_request(
                jar,
                bkn,
                "/cgi-bin/qunapp/honor_talkative",
                {"gc": group_id, "num": HONOR_LIMIT},
            )
            raw_rows = _rows(data.get("talkative_list"))
            rows = [_honor_row(row, 1) for row in raw_rows]
            result["talkative_list"] = rows
            raw_current = data.get("current_talkative")
            current: dict[str, Any] = {}
            if isinstance(raw_current, dict) and raw_current:
                current_id = _text(raw_current.get("uin", raw_current.get("user_id")))
                matched = next(
                    (
                        normalized
                        for raw, normalized in zip(raw_rows, rows)
                        if current_id
                        and _text(raw.get("uin", raw.get("user_id"))) == current_id
                    ),
                    None,
                )
                current = matched or _honor_row(raw_current, 1)
            elif rows:
                # OneBot implementations historically exposed the first talkative
                # row as current_talkative when the page did not provide one.
                current = rows[0]
            result["current_talkative"] = current
        elif number in (2, 3, 4, 5):
            data = await _honor_request(
                jar,
                bkn,
                "/cgi-bin/qunapp/honor_continuous",
                {"gc": group_id, "num": HONOR_LIMIT, "continuous_type": number},
            )
            result[f"{name}_list"] = _honor_list(data, "continuous_list", number)
        elif number == 6:
            data = await _honor_request(
                jar,
                bkn,
                "/cgi-bin/qunapp/honor_emotion",
                {"gc": group_id, "num": HONOR_LIMIT},
            )
            result["emotion_list"] = _honor_list(data, "emotion_list", 6)
    return result


def _essence_content(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    kind = _non_negative(raw.get("msg_type"))
    if kind == 1:
        return {"type": "text", "data": {"text": _text(raw.get("text"))}}
    if kind == 2:
        return {"type": "face", "data": {"id": str(_non_negative(raw.get("face_index")))}}
    if kind == 3:
        return {"type": "image", "data": {"file": "", "url": _text(raw.get("image_url"))}}
    if kind == 4:
        file_name = _text(raw.get("file_name"))
        file_id = _text(raw.get("file_id"))
        size = _non_negative(raw.get("file_size"))
        bus_id = _non_negative(raw.get("file_bus_id"))
        return {
            "type": "file",
            "data": {
                "file": file_name,
                "file_id": file_id,
                "file_size": size,
                "name": file_name,
                "id": file_id,
                "size": size,
                "busid": bus_id,
            },
        }
    # Older digests may carry a share card instead of a typed message segment.
    title = _text(raw.get("share_title") or raw.get("share_summary") or raw.get("share_brief"))
    url = _text(raw.get("share_url"))
    if title or url:
        return {"type": "text", "data": {"text": title or url}}
    return None


def _essence_message_id(group_id: int, sequence: int) -> int:
    """Stable positive 31-bit id for a digest row that has no local message id."""
    digest = hashlib.sha256(f"{group_id}:{sequence}".encode("utf-8")).digest()
    value = int.from_bytes(digest[:4], "big") & 0x7FFFFFFF
    return value or 1


def _essence_row(row: dict[str, Any], group_id: int) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    sequence = _positive(row.get("msg_seq"))
    if sequence is None:
        return None
    content = row.get("msg_content")
    segments = [segment for item in content if (segment := _essence_content(item)) is not None] \
        if isinstance(content, list) else []
    return {
        "msg_seq": sequence,
        "msg_random": _non_negative(row.get("msg_random")),
        "sender_id": _positive(row.get("sender_uin")) or 0,
        "sender_nick": _text(row.get("sender_nick")),
        "sender_time": _non_negative(row.get("sender_time")),
        "operator_id": _positive(row.get("add_digest_uin")) or 0,
        "operator_nick": _text(row.get("add_digest_nick")),
        "operator_time": _non_negative(row.get("add_digest_time")),
        "message_id": _essence_message_id(group_id, sequence),
        "content": segments,
    }


async def get_essence_list(ctx: Any, group_id: int) -> list[dict[str, Any]]:
    """群精华消息列表（get_essence_msg_list）。"""
    jar, skey_bkn, _ = await _jar(ctx)
    rows: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    for page in range(20):
        query = urllib.parse.urlencode({
            "bkn": skey_bkn,
            "page_start": str(page),
            "page_limit": "50",
            "group_code": str(group_id),
        })
        payload = await _request_json(
            f"https://qun.qq.com/cgi-bin/group_digest/digest_list?{query}", jar=jar)
        if not isinstance(payload, dict):
            raise ActionError("qun.qq.com essence response is not an object", models.UPSTREAM)
        if _non_negative(payload.get("retcode")) != 0:
            raise ActionError(
                f"qun.qq.com essence failed: retcode={payload.get('retcode')} {payload.get('retmsg') or ''}".strip(),
                models.UPSTREAM,
            )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        messages = data.get("msg_list")
        # An empty group answers is_end=true with msg_list=null; that is an empty list, not a
        # malformed response. A null page that is not the end is still an error.
        if messages is None and data.get("is_end") is True:
            messages = []
        if not isinstance(messages, list):
            raise ActionError("qun.qq.com essence response is missing data.msg_list", models.UPSTREAM)
        for entry in messages:
            if not isinstance(entry, dict):
                continue
            row = _essence_row(entry, group_id)
            if row is None:
                continue
            key = (row["msg_seq"], row["msg_random"])
            if key not in seen:
                seen.add(key)
                rows.append(row)
        if data.get("is_end") is True:
            return rows
    raise ActionError("qun.qq.com essence pagination exceeded 20 pages", models.UPSTREAM)
