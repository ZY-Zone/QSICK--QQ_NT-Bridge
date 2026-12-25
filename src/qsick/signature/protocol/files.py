"""Group/private file upload for the signature transport.

Unlike images/voice/video, group files use the legacy OIDB pipeline:

    OIDB 0x6D6_0 preflight -> Highway cmdId 71 -> OIDB 0x6D9_4 publish

The upload byte stream and hashes are read from a local path because the
QSICK file actions have already materialized their source.  Group files use
0x6D6_0 + Highway 71 + 0x6D9_4; private files use 0xE37_1700 + Highway 95 and
the message is posted by :class:`MessageLayer` through ``trans0x211``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import logging
import secrets
import time
from pathlib import Path
from typing import Any

import httpx

from . import oidb
from .errors import MessageSendError
from .proto import pb_bytes, pb_fields, pb_message, pb_string, pb_varint
from .rich_media import (
    HIGHWAY_BLOCK_SIZE,
    HIGHWAY_URL_PATH,
    HIGHWAY_USER_AGENT,
    HighwaySession,
    _build_highway_head,
    _pack_highway_frame,
    _parse_highway_response,
    fetch_highway_session,
)

logger = logging.getLogger(__name__)

GROUP_FILE_UPLOAD_COMMAND = (0x6D6, 0)
GROUP_FILE_PUBLISH_COMMAND = (0x6D9, 4)
GROUP_FILE_HIGHWAY_COMMAND = 71
PRIVATE_FILE_UPLOAD_COMMAND = (0xE37, 1700)
PRIVATE_FILE_FINISH_COMMAND = (0xE37, 800)
PRIVATE_FILE_HIGHWAY_COMMAND = 95
DEFAULT_GROUP_FILE_BUS_ID = 102
FILE_MD5_HEAD_LIMIT = 10_002_432
PRIVATE_FILE_MAX_BYTES = 0xFFFFFFFF
SHA1_SAMPLE_LIMIT = 30 * 1024 * 1024
SHA1_SAMPLE_SIZE = 10 * 1024 * 1024


def _hash_file(path: Path) -> tuple[int, bytes, bytes]:
    md5 = hashlib.md5()
    sha1 = hashlib.sha1()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(HIGHWAY_BLOCK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            md5.update(chunk)
            sha1.update(chunk)
    return size, md5.digest(), sha1.digest()


@dataclasses.dataclass(slots=True)
class PrivateFileHashes:
    size: int
    md5: bytes
    sha1: bytes
    head_md5: bytes
    tri_sha1: bytes


def _tri_sha1(path: Path, size: int) -> bytes:
    """QQ's TriSha1: SHA1 of sampled file bytes plus the little-endian size."""

    length_suffix = int(size).to_bytes(8, "little")
    digest = hashlib.sha1()
    with path.open("rb") as handle:
        if size <= SHA1_SAMPLE_LIMIT:
            while True:
                chunk = handle.read(HIGHWAY_BLOCK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
        else:
            digest.update(handle.read(SHA1_SAMPLE_SIZE))
            handle.seek(size // 2 - SHA1_SAMPLE_SIZE // 2)
            digest.update(handle.read(SHA1_SAMPLE_SIZE))
            handle.seek(size - SHA1_SAMPLE_SIZE)
            digest.update(handle.read(SHA1_SAMPLE_SIZE))
    digest.update(length_suffix)
    return digest.digest()


def _hash_private_file(path: Path) -> PrivateFileHashes:
    md5 = hashlib.md5()
    sha1 = hashlib.sha1()
    head_md5 = hashlib.md5()
    size = 0
    head_remaining = FILE_MD5_HEAD_LIMIT
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(HIGHWAY_BLOCK_SIZE)
            if not chunk:
                break
            size += len(chunk)
            md5.update(chunk)
            sha1.update(chunk)
            if head_remaining > 0:
                head = chunk[:head_remaining]
                head_md5.update(head)
                head_remaining -= len(head)
    return PrivateFileHashes(
        size=size,
        md5=md5.digest(),
        sha1=sha1.digest(),
        head_md5=head_md5.digest(),
        tri_sha1=_tri_sha1(path, size),
    )


def build_group_file_upload_request(
    *,
    group_id: int,
    file_name: str,
    file_size: int,
    md5: bytes,
    sha1: bytes,
    folder_id: str = "/",
) -> bytes:
    file = (
        pb_varint(1, int(group_id))
        + pb_varint(2, 4)  # appId
        + pb_varint(3, DEFAULT_GROUP_FILE_BUS_ID)
        + pb_varint(4, 6)  # entrance
        + pb_string(5, folder_id)
        + pb_string(6, file_name)
        + pb_string(7, f"/{file_name}")
        + pb_varint(8, int(file_size))
        + pb_bytes(9, sha1)
        + pb_bytes(10, b"")  # fileSha3
        + pb_bytes(11, md5)
        + pb_varint(15, 1)
    )
    return pb_message(1, file)


def build_group_file_upload_ext(
    *,
    sender_uin: int,
    group_id: int,
    file_name: str,
    file_size: int,
    md5: bytes,
    check_key: bytes,
    file_id: str,
    upload_key: bytes,
    upload_host: str,
    upload_port: int,
) -> bytes:
    busi_buff = (
        pb_varint(100, int(sender_uin))
        + pb_varint(200, int(group_id))
        + pb_varint(400, int(group_id))
    )
    file_entry = (
        pb_varint(100, int(file_size))
        + pb_bytes(200, md5)
        + pb_bytes(300, check_key)
        + pb_bytes(400, md5)
        + pb_string(600, file_id)
        + pb_bytes(700, upload_key)
    )
    client_info = (
        pb_varint(100, 3)
        + pb_string(200, "100")
        + pb_varint(300, 3)
        + pb_string(400, "1.1.1")
        + pb_varint(600, 4)
    )
    file_name_info = pb_string(100, file_name)
    upload_url = pb_varint(1, 1) + pb_string(2, upload_host)
    host = pb_message(
        200,
        pb_message(1, upload_url) + pb_varint(2, int(upload_port)),
    )
    entry = (
        pb_message(100, busi_buff)
        + pb_message(200, file_entry)
        + pb_message(300, client_info)
        + pb_message(400, file_name_info)
        + pb_message(500, host)
    )
    return pb_varint(1, 100) + pb_varint(2, 1) + pb_message(100, entry)


def build_group_file_publish_request(
    *,
    group_id: int,
    file_id: str,
    bus_id: int = DEFAULT_GROUP_FILE_BUS_ID,
) -> bytes:
    info = (
        pb_varint(1, int(bus_id))
        + pb_string(2, file_id)
        + pb_varint(3, secrets.randbelow(0x7FFFFFFF))
        + pb_varint(5, 1)
    )
    body = (
        pb_varint(1, int(group_id))
        + pb_varint(2, 2)
        + pb_message(3, info)
    )
    # The publish request wraps its body in field 5, not field 1.
    return pb_message(5, body)


def parse_group_file_publish_response(body: bytes) -> None:
    root = pb_fields(body)
    feeds = pb_fields(oidb.field_bytes(root, 5))
    if not feeds:
        return
    code = oidb.field_int(feeds, 1)
    if code:
        message = oidb.field_text(feeds, 2) or oidb.field_text(feeds, 3)
        raise MessageSendError(
            f"group file publish rejected: {message or code}", code=code
        )


def build_private_file_upload_request(
    *,
    sender_uid: str,
    receiver_uid: str,
    file_name: str,
    file_size: int,
    md5: bytes,
    sha1: bytes,
    head_md5: bytes,
    tri_sha1: bytes,
) -> bytes:
    if not sender_uid or not receiver_uid:
        raise MessageSendError("private file upload requires both account UIDs")
    if not 0 < int(file_size) <= PRIVATE_FILE_MAX_BYTES:
        raise MessageSendError(
            "private file upload requires a size between 1 and 4 GiB"
        )
    upload = (
        pb_string(10, sender_uid)
        + pb_string(20, receiver_uid)
        + pb_varint(30, int(file_size))
        + pb_string(40, file_name)
        + pb_bytes(50, head_md5)
        + pb_bytes(60, sha1)
        + pb_string(70, "/")
        + pb_bytes(110, md5)
        + pb_bytes(120, tri_sha1)
    )
    return (
        pb_varint(1, 1700)
        + pb_varint(2, 0)
        + pb_message(19, upload)
        + pb_varint(101, 3)
        + pb_varint(102, 1)
        + pb_varint(200, 1)
    )


def build_private_file_upload_ext(
    *,
    sender_uin: int,
    file_name: str,
    file_size: int,
    md5: bytes,
    sha1: bytes,
    head_md5: bytes,
    tri_sha1: bytes,
    file_id: str,
    upload_key: bytes,
    upload_host: str,
    upload_port: int,
) -> bytes:
    busi_buff = pb_varint(100, int(sender_uin))
    file_entry = (
        pb_varint(100, int(file_size))
        + pb_bytes(200, md5)
        + pb_bytes(300, sha1)
        + pb_bytes(400, head_md5)
        + pb_bytes(500, tri_sha1)
        + pb_string(600, file_id)
        + pb_bytes(700, upload_key)
    )
    client_info = (
        pb_varint(100, 3)
        + pb_string(200, "100")
        + pb_varint(300, 3)
        + pb_string(400, "1.1.1")
        + pb_varint(600, 4)
    )
    file_name_info = pb_string(100, file_name)
    upload_url = pb_varint(1, 1) + pb_string(2, upload_host)
    host = pb_message(
        200,
        pb_message(1, upload_url) + pb_varint(2, int(upload_port)),
    )
    entry = (
        pb_message(100, busi_buff)
        + pb_message(200, file_entry)
        + pb_message(300, client_info)
        + pb_message(400, file_name_info)
        + pb_message(500, host)
    )
    return (
        pb_varint(1, 100)
        + pb_varint(2, 1)
        + pb_message(100, entry)
        + pb_varint(200, 1)
    )


def _uint32_ipv4_text(value: int) -> str:
    number = int(value) & 0xFFFFFFFF
    return ".".join(
        str((number >> shift) & 0xFF) for shift in (0, 8, 16, 24)
    )


def parse_private_file_upload_response(body: bytes) -> dict[str, Any]:
    root = pb_fields(body)
    upload = pb_fields(oidb.field_bytes(root, 19))
    if not upload:
        raise MessageSendError("private file upload response has no upload block")
    code = oidb.field_int(upload, 10)
    if code:
        message = oidb.field_text(upload, 20)
        raise MessageSendError(
            f"private file upload rejected: {message or code}", code=code
        )
    file_id = oidb.field_text(upload, 90)
    if not file_id:
        raise MessageSendError("private file upload response has no uuid")
    upload_key = oidb.field_bytes(upload, 220) or oidb.field_bytes(upload, 100)
    upload_port = oidb.field_int(upload, 80)
    upload_ip = oidb.field_text(upload, 60)
    upload_domain = oidb.field_text(upload, 70)
    https_domain = oidb.field_text(upload, 150)
    upload_dns = oidb.field_text(upload, 160)
    https_port = oidb.field_int(upload, 140)
    ip_list = [
        raw.decode("utf-8", "replace")
        for raw in oidb.all_bytes(upload, 130)
        if raw
    ]
    ip_list_first = ip_list[0] if ip_list else ""
    rtp_ip = ""
    rtp_port = 0
    for address in oidb.all_messages(upload, 210):
        inner_ip = oidb.field_int(address, 3)
        inner_port = oidb.field_int(address, 4)
        if inner_ip and inner_port:
            rtp_ip = _uint32_ipv4_text(inner_ip)
            rtp_port = inner_port
            break
    if rtp_ip:
        upload_host = rtp_ip
        port = rtp_port
    else:
        upload_host = (
            upload_ip
            or upload_domain
            or ip_list_first
            or https_domain
            or upload_dns
        )
        https_only = not (
            upload_ip or upload_domain or ip_list_first
        )
        port = (
            https_port
            if https_only and https_domain and https_port > 0
            else upload_port
        )
    if not upload_host or port <= 0:
        raise MessageSendError(
            "private file upload response has no usable upload host/port"
        )
    return {
        "file_id": file_id,
        "file_hash": oidb.field_text(upload, 200),
        "fast_upload": bool(oidb.field_int(upload, 110)),
        "upload_key": upload_key,
        "upload_host": upload_host,
        "upload_port": port,
    }


def build_private_file_extra(
    *,
    file_id: str,
    file_name: str,
    file_size: int,
    md5: bytes,
    file_hash: str = "",
    expire_time: int | None = None,
) -> bytes:
    expire = (
        int(expire_time)
        if expire_time is not None
        else int(time.time()) + 7 * 24 * 60 * 60
    )
    file = (
        pb_varint(1, 0)
        + pb_string(3, file_id)
        + pb_bytes(4, md5)
        + pb_string(5, file_name)
        + pb_varint(6, int(file_size))
        + pb_varint(9, 1)
        + pb_varint(50, 0)
        + pb_varint(55, expire)
        + (pb_string(57, file_hash) if file_hash else b"")
    )
    return pb_message(1, file)


def parse_group_file_upload_response(body: bytes) -> dict[str, Any]:
    root = pb_fields(body)
    upload = pb_fields(oidb.field_bytes(root, 1))
    if not upload:
        raise MessageSendError("group file upload response has no upload block")
    code = oidb.field_int(upload, 1)
    if code:
        message = oidb.field_text(upload, 2) or oidb.field_text(upload, 3)
        raise MessageSendError(
            f"group file upload rejected: {message or code}", code=code
        )
    file_id = oidb.field_text(upload, 7)
    if not file_id:
        raise MessageSendError("group file upload response has no file_id")
    return {
        "file_id": file_id,
        "bus_id": oidb.field_int(upload, 6) or DEFAULT_GROUP_FILE_BUS_ID,
        "check_key": oidb.field_bytes(upload, 8),
        "file_key": oidb.field_bytes(upload, 9),
        "fast_upload": bool(oidb.field_int(upload, 10)),
        "upload_host": oidb.field_text(upload, 4) or oidb.field_text(upload, 5),
        "upload_port": oidb.field_int(upload, 14),
    }


class GroupFileUploader:
    """Upload and publish one group file using the legacy file pipeline."""

    def __init__(self, *, http_transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http_transport = http_transport

    def _http_client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(120.0, connect=10.0),
            "follow_redirects": True,
            "trust_env": False,
        }
        if self.http_transport is not None:
            kwargs["transport"] = self.http_transport
        return httpx.AsyncClient(**kwargs)

    async def _upload_highway(
        self,
        *,
        session: HighwaySession,
        uin: int,
        path: Path,
        file_size: int,
        file_md5: bytes,
        extend: bytes,
        command_id: int = GROUP_FILE_HIGHWAY_COMMAND,
        label: str = "group file",
    ) -> None:
        if not session.servers:
            raise MessageSendError("highway group-file upload has no server")
        host, port = session.servers[0]
        path_part = HIGHWAY_URL_PATH.format(uin=uin)
        url = f"http://{host}:{port}{path_part}"
        offset = 0
        async with self._http_client() as client:
            with path.open("rb") as handle:
                while offset < file_size:
                    chunk = await asyncio.to_thread(handle.read, HIGHWAY_BLOCK_SIZE)
                    if not chunk:
                        raise MessageSendError(
                            "group file ended before its declared size"
                        )
                    if offset + len(chunk) > file_size:
                        chunk = chunk[: file_size - offset]
                    head = _build_highway_head(
                        uin=uin,
                        command_id=command_id,
                        file_size=file_size,
                        offset=offset,
                        chunk=chunk,
                        file_md5=file_md5,
                        sig_session=session.sig_session,
                        extend=extend,
                    )
                    frame = _pack_highway_frame(head, chunk)
                    last_error: Exception | None = None
                    response_frame: bytes | None = None
                    for _ in range(3):
                        try:
                            response = await client.post(
                                url,
                                content=frame,
                                headers={
                                    "Connection": "keep-alive",
                                    "Accept-Encoding": "identity",
                                    "User-Agent": HIGHWAY_USER_AGENT,
                                },
                            )
                            response.raise_for_status()
                            response_frame = response.content
                            break
                        except (httpx.HTTPError, OSError) as exc:
                            last_error = exc
                            await asyncio.sleep(0.3)
                    if response_frame is None:
                        raise MessageSendError(
                            f"highway {label} upload transport failed: {last_error}"
                        )
                    _parse_highway_response(response_frame, label=label)
                    offset += len(chunk)

    async def upload_group_file(
        self,
        client: Any,
        *,
        sender_uin: int,
        group_id: int,
        file_path: str,
        file_name: str = "",
        folder_id: str = "/",
        sign_upload: bool,
        sign_publish: bool,
        sign_http: bool,
    ) -> dict[str, Any]:
        if int(group_id) <= 0:
            raise MessageSendError("group file upload requires a positive group_id")
        if int(sender_uin) <= 0:
            raise MessageSendError("group file upload needs the current UIN")
        raw_path = str(file_path or "")
        if not raw_path or "\x00" in raw_path:
            raise MessageSendError("group file upload requires a local file path")
        path = Path(raw_path).expanduser()
        try:
            if not path.is_file():
                raise MessageSendError(
                    "group file upload source is not a readable regular file"
                )
            stat = path.stat()
        except OSError as exc:
            raise MessageSendError(f"cannot read group file source: {exc}") from exc
        if stat.st_size <= 0:
            raise MessageSendError("group file may not be empty")
        name = str(file_name or "").strip() or path.name
        if not name or "\x00" in name:
            raise MessageSendError("group file upload requires a file name")
        folder = str(folder_id or "/").strip() or "/"

        try:
            file_size, md5, sha1 = await asyncio.to_thread(_hash_file, path)
        except OSError as exc:
            raise MessageSendError(f"cannot hash group file source: {exc}") from exc
        if file_size != stat.st_size:
            raise MessageSendError("group file changed while being prepared")

        upload_body = await oidb.call(
            client,
            *GROUP_FILE_UPLOAD_COMMAND,
            build_group_file_upload_request(
                group_id=group_id,
                file_name=name,
                file_size=file_size,
                md5=md5,
                sha1=sha1,
                folder_id=folder,
            ),
            reserved=1,
            sign=sign_upload,
        )
        upload = parse_group_file_upload_response(upload_body)
        if not upload["fast_upload"]:
            host = str(upload["upload_host"] or "")
            port = int(upload["upload_port"] or 0)
            if not host or port <= 0:
                raise MessageSendError(
                    "group file upload response has no upload host/port"
                )
            extend = build_group_file_upload_ext(
                sender_uin=sender_uin,
                group_id=group_id,
                file_name=name,
                file_size=file_size,
                md5=md5,
                check_key=upload["check_key"],
                file_id=upload["file_id"],
                upload_key=upload["file_key"],
                upload_host=host,
                upload_port=port,
            )
            session = await fetch_highway_session(client, sign=sign_http)
            await self._upload_highway(
                session=session,
                uin=sender_uin,
                path=path,
                file_size=file_size,
                file_md5=md5,
                extend=extend,
            )

        publish_body = await oidb.call(
            client,
            *GROUP_FILE_PUBLISH_COMMAND,
            build_group_file_publish_request(
                group_id=group_id,
                file_id=upload["file_id"],
                bus_id=upload["bus_id"],
            ),
            reserved=0,
            sign=sign_publish,
        )
        parse_group_file_publish_response(publish_body)
        return {
            "group_id": int(group_id),
            "folder_id": folder,
            "file_id": upload["file_id"],
            "file_name": name,
            "file_size": file_size,
            "md5": md5.hex(),
            "sha1": sha1.hex(),
            "bus_id": upload["bus_id"],
            "fast_upload": upload["fast_upload"],
            "published": True,
        }


class PrivateFileUploader(GroupFileUploader):
    """Upload a private file through 0xE37_1700 and Highway command 95.

    Mirrors Lagrange.Core's ``SendFriendFile`` / ``BuildTrans0X211`` flow.
    The optional 0xE37_800 finalize and ``FileExtra.field6`` are not invoked;
    the file reference itself is sufficient for delivery.
    """

    async def upload_private_file(
        self,
        client: Any,
        *,
        sender_uin: int,
        sender_uid: str,
        receiver_uid: str,
        file_path: str,
        file_name: str = "",
        sign_upload: bool,
        sign_http: bool,
    ) -> dict[str, Any]:
        if int(sender_uin) <= 0:
            raise MessageSendError("private file upload needs the current UIN")
        if not sender_uid or not receiver_uid:
            raise MessageSendError("private file upload requires both account UIDs")
        raw_path = str(file_path or "")
        if not raw_path or "\x00" in raw_path:
            raise MessageSendError("private file upload requires a local file path")
        path = Path(raw_path).expanduser()
        try:
            if not path.is_file():
                raise MessageSendError(
                    "private file upload source is not a readable regular file"
                )
            stat = path.stat()
        except OSError as exc:
            raise MessageSendError(f"cannot read private file source: {exc}") from exc
        if stat.st_size <= 0:
            raise MessageSendError("private file may not be empty")
        if stat.st_size > PRIVATE_FILE_MAX_BYTES:
            raise MessageSendError("private file may not exceed 4 GiB")
        name = str(file_name or "").strip() or path.name
        if not name or "\x00" in name:
            raise MessageSendError("private file upload requires a file name")
        try:
            hashes = await asyncio.to_thread(_hash_private_file, path)
        except OSError as exc:
            raise MessageSendError(f"cannot hash private file source: {exc}") from exc
        if hashes.size != stat.st_size:
            raise MessageSendError("private file changed while being prepared")

        upload_body = await oidb.call(
            client,
            *PRIVATE_FILE_UPLOAD_COMMAND,
            build_private_file_upload_request(
                sender_uid=sender_uid,
                receiver_uid=receiver_uid,
                file_name=name,
                file_size=hashes.size,
                md5=hashes.md5,
                sha1=hashes.sha1,
                head_md5=hashes.head_md5,
                tri_sha1=hashes.tri_sha1,
            ),
            reserved=0,
            sign=sign_upload,
        )
        upload = parse_private_file_upload_response(upload_body)
        if not upload["fast_upload"]:
            extend = build_private_file_upload_ext(
                sender_uin=sender_uin,
                file_name=name,
                file_size=hashes.size,
                md5=hashes.md5,
                sha1=hashes.sha1,
                head_md5=hashes.head_md5,
                tri_sha1=hashes.tri_sha1,
                file_id=upload["file_id"],
                upload_key=upload["upload_key"],
                upload_host=upload["upload_host"],
                upload_port=upload["upload_port"],
            )
            session = await fetch_highway_session(client, sign=sign_http)
            await self._upload_highway(
                session=session,
                uin=sender_uin,
                path=path,
                file_size=hashes.size,
                file_md5=hashes.md5,
                extend=extend,
                command_id=PRIVATE_FILE_HIGHWAY_COMMAND,
                label="private file",
            )
        return {
            "file_id": upload["file_id"],
            "file_hash": upload["file_hash"],
            "file_name": name,
            "file_size": hashes.size,
            "md5": hashes.md5,
            "sha1": hashes.sha1,
            "head_md5": hashes.head_md5,
            "tri_sha1": hashes.tri_sha1,
            "fast_upload": upload["fast_upload"],
        }


__all__ = [
    "GROUP_FILE_HIGHWAY_COMMAND",
    "GROUP_FILE_PUBLISH_COMMAND",
    "GROUP_FILE_UPLOAD_COMMAND",
    "PRIVATE_FILE_FINISH_COMMAND",
    "PRIVATE_FILE_HIGHWAY_COMMAND",
    "PRIVATE_FILE_UPLOAD_COMMAND",
    "GroupFileUploader",
    "PrivateFileUploader",
    "build_private_file_extra",
    "build_private_file_upload_ext",
    "build_private_file_upload_request",
    "build_group_file_publish_request",
    "build_group_file_upload_ext",
    "build_group_file_upload_request",
    "parse_group_file_publish_response",
    "parse_group_file_upload_response",
    "parse_private_file_upload_response",
]
