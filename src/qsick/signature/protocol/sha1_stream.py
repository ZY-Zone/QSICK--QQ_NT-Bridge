"""Streaming SHA-1 with snapshots of the unfinalized chaining state.

Highway video uploads send the unfinalized SHA-1 state after every complete
1 MiB block (five little-endian uint32 words), followed by the finalized
whole-file SHA-1.  ``hashlib`` only exposes the finalized digest, so this
module implements the compression function to capture those boundary states.
"""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

SHA1_STREAM_BLOCK_SIZE = 1024 * 1024
_SHA1_BLOCK_SIZE = 64
_MASK32 = 0xFFFFFFFF


def _rotl(value: int, shift: int) -> int:
    return ((value << shift) | (value >> (32 - shift))) & _MASK32


class Sha1Stream:
    """Incremental SHA-1 that can expose its current state without padding."""

    def __init__(self) -> None:
        self._state = [
            0x67452301,
            0xEFCDAB89,
            0x98BADCFE,
            0x10325476,
            0xC3D2E1F0,
        ]
        self._buffer = bytearray()

    def _compress(self, data: bytes, offset: int) -> None:
        words = list(struct.unpack_from(">16I", data, offset))
        for index in range(16, 80):
            words.append(
                _rotl(
                    words[index - 3]
                    ^ words[index - 8]
                    ^ words[index - 14]
                    ^ words[index - 16],
                    1,
                )
            )

        a, b, c, d, e = self._state
        for index in range(80):
            if index < 20:
                mixed = ((b & c) | (~b & d)) + 0x5A827999
            elif index < 40:
                mixed = (b ^ c ^ d) + 0x6ED9EBA1
            elif index < 60:
                mixed = ((b & c) | (b & d) | (c & d)) + 0x8F1BBCDC
            else:
                mixed = (b ^ c ^ d) + 0xCA62C1D6
            temp = (
                (mixed & _MASK32)
                + _rotl(a, 5)
                + e
                + words[index]
            ) & _MASK32
            e = d
            d = c
            c = _rotl(b, 30)
            b = a
            a = temp

        self._state = [
            (self._state[0] + a) & _MASK32,
            (self._state[1] + b) & _MASK32,
            (self._state[2] + c) & _MASK32,
            (self._state[3] + d) & _MASK32,
            (self._state[4] + e) & _MASK32,
        ]

    def update(self, data: bytes) -> None:
        if not data:
            return
        view = memoryview(data)
        if self._buffer:
            needed = _SHA1_BLOCK_SIZE - len(self._buffer)
            self._buffer.extend(view[:needed])
            view = view[needed:]
            if len(self._buffer) == _SHA1_BLOCK_SIZE:
                self._compress(bytes(self._buffer), 0)
                self._buffer.clear()
        offset = 0
        length = len(view)
        while offset + _SHA1_BLOCK_SIZE <= length:
            self._compress(view, offset)
            offset += _SHA1_BLOCK_SIZE
        if offset < length:
            self._buffer.extend(view[offset:])

    def state_little_endian(self) -> bytes:
        return struct.pack("<5I", *self._state)


def video_sha1_blocks_from_file(
    path: Path,
    *,
    block_size: int = SHA1_STREAM_BLOCK_SIZE,
) -> tuple[bytes, list[bytes]]:
    """Return ``(overall_sha1, [block_states..., overall_sha1])``."""

    if block_size <= 0 or block_size % _SHA1_BLOCK_SIZE:
        raise ValueError("block_size must be a positive multiple of 64")
    stream = Sha1Stream()
    digest = hashlib.sha1()
    states: list[bytes] = []
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(block_size)
            if not chunk:
                break
            stream.update(chunk)
            digest.update(chunk)
            if len(chunk) == block_size:
                states.append(stream.state_little_endian())
    overall = digest.digest()
    states.append(overall)
    return overall, states


def video_hashes_from_file(
    path: Path,
    *,
    block_size: int = SHA1_STREAM_BLOCK_SIZE,
) -> tuple[int, bytes, bytes, list[bytes]]:
    """Return ``(size, md5, sha1, [boundary_states..., sha1])``."""

    if block_size <= 0 or block_size % _SHA1_BLOCK_SIZE:
        raise ValueError("block_size must be a positive multiple of 64")
    stream = Sha1Stream()
    sha1 = hashlib.sha1()
    md5 = hashlib.md5()
    states: list[bytes] = []
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(block_size)
            if not chunk:
                break
            stream.update(chunk)
            sha1.update(chunk)
            md5.update(chunk)
            size += len(chunk)
            if len(chunk) == block_size:
                states.append(stream.state_little_endian())
    overall = sha1.digest()
    states.append(overall)
    return size, md5.digest(), overall, states


__all__ = [
    "SHA1_STREAM_BLOCK_SIZE",
    "Sha1Stream",
    "video_hashes_from_file",
    "video_sha1_blocks_from_file",
]
