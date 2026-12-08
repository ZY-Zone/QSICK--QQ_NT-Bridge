"""A cached video has no URL; it must go through download_file/media.download."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (str(ROOT), str(ROOT / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)


@pytest.fixture()
def webui(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from qsick.config import RuntimeConfig
    from qsick.protocol.message import Message
    from qsick.runtime import Runtime
    from qsick.webui.app import create_app

    runtime = Runtime(RuntimeConfig(data_dir=str(tmp_path / "data")))
    monkeypatch.setattr("qsick.webui.app._QSICK_ROOT", tmp_path / "root")
    client = TestClient(create_app(runtime))
    return SimpleNamespace(client=client, runtime=runtime, message=Message, tmp_path=tmp_path)


def video_message(Message, *, element_id="7714698395781247256", message_id=7788915430976382188):
    return Message.from_payload({
        "message_id": message_id,
        "time": 1,
        "chat": {"type": "group", "id": 2169010946},
        "elements": [{"type": "video", "data": {
            "file_id": "4c811bc15b7079732031b987eb154083",
            "file_name": "sample-5s-360p.mp4",
            "file_size": "1137884",
            "path": "Z:/does-not-exist/sample.mp4",
            "element_id": element_id,
            "duration": 6,
        }}],
        "sender": {"uin": 3905548034, "nickname": "test"},
        "account": "3905548034",
    })


def test_video_is_fetched_through_download_file(webui):
    message = video_message(webui.message)
    webui.runtime.cache_store.put(message)

    staged = webui.tmp_path / "client-video.mp4"
    staged.write_bytes(b"fake mp4 bytes")
    asked: list[tuple[str, dict]] = []

    async def invoke(name, params=None):
        asked.append((name, dict(params or {})))
        return {"status": "ok", "retcode": 0, "data": {"file_path": str(staged)}}

    webui.runtime.invoke = invoke  # type: ignore[method-assign]
    response = webui.client.get(
        f"/messages/media/{message.message_id}/0", follow_redirects=False)

    assert response.status_code in (302, 307), response.text
    assert asked and asked[0][0] == "download_file"
    params = asked[0][1]
    assert params["message_id"] == str(message.message_id)
    assert params["element_id"] == "7714698395781247256"
    assert params["chat_type"] == "group"
    assert params["chat_id"] == 2169010946
    location = response.headers["location"]
    assert location.startswith("/downloads/")
    saved = webui.tmp_path / "root" / "downloads" / Path(location).name
    assert saved.is_file() and saved.read_bytes() == b"fake mp4 bytes"


def test_video_without_element_id_is_a_clear_409(webui):
    message = video_message(webui.message, element_id="")
    webui.runtime.cache_store.put(message)

    async def invoke(name, params=None):  # pragma: no cover - must not run
        raise AssertionError("download_file must not be called without element_id")

    webui.runtime.invoke = invoke  # type: ignore[method-assign]
    response = webui.client.get(
        f"/messages/media/{message.message_id}/0", follow_redirects=False)
    assert response.status_code == 409
    assert "element_id" in response.text


def test_video_download_failure_is_reported_not_hidden(webui):
    message = video_message(webui.message)
    webui.runtime.cache_store.put(message)

    async def invoke(name, params=None):
        return {"status": "failed", "retcode": 1502, "data": None,
                "message": "rich-media download did not confirm"}

    webui.runtime.invoke = invoke  # type: ignore[method-assign]
    response = webui.client.get(
        f"/messages/media/{message.message_id}/0", follow_redirects=False)
    assert response.status_code == 502
    assert "rich-media download did not confirm" in response.text
