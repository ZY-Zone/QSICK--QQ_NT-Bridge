"""Message-page voice downloads are transcoded to MP3 and named by message id."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture()
def webui(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from qsick.config import RuntimeConfig
    from qsick.protocol.message import Message
    from qsick.runtime import Runtime
    from qsick.webui.app import create_app

    runtime = Runtime(RuntimeConfig(data_dir=str(tmp_path / "data")))
    monkeypatch.setattr("qsick.webui.app._QSICK_ROOT", tmp_path / "root")
    return SimpleNamespace(
        client=TestClient(create_app(runtime)),
        runtime=runtime,
        message=Message,
        tmp_path=tmp_path,
    )


def _record_message(Message, message_id: int, path: Path):
    return Message.from_payload({
        "message_id": message_id,
        "time": 2,
        "chat": {"type": "group", "id": 10001},
        "elements": [{
            "type": "record",
            "data": {
                "path": str(path),
                "file_name": "voice.amr",
                "file_id": "voice-uuid",
                "duration": 3,
            },
        }],
        "sender": {"uin": 10002, "nickname": "tester"},
    })


def test_record_download_is_transcoded_to_mp3_named_by_message_id(webui, monkeypatch):
    raw = webui.tmp_path / "voice.amr"
    raw.write_bytes(b"\x02#!SILK_V3fake")
    webui.runtime.cache_store.put(_record_message(webui.message, 701, raw))

    calls = []

    def fake_transcode(data: bytes, out_format: str) -> bytes:
        calls.append((data, out_format))
        return b"ID3fake-mp3"

    monkeypatch.setattr("qsick.webui.app.audio_mod.transcode", fake_transcode)

    response = webui.client.get("/messages/media/701/0", follow_redirects=False)

    assert response.status_code in (302, 307), response.text
    assert response.headers["location"] == "/downloads/701.mp3"
    assert calls == [(raw.read_bytes(), "mp3")]

    download = webui.client.get(response.headers["location"])
    assert download.status_code == 200
    assert download.content == b"ID3fake-mp3"
    assert 'filename="701.mp3"' in download.headers.get("content-disposition", "")


def test_record_download_honors_the_configured_format(webui, monkeypatch):
    raw = webui.tmp_path / "voice.amr"
    raw.write_bytes(b"voice")
    webui.runtime.cache_store.put(_record_message(webui.message, 703, raw))
    webui.runtime.config.webui.record_download_format = "wav"

    calls = []

    def fake_transcode(data: bytes, out_format: str) -> bytes:
        calls.append(out_format)
        return b"RIFFfake-wav"

    monkeypatch.setattr("qsick.webui.app.audio_mod.transcode", fake_transcode)

    response = webui.client.get("/messages/media/703/0", follow_redirects=False)

    assert response.status_code in (302, 307), response.text
    assert response.headers["location"] == "/downloads/703.wav"
    assert calls == ["wav"]
    assert webui.client.get(response.headers["location"]).content == b"RIFFfake-wav"


def test_an_unsupported_configured_format_falls_back_to_mp3(webui, monkeypatch):
    raw = webui.tmp_path / "voice.amr"
    raw.write_bytes(b"voice")
    webui.runtime.cache_store.put(_record_message(webui.message, 704, raw))
    webui.runtime.config.webui.record_download_format = "not-an-audio-format"

    calls = []

    def fake_transcode(data: bytes, out_format: str) -> bytes:
        calls.append(out_format)
        return b"ID3fallback"

    monkeypatch.setattr("qsick.webui.app.audio_mod.transcode", fake_transcode)

    response = webui.client.get("/messages/media/704/0", follow_redirects=False)

    assert response.status_code in (302, 307), response.text
    assert response.headers["location"] == "/downloads/704.mp3"
    assert calls == ["mp3"]


def test_an_unavailable_configured_encoder_falls_back_to_mp3(webui, monkeypatch):
    raw = webui.tmp_path / "voice.amr"
    raw.write_bytes(b"voice")
    webui.runtime.cache_store.put(_record_message(webui.message, 705, raw))
    webui.runtime.config.webui.record_download_format = "wav"

    calls = []

    def fake_transcode(data: bytes, out_format: str) -> bytes:
        calls.append(out_format)
        if out_format == "wav":
            raise RuntimeError("wav encoder unavailable")
        return b"ID3fallback"

    monkeypatch.setattr("qsick.webui.app.audio_mod.transcode", fake_transcode)

    response = webui.client.get("/messages/media/705/0", follow_redirects=False)

    assert response.status_code in (302, 307), response.text
    assert response.headers["location"] == "/downloads/705.mp3"
    assert calls == ["wav", "mp3"]


def test_record_in_package_keeps_the_mp3_name(webui, monkeypatch):
    import io
    import zipfile

    record = webui.tmp_path / "voice.amr"
    record.write_bytes(b"voice")
    image = webui.tmp_path / "picture.png"
    image.write_bytes(b"image")

    from qsick.protocol.elements import Element

    message = _record_message(webui.message, 702, record)
    message.elements.append(Element("image", {"path": str(image), "file_name": "picture.png"}))
    webui.runtime.cache_store.put(message)

    monkeypatch.setattr("qsick.webui.app.audio_mod.transcode", lambda data, out_format: b"mp3")
    monkeypatch.setattr("qsick.downloads.find_7z", lambda: None)

    response = webui.client.get("/messages/package/702", follow_redirects=False)
    assert response.status_code in (302, 307), response.text
    archive = webui.client.get(response.headers["location"])
    assert archive.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        assert set(bundle.namelist()) == {"702.mp3", "picture.png"}
