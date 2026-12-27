"""Offline tests for signature image OCR and image URL resolution."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qsick.protocol.media import IMAGE_HOST
from qsick.signature.protocol import oidb
from qsick.signature.protocol.engine import QrLoginEngine
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.media_download import SignatureMediaDownloader
from qsick.signature.protocol.ocr import OCR_COMMAND, image_ocr
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_message,
    pb_string,
    pb_varint,
)


class _FakeClient:
    connected = True

    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.calls: list[tuple[str, bytes]] = []

    async def call(
        self,
        command: str,
        payload: bytes,
        *,
        encrypt_type: str = "d2",
        timeout: float | None = None,
    ) -> Any:
        self.calls.append((command, payload))
        return SimpleNamespace(ret_code=0, extra="", payload=self.payload)


def _oidb_response(body: bytes) -> bytes:
    return pb_varint(3, 0) + pb_bytes(4, body)


def _ocr_response_body() -> bytes:
    coordinates = (
        pb_message(1, pb_varint(1, 10) + pb_varint(2, 20))
        + pb_message(1, pb_varint(1, 30) + pb_varint(2, 40))
    )
    detection = (
        pb_string(1, "hello")
        + pb_varint(2, 97)
        + pb_message(3, coordinates)
    )
    ocr_body = pb_message(1, detection) + pb_string(2, "zh")
    return pb_varint(1, 0) + pb_message(10, ocr_body)


async def test_ocr_image_encodes_request_and_decodes_text() -> None:
    client = _FakeClient(_oidb_response(_ocr_response_body()))
    result = await image_ocr(client, "https://example.test/image.png")
    assert result == {
        "texts": [
            {
                "text": "hello",
                "confidence": 97,
                "coordinates": [{"x": 10, "y": 20}, {"x": 30, "y": 40}],
            }
        ],
        "language": "zh",
    }

    command, payload = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0xe07_0"
    fields = pb_fields(payload)
    assert oidb.field_int(fields, 1) == OCR_COMMAND[0]
    assert oidb.field_int(fields, 2) == OCR_COMMAND[1]
    assert oidb.field_int(fields, 12) == 0
    body = pb_fields(oidb.field_bytes(fields, 4))
    assert oidb.field_int(body, 1) == 1
    assert oidb.field_int(body, 2) == 0
    assert oidb.field_int(body, 3) == 1
    request = pb_fields(oidb.field_bytes(body, 10))
    assert oidb.field_text(request, 1) == "https://example.test/image.png"
    assert oidb.field_text(request, 10) == ""
    assert oidb.field_text(request, 14) == ""
    assert oidb.field_int(request, 15) == 0


async def test_ocr_image_raises_on_body_retcode() -> None:
    body = (
        pb_varint(1, 5)
        + pb_string(2, "bad image")
        + pb_string(3, "try another image")
    )
    client = _FakeClient(_oidb_response(body))
    with pytest.raises(MessageSendError) as caught:
        await image_ocr(client, "https://example.test/image.png")
    assert caught.value.code == 5
    assert "bad image" in str(caught.value)


async def test_ocr_image_requires_http_url() -> None:
    with pytest.raises(MessageSendError, match="http"):
        await image_ocr(_FakeClient(b""), "C:/tmp/image.png")


async def test_engine_ocr_image_dispatches_to_oidb(tmp_path: Path) -> None:
    client = _FakeClient(_oidb_response(_ocr_response_body()))
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = client
    engine._state["logged_in"] = True
    result = await engine.send(
        "ocr_image", {"image": "https://example.test/image.png"}
    )
    assert result["texts"][0]["text"] == "hello"
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0xe07_0"


class _FakeDirectory:
    async def send(self, client: Any, op: str, params: Any = None) -> Any:
        return {"rkeys": []}


class _FakeMessages:
    def __init__(self, records: list[Any]) -> None:
        self.records = OrderedDict(
            (index + 1, record) for index, record in enumerate(records)
        )


def _image_record() -> Any:
    return SimpleNamespace(
        chat_type="group",
        elements=[
            {
                "type": "image",
                "data": {
                    "file_id": "uuid-image",
                    "md5": "a" * 32,
                },
            }
        ],
    )


async def test_resolve_image_url_from_cached_file_id() -> None:
    downloader = SignatureMediaDownloader(
        _FakeMessages([_image_record()]),
        _FakeDirectory(),
    )
    result = await downloader.resolve_image_url(
        object(), "uuid-image"
    )
    assert result == (
        f"{IMAGE_HOST}/gchatpic_new/0/0-0-{'A' * 32}/0"
    )


async def test_resolve_image_url_passes_http_url_through() -> None:
    downloader = SignatureMediaDownloader(
        _FakeMessages([]),
        _FakeDirectory(),
    )
    url = "https://example.test/direct.png"
    assert await downloader.resolve_image_url(object(), url) == url


async def test_resolve_image_url_rejects_unknown_handle() -> None:
    downloader = SignatureMediaDownloader(
        _FakeMessages([]),
        _FakeDirectory(),
    )
    with pytest.raises(MessageSendError, match="cached image file_id"):
        await downloader.resolve_image_url(object(), "missing-image")
