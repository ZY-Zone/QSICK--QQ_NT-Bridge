"""一条消息有多个可下载元素时，消息页只给一个“下载整包”，服务端把它们打成一个包。

单元素仍走原来的逐元素按钮；整包端点复用 `message_media` 的下载分支，只负责收集与打包。
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def webui(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from qsick.config import RuntimeConfig
    from qsick.protocol.message import Message
    from qsick.runtime import Runtime
    from qsick.webui.app import create_app

    runtime = Runtime(RuntimeConfig(data_dir=str(tmp_path / "data")))
    monkeypatch.setattr("qsick.webui.app._QSICK_ROOT", tmp_path / "root")

    def put(message):
        runtime.cache_store.put(message)
        return message

    return SimpleNamespace(
        client=TestClient(create_app(runtime)),
        runtime=runtime,
        put=put,
        message=Message,
        tmp_path=tmp_path,
    )


def _message_with_files(Message, message_id: int, paths: list[Path]):
    elements = []
    for index, path in enumerate(paths):
        elements.append({
            "type": "image",
            "data": {"path": str(path), "file_name": f"part-{index}.txt"},
        })
    return Message.from_payload({
        "message_id": message_id,
        "time": 2,
        "chat": {"type": "group", "id": 10001},
        "elements": elements,
        "sender": {"uin": 10002, "nickname": "tester"},
    })


def test_multiple_attachments_collapse_to_one_package_button(webui):
    first = webui.tmp_path / "a.txt"
    second = webui.tmp_path / "b.txt"
    first.write_text("a", encoding="utf-8")
    second.write_text("b", encoding="utf-8")
    message = _message_with_files(webui.message, 501, [first, second])
    webui.put(message)

    page = webui.client.get("/messages")

    assert page.status_code == 200
    assert "下载整包" in page.text
    assert f"/messages/package/501" in page.text
    assert f"/messages/media/501/" not in page.text


def test_single_attachment_keeps_the_direct_button(webui):
    only = webui.tmp_path / "only.txt"
    only.write_text("only", encoding="utf-8")
    webui.put(_message_with_files(webui.message, 502, [only]))

    page = webui.client.get("/messages")

    assert "下载整包" not in page.text
    assert "/messages/media/502/0" in page.text


def test_package_download_contains_every_element(webui, monkeypatch):
    first = webui.tmp_path / "first.txt"
    second = webui.tmp_path / "second.txt"
    first.write_text("first body", encoding="utf-8")
    second.write_text("second body", encoding="utf-8")
    webui.put(_message_with_files(webui.message, 503, [first, second]))

    # CI 上没有 7-Zip 时走 zip；这里固定走 zip，便于用标准库读内容。
    monkeypatch.setattr("qsick.downloads.find_7z", lambda: None)

    response = webui.client.get("/messages/package/503", follow_redirects=False)
    assert response.status_code in (302, 307), response.text
    location = response.headers["location"]
    assert location.startswith("/downloads/")

    archive = webui.client.get(location)
    assert archive.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        names = set(bundle.namelist())
        # 文件名取元素自带的 file_name。
        assert names == {"part-0.txt", "part-1.txt"}, names
        contents = {
            name: bundle.read(name).decode("utf-8", "replace")
            for name in names
        }
    assert "first body" in contents.values()
    assert "second body" in contents.values()


def test_package_directory_prefers_7z_when_available(tmp_path):
    from qsick import downloads

    seven = downloads.find_7z()
    if not seven:
        pytest.skip("这台机器没有 7-Zip")
    staging = downloads.new_package_dir(tmp_path / "downloads")
    (staging / "hello.txt").write_text("hello", encoding="utf-8")
    try:
        packed = downloads.package_directory(staging, "demo")
        assert packed["kind"] == "7z"
        assert packed["path"].read_bytes().startswith(b"7z\xbc\xaf\x27\x1c")
    finally:
        import shutil
        shutil.rmtree(staging, ignore_errors=True)


def _forward_message(Message, message_id: int):
    return Message.from_payload({
        "message_id": message_id,
        "time": 3,
        "chat": {"type": "group", "id": 10001},
        "elements": [{"type": "forward", "data": {
            "res_id": "res-1",
            "file_name": "6cff2a25-d0f0-4f67-b44a-db7777c11d6a",
            "summary": "查看1条转发消息",
        }}],
        "sender": {"uin": 10002, "nickname": "tester"},
    })


def test_merged_forward_has_a_download_button(webui):
    webui.put(_forward_message(webui.message, 601))

    page = webui.client.get("/messages")

    assert "下载聊天记录" in page.text
    assert "/messages/media/601/0" in page.text
    assert "下载整包" not in page.text


def test_merged_forward_downloads_as_json(webui):
    webui.put(_forward_message(webui.message, 602))

    async def invoke(name, params=None):
        assert name == "get_forward_msg", name
        return {"status": "ok", "retcode": 0, "data": {
            "message": [{"sender": {"uin": 1, "nickname": "a"}, "time": 1,
                         "content": [{"type": "text", "data": {"text": "inside"}}]}],
            "messages": [],
        }}

    webui.runtime.invoke = invoke  # type: ignore[method-assign]
    response = webui.client.get("/messages/media/602/0", follow_redirects=False)

    assert response.status_code in (302, 307), response.text
    location = response.headers["location"]
    assert location.startswith("/downloads/")
    downloaded = webui.client.get(location)
    assert downloaded.status_code == 200
    payload = json.loads(downloaded.content)
    assert payload["message_id"] == 602
    assert payload["forward"]["message"][0]["content"][0]["data"]["text"] == "inside"


def test_forward_and_media_are_packaged_together(webui, monkeypatch):
    image = webui.tmp_path / "inside.png"
    image.write_bytes(b"png")
    message = _forward_message(webui.message, 603)
    message.elements.append(webui.message.from_payload({
        "message_id": 603,
        "elements": [{"type": "image", "data": {"path": str(image), "file_name": "inside.png"}}],
    }).elements[0])
    webui.put(message)

    async def invoke(name, params=None):
        return {"status": "ok", "retcode": 0, "data": {"message": [], "messages": []}}

    webui.runtime.invoke = invoke  # type: ignore[method-assign]
    monkeypatch.setattr("qsick.downloads.find_7z", lambda: None)

    page = webui.client.get("/messages")
    assert "下载整包" in page.text
    response = webui.client.get("/messages/package/603", follow_redirects=False)
    assert response.status_code in (302, 307), response.text
    archive = webui.client.get(response.headers["location"])
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        names = bundle.namelist()
        assert any(name.endswith(".json") for name in names), names
        assert any(name.endswith("inside.png") for name in names), names
