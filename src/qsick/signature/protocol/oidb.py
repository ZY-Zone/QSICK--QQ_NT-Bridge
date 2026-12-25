"""Small OIDB client used by the signature transport's directory lookups.

QQ exposes most profile/group/directory services as OIDB commands carried
inside a normal SSO protocol-12 request.  The envelope mirrors Lagrange.Core:
``1=command, 2=service, 3=result, 4=body, 5=message, 12=reserved``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .errors import MessageSendError, ProtocolError
from .proto import PbField, pb_bytes, pb_fields, pb_first, pb_varint


def service_name(command: int, service: int, *, style: str = "lower") -> str:
    """Return an OIDB command name.

    QQ routes different commands under different spellings.  ``lower`` is the
    Lagrange.Core spelling used by our known directory services, ``trpc`` is
    the upper-case trpc spelling and ``plain`` is the legacy ``OidbSvc`` form.
    """

    command = int(command)
    service = int(service)
    if style == "plain":
        return f"OidbSvc.0x{command:X}_{service}"
    if style == "trpc":
        return f"OidbSvcTrpcTcp.0x{command:X}_{service}"
    if style == "lower":
        return f"OidbSvcTrpcTcp.0x{command:x}_{service}"
    raise ValueError(f"unknown OIDB command style: {style!r}")


def encode_request(command: int, service: int, body: bytes, *, reserved: int = 0) -> bytes:
    """Encode one OIDB request envelope.

    Field 12 is always present.  QQ rejects some OIDB packets when the field is
    omitted instead of being explicitly zero.
    """

    return (
        pb_varint(1, int(command))
        + pb_varint(2, int(service))
        + pb_bytes(4, body)
        + pb_varint(12, int(reserved))
    )


def decode_response(payload: bytes) -> tuple[int, str, bytes]:
    """Return ``(result, message, body)`` from one OIDB response."""

    fields = pb_fields(payload)
    result = field_int(fields, 3)
    message = field_text(fields, 5)
    body = field_bytes(fields, 4)
    return result, message, body


async def call(
    client: Any,
    command: int,
    service: int,
    body: bytes,
    *,
    reserved: int = 0,
    style: str = "lower",
    sign: bool = True,
    timeout: float | None = None,
) -> bytes:
    """Send one OIDB request and return its body, raising on refusal."""

    name = service_name(command, service, style=style)
    request = encode_request(command, service, body, reserved=reserved)
    kwargs: dict[str, Any] = {"encrypt_type": "d2", "timeout": timeout}
    # Keep the default client signature call shape.  The client signs by
    # default; only an explicit opt-out needs to cross the call boundary.
    if not sign:
        kwargs["sign"] = False
    response = await client.call(name, request, **kwargs)
    if response.ret_code != 0:
        raise MessageSendError(
            f"OIDB {name} transport rejected: {response.extra or response.ret_code}",
            code=response.ret_code,
        )
    result, message, response_body = decode_response(response.payload)
    if result != 0:
        raise MessageSendError(
            f"OIDB {name} rejected: {message or result}",
            code=result,
        )
    return response_body


async def send_raw(
    client: Any,
    command: int,
    service: int,
    body: bytes,
    *,
    reserved: int = 1,
    style: str = "plain",
    timeout: float | None = None,
) -> dict[str, Any]:
    """Send one OIDB command and retain its error code and body.

    This backs the generic ``oidb_call`` action, whose contract is to report
    QQ's OIDB result to the caller instead of turning it into an exception.
    """

    name = service_name(command, service, style=style)
    request = encode_request(command, service, body, reserved=reserved)
    response = await client.call(name, request, encrypt_type="d2", timeout=timeout)
    if response.ret_code != 0:
        raise MessageSendError(
            f"OIDB {name} transport rejected: {response.extra or response.ret_code}",
            code=response.ret_code,
        )
    result, message, response_body = decode_response(response.payload)
    return {
        "command": int(command),
        "sub_command": int(service),
        "resolved": name,
        "reserved": int(reserved),
        "error_code": int(result),
        "error_message": message,
        "body_hex": response_body.hex(),
        "body_size": len(response_body),
    }


# ---------------------------------------------------------------------------
# protobuf field helpers
# ---------------------------------------------------------------------------


def field_int(fields: dict[int, list[PbField]], number: int, default: int = 0) -> int:
    field = pb_first(fields, number)
    if field is None or not isinstance(field.value, int):
        return default
    return field.value


def field_bytes(fields: dict[int, list[PbField]], number: int, default: bytes = b"") -> bytes:
    field = pb_first(fields, number)
    if field is None or isinstance(field.value, int):
        return default
    return bytes(field.value)


def field_text(fields: dict[int, list[PbField]], number: int, default: str = "") -> str:
    raw = field_bytes(fields, number, b"")
    return raw.decode("utf-8", "replace") if raw else default


def all_bytes(fields: dict[int, list[PbField]], number: int) -> list[bytes]:
    return [
        bytes(field.value)
        for field in fields.get(number, [])
        if not isinstance(field.value, int)
    ]


def all_messages(fields: dict[int, list[PbField]], number: int) -> list[dict[int, list[PbField]]]:
    return [pb_fields(raw) for raw in all_bytes(fields, number)]


def repeated_ints(fields: dict[int, list[PbField]], number: int) -> list[int]:
    """Read a repeated varint field in either packed or unpacked encoding."""

    out: list[int] = []
    for field in fields.get(number, []):
        if isinstance(field.value, int):
            out.append(field.value)
            continue
        value = bytes(field.value)
        index = 0
        while index < len(value):
            result = 0
            shift = 0
            for _ in range(10):
                if index >= len(value):
                    raise ProtocolError("truncated packed varint")
                byte = value[index]
                index += 1
                result |= (byte & 0x7F) << shift
                if not byte & 0x80:
                    out.append(result)
                    break
                shift += 7
            else:
                raise ProtocolError("packed varint is too long")
    return out


def map_entries(
    fields: dict[int, list[PbField]],
    number: int,
) -> list[tuple[int, bytes]]:
    """Decode a protobuf map encoded as repeated ``{1:key, 2:bytes}`` entries."""

    out: list[tuple[int, bytes]] = []
    for entry in all_messages(fields, number):
        key = field_int(entry, 1)
        value = field_bytes(entry, 2, b"")
        if key:
            out.append((key, value))
    return out


def int_map(fields: dict[int, list[PbField]], number: int) -> dict[int, int]:
    out: dict[int, int] = {}
    for entry in all_messages(fields, number):
        key = field_int(entry, 1)
        value = field_int(entry, 2)
        if key:
            out[key] = value
    return out


def text_map(fields: dict[int, list[PbField]], number: int) -> dict[int, str]:
    out: dict[int, str] = {}
    for entry in all_messages(fields, number):
        key = field_int(entry, 1)
        value = field_text(entry, 2)
        if key:
            out[key] = value
    return out


def flags(numbers: Iterable[int]) -> bytes:
    """Encode booleans that are all ``true``."""

    return b"".join(pb_varint(number, 1) for number in numbers)


__all__ = [
    "all_bytes",
    "all_messages",
    "call",
    "decode_response",
    "encode_request",
    "field_bytes",
    "field_int",
    "field_text",
    "flags",
    "int_map",
    "map_entries",
    "repeated_ints",
    "send_raw",
    "service_name",
    "text_map",
]
