"""NTV2 rich-media upload for the signature transport.

The current client sends images through the same two-stage pipeline QQ NT
uses: an OIDB preflight (``0x11C4_100`` for groups, ``0x11C5_100`` for
private chats) followed, when the server did not fast-path the MD5, by an
unchunked/framed Highway PUT.  ``compatQMsg`` from the preflight response is
the legacy image element; the returned MsgInfo is the modern
``commonElem(serviceType=48)`` payload.

Images, voice and their shared NTV2 wire helpers are covered here.  The wire
helpers are deliberately small and mirror the shapes used by Lagrange.Core /
SnowLuma / WeQ.

Voice messages reuse the same NTV2 pipeline with OIDB ``0x126D_100`` /
``0x126E_100`` and Highway command ids 1007/1008.  Audio sources are decoded
to PCM and encoded to Tencent SILK before upload.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import hashlib
import logging
import re
import secrets
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

from . import oidb
from .errors import MessageSendError
from .proto import (
    PbField,
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
    varint,
)

logger = logging.getLogger(__name__)

HTTP_CONN_COMMAND = "HttpConn.0x6ff_501"
HTTP_CONN_TAG = 0x501
IMAGE_OIDB_PRIVATE = (0x11C5, 100)
IMAGE_OIDB_GROUP = (0x11C4, 100)
IMAGE_HIGHWAY_PRIVATE = 1003
IMAGE_HIGHWAY_GROUP = 1004
RECORD_OIDB_PRIVATE = (0x126D, 100)
RECORD_OIDB_GROUP = (0x126E, 100)
RECORD_HIGHWAY_PRIVATE = 1007
RECORD_HIGHWAY_GROUP = 1008
VIDEO_OIDB_PRIVATE = (0x11E9, 100)
VIDEO_OIDB_GROUP = (0x11EA, 100)
VIDEO_HIGHWAY_PRIVATE = 1001
VIDEO_HIGHWAY_GROUP = 1005
VIDEO_THUMB_HIGHWAY_PRIVATE = 1002
VIDEO_THUMB_HIGHWAY_GROUP = 1006
HIGHWAY_COMMAND = "PicUp.DataUp"
HIGHWAY_APP_ID = 1600001604
HIGHWAY_BLOCK_SIZE = 1024 * 1024
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_RECORD_BYTES = 64 * 1024 * 1024
MAX_VIDEO_BYTES = 1024 * 1024 * 1024
MAX_VIDEO_THUMB_BYTES = 1024 * 1024
HIGHWAY_URL_PATH = "/cgi-bin/httpconn?htcmd=0x6FF0087&uin={uin}"
HIGHWAY_USER_AGENT = "Mozilla/5.0 (compatible; MSIE 10.0; Windows NT 6.2)"
DOWNLOAD_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_FORMAT_EXT = {
    1000: "jpg",
    1001: "png",
    1002: "webp",
    1005: "bmp",
    2000: "gif",
}
_PTT_RESERVE_LEGACY = b"\x08\x00\x38\x00"
_PTT_GENERAL_FLAGS = bytes.fromhex("9a0107aa030408081200")


@dataclasses.dataclass(slots=True)
class ImageData:
    content: bytes
    md5: bytes
    sha1: bytes
    md5_hex: str
    sha1_hex: str
    file_name: str
    width: int
    height: int
    pic_format: int
    ext: str
    sub_type: int
    summary: str

    @property
    def file_size(self) -> int:
        return len(self.content)


@dataclasses.dataclass(slots=True)
class HighwaySession:
    sig_session: bytes
    session_key: bytes
    servers: list[tuple[str, int]]


@dataclasses.dataclass(slots=True)
class UploadedImage:
    image: ImageData
    msg_info: bytes
    compat_qmsg: bytes
    file_uuid: str
    file_name: str
    file_size: int
    md5_hex: str
    width: int
    height: int
    url: str
    sub_type: int
    summary: str


@dataclasses.dataclass(slots=True)
class RecordData:
    content: bytes
    md5: bytes
    sha1: bytes
    md5_hex: str
    sha1_hex: str
    file_name: str
    duration: int
    voice_format: int = 1

    @property
    def file_size(self) -> int:
        return len(self.content)


@dataclasses.dataclass(slots=True)
class UploadedRecord:
    record: RecordData
    msg_info: bytes
    compat_qmsg: bytes
    file_uuid: str
    file_name: str
    file_size: int
    md5_hex: str
    duration: int


@dataclasses.dataclass(slots=True)
class VideoThumbnail:
    content: bytes
    md5: bytes
    sha1: bytes
    md5_hex: str
    sha1_hex: str
    file_name: str
    width: int
    height: int
    pic_format: int
    ext: str

    @property
    def file_size(self) -> int:
        return len(self.content)


@dataclasses.dataclass(slots=True)
class VideoData:
    path: Path
    file_size: int
    md5: bytes
    sha1: bytes
    sha1_blocks: list[bytes]
    file_name: str
    width: int
    height: int
    duration: int
    thumbnail: VideoThumbnail
    temporary: bool = False
    mtime_ns: int = 0

    @property
    def md5_hex(self) -> str:
        return self.md5.hex()

    @property
    def sha1_hex(self) -> str:
        return self.sha1.hex()

    def cleanup(self) -> None:
        if self.temporary:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass


@dataclasses.dataclass(slots=True)
class UploadedVideo:
    video: VideoData
    msg_info: bytes
    compat_qmsg: bytes
    file_uuid: str
    file_name: str
    file_size: int
    md5_hex: str
    sha1_hex: str
    width: int
    height: int
    duration: int


def _first_int(fields: dict[int, list[PbField]], number: int, default: int = 0) -> int:
    field = pb_first(fields, number)
    if field is None or not isinstance(field.value, int):
        return default
    return field.value


def _first_text(fields: dict[int, list[PbField]], number: int) -> str:
    field = pb_first(fields, number)
    if field is None or not isinstance(field.value, (bytes, bytearray)):
        return ""
    return bytes(field.value).decode("utf-8", "replace")


def _first_bytes(fields: dict[int, list[PbField]], number: int) -> bytes:
    field = pb_first(fields, number)
    if field is None or not isinstance(field.value, (bytes, bytearray)):
        return b""
    return bytes(field.value)


def _all_bytes(fields: dict[int, list[PbField]], number: int) -> list[bytes]:
    return [
        bytes(field.value)
        for field in fields.get(number, [])
        if isinstance(field.value, (bytes, bytearray))
    ]


def _field_ip(field: PbField | None) -> str:
    """Format the two ``fixed32``/``uint32`` IPv4 representations QQ uses."""

    if field is None:
        return ""
    value = field.value
    if isinstance(value, (bytes, bytearray)):
        # fixed32 on the wire is little-endian.  The raw bytes are the four
        # address octets in display order once QQ's low-byte-first convention
        # is applied (matching the reference client).
        if len(value) == 4:
            return ".".join(str(part) for part in value)
        return ""
    if isinstance(value, int):
        return ".".join(str((value >> (8 * shift)) & 0xFF) for shift in range(4))
    return ""


def _packed_varints(values: tuple[int, ...]) -> bytes:
    return b"".join(varint(value) for value in values)


def _encode_field(field: PbField) -> bytes:
    """Re-encode a decoded protobuf field without losing its wire type."""

    tag = varint((field.number << 3) | field.wire_type)
    if field.wire_type == 0:
        return tag + varint(int(field.value))
    if field.wire_type == 2:
        payload = bytes(field.value)
        return tag + varint(len(payload)) + payload
    if field.wire_type in (1, 5):
        return tag + bytes(field.value)
    raise MessageSendError(f"unsupported protobuf wire type {field.wire_type}")


# ------------------------------------------------------------------ sources


def _file_uri_path(uri: str) -> str:
    parts = urlsplit(uri)
    if parts.scheme.lower() != "file" or parts.query or parts.fragment:
        raise MessageSendError("file URI must not contain a query or fragment")
    authority = parts.netloc
    path = unquote(parts.path, errors="strict")
    if authority and authority.lower() != "localhost":
        if re.fullmatch(r"[A-Za-z]:", authority):
            path = authority + path
        elif any(char in authority for char in "@:%\\"):
            raise MessageSendError("invalid file URI authority")
        else:
            path = "//" + authority + path
    if re.match(r"^/[A-Za-z]:[/\\]", path):
        path = path[1:]
    if not path or "\x00" in path:
        raise MessageSendError("invalid file URI path")
    return path


def _decode_base64_source(
    source: str, max_bytes: int, *, label: str = "image"
) -> bytes:
    lowered = source.lower()
    if lowered.startswith("base64://"):
        payload = source[len("base64://") :]
    elif lowered.startswith("data:"):
        comma = source.find(",")
        if comma < 0:
            raise MessageSendError("data URL is missing its payload separator")
        metadata = source[5:comma].lower()
        if not metadata.endswith(";base64"):
            raise MessageSendError("data URL must use base64 encoding")
        payload = source[comma + 1 :]
    else:
        raise MessageSendError("source is not an inline base64 URI")
    compact = "".join(payload.split())
    if not compact:
        raise MessageSendError(f"inline {label} source is empty")
    if len(compact) > 4 * ((max_bytes + 2) // 3) + 4:
        raise MessageSendError(f"inline {label} source exceeds the size limit")
    try:
        decoded = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MessageSendError(
            f"invalid inline base64 {label} source"
        ) from exc
    if not decoded:
        raise MessageSendError(f"inline {label} source is empty")
    if len(decoded) > max_bytes:
        raise MessageSendError(f"inline {label} source exceeds the size limit")
    return decoded


def _read_local_source(
    path_text: str, max_bytes: int, *, label: str = "image"
) -> bytes:
    if "\x00" in path_text:
        raise MessageSendError(f"{label} path contains NUL")
    path = Path(path_text).expanduser()
    try:
        if not path.is_file():
            raise MessageSendError(f"{label} source is not a readable regular file")
        size = path.stat().st_size
        if size <= 0:
            raise MessageSendError(f"{label} source is empty")
        if size > max_bytes:
            raise MessageSendError(f"{label} source exceeds the size limit")
        data = path.read_bytes()
    except MessageSendError:
        raise
    except OSError as exc:
        raise MessageSendError(f"cannot read {label} source: {exc}") from exc
    if len(data) > max_bytes:
        raise MessageSendError(f"{label} source exceeds the size limit")
    return data


async def _download_source(
    url: str, max_bytes: int, *, label: str = "image"
) -> bytes:
    timeout = httpx.Timeout(60.0, connect=10.0)
    total = 0
    chunks: list[bytes] = []
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": DOWNLOAD_USER_AGENT, "Accept": "*/*"},
        ) as client:
            async with client.stream("GET", url) as response:
                response.raise_for_status()
                declared = response.headers.get("content-length")
                if declared:
                    try:
                        if int(declared) > max_bytes:
                            raise MessageSendError(
                                f"{label} source exceeds the size limit"
                            )
                    except ValueError:
                        pass
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise MessageSendError(
                            f"{label} source exceeds the size limit"
                        )
                    chunks.append(chunk)
    except MessageSendError:
        raise
    except (httpx.HTTPError, OSError) as exc:
        raise MessageSendError(f"cannot download {label} source: {exc}") from exc
    data = b"".join(chunks)
    if not data:
        raise MessageSendError(f"downloaded {label} source is empty")
    return data


def _candidate_sources(data: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for key in ("file_id", "file", "path", "local_path", "url", "download_url"):
        value = data.get(key)
        if isinstance(value, str) and value.strip() and value not in out:
            out.append(value.strip())
    return out


async def _load_source_bytes(
    data: Mapping[str, Any], max_bytes: int, *, label: str = "image"
) -> bytes:
    sources = _candidate_sources(data)
    if not sources:
        raise MessageSendError(f"{label} element has no source")

    # Inline payloads win over paths/URLs: they were explicitly supplied and
    # never touch the network or filesystem.
    for source in sources:
        lowered = source.lower()
        if lowered.startswith(("base64://", "data:")):
            return await asyncio.to_thread(
                _decode_base64_source, source, max_bytes, label=label
            )

    paths: list[str] = []
    urls: list[str] = []
    for source in sources:
        lowered = source.lower()
        if lowered.startswith("file://"):
            paths.append(_file_uri_path(source))
        elif lowered.startswith(("http://", "https://")):
            urls.append(source)
        else:
            paths.append(source)

    for path in paths:
        try:
            exists = await asyncio.to_thread(Path(path).expanduser().is_file)
        except OSError:
            exists = False
        if exists:
            return await asyncio.to_thread(
                _read_local_source, path, max_bytes, label=label
            )

    for url in urls:
        return await _download_source(url, max_bytes, label=label)

    raise MessageSendError(
        f"{label} source is not readable; provide base64://, a local file, "
        "file:// or an http(s) URL"
    )


# ------------------------------------------------------------------- format


def _read_be16(data: bytes, offset: int) -> int:
    return (data[offset] << 8) | data[offset + 1]


def _read_be32(data: bytes, offset: int) -> int:
    return (
        (data[offset] << 24)
        | (data[offset + 1] << 16)
        | (data[offset + 2] << 8)
        | data[offset + 3]
    )


def _read_le16(data: bytes, offset: int) -> int:
    return data[offset] | (data[offset + 1] << 8)


def _read_le24(data: bytes, offset: int) -> int:
    return data[offset] | (data[offset + 1] << 8) | (data[offset + 2] << 16)


def _read_le32(data: bytes, offset: int) -> int:
    return (
        data[offset]
        | (data[offset + 1] << 8)
        | (data[offset + 2] << 16)
        | (data[offset + 3] << 24)
    )


def detect_image_format(data: bytes) -> tuple[int, int, int] | None:
    """Return ``(pic_format, width, height)`` for an uploadable image."""

    if (
        len(data) >= 24
        and data[:4] == b"\x89PNG"
    ):
        return 1001, _read_be32(data, 16), _read_be32(data, 20)

    if (
        len(data) >= 10
        and data[:4] == b"GIF8"
        and data[4] in (0x37, 0x39)
        and data[5] == 0x61
    ):
        return 2000, _read_le16(data, 6), _read_le16(data, 8)

    if len(data) >= 26 and data[:2] == b"BM":
        return 1005, _read_le32(data, 18), _read_le32(data, 22)

    if (
        len(data) >= 30
        and data[:4] == b"RIFF"
        and data[8:12] == b"WEBP"
    ):
        kind = data[12:16]
        if kind == b"VP8 ":
            return 1002, _read_le16(data, 26), _read_le16(data, 28)
        if kind == b"VP8L":
            bits = _read_le32(data, 21)
            return 1002, (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if kind == b"VP8X":
            return 1002, _read_le24(data, 24) + 1, _read_le24(data, 27) + 1

    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        offset = 2
        while offset + 9 <= len(data):
            if data[offset] != 0xFF:
                offset += 1
                continue
            marker = data[offset + 1]
            if marker in (0xD8, 0xD9):
                offset += 2
                continue
            if offset + 4 > len(data):
                break
            seg_len = _read_be16(data, offset + 2)
            if seg_len < 2 or offset + 2 + seg_len > len(data):
                break
            is_sof = (
                0xC0 <= marker <= 0xCF
                and marker not in (0xC4, 0xC8, 0xCC)
            )
            if is_sof and seg_len >= 7:
                height = _read_be16(data, offset + 5)
                width = _read_be16(data, offset + 7)
                return 1000, width, height
            offset += 2 + seg_len
        return 1000, 0, 0

    return None


async def load_image(data: Mapping[str, Any], *, max_bytes: int = MAX_IMAGE_BYTES) -> ImageData:
    raw = await _load_source_bytes(data, max_bytes)
    detected = detect_image_format(raw)
    if detected is None:
        raise MessageSendError("unsupported image format; use PNG, JPEG, GIF, BMP or WebP")
    pic_format, width, height = detected
    ext = _FORMAT_EXT.get(pic_format, "jpg")
    md5 = hashlib.md5(raw).digest()
    sha1 = hashlib.sha1(raw).digest()
    md5_hex = md5.hex()
    sha1_hex = sha1.hex()
    try:
        sub_type = int(data.get("sub_type", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise MessageSendError("image sub_type must be an integer") from exc
    summary = str(data.get("summary") or "").strip()
    if not summary:
        summary = "[动画表情]" if sub_type == 1 else "[图片]"
    return ImageData(
        content=raw,
        md5=md5,
        sha1=sha1,
        md5_hex=md5_hex,
        sha1_hex=sha1_hex,
        file_name=f"{md5_hex}.{ext}",
        width=width,
        height=height,
        pic_format=pic_format,
        ext=ext,
        sub_type=sub_type,
        summary=summary,
    )


async def load_record(
    data: Mapping[str, Any], *, max_bytes: int = MAX_RECORD_BYTES
) -> RecordData:
    """Read an outgoing voice source and normalize it to Tencent SILK."""

    from qsick.onebot import audio as audio_tools

    raw = await _load_source_bytes(data, max_bytes, label="record")
    if raw[:1] == b"\x03" and raw[1:].startswith(b"#!SILK_V3"):
        # QQ AI voice files use the 0x03 SILK container marker.  Normalize the
        # byte-identical payload to the ordinary 0x02 marker for upload.
        raw = b"\x02" + raw[1:]
    try:
        pcm = await asyncio.to_thread(audio_tools.to_pcm, raw)
    except audio_tools.AudioTranscodeError as exc:
        raise MessageSendError(f"record audio could not be decoded: {exc}") from exc
    if audio_tools.is_silk(raw):
        silk = raw
    else:
        try:
            silk = await asyncio.to_thread(audio_tools.pcm_to_silk, pcm)
        except audio_tools.AudioTranscodeError as exc:
            raise MessageSendError(f"record audio could not be encoded: {exc}") from exc
    if not silk:
        raise MessageSendError("record audio conversion produced no data")
    md5 = hashlib.md5(silk).digest()
    sha1 = hashlib.sha1(silk).digest()
    md5_hex = md5.hex()
    duration = max(1, int(round(audio_tools.pcm_duration_seconds(pcm))))
    return RecordData(
        content=silk,
        md5=md5,
        sha1=sha1,
        md5_hex=md5_hex,
        sha1_hex=sha1.hex(),
        file_name=f"{md5_hex}.amr",
        duration=duration,
    )


def _video_temp_path(suffix: str) -> Path:
    suffix = suffix if suffix.startswith(".") and len(suffix) <= 12 else ".mp4"
    handle = tempfile.NamedTemporaryFile(
        prefix="qsick-video-", suffix=suffix, delete=False
    )
    handle.close()
    return Path(handle.name)


async def _download_video_source(
    url: str, *, max_bytes: int, suffix: str
) -> Path:
    target = _video_temp_path(suffix)
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(300.0, connect=10.0),
            follow_redirects=True,
            trust_env=False,
        ) as client:
            async with client.stream(
                "GET",
                url,
                headers={"User-Agent": DOWNLOAD_USER_AGENT},
            ) as response:
                response.raise_for_status()
                declared = int(response.headers.get("content-length") or 0)
                if declared < 0 or declared > max_bytes:
                    raise MessageSendError(
                        "video source is larger than the upload limit"
                    )
                seen = 0
                with target.open("wb") as output:
                    async for chunk in response.aiter_bytes(
                        HIGHWAY_BLOCK_SIZE
                    ):
                        seen += len(chunk)
                        if seen > max_bytes:
                            raise MessageSendError(
                                "video source is larger than the upload limit"
                            )
                        output.write(chunk)
                if not seen:
                    raise MessageSendError("downloaded video source is empty")
                if declared and seen != declared:
                    raise MessageSendError(
                        "downloaded video source is incomplete"
                    )
        return target
    except Exception:
        target.unlink(missing_ok=True)
        raise


async def _stage_video_source(
    data: Mapping[str, Any], *, max_bytes: int
) -> tuple[Path, bool, str]:
    sources = _candidate_sources(data)
    if not sources:
        raise MessageSendError("video element has no source")

    for source in sources:
        lowered = source.lower()
        if lowered.startswith(("base64://", "data:")):
            suffix = Path(
                str(data.get("name") or data.get("file_name") or "")
            ).suffix
            target = _video_temp_path(suffix)
            try:
                raw = await asyncio.to_thread(
                    _decode_base64_source,
                    source,
                    max_bytes,
                    label="video",
                )
                target.write_bytes(raw)
            except Exception:
                target.unlink(missing_ok=True)
                raise
            return target, True, suffix or ".mp4"

    paths: list[str] = []
    urls: list[str] = []
    for source in sources:
        lowered = source.lower()
        if lowered.startswith("file://"):
            paths.append(_file_uri_path(source))
        elif lowered.startswith(("http://", "https://")):
            urls.append(source)
        else:
            paths.append(source)
    for path_text in paths:
        try:
            path = Path(path_text).expanduser()
            if path.is_file():
                return path, False, path.suffix
        except OSError:
            continue
    if urls:
        url = urls[0]
        suffix = Path(urlsplit(url).path).suffix
        if not suffix:
            suffix = Path(
                str(data.get("name") or data.get("file_name") or "")
            ).suffix
        path = await _download_video_source(
            url, max_bytes=max_bytes, suffix=suffix
        )
        return path, True, suffix or ".mp4"
    raise MessageSendError(
        "video source is not readable; provide base64://, a local file, "
        "file:// or an http(s) URL"
    )


async def _video_thumbnail_bytes(
    data: Mapping[str, Any], path: Path, duration: float
) -> bytes:
    from qsick.onebot import video as video_tools

    supplied: Any = data.get("thumb", data.get("thumbnail"))
    if isinstance(supplied, Mapping):
        supplied = (
            supplied.get("file")
            or supplied.get("url")
            or supplied.get("path")
            or supplied.get("file_id")
        )
    if isinstance(supplied, bytes):
        if len(supplied) > MAX_VIDEO_THUMB_BYTES:
            raise MessageSendError(
                "video thumbnail exceeds the 1 MiB limit"
            )
        return supplied
    if isinstance(supplied, str) and supplied.strip():
        raw = await _load_source_bytes(
            {"file": supplied},
            MAX_VIDEO_THUMB_BYTES,
            label="video thumbnail",
        )
        if len(raw) > MAX_VIDEO_THUMB_BYTES:
            raise MessageSendError(
                "video thumbnail exceeds the 1 MiB limit"
            )
        return raw
    try:
        return await asyncio.to_thread(
            video_tools.extract_thumbnail_jpeg,
            path,
            duration=duration,
        )
    except Exception as exc:  # noqa: BLE001 - surface a media-level error
        raise MessageSendError(
            f"video thumbnail could not be generated: {exc}"
        ) from exc


async def load_video(
    data: Mapping[str, Any], *, max_bytes: int = MAX_VIDEO_BYTES
) -> VideoData:
    """Read, probe and hash a local/streamed video source.

    The file bytes are never loaded into memory here.  The caller must invoke
    :meth:`VideoData.cleanup` when the upload has finished.
    """

    from qsick.onebot import video as video_tools
    from .sha1_stream import video_hashes_from_file

    path, temporary, staged_suffix = await _stage_video_source(
        data, max_bytes=max_bytes
    )
    try:
        stat = path.stat()
        if stat.st_size <= 0:
            raise MessageSendError("video source is empty")
        if stat.st_size > max_bytes:
            raise MessageSendError(
                f"video source exceeds the {max_bytes} byte upload limit"
            )
        size, md5, sha1, blocks = await asyncio.to_thread(
            video_hashes_from_file, path
        )
        if size != stat.st_size:
            raise MessageSendError("video source changed while it was hashed")

        probe_error: Exception | None = None
        width = 0
        height = 0
        duration_float = 0.0
        try:
            width, height, duration_float = await asyncio.to_thread(
                video_tools.probe_video, path
            )
        except Exception as exc:  # noqa: BLE001 - fall back to caller metadata
            probe_error = exc

        try:
            supplied_width = int(data.get("width") or 0)
            supplied_height = int(data.get("height") or 0)
            supplied_duration = float(data.get("duration") or 0)
        except (TypeError, ValueError) as exc:
            raise MessageSendError(
                "video width/height/duration must be numeric"
            ) from exc
        if width <= 0:
            width = supplied_width
        if height <= 0:
            height = supplied_height
        if duration_float <= 0:
            duration_float = supplied_duration
        if probe_error is not None and (
            width <= 0 or height <= 0 or duration_float <= 0
        ):
            raise MessageSendError(
                "video metadata could not be probed; supply width, height "
                "and duration explicitly"
            ) from probe_error
        duration = max(1, int(round(duration_float)))

        thumb_raw = await _video_thumbnail_bytes(
            data, path, duration_float or float(duration)
        )
        detected = detect_image_format(thumb_raw)
        if detected is None:
            raise MessageSendError(
                "video thumbnail is not a supported JPEG/PNG/GIF/WebP image"
            )
        pic_format, thumb_width, thumb_height = detected
        if thumb_width <= 0 or thumb_height <= 0:
            raise MessageSendError(
                "video thumbnail dimensions are unavailable"
            )
        thumb_ext = _FORMAT_EXT.get(pic_format, "jpg")
        thumb_md5 = hashlib.md5(thumb_raw).digest()
        thumb_sha1 = hashlib.sha1(thumb_raw).digest()
        thumb = VideoThumbnail(
            content=thumb_raw,
            md5=thumb_md5,
            sha1=thumb_sha1,
            md5_hex=thumb_md5.hex(),
            sha1_hex=thumb_sha1.hex(),
            file_name=f"{thumb_md5.hex()}.{thumb_ext}",
            width=thumb_width,
            height=thumb_height,
            pic_format=pic_format,
            ext=thumb_ext,
        )

        md5_hex = md5.hex()
        raw_name = str(
            data.get("name") or data.get("file_name") or path.name or ""
        )
        raw_name = raw_name.replace("\x00", "")
        file_name = Path(raw_name).name
        if not file_name:
            file_name = f"{md5_hex}{staged_suffix or '.mp4'}"
        if not Path(file_name).suffix:
            file_name += ".mp4"
        return VideoData(
            path=path,
            file_size=size,
            md5=md5,
            sha1=sha1,
            sha1_blocks=blocks,
            file_name=file_name,
            width=width,
            height=height,
            duration=duration,
            thumbnail=thumb,
            temporary=temporary,
            mtime_ns=stat.st_mtime_ns,
        )
    except Exception:
        if temporary:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


# ------------------------------------------------------------------ request


def _pic_reserve(sub_type: int, summary: str, *, is_group: bool) -> bytes:
    if is_group:
        # Field 12 is the group reserve / PicExtData shape.  Both the
        # Lagrange/WeQ and SnowLuma layouts carry the subtype here, and a
        # missing subtype is the known "image expired" trap.
        return pb_varint(1, sub_type) + pb_string(9, summary)
    # Field 11 is the C2C reserve (NotOnlineImagePbReserve).
    return pb_varint(1, sub_type) + pb_string(8, summary)


def _pic_ext_biz(image: ImageData, *, is_group: bool) -> bytes:
    out = pb_varint(1, image.sub_type) + pb_string(2, image.summary)
    reserve = _pic_reserve(image.sub_type, image.summary, is_group=is_group)
    out += pb_bytes(12 if is_group else 11, reserve)
    return out


def _ext_biz_info(image: ImageData, *, is_group: bool) -> bytes:
    # Empty video/PTT placeholders are sent by the reference clients; keeping
    # them present avoids a server-side shape check depending on which rich
    # media type this MsgInfo is later reused for.
    return (
        pb_message(1, _pic_ext_biz(image, is_group=is_group))
        + pb_message(2, b"")
        + pb_message(3, b"")
    )


def build_image_upload_request(
    image: ImageData,
    *,
    is_group: bool,
    group_uin: int | None = None,
    target_uid: str = "",
    client_random_id: int | None = None,
) -> bytes:
    if is_group:
        if not group_uin or group_uin <= 0:
            raise MessageSendError("group image upload requires a group id")
    elif not target_uid:
        raise MessageSendError("private image upload requires the target UID")

    file_type = pb_varint(1, 1) + pb_varint(2, image.pic_format)
    file_info = (
        pb_varint(1, image.file_size)
        + pb_string(2, image.md5_hex)
        + pb_string(3, image.sha1_hex)
        + pb_string(4, image.file_name)
        + pb_message(5, file_type)
        + pb_varint(6, image.width)
        + pb_varint(7, image.height)
        + pb_varint(8, 0)
        + pb_varint(9, 1)
    )
    upload_info = pb_message(1, file_info) + pb_varint(2, 0)

    if client_random_id is None:
        client_random_id = secrets.randbelow(0x7FFFFFFFFFFF) + 1

    upload = (
        pb_message(1, upload_info)
        + pb_varint(2, 1)  # tryFastUploadCompleted
        + pb_varint(4, client_random_id)
        + pb_varint(5, 2 if is_group else 1)  # compatQmsgSceneType
        + pb_message(6, _ext_biz_info(image, is_group=is_group))
    )

    scene = pb_varint(101, 2) + pb_varint(102, 1)
    scene += pb_varint(200, 2 if is_group else 1)
    if is_group:
        scene += pb_message(202, pb_varint(1, int(group_uin or 0)))
    else:
        scene += pb_message(201, pb_varint(1, 2) + pb_string(2, target_uid))
    req_head = (
        pb_message(1, pb_varint(1, 1) + pb_varint(2, 100))
        + pb_message(2, scene)
        + pb_message(3, pb_varint(1, 2))
    )
    return pb_message(1, req_head) + pb_message(2, upload)


def build_record_upload_request(
    record: RecordData,
    *,
    is_group: bool,
    group_uin: int | None = None,
    target_uid: str = "",
    client_random_id: int | None = None,
) -> bytes:
    if is_group:
        if not group_uin or group_uin <= 0:
            raise MessageSendError("group record upload requires a group id")
    elif not target_uid:
        raise MessageSendError("private record upload requires the target UID")

    file_type = pb_varint(1, 3) + pb_varint(4, record.voice_format)
    file_info = (
        pb_varint(1, record.file_size)
        + pb_string(2, record.md5_hex)
        + pb_string(3, record.sha1_hex)
        + pb_string(4, record.file_name)
        + pb_message(5, file_type)
        + pb_varint(8, record.duration)
    )
    upload_info = pb_message(1, file_info) + pb_varint(2, 0)
    if client_random_id is None:
        client_random_id = secrets.randbelow(0x7FFFFFFFFFFF) + 1

    pic = pb_string(2, "Nya~")
    video = pb_bytes(3, b"")
    ptt = (
        pb_bytes(11, _PTT_RESERVE_LEGACY)
        + pb_bytes(12, b"")
        + (pb_bytes(13, _PTT_GENERAL_FLAGS) if is_group else b"")
    )
    ext_biz = (
        pb_message(1, pic)
        + pb_message(2, video)
        + pb_message(3, ptt)
    )
    upload = (
        pb_message(1, upload_info)
        + pb_varint(2, 1)
        + pb_varint(4, client_random_id)
        + pb_varint(5, 2 if is_group else 1)
        + pb_message(6, ext_biz)
    )
    scene = pb_varint(101, 2) + pb_varint(102, 3)
    scene += pb_varint(200, 2 if is_group else 1)
    if is_group:
        scene += pb_message(202, pb_varint(1, int(group_uin or 0)))
    else:
        scene += pb_message(201, pb_varint(1, 2) + pb_string(2, target_uid))
    req_head = (
        pb_message(
            1,
            pb_varint(1, 1 if is_group else 4) + pb_varint(2, 100),
        )
        + pb_message(2, scene)
        + pb_message(3, pb_varint(1, 2))
    )
    return pb_message(1, req_head) + pb_message(2, upload)


def build_video_upload_request(
    video: VideoData,
    *,
    is_group: bool,
    group_uin: int | None = None,
    target_uid: str = "",
    client_random_id: int | None = None,
) -> bytes:
    """Build the two-sub-file NTV2 video preflight.

    Group videos carry the real dimensions; private videos deliberately send
    zero in those fields (the QQNT server rejects non-zero C2C dimensions).
    Both scenes use ``compatQmsgSceneType=2``.
    """

    if is_group:
        if not group_uin or group_uin <= 0:
            raise MessageSendError("group video upload requires a group id")
    elif not target_uid:
        raise MessageSendError("private video upload requires the target UID")

    main_type = pb_varint(1, 2)
    main_file = (
        pb_varint(1, video.file_size)
        + pb_string(2, video.md5_hex)
        + pb_string(3, video.sha1_hex)
        + pb_string(4, video.file_name)
        + pb_message(5, main_type)
        + pb_varint(6, video.width if is_group else 0)
        + pb_varint(7, video.height if is_group else 0)
        + pb_varint(8, video.duration)
        + pb_varint(9, 0)
    )
    thumb = video.thumbnail
    thumb_type = pb_varint(1, 1) + pb_varint(2, thumb.pic_format)
    thumb_file = (
        pb_varint(1, thumb.file_size)
        + pb_string(2, thumb.md5_hex)
        + pb_string(3, thumb.sha1_hex)
        + pb_string(4, thumb.file_name)
        + pb_message(5, thumb_type)
        + pb_varint(6, thumb.width)
        + pb_varint(7, thumb.height)
        + pb_varint(8, 0)
        + pb_varint(9, 0)
    )
    main_upload = pb_message(1, main_file) + pb_varint(2, 0)
    thumb_upload = pb_message(1, thumb_file) + pb_varint(2, 100)
    if client_random_id is None:
        client_random_id = secrets.randbelow(0x7FFFFFFFFFFF) + 1

    pic = pb_varint(1, 0) + pb_string(2, "Nya~")
    video_ext = pb_bytes(3, b"\x80\x01\x00")
    ptt = pb_bytes(11, b"") + pb_bytes(12, b"") + pb_bytes(13, b"")
    ext_biz = (
        pb_message(1, pic)
        + pb_message(2, video_ext)
        + pb_message(3, ptt)
    )
    upload = (
        pb_message(1, main_upload)
        + pb_message(1, thumb_upload)
        + pb_varint(2, 1)
        + pb_varint(4, client_random_id)
        + pb_varint(5, 2)
        + pb_message(6, ext_biz)
    )
    scene = pb_varint(101, 2) + pb_varint(102, 2)
    scene += pb_varint(200, 2 if is_group else 1)
    if is_group:
        scene += pb_message(202, pb_varint(1, int(group_uin or 0)))
    else:
        scene += pb_message(201, pb_varint(1, 2) + pb_string(2, target_uid))
    req_head = (
        pb_message(1, pb_varint(1, 3) + pb_varint(2, 100))
        + pb_message(2, scene)
        + pb_message(3, pb_varint(1, 2))
    )
    return pb_message(1, req_head) + pb_message(2, upload)


def build_http_conn_request() -> bytes:
    """Build the ``HttpConn.0x6ff_501`` session request.

    Field numbers follow the captured NapCat/WeQ/SnowLuma shape: the body is
    nested under tag ``0x501`` and version ``"1.0.1"`` is field 15.
    """

    body = (
        pb_varint(1, 0)
        + pb_varint(2, 0)
        + pb_varint(3, 16)
        + pb_varint(4, 1)
        + pb_varint(6, 3)
        + pb_bytes(7, _packed_varints((1, 5, 10, 21)))
        + pb_varint(9, 2)
        + pb_varint(10, 9)
        + pb_varint(11, 8)
        + pb_string(15, "1.0.1")
    )
    return pb_bytes(HTTP_CONN_TAG, body)


# --------------------------------------------------------------- response


def _parse_upload_ipv4(entry: bytes) -> tuple[str, int]:
    fields = pb_fields(entry)
    ip = _field_ip(pb_first(fields, 1))
    port = _first_int(fields, 2)
    return ip, port


async def fetch_highway_session(client: Any, *, sign: bool) -> HighwaySession:
    request = build_http_conn_request()
    response = await client.call(
        HTTP_CONN_COMMAND, request, encrypt_type="d2", sign=sign
    )
    if response.ret_code != 0:
        raise MessageSendError(
            f"HttpConn.0x6ff_501 rejected: {response.extra or response.ret_code}",
            code=response.ret_code,
        )
    outer = pb_fields(response.payload)
    inner_bytes = _first_bytes(outer, HTTP_CONN_TAG)
    inner = pb_fields(inner_bytes if inner_bytes else response.payload)
    sig_session = _first_bytes(inner, 1)
    session_key = _first_bytes(inner, 2)
    if not sig_session:
        raise MessageSendError("HttpConn.0x6ff_501 returned no sig_session")

    servers: list[tuple[str, int]] = []
    for service_bytes in _all_bytes(inner, 3):
        service = pb_fields(service_bytes)
        if _first_int(service, 1) != 1:
            continue
        for addr_bytes in _all_bytes(service, 2):
            addr = pb_fields(addr_bytes)
            ip = _field_ip(pb_first(addr, 2))
            port = _first_int(addr, 3)
            if ip and port:
                servers.append((ip, port))
    if not servers:
        # QQ's documented fallback endpoint.  The session itself still must
        # have been issued by the server above.
        servers = [("htdata3.qq.com", 80)]
    return HighwaySession(
        sig_session=sig_session,
        session_key=session_key,
        servers=servers,
    )


@dataclasses.dataclass(slots=True)
class _UploadReply:
    u_key: str
    ipv4s: list[tuple[str, int]]
    msg_info: bytes
    compat_qmsg: bytes
    sub_file_infos: list["_SubFileReply"] = dataclasses.field(
        default_factory=list
    )


@dataclasses.dataclass(slots=True)
class _SubFileReply:
    sub_type: int
    u_key: str
    ipv4s: list[tuple[str, int]]


def _parse_upload_reply(
    body: bytes, *, label: str = "image"
) -> _UploadReply:
    fields = pb_fields(body)
    head = pb_fields(_first_bytes(fields, 1))
    ret_code = _first_int(head, 2)
    if ret_code:
        raise MessageSendError(
            f"NTV2 {label} upload rejected: {_first_text(head, 3) or ret_code}",
            code=ret_code,
        )
    upload_bytes = _first_bytes(fields, 2)
    if not upload_bytes:
        raise MessageSendError(f"NTV2 {label} upload returned no upload body")
    upload = pb_fields(upload_bytes)
    u_key = _first_text(upload, 1)
    ipv4s: list[tuple[str, int]] = []
    for entry in _all_bytes(upload, 3):
        ip, port = _parse_upload_ipv4(entry)
        if ip and port:
            ipv4s.append((ip, port))
    msg_info = _first_bytes(upload, 6)
    compat_qmsg = _first_bytes(upload, 8)
    if not msg_info:
        raise MessageSendError(f"NTV2 {label} upload returned no msgInfo")
    sub_file_infos: list[_SubFileReply] = []
    for item in _all_bytes(upload, 10):
        sub = pb_fields(item)
        sub_ipv4s: list[tuple[str, int]] = []
        for entry in _all_bytes(sub, 4):
            ip, port = _parse_upload_ipv4(entry)
            if ip and port:
                sub_ipv4s.append((ip, port))
        sub_file_infos.append(
            _SubFileReply(
                sub_type=_first_int(sub, 1),
                u_key=_first_text(sub, 2),
                ipv4s=sub_ipv4s,
            )
        )
    return _UploadReply(
        u_key=u_key,
        ipv4s=ipv4s,
        msg_info=msg_info,
        compat_qmsg=compat_qmsg,
        sub_file_infos=sub_file_infos,
    )


async def upload_image_ntv2(
    client: Any,
    image: ImageData,
    *,
    is_group: bool,
    group_uin: int | None,
    target_uid: str,
    sign: bool,
) -> _UploadReply:
    request = build_image_upload_request(
        image,
        is_group=is_group,
        group_uin=group_uin,
        target_uid=target_uid,
    )
    command, service = IMAGE_OIDB_GROUP if is_group else IMAGE_OIDB_PRIVATE
    body = await oidb.call(
        client,
        command,
        service,
        request,
        reserved=1,
        sign=sign,
    )
    return _parse_upload_reply(body)


async def upload_record_ntv2(
    client: Any,
    record: RecordData,
    *,
    is_group: bool,
    group_uin: int | None,
    target_uid: str,
    sign: bool,
    client_random_id: int | None = None,
) -> _UploadReply:
    request = build_record_upload_request(
        record,
        is_group=is_group,
        group_uin=group_uin,
        target_uid=target_uid,
        client_random_id=client_random_id,
    )
    command, service = (
        RECORD_OIDB_GROUP if is_group else RECORD_OIDB_PRIVATE
    )
    body = await oidb.call(
        client,
        command,
        service,
        request,
        reserved=1,
        sign=sign,
    )
    return _parse_upload_reply(body, label="record")


async def upload_video_ntv2(
    client: Any,
    video: VideoData,
    *,
    is_group: bool,
    group_uin: int | None,
    target_uid: str,
    sign: bool,
    client_random_id: int | None = None,
) -> _UploadReply:
    request = build_video_upload_request(
        video,
        is_group=is_group,
        group_uin=group_uin,
        target_uid=target_uid,
        client_random_id=client_random_id,
    )
    command, service = (
        VIDEO_OIDB_GROUP if is_group else VIDEO_OIDB_PRIVATE
    )
    body = await oidb.call(
        client,
        command,
        service,
        request,
        reserved=1,
        sign=sign,
    )
    return _parse_upload_reply(body, label="video")


def _msg_info_parts(msg_info: bytes) -> tuple[list[bytes], str]:
    fields = pb_fields(msg_info)
    bodies = _all_bytes(fields, 1)
    if not bodies:
        raise MessageSendError("upload response msgInfo has no body")
    body = pb_fields(bodies[0])
    index = pb_fields(_first_bytes(body, 1))
    return bodies, _first_text(index, 2)


def _msg_info_uuid_at(msg_info: bytes, index: int) -> str:
    fields = pb_fields(msg_info)
    bodies = _all_bytes(fields, 1)
    if index >= len(bodies):
        return ""
    body = pb_fields(bodies[index])
    info = pb_fields(_first_bytes(body, 1))
    return _first_text(info, 2)


def _finalize_msg_info(
    msg_info: bytes,
    image: ImageData,
    *,
    is_group: bool,
) -> bytes:
    """Apply this send's presentation fields to the server's MsgInfo.

    The upload response can be a cache hit whose extBizInfo still carries an
    older presentation.  Keep its resource/URL fields, but replace the image
    style fields with this request's values, as the reference clients do.
    """

    top = pb_fields(msg_info)
    ext = pb_fields(_first_bytes(top, 2))
    original_pic = pb_fields(_first_bytes(ext, 1))
    pic_out = bytearray()
    skip = {1, 2, 12 if is_group else 11}
    for number, values in original_pic.items():
        if number in skip:
            continue
        for field in values:
            pic_out += _encode_field(field)
    pic_out += pb_varint(1, image.sub_type) + pb_string(2, image.summary)
    reserve = _pic_reserve(image.sub_type, image.summary, is_group=is_group)
    pic_out += pb_bytes(12 if is_group else 11, reserve)

    ext_out = bytearray()
    ext_pic_written = False
    for number, values in ext.items():
        if number == 1:
            if not ext_pic_written:
                ext_out += pb_message(1, bytes(pic_out))
                ext_pic_written = True
            continue
        for field in values:
            ext_out += _encode_field(field)
    if not ext_pic_written:
        ext_out = bytearray(pb_message(1, bytes(pic_out))) + ext_out

    top_out = bytearray()
    ext_written = False
    for number, values in top.items():
        if number == 2:
            if not ext_written:
                top_out += pb_message(2, bytes(ext_out))
                ext_written = True
            continue
        for field in values:
            top_out += _encode_field(field)
    if not ext_written:
        top_out += pb_message(2, bytes(ext_out))
    return bytes(top_out)


def _msg_info_metadata(
    msg_info: bytes,
    *,
    is_group: bool,
    fallback: ImageData,
) -> tuple[str, str, int, int, int, str, int, str]:
    fields = pb_fields(msg_info)
    bodies = _all_bytes(fields, 1)
    file_uuid = ""
    file_name = fallback.file_name
    file_size = fallback.file_size
    md5_hex = fallback.md5_hex
    width = fallback.width
    height = fallback.height
    sub_type = fallback.sub_type
    summary = fallback.summary
    if bodies:
        body = pb_fields(bodies[0])
        index = pb_fields(_first_bytes(body, 1))
        file_uuid = _first_text(index, 2)
        info = pb_fields(_first_bytes(index, 1))
        file_name = _first_text(info, 4) or file_name
        if _first_int(info, 1):
            file_size = _first_int(info, 1)
        md5_hex = _first_text(info, 2) or md5_hex
        if _first_int(info, 6):
            width = _first_int(info, 6)
        if _first_int(info, 7):
            height = _first_int(info, 7)
    ext = pb_fields(_first_bytes(fields, 2))
    pic = pb_fields(_first_bytes(ext, 1))
    if pic:
        if _first_int(pic, 1):
            sub_type = _first_int(pic, 1)
        summary = _first_text(pic, 2) or summary
    return (
        file_uuid,
        file_name,
        file_size,
        width,
        height,
        md5_hex,
        sub_type,
        summary,
    )


# ----------------------------------------------------------------- highway


def _build_highway_extend(
    *,
    file_uuid: str,
    u_key: str,
    ipv4s: list[tuple[str, int]],
    bodies: list[bytes],
    sha1: bytes | None = None,
    sha1s: list[bytes] | None = None,
) -> bytes:
    network = bytearray()
    for ip, port in ipv4s:
        domain = pb_varint(1, 1) + pb_string(2, ip)
        network += pb_message(1, pb_message(1, domain) + pb_varint(2, port))
    out = bytearray()
    out += pb_string(1, file_uuid)
    out += pb_string(2, u_key)
    out += pb_message(5, bytes(network))
    for body in bodies:
        out += pb_bytes(6, body)
    out += pb_varint(10, HIGHWAY_BLOCK_SIZE)
    values = list(sha1s) if sha1s is not None else [sha1 or b""]
    out += pb_message(
        11, b"".join(pb_bytes(1, value) for value in values)
    )
    return bytes(out)


def _build_highway_head(
    *,
    uin: int,
    command_id: int,
    file_size: int,
    offset: int,
    chunk: bytes,
    file_md5: bytes,
    sig_session: bytes,
    extend: bytes,
) -> bytes:
    base = (
        pb_varint(1, 1)
        + pb_string(2, str(uin))
        + pb_string(3, HIGHWAY_COMMAND)
        + pb_varint(4, 0)
        + pb_varint(5, 0)
        + pb_varint(6, HIGHWAY_APP_ID)
        + pb_varint(7, 16)
        + pb_varint(8, command_id)
    )
    seg = (
        pb_varint(1, 0)
        + pb_varint(2, file_size)
        + pb_varint(3, offset)
        + pb_varint(4, len(chunk))
        + pb_varint(5, 0)
        + pb_bytes(6, sig_session)
        + pb_varint(7, 0)
        + pb_bytes(8, hashlib.md5(chunk).digest())
        + pb_bytes(9, file_md5)
        + pb_varint(10, 0)
        + pb_varint(13, 0)
    )
    return (
        pb_message(1, base)
        + pb_message(2, seg)
        + pb_bytes(3, extend)
        + pb_varint(4, 0)
        + pb_message(5, pb_varint(1, 8) + pb_varint(3, HIGHWAY_APP_ID))
    )


def _pack_highway_frame(head: bytes, body: bytes) -> bytes:
    return (
        b"\x28"
        + len(head).to_bytes(4, "big")
        + len(body).to_bytes(4, "big")
        + head
        + body
        + b"\x29"
    )


def _unpack_highway_frame(frame: bytes) -> tuple[bytes, bytes]:
    if len(frame) < 10 or frame[0] != 0x28 or frame[-1] != 0x29:
        raise MessageSendError("invalid highway response frame")
    head_len = int.from_bytes(frame[1:5], "big")
    body_len = int.from_bytes(frame[5:9], "big")
    if 9 + head_len + body_len + 1 > len(frame):
        raise MessageSendError("truncated highway response frame")
    head = frame[9 : 9 + head_len]
    body = frame[9 + head_len : 9 + head_len + body_len]
    return head, body


def _parse_highway_response(
    frame: bytes, *, label: str = "image"
) -> None:
    head, _ = _unpack_highway_frame(frame)
    fields = pb_fields(head)
    error_code = _first_int(fields, 3)
    seg = pb_fields(_first_bytes(fields, 2))
    seg_result = _first_int(seg, 5)
    if error_code or seg_result:
        raise MessageSendError(
            f"highway {label} upload rejected: "
            f"error_code={error_code}, segment={seg_result}",
            code=error_code or seg_result,
        )


class RichMediaUploader:
    """Image upload helpers attached to one :class:`MessageLayer`.

    The HTTP transport is injectable so protocol tests never open sockets.
    """

    def __init__(self, *, http_transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.http_transport = http_transport

    def _http_client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(60.0, connect=10.0),
            "follow_redirects": True,
            "trust_env": False,
        }
        if self.http_transport is not None:
            kwargs["transport"] = self.http_transport
        return httpx.AsyncClient(**kwargs)

    async def _put_highway(
        self,
        *,
        session: HighwaySession,
        uin: int,
        command_id: int,
        content: bytes,
        file_md5: bytes,
        extend: bytes,
        label: str = "image",
    ) -> None:
        path = HIGHWAY_URL_PATH.format(uin=uin)
        offset = 0
        async with self._http_client() as client:
            while offset < len(content):
                chunk = content[offset : offset + HIGHWAY_BLOCK_SIZE]
                head = _build_highway_head(
                    uin=uin,
                    command_id=command_id,
                    file_size=len(content),
                    offset=offset,
                    chunk=chunk,
                    file_md5=file_md5,
                    sig_session=session.sig_session,
                    extend=extend,
                )
                frame = _pack_highway_frame(head, chunk)
                last_error: Exception | None = None
                response_frame: bytes | None = None
                for _ in range(3):
                    host, port = session.servers[0]
                    url = f"http://{host}:{port}{path}"
                    try:
                        response = await client.post(
                            url,
                            content=frame,
                            headers={
                                "Connection": "keep-alive",
                                "Accept-Encoding": "identity",
                                "User-Agent": HIGHWAY_USER_AGENT,
                            },
                        )
                        response.raise_for_status()
                        response_frame = response.content
                        break
                    except (httpx.HTTPError, OSError) as exc:
                        last_error = exc
                        await asyncio.sleep(0.3)
                if response_frame is None:
                    raise MessageSendError(
                        f"highway {label} upload transport failed: {last_error}"
                    )
                _parse_highway_response(response_frame, label=label)
                offset += len(chunk)

    async def _put_highway_file(
        self,
        *,
        session: HighwaySession,
        uin: int,
        command_id: int,
        path: Path,
        file_size: int,
        file_md5: bytes,
        extend: bytes,
        label: str = "video",
    ) -> None:
        path_text = HIGHWAY_URL_PATH.format(uin=uin)
        offset = 0
        async with self._http_client() as client:
            with path.open("rb") as handle:
                while offset < file_size:
                    chunk = await asyncio.to_thread(
                        handle.read, HIGHWAY_BLOCK_SIZE
                    )
                    if not chunk:
                        break
                    head = _build_highway_head(
                        uin=uin,
                        command_id=command_id,
                        file_size=file_size,
                        offset=offset,
                        chunk=chunk,
                        file_md5=file_md5,
                        sig_session=session.sig_session,
                        extend=extend,
                    )
                    frame = _pack_highway_frame(head, chunk)
                    last_error: Exception | None = None
                    response_frame: bytes | None = None
                    for _ in range(3):
                        host, port = session.servers[0]
                        url = f"http://{host}:{port}{path_text}"
                        try:
                            response = await client.post(
                                url,
                                content=frame,
                                headers={
                                    "Connection": "keep-alive",
                                    "Accept-Encoding": "identity",
                                    "User-Agent": HIGHWAY_USER_AGENT,
                                },
                            )
                            response.raise_for_status()
                            response_frame = response.content
                            break
                        except (httpx.HTTPError, OSError) as exc:
                            last_error = exc
                            await asyncio.sleep(0.3)
                    if response_frame is None:
                        raise MessageSendError(
                            f"highway {label} upload transport failed: "
                            f"{last_error}"
                        )
                    _parse_highway_response(response_frame, label=label)
                    offset += len(chunk)
        if offset != file_size:
            raise MessageSendError(
                f"video source length changed during {label} upload"
            )

    async def upload_video(
        self,
        client: Any,
        *,
        data: Mapping[str, Any],
        is_group: bool,
        group_uin: int | None,
        target_uid: str,
        uin: int,
        sign: bool,
        http_sign: bool | None = None,
    ) -> UploadedVideo:
        video = await load_video(data)
        try:
            if not is_group and not target_uid:
                raise MessageSendError(
                    "private video upload requires the target UID"
                )
            if is_group and (video.width <= 0 or video.height <= 0):
                raise MessageSendError(
                    "group video upload requires probed width and height"
                )
            try:
                stat = video.path.stat()
            except OSError as exc:
                raise MessageSendError(
                    f"video source is no longer readable: {exc}"
                ) from exc
            if stat.st_size != video.file_size or (
                video.mtime_ns and stat.st_mtime_ns != video.mtime_ns
            ):
                raise MessageSendError(
                    "video source changed after it was hashed"
                )

            reply = await upload_video_ntv2(
                client,
                video,
                is_group=is_group,
                group_uin=group_uin,
                target_uid=target_uid,
                sign=sign,
            )
            bodies = _all_bytes(pb_fields(reply.msg_info), 1)
            if len(bodies) < 2:
                raise MessageSendError(
                    "video upload response did not include both "
                    "video and thumbnail MsgInfo bodies"
                )
            main_uuid = _msg_info_uuid_at(reply.msg_info, 0)
            thumb_uuid = _msg_info_uuid_at(reply.msg_info, 1)
            if not main_uuid or not thumb_uuid:
                raise MessageSendError(
                    "video upload response did not include file UUIDs"
                )

            thumb_sub = next(
                (
                    item
                    for item in reply.sub_file_infos
                    if item.sub_type == 100
                ),
                None,
            )
            if thumb_sub is None and reply.sub_file_infos:
                thumb_sub = reply.sub_file_infos[0]
            thumb_u_key = thumb_sub.u_key if thumb_sub else ""
            if reply.u_key or thumb_u_key:
                session = await fetch_highway_session(
                    client,
                    sign=sign if http_sign is None else http_sign,
                )
                if reply.u_key:
                    extend = _build_highway_extend(
                        file_uuid=main_uuid,
                        u_key=reply.u_key,
                        ipv4s=reply.ipv4s,
                        bodies=bodies,
                        sha1s=video.sha1_blocks,
                    )
                    await self._put_highway_file(
                        session=session,
                        uin=uin,
                        command_id=(
                            VIDEO_HIGHWAY_GROUP
                            if is_group
                            else VIDEO_HIGHWAY_PRIVATE
                        ),
                        path=video.path,
                        file_size=video.file_size,
                        file_md5=video.md5,
                        extend=extend,
                        label="video",
                    )
                if thumb_u_key:
                    thumb_ipv4s = (
                        thumb_sub.ipv4s
                        if thumb_sub and thumb_sub.ipv4s
                        else reply.ipv4s
                    )
                    extend = _build_highway_extend(
                        file_uuid=thumb_uuid,
                        u_key=thumb_u_key,
                        ipv4s=thumb_ipv4s,
                        bodies=bodies,
                        sha1s=[video.thumbnail.sha1],
                    )
                    await self._put_highway(
                        session=session,
                        uin=uin,
                        command_id=(
                            VIDEO_THUMB_HIGHWAY_GROUP
                            if is_group
                            else VIDEO_THUMB_HIGHWAY_PRIVATE
                        ),
                        content=video.thumbnail.content,
                        file_md5=video.thumbnail.md5,
                        extend=extend,
                        label="video thumbnail",
                    )

            return UploadedVideo(
                video=video,
                msg_info=reply.msg_info,
                compat_qmsg=reply.compat_qmsg,
                file_uuid=main_uuid,
                file_name=video.file_name,
                file_size=video.file_size,
                md5_hex=video.md5_hex,
                sha1_hex=video.sha1_hex,
                width=video.width,
                height=video.height,
                duration=video.duration,
            )
        finally:
            video.cleanup()

    async def upload_image(
        self,
        client: Any,
        *,
        data: Mapping[str, Any],
        is_group: bool,
        group_uin: int | None,
        target_uid: str,
        uin: int,
        sign: bool,
    ) -> UploadedImage:
        image = await load_image(data)
        if not is_group and not target_uid:
            raise MessageSendError("private image upload requires the target UID")

        reply = await upload_image_ntv2(
            client,
            image,
            is_group=is_group,
            group_uin=group_uin,
            target_uid=target_uid,
            sign=sign,
        )
        final_msg_info = _finalize_msg_info(
            reply.msg_info, image, is_group=is_group
        )
        bodies, file_uuid = _msg_info_parts(final_msg_info)
        if reply.u_key:
            session = await fetch_highway_session(client, sign=sign)
            extend = _build_highway_extend(
                file_uuid=file_uuid,
                u_key=reply.u_key,
                ipv4s=reply.ipv4s,
                bodies=bodies,
                sha1=image.sha1,
            )
            await self._put_highway(
                session=session,
                uin=uin,
                command_id=IMAGE_HIGHWAY_GROUP if is_group else IMAGE_HIGHWAY_PRIVATE,
                content=image.content,
                file_md5=image.md5,
                extend=extend,
            )

        (
            meta_uuid,
            meta_name,
            meta_size,
            meta_width,
            meta_height,
            meta_md5,
            meta_sub_type,
            meta_summary,
        ) = _msg_info_metadata(final_msg_info, is_group=is_group, fallback=image)

        # Build the canonical URL separately; the metadata helper returns the
        # parsed fields we need for the outgoing cache.
        url = _image_url_from_msg_info(final_msg_info, is_group=is_group)
        return UploadedImage(
            image=image,
            msg_info=final_msg_info,
            compat_qmsg=reply.compat_qmsg,
            file_uuid=meta_uuid,
            file_name=meta_name,
            file_size=meta_size,
            md5_hex=meta_md5,
            width=meta_width,
            height=meta_height,
            url=url,
            sub_type=meta_sub_type,
            summary=meta_summary,
        )

    async def upload_record(
        self,
        client: Any,
        *,
        data: Mapping[str, Any],
        is_group: bool,
        group_uin: int | None,
        target_uid: str,
        uin: int,
        sign: bool,
        http_sign: bool | None = None,
    ) -> UploadedRecord:
        record = await load_record(data)
        if not is_group and not target_uid:
            raise MessageSendError("private record upload requires the target UID")

        reply = await upload_record_ntv2(
            client,
            record,
            is_group=is_group,
            group_uin=group_uin,
            target_uid=target_uid,
            sign=sign,
        )
        msg_info = reply.msg_info
        bodies, file_uuid = _msg_info_parts(msg_info)
        if reply.u_key:
            session = await fetch_highway_session(
                client, sign=sign if http_sign is None else http_sign
            )
            extend = _build_highway_extend(
                file_uuid=file_uuid,
                u_key=reply.u_key,
                ipv4s=reply.ipv4s,
                bodies=bodies,
                sha1=record.sha1,
            )
            await self._put_highway(
                session=session,
                uin=uin,
                command_id=(
                    RECORD_HIGHWAY_GROUP
                    if is_group
                    else RECORD_HIGHWAY_PRIVATE
                ),
                content=record.content,
                file_md5=record.md5,
                extend=extend,
                label="record",
            )

        return UploadedRecord(
            record=record,
            msg_info=msg_info,
            compat_qmsg=reply.compat_qmsg,
            file_uuid=file_uuid,
            file_name=record.file_name,
            file_size=record.file_size,
            md5_hex=record.md5_hex,
            duration=record.duration,
        )


def _image_url_from_msg_info(msg_info: bytes, *, is_group: bool) -> str:
    fields = pb_fields(msg_info)
    bodies = _all_bytes(fields, 1)
    if not bodies:
        return ""
    body = pb_fields(bodies[0])
    index = pb_fields(_first_bytes(body, 1))
    file_uuid = _first_text(index, 2)
    picture = pb_fields(_first_bytes(body, 2))
    if picture:
        url_path = _first_text(picture, 1)
        domain = _first_text(picture, 3) or "multimedia.nt.qq.com.cn"
        ext = pb_fields(_first_bytes(picture, 2))
        original = _first_text(ext, 1)
        if url_path:
            if domain.startswith(("http://", "https://")):
                return f"{domain.rstrip('/')}{url_path}{original}"
            return f"https://{domain.rstrip('/')}{url_path}{original}"
    if file_uuid:
        appid = 1407 if is_group else 1406
        return (
            f"https://multimedia.nt.qq.com.cn/download?appid={appid}"
            f"&fileid={quote(file_uuid)}"
        )
    return ""


__all__ = [
    "HighwaySession",
    "ImageData",
    "RecordData",
    "RichMediaUploader",
    "UploadedImage",
    "UploadedRecord",
    "UploadedVideo",
    "VideoData",
    "VideoThumbnail",
    "build_http_conn_request",
    "build_image_upload_request",
    "build_record_upload_request",
    "build_video_upload_request",
    "detect_image_format",
    "fetch_highway_session",
    "load_image",
    "load_record",
    "load_video",
    "upload_record_ntv2",
    "upload_video_ntv2",
]
