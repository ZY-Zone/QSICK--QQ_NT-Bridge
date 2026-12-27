"""Offline tests for the signature transport's group-file upload pipeline."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from qsick.signature.protocol import oidb
from qsick.signature.protocol.capabilities import SIGNATURE_METHODS
from qsick.signature.protocol.directory import Directory
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.files import (
    FILE_MD5_HEAD_LIMIT,
    GroupFileUploader,
    PrivateFileUploader,
    _hash_file,
    _hash_private_file,
    build_private_file_extra,
    build_private_file_upload_ext,
    build_private_file_upload_request,
    build_group_file_publish_request,
    build_group_file_upload_ext,
    build_group_file_upload_request,
    parse_group_file_publish_response,
    parse_private_file_upload_response,
)
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.sso import AppProfile


def _oidb_reply(command: int, service: int, body: bytes, *, result: int = 0) -> bytes:
    return (
        pb_varint(1, command)
        + pb_varint(2, service)
        + pb_varint(3, result)
        + pb_bytes(4, body)
        + pb_varint(12, 0)
    )


def _http_conn_response() -> bytes:
    address = pb_varint(2, 0x0100007F) + pb_varint(3, 8080)
    service = pb_varint(1, 1) + pb_message(2, address)
    inner = pb_bytes(1, b"sig-session-123") + pb_message(3, service)
    return pb_bytes(0x501, inner)


def _group_file_upload_response(*, fast: bool = False) -> bytes:
    upload = (
        pb_varint(1, 0)
        + pb_string(4, "127.0.0.1")
        + pb_varint(6, 102)
        + pb_string(7, "file-id-123")
        + pb_bytes(8, b"check-key")
        + pb_bytes(9, b"file-key")
        + pb_varint(10, 1 if fast else 0)
        + pb_varint(14, 8080)
    )
    return pb_message(1, upload)


def _private_file_upload_response(*, fast: bool = False) -> bytes:
    address = (
        pb_varint(1, 0)
        + pb_varint(2, 0)
        + pb_varint(3, 0x0100007F)  # 127.0.0.1, little-endian bytes
        + pb_varint(4, 8080)
        + pb_varint(5, 1)
    )
    upload = (
        pb_varint(10, 0)
        + pb_varint(80, 80)
        + pb_string(90, "private-file-id")
        + pb_bytes(100, b"legacy-key")
        + pb_varint(110, 1 if fast else 0)
        + pb_string(200, "file-addon")
        + pb_message(210, address)
        + pb_bytes(220, b"media-key")
    )
    return pb_message(19, upload)


def _highway_response_frame() -> bytes:
    head = pb_varint(3, 0) + pb_message(2, pb_varint(5, 0))
    return (
        b"\x28"
        + len(head).to_bytes(4, "big")
        + b"\x00\x00\x00\x00"
        + head
        + b"\x29"
    )


class FakeClient:
    def __init__(self, *, fast: bool = False) -> None:
        self.fast = fast
        self.profile = SimpleNamespace(app_id=1600001615)
        self.calls: list[tuple[str, bytes, dict[str, Any]]] = []

    async def call(self, command: str, payload: bytes, **kwargs: Any):
        self.calls.append((command, payload, kwargs))
        if command == "OidbSvcTrpcTcp.0x6d6_0":
            return SimpleNamespace(
                ret_code=0,
                extra="",
                payload=_oidb_reply(
                    0x6D6, 0, _group_file_upload_response(fast=self.fast)
                ),
            )
        if command == "HttpConn.0x6ff_501":
            return SimpleNamespace(
                ret_code=0, extra="", payload=_http_conn_response()
            )
        if command == "OidbSvcTrpcTcp.0x6d9_4":
            return SimpleNamespace(
                ret_code=0, extra="", payload=_oidb_reply(0x6D9, 4, b"")
            )
        raise AssertionError(f"unexpected SSO command {command}")


class PrivateFakeClient:
    def __init__(self, *, fast: bool = False) -> None:
        self.fast = fast
        self.calls: list[tuple[str, bytes, dict[str, Any]]] = []

    async def call(self, command: str, payload: bytes, **kwargs: Any):
        self.calls.append((command, payload, kwargs))
        if command == "OidbSvcTrpcTcp.0xe37_1700":
            return SimpleNamespace(
                ret_code=0,
                extra="",
                payload=_oidb_reply(
                    0xE37, 1700, _private_file_upload_response(fast=self.fast)
                ),
            )
        if command == "HttpConn.0x6ff_501":
            return SimpleNamespace(
                ret_code=0, extra="", payload=_http_conn_response()
            )
        raise AssertionError(f"unexpected SSO command {command}")


def _highway_head_and_body(frame: bytes) -> tuple[bytes, bytes]:
    head_len = int.from_bytes(frame[1:5], "big")
    body_len = int.from_bytes(frame[5:9], "big")
    return frame[9 : 9 + head_len], frame[9 + head_len : 9 + head_len + body_len]


def test_group_file_request_shapes() -> None:
    assert "upload_group_file" in SIGNATURE_METHODS
    md5 = bytes.fromhex("11" * 16)
    sha1 = bytes.fromhex("22" * 20)
    request = build_group_file_upload_request(
        group_id=123456,
        file_name="demo.bin",
        file_size=0x12345678,
        md5=md5,
        sha1=sha1,
        folder_id="/docs",
    )
    file = pb_fields(pb_first(pb_fields(request), 1).as_bytes())
    assert oidb.field_int(file, 1) == 123456
    assert oidb.field_int(file, 2) == 4
    assert oidb.field_int(file, 3) == 102
    assert oidb.field_int(file, 4) == 6
    assert oidb.field_text(file, 5) == "/docs"
    assert oidb.field_text(file, 6) == "demo.bin"
    assert oidb.field_text(file, 7) == "/demo.bin"
    assert oidb.field_int(file, 8) == 0x12345678
    assert oidb.field_bytes(file, 9) == sha1
    assert oidb.field_bytes(file, 10) == b""
    assert oidb.field_bytes(file, 11) == md5
    assert oidb.field_int(file, 15) == 1

    extend = build_group_file_upload_ext(
        sender_uin=10001,
        group_id=123456,
        file_name="demo.bin",
        file_size=99,
        md5=md5,
        head_md5=b"H" * 16,
        check_key=b"check",
        file_id="file-id-123",
        upload_key=b"upload-key",
        upload_host="127.0.0.1",
        upload_port=8080,
    )
    top = pb_fields(extend)
    assert oidb.field_int(top, 1) == 100
    assert oidb.field_int(top, 2) == 1
    assert 200 not in top  # group files omit the private-only discriminator
    entry = pb_fields(oidb.field_bytes(top, 100))
    busi = pb_fields(oidb.field_bytes(entry, 100))
    assert oidb.field_int(busi, 1) == 0
    assert oidb.field_int(busi, 100) == 10001
    assert oidb.field_int(busi, 200) == 123456
    assert oidb.field_int(busi, 400) == 123456
    file_entry = pb_fields(oidb.field_bytes(entry, 200))
    assert oidb.field_int(file_entry, 100) == 99
    assert oidb.field_bytes(file_entry, 200) == md5
    assert oidb.field_bytes(file_entry, 300) == b"check"
    assert oidb.field_bytes(file_entry, 400) == b"H" * 16
    assert oidb.field_text(file_entry, 600) == "file-id-123"
    assert oidb.field_bytes(file_entry, 700) == b"upload-key"
    client_info = pb_fields(oidb.field_bytes(entry, 300))
    assert oidb.field_int(client_info, 100) == 3
    assert oidb.field_text(client_info, 200) == "100"
    assert oidb.field_int(client_info, 300) == 3
    assert oidb.field_text(client_info, 400) == "1.1.1"
    assert oidb.field_int(client_info, 600) == 4
    name_info = pb_fields(oidb.field_bytes(entry, 400))
    assert oidb.field_text(name_info, 100) == "demo.bin"
    host = pb_fields(oidb.field_bytes(entry, 500))
    hosts = oidb.all_messages(host, 200)
    assert len(hosts) == 1
    assert oidb.field_int(hosts[0], 2) == 8080
    url = pb_fields(oidb.field_bytes(hosts[0], 1))
    assert oidb.field_int(url, 1) == 1
    assert oidb.field_text(url, 2) == "127.0.0.1"

    publish = build_group_file_publish_request(
        group_id=123456, file_id="file-id-123", bus_id=102
    )
    publish_top = pb_fields(publish)
    body = pb_fields(pb_first(publish_top, 5).as_bytes())
    assert oidb.field_int(body, 1) == 123456
    assert oidb.field_int(body, 2) == 2
    info = pb_fields(pb_first(body, 3).as_bytes())
    assert oidb.field_int(info, 1) == 102
    assert oidb.field_text(info, 2) == "file-id-123"
    assert 0 < oidb.field_int(info, 3) < 0x80000000
    assert oidb.field_int(info, 5) == 1


def test_group_file_publish_application_errors_are_surfaced() -> None:
    from qsick.signature.protocol.errors import MessageSendError

    publish_response = pb_message(
        5, pb_varint(1, 1502) + pb_string(2, "publish denied")
    )
    with pytest.raises(MessageSendError, match="publish denied"):
        parse_group_file_publish_response(publish_response)
    parse_group_file_publish_response(b"")


@pytest.mark.asyncio
async def test_group_file_upload_streams_chunks_and_publishes(tmp_path: Path) -> None:
    content = (b"0123456789abcdef" * 100_000) + b"tail"
    path = tmp_path / "demo.bin"
    path.write_bytes(content)
    client = FakeClient()
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_highway_response_frame())

    uploader = GroupFileUploader(http_transport=httpx.MockTransport(handler))
    result = await uploader.upload_group_file(
        client,
        sender_uin=10001,
        group_id=123456,
        file_path=str(path),
        file_name="demo.bin",
        folder_id="/docs",
        sign_upload=False,
        sign_publish=True,
        sign_http=False,
    )

    assert result["file_id"] == "file-id-123"
    assert result["file_name"] == "demo.bin"
    assert result["file_size"] == len(content)
    assert result["md5"] == hashlib.md5(content).hexdigest()
    assert result["sha1"] == hashlib.sha1(content).hexdigest()
    assert result["fast_upload"] is False
    assert result["published"] is True
    assert result["folder_id"] == "/docs"

    assert [item[0] for item in client.calls] == [
        "OidbSvcTrpcTcp.0x6d6_0",
        "HttpConn.0x6ff_501",
        "OidbSvcTrpcTcp.0x6d9_4",
    ]
    assert client.calls[0][2].get("sign") is False
    assert client.calls[1][2].get("sign") is False
    assert "sign" not in client.calls[2][2]  # sign_publish=True uses the client default

    upload_envelope = pb_fields(client.calls[0][1])
    assert oidb.field_int(upload_envelope, 1) == 0x6D6
    assert oidb.field_int(upload_envelope, 2) == 0
    assert oidb.field_int(upload_envelope, 12) == 1
    upload_fields = pb_fields(oidb.field_bytes(upload_envelope, 4))
    file = pb_fields(pb_first(upload_fields, 1).as_bytes())
    assert oidb.field_int(file, 1) == 123456
    assert oidb.field_text(file, 6) == "demo.bin"
    assert oidb.field_bytes(file, 9) == hashlib.sha1(content).digest()
    assert oidb.field_bytes(file, 11) == hashlib.md5(content).digest()

    # One HTTP PUT per Highway block; the reassembled body is the whole file.
    assert len(captured) >= 2
    bodies: list[bytes] = []
    for request in captured:
        assert request.method == "POST"
        assert request.url.path == "/cgi-bin/httpconn"
        assert request.url.params["htcmd"] == "0x6FF0087"
        assert request.url.params["uin"] == "10001"
        head, body = _highway_head_and_body(request.content)
        base = pb_fields(oidb.field_bytes(pb_fields(head), 1))
        assert oidb.field_int(base, 6) == 1600001615
        assert oidb.field_int(base, 8) == 71
        bodies.append(body)
    assert b"".join(bodies) == content

    extend = pb_fields(oidb.field_bytes(pb_fields(head), 3))
    entry = pb_fields(oidb.field_bytes(extend, 100))
    file_entry = pb_fields(oidb.field_bytes(entry, 200))
    assert oidb.field_text(file_entry, 600) == "file-id-123"

    publish_envelope = pb_fields(client.calls[2][1])
    assert oidb.field_int(publish_envelope, 1) == 0x6D9
    assert oidb.field_int(publish_envelope, 2) == 4
    assert oidb.field_int(publish_envelope, 12) == 0


@pytest.mark.asyncio
async def test_fast_group_file_upload_skips_highway(tmp_path: Path) -> None:
    path = tmp_path / "fast.bin"
    path.write_bytes(b"already-on-server")
    client = FakeClient(fast=True)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("fast upload must not open a highway request")

    uploader = GroupFileUploader(http_transport=httpx.MockTransport(handler))
    result = await uploader.upload_group_file(
        client,
        sender_uin=10001,
        group_id=123456,
        file_path=str(path),
        file_name="fast.bin",
        sign_upload=False,
        sign_publish=True,
        sign_http=False,
    )
    assert result["fast_upload"] is True
    assert [item[0] for item in client.calls] == [
        "OidbSvcTrpcTcp.0x6d6_0",
        "OidbSvcTrpcTcp.0x6d9_4",
    ]


@pytest.mark.asyncio
async def test_directory_routes_upload_group_file_with_signature_policies(
    tmp_path: Path,
) -> None:
    path = tmp_path / "route.bin"
    path.write_bytes(b"payload")
    seen: dict[str, Any] = {}

    class FakeUploader:
        async def upload_group_file(self, client: Any, **kwargs: Any):
            seen.update(kwargs)
            return {
                "group_id": kwargs["group_id"],
                "folder_id": kwargs["folder_id"],
                "file_id": "uploaded-id",
                "file_name": kwargs["file_name"],
                "file_size": 7,
                "md5": "00" * 16,
                "sha1": "11" * 20,
                "bus_id": 102,
                "fast_upload": False,
                "published": True,
            }

    directory = Directory(
        AppProfile.for_platform("linux"), file_uploader=FakeUploader()
    )
    client = SimpleNamespace(uin=10001, sign_mode="auto")
    result = await directory.send(
        client,
        "upload_group_file",
        {
            "group_id": 123456,
            "file_path": str(path),
            "name": "route.bin",
            "folder_id": "/docs",
        },
    )
    assert seen["sender_uin"] == 10001
    assert seen["group_id"] == 123456
    assert seen["file_path"] == str(path)
    assert seen["file_name"] == "route.bin"
    assert seen["folder_id"] == "/docs"
    assert seen["sign_upload"] is False
    assert seen["sign_publish"] is True
    assert seen["sign_http"] is False
    assert result["file_id"] == "uploaded-id"
    assert result["chat_type"] == "group"
    assert result["ok"] is True
    assert result["file_id_pending"] is False

    windows = Directory(
        AppProfile.for_platform("windows"), file_uploader=FakeUploader()
    )
    seen.clear()
    await windows.send(
        SimpleNamespace(uin=10001, sign_mode="auto"),
        "upload_group_file",
        {"group_id": 1, "file_path": str(path)},
    )
    assert seen["sign_http"] is True
    assert seen["sign_upload"] is False
    assert seen["sign_publish"] is True


@pytest.mark.asyncio
async def test_group_file_upload_rejects_missing_preflight_file(tmp_path: Path) -> None:
    uploader = GroupFileUploader()
    with pytest.raises(MessageSendError, match="readable regular file"):
        await uploader.upload_group_file(
            FakeClient(),
            sender_uin=10001,
            group_id=123456,
            file_path=str(tmp_path / "missing.bin"),
            sign_upload=False,
            sign_publish=True,
            sign_http=False,
        )


def test_private_file_request_extension_and_extra_shapes() -> None:
    assert "upload_private_file" in SIGNATURE_METHODS
    md5 = bytes.fromhex("11" * 16)
    sha1 = bytes.fromhex("22" * 20)
    head_md5 = bytes.fromhex("33" * 16)
    tri_sha1 = bytes.fromhex("44" * 20)
    request = build_private_file_upload_request(
        sender_uid="u_self",
        receiver_uid="u_peer",
        file_name="report.bin",
        file_size=12345,
        md5=md5,
        sha1=sha1,
        head_md5=head_md5,
        tri_sha1=tri_sha1,
    )
    top = pb_fields(request)
    assert oidb.field_int(top, 1) == 1700
    assert oidb.field_int(top, 2) == 0
    assert oidb.field_int(top, 101) == 3
    assert oidb.field_int(top, 102) == 1
    assert oidb.field_int(top, 200) == 1
    upload = pb_fields(pb_first(top, 19).as_bytes())
    assert oidb.field_text(upload, 10) == "u_self"
    assert oidb.field_text(upload, 20) == "u_peer"
    assert oidb.field_int(upload, 30) == 12345
    assert oidb.field_text(upload, 40) == "report.bin"
    assert oidb.field_bytes(upload, 50) == head_md5
    assert oidb.field_bytes(upload, 60) == sha1
    assert oidb.field_text(upload, 70) == "/"
    assert oidb.field_bytes(upload, 110) == md5
    assert oidb.field_bytes(upload, 120) == tri_sha1

    extend = build_private_file_upload_ext(
        sender_uin=10001,
        file_name="report.bin",
        file_size=12345,
        md5=md5,
        sha1=sha1,
        head_md5=head_md5,
        tri_sha1=tri_sha1,
        file_id="private-file-id",
        upload_key=b"media-key",
        upload_host="127.0.0.1",
        upload_port=8080,
    )
    ext = pb_fields(extend)
    assert oidb.field_int(ext, 1) == 100
    assert oidb.field_int(ext, 2) == 1
    assert oidb.field_int(ext, 200) == 1
    entry = pb_fields(oidb.field_bytes(ext, 100))
    busi = pb_fields(oidb.field_bytes(entry, 100))
    assert oidb.field_int(busi, 1) == 0
    assert oidb.field_int(busi, 100) == 10001
    assert 200 not in busi and 400 not in busi
    file_entry = pb_fields(oidb.field_bytes(entry, 200))
    assert oidb.field_int(file_entry, 100) == 12345
    assert oidb.field_bytes(file_entry, 200) == md5
    assert oidb.field_bytes(file_entry, 300) == sha1
    assert oidb.field_bytes(file_entry, 400) == head_md5
    assert oidb.field_bytes(file_entry, 500) == tri_sha1
    assert oidb.field_text(file_entry, 600) == "private-file-id"
    assert oidb.field_bytes(file_entry, 700) == b"media-key"
    hosts = oidb.all_messages(pb_fields(oidb.field_bytes(entry, 500)), 200)
    assert len(hosts) == 1
    assert oidb.field_int(hosts[0], 2) == 8080
    assert oidb.field_text(pb_fields(oidb.field_bytes(hosts[0], 1)), 2) == "127.0.0.1"

    extra = build_private_file_extra(
        file_id="private-file-id",
        file_name="report.bin",
        file_size=12345,
        md5=md5,
        file_hash="file-addon",
        expire_time=123456789,
    )
    extra_file = pb_fields(pb_first(pb_fields(extra), 1).as_bytes())
    assert oidb.field_int(extra_file, 1) == 0
    assert oidb.field_text(extra_file, 3) == "private-file-id"
    assert oidb.field_bytes(extra_file, 4) == md5
    assert oidb.field_text(extra_file, 5) == "report.bin"
    assert oidb.field_int(extra_file, 6) == 12345
    assert oidb.field_int(extra_file, 9) == 1
    assert oidb.field_int(extra_file, 50) == 0
    assert oidb.field_int(extra_file, 55) == 123456789
    assert oidb.field_text(extra_file, 57) == "file-addon"


@pytest.mark.asyncio
async def test_private_file_uploader_streams_and_uses_rtp_upload_address(
    tmp_path: Path,
) -> None:
    content = (b"0123456789abcdef" * 100_000) + b"tail"
    path = tmp_path / "report.bin"
    path.write_bytes(content)
    client = PrivateFakeClient()
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_highway_response_frame())

    uploader = PrivateFileUploader(http_transport=httpx.MockTransport(handler))
    result = await uploader.upload_private_file(
        client,
        sender_uin=10001,
        sender_uid="u_self",
        receiver_uid="u_peer",
        file_path=str(path),
        file_name="report.bin",
        sign_upload=False,
        sign_http=False,
    )
    head_md5 = hashlib.md5(content).digest()
    tri_sha1 = hashlib.sha1(
        content + len(content).to_bytes(8, "little")
    ).digest()
    assert result["file_id"] == "private-file-id"
    assert result["file_hash"] == "file-addon"
    assert result["file_name"] == "report.bin"
    assert result["file_size"] == len(content)
    assert result["md5"] == hashlib.md5(content).digest()
    assert result["sha1"] == hashlib.sha1(content).digest()
    assert result["head_md5"] == head_md5
    assert result["tri_sha1"] == tri_sha1
    assert result["fast_upload"] is False

    assert [item[0] for item in client.calls] == [
        "OidbSvcTrpcTcp.0xe37_1700",
        "HttpConn.0x6ff_501",
    ]
    assert client.calls[0][2].get("sign") is False
    assert client.calls[1][2].get("sign") is False
    envelope = pb_fields(client.calls[0][1])
    assert oidb.field_int(envelope, 1) == 0xE37
    assert oidb.field_int(envelope, 2) == 1700
    assert oidb.field_int(envelope, 12) == 0
    body = pb_fields(oidb.field_bytes(envelope, 4))
    upload = pb_fields(pb_first(body, 19).as_bytes())
    assert oidb.field_bytes(upload, 50) == head_md5
    assert oidb.field_bytes(upload, 110) == hashlib.md5(content).digest()
    assert oidb.field_bytes(upload, 120) == tri_sha1

    assert len(captured) >= 2
    bodies: list[bytes] = []
    for request in captured:
        assert request.method == "POST"
        assert request.url.path == "/cgi-bin/httpconn"
        assert request.url.params["uin"] == "10001"
        head, chunk = _highway_head_and_body(request.content)
        head_fields = pb_fields(head)
        base = pb_fields(oidb.field_bytes(head_fields, 1))
        assert oidb.field_int(base, 8) == 95
        bodies.append(chunk)
    assert b"".join(bodies) == content
    extend = pb_fields(oidb.field_bytes(head_fields, 3))
    assert oidb.field_int(extend, 200) == 1
    entry = pb_fields(oidb.field_bytes(extend, 100))
    file_entry = pb_fields(oidb.field_bytes(entry, 200))
    assert oidb.field_text(file_entry, 600) == "private-file-id"
    assert oidb.field_bytes(file_entry, 700) == b"media-key"
    assert oidb.field_bytes(file_entry, 400) == head_md5
    assert oidb.field_bytes(file_entry, 500) == tri_sha1
    hosts = oidb.all_messages(pb_fields(oidb.field_bytes(entry, 500)), 200)
    assert oidb.field_int(hosts[0], 2) == 8080
    host_url = pb_fields(oidb.field_bytes(hosts[0], 1))
    assert oidb.field_text(host_url, 2) == "127.0.0.1"


@pytest.mark.asyncio
async def test_private_file_fast_upload_skips_highway(tmp_path: Path) -> None:
    path = tmp_path / "fast.bin"
    path.write_bytes(b"already-uploaded")
    client = PrivateFakeClient(fast=True)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("fast private upload must not open a highway request")

    uploader = PrivateFileUploader(http_transport=httpx.MockTransport(handler))
    result = await uploader.upload_private_file(
        client,
        sender_uin=10001,
        sender_uid="u_self",
        receiver_uid="u_peer",
        file_path=str(path),
        sign_upload=False,
        sign_http=False,
    )
    assert result["fast_upload"] is True
    assert [item[0] for item in client.calls] == [
        "OidbSvcTrpcTcp.0xe37_1700",
    ]


def test_private_file_hashes_use_the_first_10mb_md5(tmp_path: Path) -> None:
    content = b"0" * (FILE_MD5_HEAD_LIMIT + 137)
    path = tmp_path / "large.bin"
    path.write_bytes(content)
    hashes = _hash_private_file(path)
    assert hashes.size == len(content)
    assert hashes.md5 == hashlib.md5(content).digest()
    assert hashes.head_md5 == hashlib.md5(
        content[:FILE_MD5_HEAD_LIMIT]
    ).digest()
    assert hashes.head_md5 != hashes.md5
    assert hashes.tri_sha1 == hashlib.sha1(
        content + len(content).to_bytes(8, "little")
    ).digest()


def test_group_file_hashes_use_the_first_10mb_md5(tmp_path: Path) -> None:
    content = b"1" * (FILE_MD5_HEAD_LIMIT + 137)
    path = tmp_path / "large-group.bin"
    path.write_bytes(content)
    size, md5, sha1, head_md5 = _hash_file(path)
    assert size == len(content)
    assert md5 == hashlib.md5(content).digest()
    assert sha1 == hashlib.sha1(content).digest()
    assert head_md5 == hashlib.md5(content[:FILE_MD5_HEAD_LIMIT]).digest()
    assert head_md5 != md5
