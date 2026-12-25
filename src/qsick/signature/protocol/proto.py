"""Small big-endian byte helpers and a minimal protobuf codec.

QQ's SSO/WTLogin structures are big-endian length-prefixed records, while
several fields inside them are protobuf messages.  Keeping both primitives here
means the rest of the package reads as protocol code rather than byte maths.
"""

from __future__ import annotations

import struct
from collections.abc import Iterator

from .errors import ProtocolError


class ByteWriter:
    """Append-only big-endian writer."""

    __slots__ = ("_buffer",)

    def __init__(self) -> None:
        self._buffer = bytearray()

    def raw(self, data: bytes | bytearray | memoryview) -> "ByteWriter":
        self._buffer.extend(data)
        return self

    def u8(self, value: int) -> "ByteWriter":
        self._buffer.append(value & 0xFF)
        return self

    def u16(self, value: int) -> "ByteWriter":
        self._buffer += struct.pack(">H", value & 0xFFFF)
        return self

    def u32(self, value: int) -> "ByteWriter":
        self._buffer += struct.pack(">I", value & 0xFFFFFFFF)
        return self

    def u64(self, value: int) -> "ByteWriter":
        self._buffer += struct.pack(">Q", value & 0xFFFFFFFFFFFFFFFF)
        return self

    def zeros(self, count: int) -> "ByteWriter":
        self._buffer += b"\x00" * count
        return self

    def prefixed(
        self,
        data: bytes | bytearray | memoryview,
        *,
        size: int = 4,
        include_prefix: bool = True,
        addition: int = 0,
    ) -> "ByteWriter":
        """Write a length followed by ``data``.

        ``include_prefix=True`` counts the prefix itself in the length (the
        ``Prefix.WithPrefix`` style used by the SSO head).  ``addition`` mirrors
        the reference packet builders that include a trailing byte in the
        length.
        """

        length = len(data) + addition
        if include_prefix:
            length += size
        self._integer(length, size)
        self.raw(data)
        return self

    def string(self, value: str, *, size: int = 4, include_prefix: bool = True) -> "ByteWriter":
        return self.prefixed(value.encode("utf-8"), size=size, include_prefix=include_prefix)

    def _integer(self, value: int, size: int) -> None:
        if size == 1:
            self.u8(value)
        elif size == 2:
            self.u16(value)
        elif size == 4:
            self.u32(value)
        else:  # pragma: no cover - programming error
            raise ValueError(f"unsupported integer width: {size}")

    def build(self) -> bytes:
        return bytes(self._buffer)

    def __len__(self) -> int:
        return len(self._buffer)


class ByteReader:
    """Checked reader over immutable bytes."""

    __slots__ = ("_data", "_pos")

    def __init__(self, data: bytes | bytearray | memoryview) -> None:
        self._data = bytes(data)
        self._pos = 0

    @property
    def remaining(self) -> int:
        return len(self._data) - self._pos

    @property
    def position(self) -> int:
        return self._pos

    def _take(self, count: int) -> bytes:
        if count < 0 or self._pos + count > len(self._data):
            raise ProtocolError(
                f"truncated packet: need {count} bytes at offset {self._pos}, "
                f"only {self.remaining} left"
            )
        chunk = self._data[self._pos : self._pos + count]
        self._pos += count
        return chunk

    def raw(self, count: int | None = None) -> bytes:
        if count is None:
            count = self.remaining
        return self._take(count)

    def rest(self) -> bytes:
        return self._take(self.remaining)

    def skip(self, count: int) -> None:
        self._take(count)

    def u8(self) -> int:
        return self._take(1)[0]

    def u16(self) -> int:
        return struct.unpack(">H", self._take(2))[0]

    def u32(self) -> int:
        return struct.unpack(">I", self._take(4))[0]

    def i32(self) -> int:
        return struct.unpack(">i", self._take(4))[0]

    def u64(self) -> int:
        return struct.unpack(">Q", self._take(8))[0]

    def i64(self) -> int:
        return struct.unpack(">q", self._take(8))[0]

    def prefixed(self, *, size: int = 4, include_prefix: bool = True) -> bytes:
        length = self._length(size)
        if include_prefix:
            length -= size
        if length < 0:
            raise ProtocolError("negative prefixed length")
        return self._take(length)

    def prefixed_string(self, *, size: int = 4, include_prefix: bool = True) -> str:
        return self.prefixed(size=size, include_prefix=include_prefix).decode("utf-8", "replace")

    def _length(self, size: int) -> int:
        if size == 1:
            return self.u8()
        if size == 2:
            return self.u16()
        if size == 4:
            return self.u32()
        raise ValueError(f"unsupported prefix width: {size}")

    def peek_u16(self) -> int:
        return struct.unpack(">H", self._data[self._pos : self._pos + 2])[0]

    def sub(self, count: int) -> "ByteReader":
        return ByteReader(self._take(count))


# ---------------------------------------------------------------------------
# Minimal protobuf codec
# ---------------------------------------------------------------------------


def varint(value: int, *, force_64: bool = False) -> bytes:
    """Encode an unsigned (or two's-complement signed) protobuf varint."""

    if value < 0:
        value &= 0xFFFFFFFFFFFFFFFF
        force_64 = True
    out = bytearray()
    if force_64 and value < 0x80:
        out.append(value & 0x7F)
        return bytes(out)
    while value > 0x7F:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value & 0x7F)
    return bytes(out)


def _tag(field: int, wire_type: int) -> bytes:
    return varint((field << 3) | wire_type)


def pb_varint(field: int, value: int) -> bytes:
    return _tag(field, 0) + varint(value)


def pb_bytes(field: int, value: bytes | bytearray | memoryview) -> bytes:
    payload = bytes(value)
    return _tag(field, 2) + varint(len(payload)) + payload


def pb_string(field: int, value: str) -> bytes:
    return pb_bytes(field, value.encode("utf-8"))


def pb_message(field: int, value: bytes) -> bytes:
    return pb_bytes(field, value)


class PbField:
    """One decoded protobuf field."""

    __slots__ = ("number", "wire_type", "value")

    def __init__(self, number: int, wire_type: int, value: int | bytes) -> None:
        self.number = number
        self.wire_type = wire_type
        self.value = value

    def as_int(self) -> int:
        if not isinstance(self.value, int):
            raise ProtocolError(f"protobuf field {self.number} is not a varint")
        return self.value

    def as_bytes(self) -> bytes:
        if not isinstance(self.value, (bytes, bytearray)):
            raise ProtocolError(f"protobuf field {self.number} is not length-delimited")
        return bytes(self.value)

    def as_text(self) -> str:
        return self.as_bytes().decode("utf-8", "replace")


def pb_iter(data: bytes | bytearray | memoryview) -> Iterator[PbField]:
    """Yield protobuf fields, skipping unknown wire types safely."""

    reader = ByteReader(data)
    while reader.remaining:
        key = _read_varint(reader)
        number = key >> 3
        wire = key & 0x7
        if number == 0:
            raise ProtocolError("protobuf field number 0")
        if wire == 0:
            yield PbField(number, wire, _read_varint(reader))
        elif wire == 2:
            length = _read_varint(reader)
            yield PbField(number, wire, reader.raw(length))
        elif wire == 5:
            yield PbField(number, wire, reader.raw(4))
        elif wire == 1:
            yield PbField(number, wire, reader.raw(8))
        else:  # groups and deprecated wire types are not used by QQ here
            raise ProtocolError(f"unsupported protobuf wire type {wire}")


def _read_varint(reader: ByteReader) -> int:
    result = 0
    shift = 0
    for _ in range(10):
        byte = reader.u8()
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result
        shift += 7
    raise ProtocolError("protobuf varint is too long")


def pb_fields(data: bytes | bytearray | memoryview) -> dict[int, list[PbField]]:
    out: dict[int, list[PbField]] = {}
    for field in pb_iter(data):
        out.setdefault(field.number, []).append(field)
    return out


def pb_first(fields: dict[int, list[PbField]], number: int) -> PbField | None:
    values = fields.get(number)
    return values[0] if values else None


__all__ = [
    "ByteReader",
    "ByteWriter",
    "PbField",
    "pb_bytes",
    "pb_fields",
    "pb_first",
    "pb_iter",
    "pb_message",
    "pb_string",
    "pb_varint",
    "varint",
]
