"""Decode the server-issued QQ SSO security token.

The token is the ``SecToken`` message nested in field 4 of the 120-byte
protobuf returned by ``SsoEstablishShareKey``.  It is a login-session value
issued by QQ; it is not derived from the device profile or the signing
server's static context.  When the outer response envelope has already been
removed, the 20-byte inner message can also be decoded directly.

Only lengths, field numbers and a timestamp are represented safely by
``repr``; callers that need the token must explicitly access ``.token`` and
must never log it.
"""

from __future__ import annotations

import dataclasses

from .errors import ProtocolError
from .proto import pb_fields, pb_first

#: Defensive bound for a raw SecToken value.  Observed Linux tokens are 12
#: bytes; the bound only prevents an unrelated blob from being mistaken for a
#: token by :func:`parse_sec_token`.
MAX_SEC_TOKEN_BYTES = 64


@dataclasses.dataclass(frozen=True, slots=True)
class SecTokenInfo:
    """Parsed ``SecToken`` message (raw token plus optional issue timestamp)."""

    token: bytes = dataclasses.field(repr=False)
    timestamp: int = 0


def _decode_token_message(raw: bytes) -> SecTokenInfo:
    try:
        fields = pb_fields(raw)
    except ProtocolError as error:
        raise ProtocolError("invalid SecToken protobuf") from error
    token_field = pb_first(fields, 1)
    if token_field is None:
        raise ProtocolError("SecToken protobuf has no token field")
    try:
        token = token_field.as_bytes()
    except ProtocolError as error:
        raise ProtocolError("SecToken token field is not length-delimited") from error
    if not token:
        raise ProtocolError("SecToken token is empty")
    if len(token) > MAX_SEC_TOKEN_BYTES:
        raise ProtocolError("SecToken token is longer than the supported bound")
    timestamp = 0
    timestamp_field = pb_first(fields, 2)
    if timestamp_field is not None:
        try:
            timestamp = timestamp_field.as_int()
        except ProtocolError as error:
            raise ProtocolError("SecToken timestamp field is not a varint") from error
    return SecTokenInfo(token=token, timestamp=timestamp)


def parse_sec_token_message(raw: bytes) -> SecTokenInfo:
    """Parse the inner ``SecToken`` message (``field 1`` token, ``field 2`` time)."""

    return _decode_token_message(bytes(raw))


def parse_sec_token_response(raw: bytes) -> SecTokenInfo:
    """Parse the 120-byte ``SsoEstablishShareKey`` protobuf and its field-4 token."""

    try:
        fields = pb_fields(bytes(raw))
    except ProtocolError as error:
        raise ProtocolError("invalid SsoEstablishShareKey protobuf") from error
    nested = pb_first(fields, 4)
    if nested is None:
        raise ProtocolError("SsoEstablishShareKey response has no token message")
    try:
        payload = nested.as_bytes()
    except ProtocolError as error:
        raise ProtocolError("SsoEstablishShareKey token field is not length-delimited") from error
    return _decode_token_message(payload)


def parse_sec_token(raw: bytes) -> SecTokenInfo:
    """Parse either the 120-byte response body or the inner 20-byte message.

    A body with a field-4 nested message is treated as the decrypted response;
    otherwise the input is treated as the inner SecToken message.
    """

    data = bytes(raw)
    try:
        fields = pb_fields(data)
    except ProtocolError as error:
        raise ProtocolError("invalid SecToken protobuf") from error
    if pb_first(fields, 4) is not None:
        return parse_sec_token_response(data)
    return _decode_token_message(data)


__all__ = [
    "MAX_SEC_TOKEN_BYTES",
    "SecTokenInfo",
    "parse_sec_token",
    "parse_sec_token_message",
    "parse_sec_token_response",
]
