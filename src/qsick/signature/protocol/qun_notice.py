"""qun.qq.com group-notice write operations for the signature transport.

The normal hook path deletes bulletins and uploads notice images through
QQNT's ``Group.deleteGroupBulletin`` / ``Group.uploadGroupBulletinPic``.  The
pure protocol transport has no QQNT service objects, so these two ops use the
same qun.qq.com web endpoints that the shared Python action layer already
uses for notice listing and publishing.  Cookies are minted from the signed
account's existing ``qzone.credentials`` client key; nothing here needs a new
QSICK-sign command.
"""

from __future__ import annotations

import json
import mimetypes
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from qsick.protocol.qzone import cookie_jar, hash33

from .errors import MessageSendError

QUN_DOMAIN = "qun.qq.com"
REQUEST_TIMEOUT = 20.0
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
GROUP_NOTICE_IMAGE_UPLOAD_URL = (
    "https://web.qun.qq.com/cgi-bin/announce/upload_img"
)
GROUP_NOTICE_DELETE_URL = (
    "https://web.qun.qq.com/cgi-bin/announce/del_feed"
)


def _bkn(value: Any) -> int:
    return hash33(str(value or ""))


def _non_negative(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _positive(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _cookie_header(jar: Mapping[str, str]) -> str:
    return "; ".join(f"{key}={value}" for key, value in jar.items())


async def _qun_cookie_jar(
    client: Any, qzone: Any, uin: int
) -> dict[str, str]:
    credentials = await qzone.fetch(client, uin)
    client_key = str(credentials.get("client_key") or "").strip()
    if not client_key:
        raise MessageSendError(
            "qun.qq.com web cookie requires a clientKey; log in again"
        )
    jar = await cookie_jar(
        client_key,
        int(credentials.get("key_index") or 19),
        str(uin),
        QUN_DOMAIN,
    )
    if not jar or not (jar.get("skey") or jar.get("p_skey")):
        raise MessageSendError(
            "qun.qq.com cookie jar is unavailable; log in again"
        )
    return jar


async def _request_json(
    url: str,
    *,
    method: str,
    body: bytes,
    jar: Mapping[str, str],
    referer: str = "",
) -> Any:
    headers = {"Cookie": _cookie_header(jar), "User-Agent": BROWSER_UA}
    if referer:
        headers["Referer"] = referer
    try:
        async with httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT, follow_redirects=True
        ) as client:
            response = await client.request(
                method, url, headers=headers, content=body
            )
    except httpx.HTTPError as exc:
        raise MessageSendError(
            f"qun.qq.com request failed: {type(exc).__name__}: {exc}"
        ) from None
    if response.status_code != 200:
        raise MessageSendError(
            f"qun.qq.com returned HTTP {response.status_code} for "
            f"{url.split('?', 1)[0]}"
        )
    try:
        return response.json()
    except ValueError:
        raise MessageSendError(
            f"qun.qq.com returned non-JSON for {url.split('?', 1)[0]}"
        ) from None


async def _post_image(
    jar: Mapping[str, str], image: bytes, filename: str
) -> str:
    skey = str(jar.get("skey") or jar.get("p_skey") or "")
    content_type = (
        mimetypes.guess_type(filename or "")[0] or "image/jpeg"
    )
    headers = {"Cookie": _cookie_header(jar), "User-Agent": BROWSER_UA}
    try:
        async with httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT, follow_redirects=True
        ) as client:
            response = await client.post(
                GROUP_NOTICE_IMAGE_UPLOAD_URL,
                headers=headers,
                data={
                    "bkn": str(_bkn(skey)),
                    "source": "troopNotice",
                    "m": "0",
                },
                files={
                    "pic_up": (
                        filename or "image.jpg",
                        image,
                        content_type,
                    )
                },
            )
    except httpx.HTTPError as exc:
        raise MessageSendError(
            "qun.qq.com group notice image upload transport failed: "
            f"{type(exc).__name__}: {exc}"
        ) from None
    if response.status_code != 200:
        raise MessageSendError(
            "qun.qq.com group notice image upload returned HTTP "
            f"{response.status_code}"
        )
    return response.text


def _parse_image_metadata(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            metadata = json.loads(raw.replace("&quot;", '"'))
        except ValueError as exc:
            raise MessageSendError(
                "qun.qq.com group notice image upload returned invalid "
                "image metadata JSON"
            ) from exc
    elif isinstance(raw, Mapping):
        metadata = raw
    else:
        metadata = None
    if not isinstance(metadata, Mapping):
        raise MessageSendError(
            "qun.qq.com group notice image upload returned malformed "
            "image metadata"
        )
    pic_id = str(metadata.get("id") or "").strip()
    width = _positive(metadata.get("w"))
    height = _positive(metadata.get("h"))
    if not pic_id or width is None or height is None:
        raise MessageSendError(
            "qun.qq.com group notice image upload returned malformed "
            "image metadata"
        )
    return {"pic_id": pic_id, "width": width, "height": height}


def parse_image_upload_response(text: str) -> dict[str, Any]:
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise MessageSendError(
            "qun.qq.com group notice image upload returned invalid JSON"
        ) from exc
    if not isinstance(payload, Mapping):
        raise MessageSendError(
            "qun.qq.com group notice image upload response is not an object"
        )
    ec = payload.get("ec")
    if ec is None or _non_negative(ec) != 0:
        detail = (
            f"ec={payload.get('ec')} em={payload.get('em') or ''}".strip()
        )
        raise MessageSendError(
            f"qun.qq.com group notice image upload failed: {detail}"
        )
    raw_id = payload.get("id")
    if not raw_id:
        raise MessageSendError(
            "qun.qq.com group notice image upload returned no picture id"
        )
    return _parse_image_metadata(raw_id)


async def upload_group_notice_image(
    client: Any, qzone: Any, uin: int, params: Mapping[str, Any]
) -> dict[str, Any]:
    if not isinstance(params, Mapping):
        raise MessageSendError(
            "_upload_group_notice_image parameters must be an object"
        )
    group_id = _positive(params.get("group_id"))
    if group_id is None:
        raise MessageSendError(
            "_upload_group_notice_image requires a positive group_id"
        )
    file_path = str(
        params.get("file_path") or params.get("file") or ""
    ).strip()
    if not file_path:
        raise MessageSendError(
            "_upload_group_notice_image requires file_path"
        )
    try:
        image = Path(file_path).read_bytes()
    except OSError as exc:
        raise MessageSendError(
            f"_upload_group_notice_image cannot read image: {exc}"
        ) from None
    if not image:
        raise MessageSendError(
            "_upload_group_notice_image image is empty"
        )
    jar = await _qun_cookie_jar(client, qzone, uin)
    text = await _post_image(jar, image, Path(file_path).name)
    uploaded = parse_image_upload_response(text)
    return {"group_id": group_id, **uploaded}


async def delete_group_notice(
    client: Any, qzone: Any, uin: int, params: Mapping[str, Any]
) -> dict[str, Any]:
    if not isinstance(params, Mapping):
        raise MessageSendError("_del_group_notice parameters must be an object")
    group_id = _positive(params.get("group_id"))
    if group_id is None:
        raise MessageSendError("_del_group_notice requires a positive group_id")
    fid = str(params.get("fid") or params.get("notice_id") or "").strip()
    if not fid:
        raise MessageSendError(
            "_del_group_notice requires fid or notice_id"
        )
    jar = await _qun_cookie_jar(client, qzone, uin)
    skey_bkn = _bkn(jar.get("skey") or jar.get("p_skey") or "")
    pskey_bkn = _bkn(jar.get("p_skey") or jar.get("skey") or "")
    body = urlencode({
        "qid": str(group_id),
        "bkn": str(skey_bkn),
        "fid": fid,
    }).encode("utf-8")
    payload = await _request_json(
        f"{GROUP_NOTICE_DELETE_URL}?"
        + urlencode({"bkn": pskey_bkn}),
        method="POST",
        body=body,
        jar=jar,
    )
    if not isinstance(payload, Mapping):
        raise MessageSendError(
            "qun.qq.com group notice delete response is not an object"
        )
    ec = payload.get("ec")
    if ec is None or _non_negative(ec) != 0:
        detail = (
            f"ec={payload.get('ec')} em={payload.get('em') or ''}".strip()
        )
        raise MessageSendError(
            f"qun.qq.com group notice delete failed: {detail}"
        )
    return {"group_id": group_id, "notice_id": fid, "ok": True}


__all__ = [
    "GROUP_NOTICE_DELETE_URL",
    "GROUP_NOTICE_IMAGE_UPLOAD_URL",
    "delete_group_notice",
    "parse_image_upload_response",
    "upload_group_notice_image",
]
