"""Offline tests for signature custom-face operations."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from qsick.signature.protocol import oidb
from qsick.signature.protocol.custom_face import (
    fetch_custom_face,
    fetch_custom_face_detail,
    modify_custom_face,
)
from qsick.signature.protocol.engine import QrLoginEngine
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_message,
    pb_string,
    pb_varint,
)


class _FakeClient:
    connected = True
    profile = SimpleNamespace(qq_version="3.2.36-55723")

    def __init__(self, body: bytes) -> None:
        self.body = body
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
        return SimpleNamespace(
            ret_code=0,
            extra="",
            payload=pb_varint(3, 0) + pb_bytes(4, self.body),
        )


def _params(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "emoji_id": 3,
        "res_id": "12345_0_0_0_9990E1BE9FE9C9A11C675F72815AE4ED_0_0",
        "md5": "9990e1be9fe9c9a11c675f72815ae4ed",
        "desc": "new description",
    }
    value.update(overrides)
    return value


async def test_modify_custom_face_sends_oidb_fields() -> None:
    client = _FakeClient(pb_varint(1, 0))
    result = await modify_custom_face(client, _params())
    assert result == {
        "emoji_id": 3,
        "res_id": "12345_0_0_0_9990E1BE9FE9C9A11C675F72815AE4ED_0_0",
        "md5": "9990e1be9fe9c9a11c675f72815ae4ed",
        "desc": "new description",
    }
    command, payload = client.calls[0]
    assert command == "OidbSvcTrpcTcp.0x902e_1"
    fields = pb_fields(payload)
    assert oidb.field_int(fields, 1) == 0x902E
    assert oidb.field_int(fields, 2) == 1
    assert oidb.field_int(fields, 12) == 0
    body = pb_fields(oidb.field_bytes(fields, 4))
    assert oidb.field_int(body, 1) == 1
    assert oidb.field_text(body, 2) == ""
    assert oidb.field_int(body, 3) == 3
    assert oidb.field_int(body, 12) == 1
    entry = pb_fields(oidb.field_bytes(body, 5))
    emoji = pb_fields(oidb.field_bytes(entry, 1))
    assert oidb.field_text(emoji, 1) == (
        "12345_0_0_0_9990E1BE9FE9C9A11C675F72815AE4ED_0_0"
    )
    assert oidb.field_text(emoji, 2) == (
        "9990E1BE9FE9C9A11C675F72815AE4ED"
    )
    assert oidb.field_text(entry, 2) == "new description"


async def test_modify_custom_face_allows_explicit_empty_desc() -> None:
    client = _FakeClient(pb_varint(1, 0))
    result = await modify_custom_face(client, _params(desc=""))
    assert result["desc"] == ""
    fields = pb_fields(client.calls[0][1])
    body = pb_fields(oidb.field_bytes(fields, 4))
    entry = pb_fields(oidb.field_bytes(body, 5))
    assert oidb.field_text(entry, 2) == ""


async def test_modify_custom_face_validates_params() -> None:
    client = _FakeClient(b"")
    with pytest.raises(MessageSendError, match="requires desc"):
        params = _params()
        params.pop("desc")
        await modify_custom_face(client, params)
    with pytest.raises(MessageSendError, match="requires res_id"):
        await modify_custom_face(client, _params(res_id=""))
    with pytest.raises(MessageSendError, match="32 hexadecimal"):
        await modify_custom_face(client, _params(md5="not-a-md5"))
    assert client.calls == []


async def test_modify_custom_face_raises_on_body_retcode() -> None:
    client = _FakeClient(pb_varint(1, 5) + pb_string(2, "bad"))
    with pytest.raises(MessageSendError) as caught:
        await modify_custom_face(client, _params())
    assert caught.value.code == 5
    assert "bad" in str(caught.value)


async def test_engine_modify_custom_face_dispatches_to_oidb(
    tmp_path: Path,
) -> None:
    client = _FakeClient(pb_varint(1, 0))
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = client
    engine._state["logged_in"] = True
    result = await engine.send("modify_custom_face", _params())
    assert result["res_id"].startswith("12345_")
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x902e_1"


class _RawClient:
    connected = True
    uin = 12345
    profile = SimpleNamespace(qq_version="3.2.36-55723")

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.calls: list[tuple[str, bytes, bool]] = []

    async def call(
        self,
        command: str,
        payload: bytes,
        *,
        encrypt_type: str = "d2",
        timeout: float | None = None,
        sign: bool = True,
    ) -> Any:
        self.calls.append((command, payload, sign))
        return SimpleNamespace(ret_code=0, extra="", payload=self.body)


PLAIN_FACE = "12345_0_0_0_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA_0_0"
MARKET_FACE = "12345_0_0_1_BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB_789_2603"


def _face_list_response() -> bytes:
    item = (
        pb_string(1, PLAIN_FACE)
        + pb_string(1, MARKET_FACE)
        + pb_string(3, "qq_expression")
    )
    return pb_varint(1, 0) + pb_message(4, item)


class _DetailClient:
    connected = True
    uin = 12345
    profile = SimpleNamespace(qq_version="3.2.36-55723")

    def __init__(self, face_body: bytes, detail_body: bytes) -> None:
        self.face_body = face_body
        self.detail_body = detail_body
        self.calls: list[tuple[str, bytes, bool]] = []

    async def call(
        self,
        command: str,
        payload: bytes,
        *,
        encrypt_type: str = "d2",
        timeout: float | None = None,
        sign: bool = True,
    ) -> Any:
        self.calls.append((command, payload, sign))
        if command == "Faceroam.OpReq":
            return SimpleNamespace(
                ret_code=0, extra="", payload=self.face_body
            )
        return SimpleNamespace(
            ret_code=0,
            extra="",
            payload=pb_varint(3, 0) + pb_bytes(4, self.detail_body),
        )


def _detail_response() -> bytes:
    return (
        pb_varint(1, 0)
        + pb_message(
            4,
            pb_message(
                1,
                pb_string(1, PLAIN_FACE)
                + pb_string(2, "A" * 32),
            )
            + pb_string(3, "hello"),
        )
        + pb_message(
            4,
            pb_message(
                1,
                pb_string(1, MARKET_FACE)
                + pb_string(2, "B" * 32),
            )
            + pb_string(2, "legacy"),
        )
    )


async def test_fetch_custom_face_builds_hook_shaped_faces() -> None:
    client = _RawClient(_face_list_response())
    result = await fetch_custom_face(client, {"count": 2})
    assert result["count"] == 2
    faces = result["faces"]
    assert faces[0]["resId"] == PLAIN_FACE
    assert faces[0]["uin"] == "12345"
    assert faces[0]["md5"] == "A" * 32
    assert faces[0]["url"] == (
        f"https://p.qpic.cn/qq_expression/12345/{PLAIN_FACE}/0"
    )
    assert faces[0]["isMarkFace"] is False
    assert faces[1]["resId"] == MARKET_FACE
    assert faces[1]["isMarkFace"] is True
    assert faces[1]["emoId"] == 2603
    assert faces[1]["eId"] == "2603"
    assert faces[1]["epId"] == "789"
    assert faces[0]["emoPath"] == ""
    assert faces[0]["desc"] == ""

    command, payload, sign = client.calls[0]
    assert command == "Faceroam.OpReq"
    assert sign is False
    fields = pb_fields(payload)
    inner = pb_fields(oidb.field_bytes(fields, 1))
    assert oidb.field_int(inner, 1) == 1
    assert oidb.field_text(inner, 2) == ""
    assert oidb.field_text(inner, 3) == "3.2.36-55723"
    assert oidb.field_int(fields, 2) == 12345
    assert oidb.field_int(fields, 3) == 1
    assert oidb.field_int(fields, 6) == 1


async def test_fetch_custom_face_slices_to_requested_count() -> None:
    client = _RawClient(_face_list_response())
    result = await fetch_custom_face(client, {"count": 1})
    assert result["count"] == 1
    assert [face["resId"] for face in result["faces"]] == [PLAIN_FACE]


async def test_fetch_custom_face_raises_on_body_retcode() -> None:
    body = pb_varint(1, 7) + pb_string(2, "denied")
    with pytest.raises(MessageSendError) as caught:
        await fetch_custom_face(_RawClient(body), {})
    assert caught.value.code == 7
    assert "denied" in str(caught.value)


async def test_engine_fetch_custom_face_dispatches_to_faceroam(
    tmp_path: Path,
) -> None:
    client = _RawClient(_face_list_response())
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = client
    engine._state["logged_in"] = True
    result = await engine.send("fetch_custom_face", {"count": 1})
    assert result["count"] == 1
    assert client.calls[0][0] == "Faceroam.OpReq"


async def test_fetch_custom_face_detail_enriches_descriptions() -> None:
    client = _DetailClient(_face_list_response(), _detail_response())
    result = await fetch_custom_face_detail(client, {"count": 2})
    assert result["count"] == 2
    faces = result["faces"]
    assert len(faces) == 2
    assert faces[0] == {
        "emoji_id": PLAIN_FACE,
        "resId": PLAIN_FACE,
        "url": f"https://p.qpic.cn/qq_expression/12345/{PLAIN_FACE}/0",
        "md5": "A" * 32,
        "desc": "hello",
    }
    assert faces[1]["resId"] == MARKET_FACE
    assert faces[1]["desc"] == "legacy"
    assert [call[0] for call in client.calls] == [
        "Faceroam.OpReq",
        "OidbSvcTrpcTcp.0x902e_1",
    ]
    fields = pb_fields(client.calls[1][1])
    assert oidb.field_int(fields, 1) == 0x902E
    assert oidb.field_int(fields, 2) == 1
    assert oidb.field_int(fields, 12) == 1
    body = pb_fields(oidb.field_bytes(fields, 4))
    assert oidb.field_int(body, 1) == 1
    assert oidb.field_int(body, 3) == 2
    emojis = oidb.all_messages(body, 4)
    assert len(emojis) == 2
    assert oidb.field_text(emojis[0], 1) == PLAIN_FACE
    assert oidb.field_text(emojis[0], 2) == "A" * 32


async def test_fetch_custom_face_detail_defaults_missing_description() -> None:
    client = _DetailClient(
        _face_list_response(),
        pb_varint(1, 0)
        + pb_message(
            4,
            pb_message(
                1,
                pb_string(1, PLAIN_FACE)
                + pb_string(2, "A" * 32),
            )
            + pb_string(3, "hello"),
        ),
    )
    result = await fetch_custom_face_detail(client, {"count": 2})
    assert result["faces"][0]["desc"] == "hello"
    assert result["faces"][1]["desc"] == ""


async def test_fetch_custom_face_detail_zero_count_makes_no_call() -> None:
    client = _DetailClient(_face_list_response(), _detail_response())
    result = await fetch_custom_face_detail(client, {"count": 0})
    assert result == {"count": 0, "faces": []}
    assert client.calls == []


async def test_engine_fetch_custom_face_detail_dispatches_to_oidb(
    tmp_path: Path,
) -> None:
    client = _DetailClient(_face_list_response(), _detail_response())
    engine = QrLoginEngine(session_path=tmp_path / "session.json")
    engine._client = client
    engine._state["logged_in"] = True
    result = await engine.send("fetch_custom_face_detail", {"count": 1})
    assert result["count"] == 1
    assert len(result["faces"]) == 1
    assert client.calls[0][0] == "Faceroam.OpReq"
    assert client.calls[1][0] == "OidbSvcTrpcTcp.0x902e_1"
