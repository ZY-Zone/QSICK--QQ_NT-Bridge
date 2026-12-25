"""WTLogin TLV container helpers (u16 count, u16 tag, u16 length, value)."""

from __future__ import annotations

from collections.abc import Iterable

from .errors import ProtocolError
from .proto import ByteReader, ByteWriter


def pack(items: Iterable[tuple[int, bytes]]) -> bytes:
    materialised = [(int(tag), bytes(value)) for tag, value in items]
    writer = ByteWriter()
    writer.u16(len(materialised))
    for tag, value in materialised:
        writer.u16(tag)
        writer.u16(len(value))
        writer.raw(value)
    return writer.build()


def unpack(data: bytes) -> dict[int, bytes]:
    reader = ByteReader(data)
    count = reader.u16()
    out: dict[int, bytes] = {}
    for _ in range(count):
        tag = reader.u16()
        length = reader.u16()
        out[tag] = reader.raw(length)
    return out


def read(reader: ByteReader) -> dict[int, bytes]:
    count = reader.u16()
    out: dict[int, bytes] = {}
    for _ in range(count):
        tag = reader.u16()
        length = reader.u16()
        out[tag] = reader.raw(length)
    return out


def single(tag: int, value: bytes) -> bytes:
    if not 0 <= tag <= 0xFFFF:
        raise ProtocolError("TLV tag out of range")
    return pack([(tag, value)])


__all__ = ["pack", "read", "single", "unpack"]
