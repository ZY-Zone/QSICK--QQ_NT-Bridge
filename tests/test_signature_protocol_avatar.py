"""Offline tests for the signature transport's personal avatar upload."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from qsick.signature.protocol import oidb
from qsick.signature.protocol.avatar import (
    SELF_AVATAR_HIGHWAY_COMMAND,
    SelfAvatarUploader,
)
from qsick.signature.protocol.capabilities import SIGNATURE_METHODS
from qsick.signature.protocol.directory import Directory
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_message,
    pb_varint,
)
from qsick.signature.protocol.sso import AppProfile


def _http_conn_response() -> bytes:
    address = pb_varint(2, 0x0100007F) + pb_varint(3, 8080)
    service = pb_varint(1, 1) + pb_message(2, address)
    inner = pb_bytes(1, b"sig-avatar-session") + pb_message(3, service)
    return pb_bytes(0x501, inner)


def _highway_response_frame() -> bytes:
    head = pb_varint(3, 0) + pb_message(2, pb_varint(5, 0))
    return (
        b"\x28"
        + len(head).to_bytes(4, "big")
        + b"\x00\x00\x00\x00"
        + head
        + b"\x29"
    )


def _highway_head_and_body(frame: bytes) -> tuple[bytes, bytes]:
    head_len = int.from_bytes(frame[1:5], "big")
    body_len = int.from_bytes(frame[5:9], "big")
    return frame[9 : 9 + head_len], frame[9 + head_len : 9 + head_len + body_len]


class FakeClient:
    def __init__(self, *, uin: int = 10001) -> None:
        self.uin = uin
        self.sign_mode = "auto"
        self.calls: list[tuple[str, bytes, dict[str, Any]]] = []

    async def call(self, command: str, payload: bytes, **kwargs: Any):
        self.calls.append((command, payload, kwargs))
        if command == "HttpConn.0x6ff_501":
            return SimpleNamespace(
                ret_code=0, extra="", payload=_http_conn_response()
            )
        raise AssertionError(f"unexpected SSO command {command}")


@pytest.mark.asyncio
async def test_set_avatar_uploads_cmd90_with_empty_extend(tmp_path: Path) -> None:
    content = b"\xff\xd8\xff\xe0" + b"avatar-bytes" * 32 + b"\xff\xd9"
    path = tmp_path / "avatar.jpg"
    path.write_bytes(content)
    client = FakeClient()
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_highway_response_frame())

    directory = Directory(
        AppProfile.for_platform("linux"),
        avatar_uploader=SelfAvatarUploader(
            http_transport=httpx.MockTransport(handler)
        ),
    )
    result = await directory.send(
        client, "set_qq_avatar", {"file_path": str(path)}
    )

    assert result == {
        "ok": True,
        "file_path": str(path),
        "result": 0,
    }
    assert "set_qq_avatar" in SIGNATURE_METHODS
    assert client.calls[0][0] == "HttpConn.0x6ff_501"
    assert client.calls[0][2].get("sign") is False

    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert request.url.path == "/cgi-bin/httpconn"
    assert request.url.params["htcmd"] == "0x6FF0087"
    assert request.url.params["uin"] == "10001"
    head, body = _highway_head_and_body(request.content)
    assert body == content
    top = pb_fields(head)
    base = pb_fields(oidb.field_bytes(top, 1))
    assert oidb.field_int(base, 8) == SELF_AVATAR_HIGHWAY_COMMAND
    seg = pb_fields(oidb.field_bytes(top, 2))
    assert oidb.field_int(seg, 2) == len(content)
    assert oidb.field_int(seg, 4) == len(content)
    assert oidb.field_bytes(seg, 6) == b"sig-avatar-session"
    assert oidb.field_bytes(seg, 9) == hashlib.md5(content).digest()
    assert oidb.field_bytes(top, 3) in (b"", None)


@pytest.mark.asyncio
async def test_set_avatar_follows_the_non_linux_http_sign_policy(
    tmp_path: Path,
) -> None:
    path = tmp_path / "avatar.jpg"
    path.write_bytes(b"avatar")
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_highway_response_frame())

    windows = Directory(
        AppProfile.for_platform("windows"),
        avatar_uploader=SelfAvatarUploader(
            http_transport=httpx.MockTransport(handler)
        ),
    )
    client = FakeClient()
    await windows.send(client, "set_qq_avatar", {"file_path": str(path)})
    assert client.calls[0][2].get("sign") is True

    forced = FakeClient()
    forced.sign_mode = "off"
    linux = Directory(
        AppProfile.for_platform("linux"),
        avatar_uploader=SelfAvatarUploader(
            http_transport=httpx.MockTransport(handler)
        ),
    )
    await linux.send(forced, "set_qq_avatar", {"file_path": str(path)})
    assert forced.calls[0][2].get("sign") is False


@pytest.mark.asyncio
async def test_set_avatar_rejects_missing_file_or_identity(tmp_path: Path) -> None:
    directory = Directory(
        AppProfile.for_platform("linux"),
        avatar_uploader=SelfAvatarUploader(),
    )
    with pytest.raises(MessageSendError, match="not a readable regular file"):
        await directory.send(
            FakeClient(),
            "set_qq_avatar",
            {"file_path": str(tmp_path / "missing.jpg")},
        )

    path = tmp_path / "avatar.jpg"
    path.write_bytes(b"avatar")
    with pytest.raises(MessageSendError, match="identity is not available"):
        await directory.send(
            FakeClient(uin=0),
            "set_qq_avatar",
            {"file_path": str(path)},
        )
