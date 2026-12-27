"""Offline tests for signature qun.qq.com group-notice write ops."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qsick.signature.protocol import engine as engine_module
from qsick.signature.protocol import qun_notice
from qsick.signature.protocol.engine import QrLoginEngine
from qsick.signature.protocol.errors import MessageSendError

JAR = {"skey": "skey", "p_skey": "pskey", "uin": "o123"}


class _FakeQzone:
    async def fetch(self, client: Any, uin: int) -> dict[str, Any]:
        return {"client_key": "client-key", "key_index": 44}


async def test_qun_cookie_jar_uses_client_key_and_qun_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    async def fake_cookie_jar(
        client_key: str, key_index: int, uin: str, domain: str
    ) -> dict[str, str]:
        seen.update(
            client_key=client_key,
            key_index=key_index,
            uin=uin,
            domain=domain,
        )
        return dict(JAR)

    monkeypatch.setattr(qun_notice, "cookie_jar", fake_cookie_jar)
    jar = await qun_notice._qun_cookie_jar(None, _FakeQzone(), 12345)
    assert jar == JAR
    assert seen == {
        "client_key": "client-key",
        "key_index": 44,
        "uin": "12345",
        "domain": "qun.qq.com",
    }


async def test_qun_cookie_jar_requires_client_key() -> None:
    class MissingKey:
        async def fetch(self, client: Any, uin: int) -> dict[str, Any]:
            return {"key_index": 19}

    with pytest.raises(MessageSendError, match="clientKey"):
        await qun_notice._qun_cookie_jar(None, MissingKey(), 12345)


async def test_upload_group_notice_image_parses_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_cookies(client: Any, qzone: Any, uin: int) -> dict[str, str]:
        return dict(JAR)

    seen: dict[str, Any] = {}

    async def fake_post(jar: dict[str, str], image: bytes, filename: str) -> str:
        seen.update(jar=jar, image=image, filename=filename)
        return json.dumps({
            "ec": 0,
            "id": (
                "{&quot;id&quot;:&quot;pic-1&quot;,"
                "&quot;w&quot;:&quot;640&quot;,"
                "&quot;h&quot;:&quot;360&quot;}"
            ),
        })

    monkeypatch.setattr(qun_notice, "_qun_cookie_jar", fake_cookies)
    monkeypatch.setattr(qun_notice, "_post_image", fake_post)
    path = tmp_path / "notice.png"
    path.write_bytes(b"\x89PNG\r\n")
    result = await qun_notice.upload_group_notice_image(
        None, _FakeQzone(), 12345,
        {"group_id": 456, "file_path": str(path)},
    )
    assert result == {
        "group_id": 456,
        "pic_id": "pic-1",
        "width": 640,
        "height": 360,
    }
    assert seen["jar"] == JAR
    assert seen["image"] == b"\x89PNG\r\n"
    assert seen["filename"] == "notice.png"


def test_image_upload_response_rejects_errors() -> None:
    with pytest.raises(MessageSendError, match="ec=14"):
        qun_notice.parse_image_upload_response(
            json.dumps({"ec": 14, "em": "denied"})
        )
    with pytest.raises(MessageSendError, match="invalid JSON"):
        qun_notice.parse_image_upload_response("not json")
    with pytest.raises(MessageSendError, match="malformed"):
        qun_notice.parse_image_upload_response(
            json.dumps({"ec": 0, "id": '{"id":"pic","w":0,"h":10}'})
        )


async def test_delete_group_notice_uses_web_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_cookies(client: Any, qzone: Any, uin: int) -> dict[str, str]:
        return dict(JAR)

    seen: dict[str, Any] = {}

    async def fake_request(
        url: str, *, method: str, body: bytes, jar: dict[str, str],
        referer: str = "",
    ) -> Any:
        seen.update(url=url, method=method, body=body, jar=jar)
        return {"ec": 0}

    monkeypatch.setattr(qun_notice, "_qun_cookie_jar", fake_cookies)
    monkeypatch.setattr(qun_notice, "_request_json", fake_request)
    result = await qun_notice.delete_group_notice(
        None, _FakeQzone(), 12345,
        {"group_id": 456, "notice_id": "fid-1"},
    )
    assert result == {"group_id": 456, "notice_id": "fid-1", "ok": True}
    assert "del_feed" in seen["url"]
    assert seen["method"] == "POST"
    assert seen["jar"] == JAR
    assert b"fid=fid-1" in seen["body"]
    assert b"qid=456" in seen["body"]
    assert b"bkn=" in seen["body"]


async def test_delete_group_notice_rejects_web_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_cookies(client: Any, qzone: Any, uin: int) -> dict[str, str]:
        return dict(JAR)

    async def fake_request(*args: Any, **kwargs: Any) -> Any:
        return {"ec": 1, "em": "denied"}

    monkeypatch.setattr(qun_notice, "_qun_cookie_jar", fake_cookies)
    monkeypatch.setattr(qun_notice, "_request_json", fake_request)
    with pytest.raises(MessageSendError, match="denied"):
        await qun_notice.delete_group_notice(
            None, _FakeQzone(), 12345,
            {"group_id": 456, "fid": "fid-1"},
        )


async def test_engine_group_notice_ops_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    async def fake_upload(
        client: Any, qzone: Any, uin: int, params: dict[str, Any]
    ) -> dict[str, Any]:
        seen.append(("upload", dict(params)))
        return {"group_id": 456, "pic_id": "pic-1", "width": 1, "height": 2}

    async def fake_delete(
        client: Any, qzone: Any, uin: int, params: dict[str, Any]
    ) -> dict[str, Any]:
        seen.append(("delete", dict(params)))
        return {"group_id": 456, "notice_id": "fid-1", "ok": True}

    monkeypatch.setattr(
        engine_module, "upload_group_notice_image", fake_upload
    )
    monkeypatch.setattr(
        engine_module, "delete_group_notice", fake_delete
    )
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = SimpleNamespace(connected=True)
    engine._state["logged_in"] = True
    engine._state["uin"] = 12345
    uploaded = await engine.send(
        "_upload_group_notice_image",
        {"group_id": 456, "file_path": "notice.png"},
    )
    deleted = await engine.send(
        "_del_group_notice", {"group_id": 456, "notice_id": "fid-1"}
    )
    assert uploaded["pic_id"] == "pic-1"
    assert deleted["ok"] is True
    assert [name for name, _ in seen] == ["upload", "delete"]
