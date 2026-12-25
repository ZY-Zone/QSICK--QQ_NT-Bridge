"""Lightweight video probing and JPEG cover extraction.

PyAV is used for metadata when available; ffmpeg (the bundled imageio-ffmpeg
binary is preferred by :func:`qsick.onebot.audio.ffmpeg_path`) decodes one
frame for the cover.  Both operations are read-only and local-only.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from .audio import ffmpeg_path

VIDEO_THUMBNAIL_MAX_BYTES = 1024 * 1024
_FFMPEG_TIMEOUT = 120.0


class VideoProbeError(RuntimeError):
    """The source could not be interpreted as a video."""


def _rotation(stream, container) -> int:
    candidates = []
    try:
        candidates.append(stream.metadata.get("rotate"))
    except Exception:  # noqa: BLE001 - metadata shapes vary by backend
        pass
    try:
        candidates.append(container.metadata.get("rotate"))
    except Exception:  # noqa: BLE001
        pass
    for value in candidates:
        try:
            angle = int(float(str(value)))
        except (TypeError, ValueError):
            continue
        return angle % 360
    return 0


def _probe_pyav(path: Path) -> tuple[int, int, float]:
    import av

    try:
        container = av.open(str(path), mode="r")
    except Exception as exc:  # noqa: BLE001 - report a media-level error
        raise VideoProbeError(f"cannot open video: {exc}") from exc
    try:
        attached = int(av.stream.Disposition.attached_pic)
        stream = next(
            (
                candidate
                for candidate in container.streams.video
                if not (int(candidate.disposition) & attached)
                and candidate.codec_context.width > 0
                and candidate.codec_context.height > 0
            ),
            None,
        )
        if stream is None:
            raise VideoProbeError("video has no usable video stream")
        width = int(stream.codec_context.width)
        height = int(stream.codec_context.height)
        duration = 0.0
        if container.duration and container.duration > 0:
            duration = float(container.duration) / float(av.time_base)
        elif stream.duration and stream.time_base:
            duration = float(stream.duration * stream.time_base)
        rotation = _rotation(stream, container)
        if rotation in (90, 270):
            width, height = height, width
        return width, height, max(0.0, duration)
    finally:
        container.close()


def _parse_ffmpeg_duration(text: str) -> float:
    import re

    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not match:
        return 0.0
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def _probe_ffmpeg(path: Path) -> tuple[int, int, float]:
    import re

    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise VideoProbeError("video probing requires PyAV or ffmpeg")
    try:
        process = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)],
            capture_output=True,
            timeout=30.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise VideoProbeError(f"ffmpeg probe failed: {exc}") from exc
    text = process.stderr.decode("utf-8", "replace")
    if "Video:" not in text:
        raise VideoProbeError("video has no usable video stream")
    match = re.search(r"Video:.*?\b(\d{2,5})x(\d{2,5})\b", text)
    if not match:
        raise VideoProbeError("ffmpeg did not report video dimensions")
    width, height = int(match.group(1)), int(match.group(2))
    rotation = 0
    rotate_match = re.search(r"rotation of\s*(-?\d+(?:\.\d+)?)\s*degrees", text)
    if rotate_match:
        rotation = int(float(rotate_match.group(1))) % 360
    if rotation in (90, 270):
        width, height = height, width
    return width, height, max(0.0, _parse_ffmpeg_duration(text))


def probe_video(path: Path) -> tuple[int, int, float]:
    """Return ``(display_width, display_height, duration_seconds)``."""

    if not path.is_file():
        raise VideoProbeError(f"video file does not exist: {path}")
    try:
        import av  # noqa: F401
    except Exception:  # noqa: BLE001 - PyAV is optional
        return _probe_ffmpeg(path)
    try:
        return _probe_pyav(path)
    except VideoProbeError:
        raise
    except Exception as exc:  # noqa: BLE001
        try:
            return _probe_ffmpeg(path)
        except VideoProbeError:
            raise VideoProbeError(f"cannot probe video: {exc}") from exc


def _extract_jpeg(
    path: Path,
    *,
    seek: float,
    max_dimension: int,
    quality: int,
) -> bytes:
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise VideoProbeError("video thumbnail requires ffmpeg")
    scale = (
        f"scale=w=min({max_dimension}\\,iw):"
        f"h=min({max_dimension}\\,ih):"
        "force_original_aspect_ratio=decrease"
    )
    command: list[str] = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if seek > 0:
        command.extend(["-ss", f"{seek:.3f}"])
    command.extend(
        [
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            scale,
            "-q:v",
            str(quality),
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "pipe:1",
        ]
    )
    try:
        process = subprocess.run(
            command,
            capture_output=True,
            timeout=_FFMPEG_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise VideoProbeError(f"ffmpeg thumbnail failed: {exc}") from exc
    if process.returncode != 0 or not process.stdout:
        detail = process.stderr.decode("utf-8", "replace").strip()
        raise VideoProbeError(
            f"ffmpeg could not extract a video frame: {detail or 'empty output'}"
        )
    return process.stdout


def extract_thumbnail_jpeg(
    path: Path,
    *,
    duration: float = 0.0,
) -> bytes:
    """Extract a JPEG cover that fits the video thumbnail size cap."""

    if not path.is_file():
        raise VideoProbeError(f"video file does not exist: {path}")
    seek = min(1.0, duration / 2.0) if duration > 1.0 else 0.0
    attempts = (
        (1280, 4),
        (1080, 6),
        (720, 8),
        (480, 10),
    )
    last_error: Exception | None = None
    for max_dimension, quality in attempts:
        try:
            data = _extract_jpeg(
                path,
                seek=seek,
                max_dimension=max_dimension,
                quality=quality,
            )
        except VideoProbeError as exc:
            last_error = exc
            if seek > 0:
                try:
                    data = _extract_jpeg(
                        path,
                        seek=0.0,
                        max_dimension=max_dimension,
                        quality=quality,
                    )
                except VideoProbeError as second:
                    last_error = second
                    continue
            else:
                continue
        if len(data) <= VIDEO_THUMBNAIL_MAX_BYTES:
            return data
    raise VideoProbeError(
        f"could not extract a small JPEG video cover: {last_error or 'too large'}"
    )


__all__ = [
    "VIDEO_THUMBNAIL_MAX_BYTES",
    "VideoProbeError",
    "extract_thumbnail_jpeg",
    "probe_video",
]
