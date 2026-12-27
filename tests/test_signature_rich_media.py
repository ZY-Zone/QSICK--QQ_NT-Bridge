"""Signature transport NTV2 image and voice upload tests."""

from __future__ import annotations

import base64
import hashlib
import io
import math
import struct
from types import SimpleNamespace

import httpx
import pytest

from qsick.onebot import audio
from qsick.signature.protocol.errors import MessageSendError
from qsick.signature.protocol.rich_media import (
    MAX_IMAGE_BYTES,
    RecordData,
    RichMediaUploader,
    build_http_conn_request,
    build_image_upload_request,
    build_record_upload_request,
    fetch_highway_session,
    load_image,
    load_record,
)
from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
    varint,
)

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
MD5_HEX = hashlib.md5(PNG_1X1).hexdigest()
SHA1_HEX = hashlib.sha1(PNG_1X1).hexdigest()


def _fixed32(field: int, raw: bytes) -> bytes:
    return varint((field << 3) | 5) + raw


def _msg_info() -> bytes:
    file_type = pb_varint(1, 1) + pb_varint(2, 1001)
    file_info = (
        pb_varint(1, len(PNG_1X1))
        + pb_string(2, MD5_HEX)
        + pb_string(3, SHA1_HEX)
        + pb_string(4, f"{MD5_HEX}.png")
        + pb_message(5, file_type)
        + pb_varint(6, 1)
        + pb_varint(7, 1)
        + pb_varint(8, 0)
        + pb_varint(9, 1)
    )
    index = pb_message(1, file_info) + pb_string(2, "file-uuid-1")
    picture = (
        pb_string(1, "/download")
        + pb_message(2, pb_string(1, "?appid=1406&fileid=file-uuid-1"))
        + pb_string(3, "multimedia.nt.qq.com.cn")
    )
    body = pb_message(1, index) + pb_message(2, picture) + pb_varint(5, 1)
    ext = pb_message(1, pb_varint(1, 0) + pb_string(2, "server summary"))
    return pb_message(1, body) + pb_message(2, ext)


def _upload_response(*, u_key: str = "u-key-xyz") -> bytes:
    upload = (
        pb_string(1, u_key)
        + pb_message(
            3,
            pb_varint(1, int.from_bytes(bytes((10, 1, 2, 3)), "little"))
            + pb_varint(2, 8080),
        )
        + pb_message(6, _msg_info())
        + pb_bytes(8, b"legacy-compat")
    )
    ntv2 = pb_message(1, pb_varint(2, 0)) + pb_message(2, upload)
    return pb_varint(3, 0) + pb_bytes(4, ntv2)


def _session_response() -> bytes:
    address = _fixed32(2, bytes((127, 0, 0, 1))) + pb_varint(3, 443)
    service = pb_varint(1, 1) + pb_message(2, address)
    inner = pb_bytes(1, b"sig-session-123") + pb_message(3, service)
    return pb_bytes(0x501, inner)


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes, dict]] = []
        self.uin = 123456789
        self.a2 = b"a2-ticket"
        self.profile = SimpleNamespace(app_id=1600001615)

    async def call(self, command: str, payload: bytes, **kwargs):
        self.calls.append((command, payload, kwargs))
        if command == "OidbSvcTrpcTcp.0x11c5_100":
            return SimpleNamespace(
                ret_code=0, extra="", payload=_upload_response()
            )
        if command == "HttpConn.0x6ff_501":
            return SimpleNamespace(
                ret_code=0, extra="", payload=_session_response()
            )
        raise AssertionError(f"unexpected SSO command {command}")


def _highway_response_frame() -> bytes:
    head = pb_varint(3, 0) + pb_message(2, pb_varint(5, 0))
    return b"\x28" + len(head).to_bytes(4, "big") + b"\x00\x00\x00\x00" + head + b"\x29"


def _parse_picture_ext(msg_info: bytes) -> dict[int, list]:
    top = pb_fields(msg_info)
    ext = pb_fields(pb_first(top, 2).as_bytes())
    pic = pb_fields(pb_first(ext, 1).as_bytes())
    return pic


def _record_data() -> RecordData:
    rate = audio.PCM_SAMPLE_RATE
    pcm = b"".join(
        struct.pack("<h", int(9000 * math.sin(2 * math.pi * 440 * i / rate)))
        for i in range(int(rate * 0.4))
    )
    silk = audio.pcm_to_silk(pcm)
    md5 = hashlib.md5(silk).digest()
    sha1 = hashlib.sha1(silk).digest()
    return RecordData(
        content=silk,
        md5=md5,
        sha1=sha1,
        md5_hex=md5.hex(),
        sha1_hex=sha1.hex(),
        file_name=f"{md5.hex()}.amr",
        duration=1,
    )


def _record_msg_info(record: RecordData) -> bytes:
    file_type = pb_varint(1, 3) + pb_varint(4, 1)
    file_info = (
        pb_varint(1, record.file_size)
        + pb_string(2, record.md5_hex)
        + pb_string(3, record.sha1_hex)
        + pb_string(4, record.file_name)
        + pb_message(5, file_type)
        + pb_varint(8, record.duration)
    )
    index = pb_message(1, file_info) + pb_string(2, "record-uuid-1")
    body = pb_message(1, index) + pb_varint(5, 1)
    ext = pb_message(
        3,
        pb_bytes(11, b"\x08\x00\x38\x00") + pb_bytes(12, b""),
    )
    return pb_message(1, body) + pb_message(2, ext)


def _record_upload_response(
    record: RecordData, compat: bytes = b""
) -> bytes:
    upload = (
        pb_string(1, "u-key-voice")
        + pb_message(
            3,
            pb_varint(1, int.from_bytes(bytes((10, 1, 2, 3)), "little"))
            + pb_varint(2, 8080),
        )
        + pb_message(6, _record_msg_info(record))
        + (pb_bytes(8, compat) if compat else b"")
    )
    ntv2 = pb_message(1, pb_varint(2, 0)) + pb_message(2, upload)
    return pb_varint(3, 0) + pb_bytes(4, ntv2)


class _RecordFakeClient:
    def __init__(self, record: RecordData, compat: bytes = b"") -> None:
        self.record = record
        self.compat = compat
        self.calls: list[tuple[str, bytes, dict]] = []
        self.uin = 123456789
        self.a2 = b"a2-ticket"
        self.profile = SimpleNamespace(app_id=1600001615)

    async def call(self, command: str, payload: bytes, **kwargs):
        self.calls.append((command, payload, kwargs))
        if command == "OidbSvcTrpcTcp.0x126d_100":
            return SimpleNamespace(
                ret_code=0,
                extra="",
                payload=_record_upload_response(self.record, self.compat),
            )
        if command == "HttpConn.0x6ff_501":
            return SimpleNamespace(
                ret_code=0, extra="", payload=_session_response()
            )
        raise AssertionError(f"unexpected SSO command {command}")


@pytest.mark.asyncio
async def test_private_image_upload_preflight_highway_and_result() -> None:
    client = _FakeClient()
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_highway_response_frame())

    uploader = RichMediaUploader(http_transport=httpx.MockTransport(handler))
    uploaded = await uploader.upload_image(
        client,
        data={
            "file_id": "base64://" + base64.b64encode(PNG_1X1).decode(),
            "sub_type": 1,
            "summary": "[动画表情]",
        },
        is_group=False,
        group_uin=None,
        target_uid="u_target",
        uin=123456789,
        sign=False,
    )

    assert len(captured) == 1
    request = captured[0]
    assert request.url.path == "/cgi-bin/httpconn"
    assert request.url.params["htcmd"] == "0x6FF0087"
    assert request.url.params["uin"] == "123456789"
    assert request.headers["user-agent"].startswith("Mozilla/5.0")
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x11c5_100"
    assert client.calls[0][2]["sign"] is False
    assert client.calls[1][0] == "HttpConn.0x6ff_501"
    assert client.calls[1][2]["sign"] is False

    envelope = pb_fields(client.calls[0][1])
    assert pb_first(envelope, 1).as_int() == 0x11C5
    assert pb_first(envelope, 2).as_int() == 100
    assert pb_first(envelope, 12).as_int() == 1  # UIN-form OIDB
    ntv2 = pb_fields(pb_first(envelope, 4).as_bytes())
    head = pb_fields(pb_first(ntv2, 1).as_bytes())
    scene = pb_fields(pb_first(head, 2).as_bytes())
    c2c = pb_fields(pb_first(scene, 201).as_bytes())
    assert pb_first(scene, 200).as_int() == 1
    assert pb_first(c2c, 1).as_int() == 2
    assert pb_first(c2c, 2).as_text() == "u_target"

    frame = request.content
    assert frame[:1] == b"\x28" and frame[-1:] == b"\x29"
    head_len = int.from_bytes(frame[1:5], "big")
    body_len = int.from_bytes(frame[5:9], "big")
    highway_head = pb_fields(frame[9 : 9 + head_len])
    highway_body = frame[9 + head_len : 9 + head_len + body_len]
    assert highway_body == PNG_1X1
    base = pb_fields(pb_first(highway_head, 1).as_bytes())
    segment = pb_fields(pb_first(highway_head, 2).as_bytes())
    extend = pb_first(highway_head, 3).as_bytes()
    assert pb_first(base, 1).as_int() == 1
    assert pb_first(base, 2).as_text() == "123456789"
    assert pb_first(base, 3).as_text() == "PicUp.DataUp"
    assert pb_first(base, 6).as_int() == 1600001615
    assert pb_first(base, 7).as_int() == 16
    assert pb_first(base, 8).as_int() == 1003
    assert pb_first(segment, 2).as_int() == len(PNG_1X1)
    assert pb_first(segment, 4).as_int() == len(PNG_1X1)
    assert pb_first(segment, 6).as_bytes() == b"sig-session-123"
    assert pb_first(segment, 8).as_bytes() == hashlib.md5(PNG_1X1).digest()
    assert pb_first(segment, 9).as_bytes() == hashlib.md5(PNG_1X1).digest()
    ext = pb_fields(extend)
    assert pb_first(ext, 1).as_text() == "file-uuid-1"
    assert pb_first(ext, 2).as_text() == "u-key-xyz"
    assert pb_first(ext, 10).as_int() == 1024 * 1024
    assert pb_first(pb_fields(pb_first(ext, 11).as_bytes()), 1).as_bytes() == hashlib.sha1(PNG_1X1).digest()
    login_sig = pb_fields(pb_first(highway_head, 5).as_bytes())
    assert pb_first(login_sig, 1).as_int() == 8
    assert pb_first(login_sig, 3).as_int() == 1600001615

    assert uploaded.file_uuid == "file-uuid-1"
    assert uploaded.file_name == f"{MD5_HEX}.png"
    assert uploaded.file_size == len(PNG_1X1)
    assert uploaded.md5_hex == MD5_HEX
    assert uploaded.width == 1
    assert uploaded.height == 1
    assert uploaded.sub_type == 1
    assert uploaded.summary == "[动画表情]"
    assert uploaded.compat_qmsg == b"legacy-compat"
    assert uploaded.url == (
        "https://multimedia.nt.qq.com.cn/download?appid=1406&fileid=file-uuid-1"
    )
    pic = _parse_picture_ext(uploaded.msg_info)
    assert pb_first(pic, 1).as_int() == 1
    assert pb_first(pic, 2).as_text() == "[动画表情]"
    assert pb_first(pic, 11) is not None  # C2C reserve kept for the server


@pytest.mark.asyncio
async def test_image_upload_request_group_scene_and_group_reserve() -> None:
    image = await load_image(
        {
            "file_id": "base64://" + base64.b64encode(PNG_1X1).decode(),
            "sub_type": 1,
            "summary": "[动画表情]",
        }
    )
    body = build_image_upload_request(
        image,
        is_group=True,
        group_uin=987654321,
        target_uid="",
    )
    top = pb_fields(body)
    head = pb_fields(pb_first(top, 1).as_bytes())
    scene = pb_fields(pb_first(head, 2).as_bytes())
    group = pb_fields(pb_first(scene, 202).as_bytes())
    assert pb_first(scene, 200).as_int() == 2
    assert pb_first(scene, 201) is None
    assert pb_first(group, 1).as_int() == 987654321
    upload = pb_fields(pb_first(top, 2).as_bytes())
    ext = pb_fields(pb_first(upload, 6).as_bytes())
    pic = pb_fields(pb_first(ext, 1).as_bytes())
    assert pb_first(pic, 1).as_int() == 1
    assert pb_first(pic, 12) is not None
    reserve = pb_fields(pb_first(pic, 12).as_bytes())
    assert pb_first(reserve, 1).as_int() == 1


@pytest.mark.asyncio
async def test_source_limit_and_unsupported_image_are_rejected(tmp_path) -> None:
    with pytest.raises(Exception):
        await load_image({"file_id": "base64://" + "A" * 100}, max_bytes=4)
    with pytest.raises(Exception):
        await load_image(
            {"file_id": "base64://" + base64.b64encode(b"not an image").decode()}
        )
    assert MAX_IMAGE_BYTES >= 1024 * 1024

    path = tmp_path / "tiny.png"
    path.write_bytes(PNG_1X1)
    loaded = await load_image({"file_id": path.as_uri()})
    assert loaded.file_size == len(PNG_1X1)
    assert loaded.width == 1
    assert loaded.height == 1


@pytest.mark.asyncio
async def test_fetch_highway_session_rejects_missing_server_list() -> None:
    class EmptySessionClient:
        uin = 123456789
        a2 = b"a2-ticket"

        async def call(self, command: str, payload: bytes, **kwargs):
            assert command == "HttpConn.0x6ff_501"
            inner = pb_bytes(1, b"sig")
            return SimpleNamespace(
                ret_code=0, extra="", payload=pb_bytes(0x501, inner)
            )

    with pytest.raises(MessageSendError, match="no highway server list"):
        await fetch_highway_session(EmptySessionClient(), sign=False)


def test_http_conn_request_uses_current_fetch_highway_shape() -> None:
    request = build_http_conn_request(
        uin=123456789, a2=b"a2-ticket-xyz"
    )
    outer = pb_fields(request)
    assert pb_first(outer, 0x501) is not None
    body = pb_fields(pb_first(outer, 0x501).as_bytes())
    assert pb_first(body, 1).as_int() == 123456789
    assert pb_first(body, 2) is None
    assert pb_first(body, 3).as_int() == 16
    assert pb_first(body, 4).as_int() == 1
    assert pb_first(body, 5).as_bytes() == b"a2-ticket-xyz"
    assert pb_first(body, 6).as_int() == 3
    assert pb_first(body, 7).as_bytes() == b"".join(
        varint(value) for value in (1, 5, 10, 21)
    )
    assert pb_first(body, 8).as_int() == 2
    assert pb_first(body, 9).as_int() == 9
    assert pb_first(body, 10).as_int() == 8
    assert pb_first(body, 11) is None
    assert pb_first(body, 15).as_text() == "1.0.1"


def test_record_upload_request_shapes() -> None:
    pytest.importorskip("pysilk")
    record = _record_data()

    private = build_record_upload_request(
        record,
        is_group=False,
        target_uid="u_target",
        client_random_id=0x12345678,
    )
    top = pb_fields(private)
    head = pb_fields(pb_first(top, 1).as_bytes())
    common = pb_fields(pb_first(head, 1).as_bytes())
    assert pb_first(common, 1).as_int() == 4
    assert pb_first(common, 2).as_int() == 100
    scene = pb_fields(pb_first(head, 2).as_bytes())
    assert pb_first(scene, 101).as_int() == 2
    assert pb_first(scene, 102).as_int() == 3
    assert pb_first(scene, 200).as_int() == 1
    c2c = pb_fields(pb_first(scene, 201).as_bytes())
    assert pb_first(c2c, 1).as_int() == 2
    assert pb_first(c2c, 2).as_text() == "u_target"
    upload = pb_fields(pb_first(top, 2).as_bytes())
    assert pb_first(upload, 2).as_int() == 1
    assert pb_first(upload, 4).as_int() == 0x12345678
    assert pb_first(upload, 5).as_int() == 1
    upload_info = pb_fields(pb_first(upload, 1).as_bytes())
    assert pb_first(upload_info, 2).as_int() == 0
    file_info = pb_fields(pb_first(upload_info, 1).as_bytes())
    assert pb_first(file_info, 1).as_int() == record.file_size
    assert pb_first(file_info, 2).as_text() == record.md5_hex
    assert pb_first(file_info, 3).as_text() == record.sha1_hex
    assert pb_first(file_info, 4).as_text() == record.file_name
    assert pb_first(file_info, 8).as_int() == record.duration
    file_type = pb_fields(pb_first(file_info, 5).as_bytes())
    assert pb_first(file_type, 1).as_int() == 3
    assert pb_first(file_type, 4).as_int() == 1
    ext = pb_fields(pb_first(upload, 6).as_bytes())
    pic = pb_fields(pb_first(ext, 1).as_bytes())
    assert pb_first(pic, 2).as_text() == "Nya~"
    ptt = pb_fields(pb_first(ext, 3).as_bytes())
    assert pb_first(ptt, 11).as_bytes() == b"\x08\x00\x38\x00"
    assert pb_first(ptt, 12).as_bytes() == b""
    assert pb_first(ptt, 13).as_bytes() == bytes.fromhex(
        "9a010baa03040808120400000000"
    )

    group = build_record_upload_request(
        record,
        is_group=True,
        group_uin=123456,
        target_uid="",
        client_random_id=0x12345678,
    )
    top = pb_fields(group)
    head = pb_fields(pb_first(top, 1).as_bytes())
    common = pb_fields(pb_first(head, 1).as_bytes())
    assert pb_first(common, 1).as_int() == 1
    scene = pb_fields(pb_first(head, 2).as_bytes())
    assert pb_first(scene, 102).as_int() == 3
    assert pb_first(scene, 200).as_int() == 2
    group_scene = pb_fields(pb_first(scene, 202).as_bytes())
    assert pb_first(group_scene, 1).as_int() == 123456
    upload = pb_fields(pb_first(top, 2).as_bytes())
    assert pb_first(upload, 5).as_int() == 2
    ext = pb_fields(pb_first(upload, 6).as_bytes())
    ptt = pb_fields(pb_first(ext, 3).as_bytes())
    assert pb_first(ptt, 11).as_bytes() == b""
    assert pb_first(ptt, 12).as_bytes() == b"\x08\x00\x38\x00"
    assert pb_first(ptt, 13).as_bytes() == bytes.fromhex(
        "9a0107aa030408081200"
    )


@pytest.mark.asyncio
async def test_private_voice_upload_sends_ntv2_and_highway() -> None:
    pytest.importorskip("pysilk")
    record = _record_data()
    compat = pb_bytes(4, b"legacy-ptt")
    client = _RecordFakeClient(record, compat)
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, content=_highway_response_frame())

    uploader = RichMediaUploader(http_transport=httpx.MockTransport(handler))
    uploaded = await uploader.upload_record(
        client,
        data={
            "file_id": "base64://" + base64.b64encode(record.content).decode()
        },
        is_group=False,
        group_uin=None,
        target_uid="u_target",
        uin=123456789,
        sign=False,
        http_sign=False,
    )
    assert uploaded.msg_info == _record_msg_info(record)
    assert uploaded.compat_qmsg == compat
    assert uploaded.file_uuid == "record-uuid-1"
    assert uploaded.file_name == record.file_name
    assert uploaded.file_size == record.file_size
    assert uploaded.md5_hex == record.md5_hex
    assert uploaded.duration == record.duration

    assert len(captured) == 1
    assert client.calls[0][0] == "OidbSvcTrpcTcp.0x126d_100"
    assert client.calls[0][2]["sign"] is False
    assert client.calls[1][0] == "HttpConn.0x6ff_501"
    assert client.calls[1][2]["sign"] is False
    envelope = pb_fields(client.calls[0][1])
    assert pb_first(envelope, 1).as_int() == 0x126D
    assert pb_first(envelope, 2).as_int() == 100
    assert pb_first(envelope, 12).as_int() == 1
    ntv2 = pb_fields(pb_first(envelope, 4).as_bytes())
    head = pb_fields(pb_first(ntv2, 1).as_bytes())
    common = pb_fields(pb_first(head, 1).as_bytes())
    assert pb_first(common, 1).as_int() == 4
    assert pb_first(common, 2).as_int() == 100
    scene = pb_fields(pb_first(head, 2).as_bytes())
    assert pb_first(scene, 102).as_int() == 3
    assert pb_first(scene, 200).as_int() == 1
    upload = pb_fields(pb_first(ntv2, 2).as_bytes())
    upload_info = pb_fields(pb_first(upload, 1).as_bytes())
    file_info = pb_fields(pb_first(upload_info, 1).as_bytes())
    assert pb_first(file_info, 1).as_int() == record.file_size
    assert pb_first(file_info, 8).as_int() == record.duration

    frame = captured[0].content
    head_len = int.from_bytes(frame[1:5], "big")
    body_len = int.from_bytes(frame[5:9], "big")
    highway_head = pb_fields(frame[9 : 9 + head_len])
    highway_body = frame[9 + head_len : 9 + head_len + body_len]
    assert highway_body == record.content
    base = pb_fields(pb_first(highway_head, 1).as_bytes())
    assert pb_first(base, 8).as_int() == 1007


@pytest.mark.asyncio
async def test_load_record_converts_wav_to_silk() -> None:
    pytest.importorskip("pysilk")
    if not audio.ffmpeg_path():
        pytest.skip("需要 ffmpeg 或 imageio-ffmpeg")
    rate = audio.PCM_SAMPLE_RATE
    pcm = b"".join(
        struct.pack("<h", int(6000 * math.sin(2 * math.pi * 220 * i / rate)))
        for i in range(int(rate * 0.5))
    )
    wav = audio.pcm_to_wav(pcm)
    record = await load_record(
        {
            "file_id": "base64://" + base64.b64encode(wav).decode(),
        }
    )
    assert audio.is_silk(record.content)
    assert record.file_name == f"{record.md5_hex}.amr"
    assert record.duration >= 1
    assert record.voice_format == 1
