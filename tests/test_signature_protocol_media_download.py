"""Signature media.download resolution and streaming tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.media_download import SignatureMediaDownloader


class FakeMessages:
    def __init__(self, record: Any = None) -> None:
        self.record = record

    def get(self, message_id: int) -> Any:
        record = self.record
        if record is not None and int(record.message_id) == int(message_id):
            return record
        return None


class FakeDirectory:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def send(self, client: Any, op: str, params: dict[str, Any]):
        self.calls.append((op, dict(params)))
        if op == "rkey":
            return {
                "rkeys": [
                    {"type": 10, "rkey": "private-rkey"},
                    {"type": 20, "rkey": "group-rkey"},
                ]
            }
        if op == "media.url":
            return {"url": "https://cdn.example/media"}
        if op == "group.file.download":
            return {"url": "https://cdn.example/group-file"}
        if op == "private.file.download_url":
            return {"url": "https://cdn.example/private-file"}
        raise AssertionError(f"unexpected directory op {op}")


def _record(elements: list[dict[str, Any]], *, chat_type: str, chat_id: int):
    return SimpleNamespace(
        message_id=100,
        chat_type=chat_type,
        chat_id=chat_id,
        elements=elements,
    )


def _downloader(
    record: Any,
    directory: FakeDirectory,
    *,
    body: bytes = b"downloaded-bytes",
):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=body)

    downloader = SignatureMediaDownloader(
        FakeMessages(record),
        directory,
        http_transport=httpx.MockTransport(handler),
    )
    return downloader, requests


async def test_media_download_image_uses_fresh_group_rkey(
    tmp_path: Path,
) -> None:
    record = _record(
        [
            {
                "type": "image",
                "data": {
                    "file_id": "image-uuid",
                    "url": (
                        "https://multimedia.nt.qq.com.cn/download"
                        "?appid=1407&fileid=image-uuid"
                    ),
                    "md5": "0123456789abcdef0123456789abcdef",
                    "element_id": "sig:0",
                },
            }
        ],
        chat_type="group",
        chat_id=987654,
    )
    directory = FakeDirectory()
    downloader, requests = _downloader(record, directory)
    output = tmp_path / "image.bin"
    result = await downloader.download(
        SimpleNamespace(uid="u_self", sign_mode="auto"),
        {
            "message_id": 100,
            "element_id": "sig:0",
            "chat": {"type": "group", "id": 987654},
            "file_path": str(output),
        },
    )
    assert result == {"file_path": str(output), "file_size": 16}
    assert output.read_bytes() == b"downloaded-bytes"
    assert directory.calls[0][0] == "rkey"
    assert len(requests) == 1
    url = str(requests[0].url)
    assert url.startswith("https://gchat.qpic.cn/download?")
    assert "appid=1407" in url
    assert "fileid=image-uuid" in url
    assert "rkey=group-rkey" in url
    assert "spec=0" in url


async def test_media_download_record_uses_ntv2_url_and_streams(
    tmp_path: Path,
) -> None:
    record = _record(
        [
            {
                "type": "record",
                "data": {
                    "file_id": "record-uuid",
                    "duration": 8,
                    "element_id": "sig:0",
                },
            }
        ],
        chat_type="group",
        chat_id=987654,
    )
    directory = FakeDirectory()
    downloader, requests = _downloader(record, directory)
    output = tmp_path / "voice.silk"
    result = await downloader.download(
        SimpleNamespace(uid="u_self", sign_mode="auto"),
        {
            "message_id": "100",
            "element_id": "sig:0",
            "file_path": str(output),
        },
    )
    assert result["file_size"] == 16
    assert output.read_bytes() == b"downloaded-bytes"
    assert directory.calls == [
        (
            "media.url",
            {
                "kind": "record",
                "file_id": "record-uuid",
                "group_id": 987654,
            },
        )
    ]
    assert str(requests[0].url) == "https://cdn.example/media"


async def test_media_download_private_file_uses_file_10m_hash(
    tmp_path: Path,
) -> None:
    record = _record(
        [
            {
                "type": "file",
                "data": {
                    "file_id": "file-uuid",
                    "file_name": "archive.zip",
                    "md5": "0123456789abcdef0123456789abcdef",
                    "file_10m_md5": "fedcba9876543210fedcba9876543210",
                    "element_id": "sig:0",
                },
            }
        ],
        chat_type="private",
        chat_id=20001,
    )
    directory = FakeDirectory()
    downloader, _requests = _downloader(record, directory)
    output = tmp_path / "archive.zip"
    await downloader.download(
        SimpleNamespace(uid="u_self", sign_mode="auto"),
        {
            "message_id": 100,
            "element_id": "sig:0",
            "file_path": str(output),
        },
    )
    assert directory.calls == [
        (
            "private.file.download_url",
            {
                "user_id": 20001,
                "file_id": "file-uuid",
                "file_hash": "fedcba9876543210fedcba9876543210",
            },
        )
    ]


async def test_media_download_group_file_resolves_group_op(
    tmp_path: Path,
) -> None:
    record = _record(
        [
            {
                "type": "file",
                "data": {
                    "file_id": "group-file-uuid",
                    "file_name": "notes.txt",
                    "element_id": "sig:0",
                },
            }
        ],
        chat_type="group",
        chat_id=987654,
    )
    directory = FakeDirectory()
    downloader, _requests = _downloader(record, directory)
    output = tmp_path / "notes.txt"
    await downloader.download(
        SimpleNamespace(uid="u_self", sign_mode="auto"),
        {
            "message_id": 100,
            "element_id": "sig:0",
            "file_path": str(output),
        },
    )
    assert directory.calls == [
        (
            "group.file.download",
            {
                "group_id": 987654,
                "file_id": "group-file-uuid",
                "file_name": "notes.txt",
            },
        )
    ]


async def test_media_download_uses_element_descriptor_after_cache_eviction(
    tmp_path: Path,
) -> None:
    directory = FakeDirectory()
    downloader, _requests = _downloader(None, directory)
    output = tmp_path / "video.mp4"
    result = await downloader.download(
        SimpleNamespace(uid="u_self", sign_mode="auto"),
        {
            "message_id": 555,
            "element_id": "sig:4",
            "chat": {"type": "group", "id": 987654},
            "file_path": str(output),
            "element": {
                "type": "video",
                "data": {"file_id": "video-uuid", "element_id": "sig:4"},
            },
        },
    )
    assert result["file_size"] == 16
    assert directory.calls == [
        (
            "media.url",
            {
                "kind": "video",
                "file_id": "video-uuid",
                "group_id": 987654,
            },
        )
    ]


async def test_media_download_rejects_unknown_synthetic_element() -> None:
    directory = FakeDirectory()
    downloader, _requests = _downloader(None, directory)
    with pytest.raises(MessageSendError, match="not available"):
        await downloader.download(
            SimpleNamespace(uid="u_self", sign_mode="auto"),
            {
                "message_id": 555,
                "element_id": "sig:4",
                "chat": {"type": "group", "id": 987654},
            },
        )


async def test_media_download_rejects_chat_mismatch() -> None:
    record = _record(
        [
            {
                "type": "video",
                "data": {"file_id": "video-uuid", "element_id": "sig:0"},
            }
        ],
        chat_type="group",
        chat_id=987654,
    )
    directory = FakeDirectory()
    downloader, _requests = _downloader(record, directory)
    with pytest.raises(MessageSendError, match="does not match"):
        await downloader.download(
            SimpleNamespace(uid="u_self", sign_mode="auto"),
            {
                "message_id": 100,
                "element_id": "sig:0",
                "chat": {"type": "group", "id": 111111},
            },
        )
