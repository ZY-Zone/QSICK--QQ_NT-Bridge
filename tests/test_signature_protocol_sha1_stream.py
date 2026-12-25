"""Golden vectors for the video Highway SHA-1 boundary states."""

from __future__ import annotations

import hashlib
from pathlib import Path

from qsick.signature.protocol.sha1_stream import (
    SHA1_STREAM_BLOCK_SIZE,
    video_sha1_blocks_from_file,
)


def _det(length: int) -> bytes:
    return bytes((index * 31 + 7) & 0xFF for index in range(length))


def test_video_sha1_blocks_match_reference_golden(tmp_path: Path) -> None:
    content = _det(2 * SHA1_STREAM_BLOCK_SIZE + 12345)
    path = tmp_path / "video.bin"
    path.write_bytes(content)
    overall, states = video_sha1_blocks_from_file(path)
    assert overall == hashlib.sha1(content).digest()
    assert [state.hex() for state in states] == [
        "ab9a20fd6c98fc1f8f0c985cd552ff14c6feacfd",
        "2ccc5923b75f46ebd8ccb78e8c413c18025178b9",
        "dd9cfd4648ab460260afa820c98bfec1b17655d4",
    ]


def test_exact_block_multiple_keeps_the_extra_boundary_state(
    tmp_path: Path,
) -> None:
    content = _det(SHA1_STREAM_BLOCK_SIZE)
    path = tmp_path / "exact.bin"
    path.write_bytes(content)
    overall, states = video_sha1_blocks_from_file(path)
    assert len(states) == 2
    assert states[-1] == overall
    assert states[-1] == hashlib.sha1(content).digest()
    assert states[0] != states[-1]


def test_small_video_only_has_the_overall_digest(tmp_path: Path) -> None:
    content = _det(1000)
    path = tmp_path / "small.bin"
    path.write_bytes(content)
    overall, states = video_sha1_blocks_from_file(path)
    assert states == [overall]
    assert overall == hashlib.sha1(content).digest()
