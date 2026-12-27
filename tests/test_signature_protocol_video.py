"""NTV2 video request, metadata and upload tests."""

from __future__ import annotations

import asyncio
import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from qsick.signature.protocol.proto import (
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)
from qsick.signature.protocol.rich_media import (
    RichMediaUploader,
    VideoData,
    VideoThumbnail,
    build_video_upload_request,
    load_video,
)
from qsick.signature.protocol import rich_media


def _video() -> VideoData:
    thumbnail = VideoThumbnail(
        content=b"\xff\xd8\xff\xd9",
        md5=bytes.fromhex("22" * 16),
        sha1=bytes.fromhex("33" * 20),
        md5_hex="22" * 16,
        sha1_hex="33" * 20,
        file_name="thumb.jpg",
        width=320,
        height=240,
        pic_format=1000,
        ext="jpg",
    )
    return VideoData(
        path=Path("ignored.mp4"),
        file_size=123456,
        md5=bytes.fromhex("11" * 16),
        sha1=bytes.fromhex("44" * 20),
        sha1_blocks=[
            bytes.fromhex("55" * 20),
            bytes.fromhex("44" * 20),
        ],
        file_name="clip.mp4",
        width=1280,
        height=720,
        duration=8,
        thumbnail=thumbnail,
    )


def _video_upload_fields(
    data: bytes,
) -> tuple[dict, dict, list[dict]]:
    root = pb_fields(data)
    upload = pb_fields(pb_first(root, 2).as_bytes())
    uploads = [pb_fields(item.as_bytes()) for item in upload.get(1, [])]
    return (
        pb_fields(pb_first(root, 1).as_bytes()),
        upload,
        uploads,
    )


@pytest.mark.parametrize("is_group", [True, False])
def test_video_upload_request_has_two_subfiles(is_group: bool) -> None:
    video = _video()
    request = build_video_upload_request(
        video,
        is_group=is_group,
        group_uin=123456 if is_group else None,
        target_uid="" if is_group else "u_peer",
        client_random_id=99,
    )
    req_head, upload, uploads = _video_upload_fields(request)
    common = pb_fields(pb_first(req_head, 1).as_bytes())
    assert pb_first(common, 1).as_int() == 3
    assert pb_first(common, 2).as_int() == 100
    scene = pb_fields(pb_first(req_head, 2).as_bytes())
    assert pb_first(scene, 101).as_int() == 2
    assert pb_first(scene, 102).as_int() == 2
    assert pb_first(scene, 200).as_int() == (2 if is_group else 1)
    if is_group:
        group = pb_fields(pb_first(scene, 202).as_bytes())
        assert pb_first(group, 1).as_int() == 123456
        assert pb_first(scene, 201) is None
    else:
        c2c = pb_fields(pb_first(scene, 201).as_bytes())
        assert pb_first(c2c, 1).as_int() == 2
        assert pb_first(c2c, 2).as_bytes() == b"u_peer"
        assert pb_first(scene, 202) is None
    client = pb_fields(pb_first(req_head, 3).as_bytes())
    assert pb_first(client, 1).as_int() == 2

    assert len(uploads) == 2
    assert [pb_first(item, 2).as_int() for item in uploads] == [0, 100]
    main = pb_fields(pb_first(uploads[0], 1).as_bytes())
    thumb = pb_fields(pb_first(uploads[1], 1).as_bytes())
    assert pb_first(main, 1).as_int() == 123456
    assert pb_first(main, 2).as_bytes() == b"11" * 16
    assert pb_first(main, 3).as_bytes() == b"44" * 20
    assert pb_first(main, 4).as_bytes() == b"clip.mp4"
    assert pb_first(pb_fields(pb_first(main, 5).as_bytes()), 1).as_int() == 2
    assert pb_first(main, 6).as_int() == (1280 if is_group else 0)
    assert pb_first(main, 7).as_int() == (720 if is_group else 0)
    assert pb_first(main, 8).as_int() == 8

    thumb_type = pb_fields(pb_first(thumb, 5).as_bytes())
    assert pb_first(thumb_type, 1).as_int() == 1
    assert pb_first(thumb_type, 2).as_int() == 1000
    assert pb_first(thumb, 6).as_int() == 320
    assert pb_first(thumb, 7).as_int() == 240
    assert pb_first(thumb, 8).as_int() == 0

    assert pb_first(upload, 2).as_int() == 1
    assert pb_first(upload, 4).as_int() == 99
    assert pb_first(upload, 5).as_int() == 2
    ext = pb_fields(pb_first(upload, 6).as_bytes())
    pic = pb_fields(pb_first(ext, 1).as_bytes())
    assert pb_first(pic, 1).as_int() == 0
    assert pb_first(pic, 2).as_bytes() == b"Nya~"
    video_ext = pb_fields(pb_first(ext, 2).as_bytes())
    assert pb_first(video_ext, 3).as_bytes() == b"\x80\x01\x00"
    ptt = pb_fields(pb_first(ext, 3).as_bytes())
    assert pb_first(ptt, 11).as_bytes() == b""
    assert pb_first(ptt, 12).as_bytes() == b""
    assert pb_first(ptt, 13).as_bytes() == b""


def test_load_video_probes_and_extracts_a_jpeg_cover(tmp_path: Path) -> None:
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    if not ffmpeg:
        pytest.skip("ffmpeg is not installed")
    path = tmp_path / "clip.mp4"
    process = subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=10",
            "-t",
            "1.2",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            str(path),
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )
    if process.returncode != 0 or not path.is_file():
        pytest.skip("ffmpeg cannot synthesize an H.264 test clip")
    data = asyncio.run(load_video({"file": str(path)}))
    assert data.width == 320
    assert data.height == 240
    assert data.duration == 1
    assert data.file_size == path.stat().st_size
    assert len(data.sha1_blocks) == 1
    assert data.thumbnail.content[:2] == b"\xff\xd8"
    assert data.thumbnail.pic_format == 1000
    assert data.thumbnail.width > 0 and data.thumbnail.height > 0
    data.cleanup()


def _oidb_reply(command: int, service: int, body: bytes) -> bytes:
    return (
        pb_varint(1, command)
        + pb_varint(2, service)
        + pb_varint(3, 0)
        + pb_bytes(4, body)
        + pb_varint(12, 0)
    )


def _http_conn_response() -> bytes:
    address = pb_varint(2, 0x0100007F) + pb_varint(3, 8080)
    service = pb_varint(1, 1) + pb_message(2, address)
    return pb_bytes(
        0x501,
        pb_bytes(1, b"sig-session-123") + pb_message(3, service),
    )


def _address(ip: int, port: int) -> bytes:
    return pb_varint(1, ip) + pb_varint(2, port)


def _video_upload_response(
    *, main_u_key: str, thumb_u_key: str
) -> bytes:
    msg_info = (
        pb_message(1, pb_message(1, pb_string(2, "video-file-uuid")))
        + pb_message(1, pb_message(1, pb_string(2, "thumb-file-uuid")))
    )
    sub_file = (
        pb_varint(1, 100)
        + pb_string(2, thumb_u_key)
        + pb_message(4, _address(0x0100007F, 9090))
    )
    upload = (
        pb_string(1, main_u_key)
        + pb_message(3, _address(0x0100007F, 8080))
        + pb_bytes(6, msg_info)
        + pb_bytes(8, b"legacy-video-compat")
        + pb_message(10, sub_file)
    )
    return pb_message(1, pb_varint(2, 0)) + pb_message(2, upload)


def _highway_response_frame() -> bytes:
    head = pb_varint(3, 0) + pb_message(2, pb_varint(5, 0))
    return (
        b"\x28"
        + len(head).to_bytes(4, "big")
        + b"\x00\x00\x00\x00"
        + head
        + b"\x29"
    )


class FakeVideoClient:
    def __init__(
        self, *, main_u_key: str = "main-key", thumb_u_key: str = "thumb-key"
    ) -> None:
        self.main_u_key = main_u_key
        self.thumb_u_key = thumb_u_key
        self.calls: list[tuple[str, bytes, dict[str, Any]]] = []

    async def call(self, command: str, payload: bytes, **kwargs: Any):
        self.calls.append((command, payload, kwargs))
        if command in (
            "OidbSvcTrpcTcp.0x11ea_100",
            "OidbSvcTrpcTcp.0x11e9_100",
        ):
            return SimpleNamespace(
                ret_code=0,
                extra="",
                payload=_oidb_reply(
                    0x11EA if "0x11ea" in command else 0x11E9,
                    100,
                    _video_upload_response(
                        main_u_key=self.main_u_key,
                        thumb_u_key=self.thumb_u_key,
                    ),
                ),
            )
        if command == "HttpConn.0x6ff_501":
            return SimpleNamespace(
                ret_code=0, extra="", payload=_http_conn_response()
            )
        raise AssertionError(f"unexpected command {command}")


def _make_video(tmp_path: Path) -> tuple[VideoData, bytes, bytes]:
    content = b"V" * (1024 * 1024 + 100)
    path = tmp_path / "clip.mp4"
    path.write_bytes(content)
    thumb_content = b"\xff\xd8\xff\xd9"
    thumb = VideoThumbnail(
        content=thumb_content,
        md5=hashlib.md5(thumb_content).digest(),
        sha1=hashlib.sha1(thumb_content).digest(),
        md5_hex=hashlib.md5(thumb_content).hexdigest(),
        sha1_hex=hashlib.sha1(thumb_content).hexdigest(),
        file_name="thumb.jpg",
        width=320,
        height=240,
        pic_format=1000,
        ext="jpg",
    )
    overall = hashlib.sha1(content).digest()
    video = VideoData(
        path=path,
        file_size=len(content),
        md5=hashlib.md5(content).digest(),
        sha1=overall,
        sha1_blocks=[bytes.fromhex("aa" * 20), overall],
        file_name="clip.mp4",
        width=1280,
        height=720,
        duration=8,
        thumbnail=thumb,
        mtime_ns=path.stat().st_mtime_ns,
    )
    return video, content, thumb_content


async def test_video_upload_streams_main_and_thumbnail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video, content, thumb_content = _make_video(tmp_path)
    video.sha1_blocks = [bytes.fromhex("aa" * 20), video.sha1]

    async def fake_load(data, **kwargs):
        return video

    monkeypatch.setattr(rich_media, "load_video", fake_load)
    client = FakeVideoClient()
    frames: list[tuple[bytes, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        frames.append(rich_media._unpack_highway_frame(request.content))
        return httpx.Response(200, content=_highway_response_frame())

    uploader = RichMediaUploader(http_transport=httpx.MockTransport(handler))
    result = await uploader.upload_video(
        client,
        data={},
        is_group=True,
        group_uin=123456,
        target_uid="",
        uin=10001,
        sign=False,
        http_sign=False,
    )
    assert [item[0] for item in client.calls] == [
        "OidbSvcTrpcTcp.0x11ea_100",
        "HttpConn.0x6ff_501",
    ]
    assert client.calls[0][2].get("sign") is False
    assert client.calls[1][2].get("sign") is False
    assert result.file_uuid == "video-file-uuid"
    assert result.file_name == "clip.mp4"
    assert result.width == 1280 and result.height == 720
    assert result.duration == 8
    assert result.compat_qmsg == b"legacy-video-compat"
    assert len(frames) == 4
    main_chunks: list[bytes] = []
    thumb_chunks: list[bytes] = []
    query_frames: list[tuple[int, bytes]] = []
    for head, body in frames:
        head_fields = pb_fields(head)
        base = pb_fields(pb_first(head_fields, 1).as_bytes())
        command = pb_first(base, 3).as_text()
        command_id = pb_first(base, 8).as_int()
        if command == "PicUp.QueryOffset":
            query_frames.append((command_id, body))
            continue
        extend = pb_fields(pb_first(head_fields, 3).as_bytes())
        if command_id == 1005:
            main_chunks.append(body)
            assert pb_first(extend, 1).as_text() == "video-file-uuid"
            assert pb_first(extend, 2).as_text() == "main-key"
            hashes = pb_fields(pb_first(extend, 11).as_bytes())
            assert [item.as_bytes() for item in hashes[1]] == video.sha1_blocks
        elif command_id == 1006:
            thumb_chunks.append(body)
            assert pb_first(extend, 1).as_text() == "thumb-file-uuid"
            assert pb_first(extend, 2).as_text() == "thumb-key"
            hashes = pb_fields(pb_first(extend, 11).as_bytes())
            assert [item.as_bytes() for item in hashes[1]] == [
                video.thumbnail.sha1
            ]
        else:
            raise AssertionError(f"unexpected highway command {command_id}")
    assert b"".join(main_chunks) == content
    assert b"".join(thumb_chunks) == thumb_content
    assert query_frames == [(1005, b"")]


async def test_video_fast_upload_skips_highway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video, _content, _thumb = _make_video(tmp_path)

    async def fake_load(data, **kwargs):
        return video

    monkeypatch.setattr(rich_media, "load_video", fake_load)
    client = FakeVideoClient(main_u_key="", thumb_u_key="")

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("fast video upload must not use Highway")

    uploader = RichMediaUploader(http_transport=httpx.MockTransport(handler))
    result = await uploader.upload_video(
        client,
        data={},
        is_group=False,
        group_uin=None,
        target_uid="u_peer",
        uin=10001,
        sign=False,
        http_sign=False,
    )
    assert result.file_uuid == "video-file-uuid"
    assert [item[0] for item in client.calls] == [
        "OidbSvcTrpcTcp.0x11e9_100",
    ]
