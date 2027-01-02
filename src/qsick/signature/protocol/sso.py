"""QQ SSO protocol-12/13 framing, reserved fields and online services.

Wire layers (all integers big-endian):

* TCP frame: ``[u32 total_length][SSO packet]``;
* protocol 12 request: ``[12][auth][u32 4+len(d2)][d2][0][uin string][cipher]``;
* protocol 13 request: ``[13][auth][i32 seq][0][uin string][cipher]``;
* cipher: QQ TEA of ``[head][payload]`` with the empty key, D2 key or no
  encryption, selected by the auth byte;
* head: sequence/sub-app id/locale/12 fixed bytes/A2/command/cookies/guid/
  version/reserved protobuf (protocol 12) or command/cookies/reserved
  (protocol 13).

Responses are decoded into :class:`SsoResponse`; the transport dispatches
them by sequence, and unsolicited ones (kick/notifications) are queued as push
events for later layers.
"""

from __future__ import annotations

import dataclasses
import random
import secrets
import zlib

from .crypto import tea_decrypt, tea_encrypt
from .errors import ProtocolError
from .proto import (
    ByteReader,
    ByteWriter,
    pb_bytes,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)

EMPTY_KEY = b"\x00" * 16
AUTH_FLAGS = {"none": 0, "d2": 1, "empty": 2}
REQUEST_TYPES = {"d2": 12, "simple": 13}

_SSO_FIXED = b"\x02" + b"\x00" * 11
_LOCALE_ID = 2052


@dataclasses.dataclass(frozen=True, slots=True)
class AppProfile:
    """Client-version constants used inside packets.

    Linux matches the version exposed by QSICK-sign's ``/appinfo`` for Linux
    QQ 3.2.36-55723.  Windows uses the 9.9.x client identity;
    its signing agent is not deployed yet, so that path is best-effort.
    """

    platform: str
    qq_version: str
    qua: str
    app_id: int
    sub_app_id: int
    app_client_version: int
    sso_version: int
    package_name: str
    pt_version: str
    sdk_version: str
    misc_bitmap: int
    sub_sig_map: int
    main_sig_map: int
    os: str
    kernel: str
    vendor_os: str

    @property
    def reserved_msg_type(self) -> int | None:
        return 32 if self.platform == "android" else None

    @property
    def nt_core_version(self) -> int | None:
        return 100 if self.platform == "android" else None

    @classmethod
    def for_platform(
        cls, platform: str = "linux", qq_version: str | None = None, qua: str | None = None
    ) -> "AppProfile":
        name = str(platform or "linux").strip().lower()
        name = {"win": "windows", "windows": "windows", "linux": "linux", "lnx": "linux"}.get(name, name)
        if name == "windows":
            version = (qq_version or "9.9.33-52230").strip()
            default_qua = "V1_WIN_NQ_" + version.replace("-", "_") + "_GW_B"
            return cls(
                platform="windows",
                qq_version=version,
                qua=(qua or default_qua).strip(),
                app_id=1600001604,
                sub_app_id=537291048,
                app_client_version=_build_number(version, 52230),
                sso_version=23,
                package_name="com.tencent.qq",
                pt_version="2.0.0",
                sdk_version="nt.wtlogin.0.0.1",
                misc_bitmap=12058620,
                sub_sig_map=0,
                main_sig_map=169742560,
                os="Windows",
                kernel="Windows_NT",
                vendor_os="win32",
            )
        if name != "linux":
            raise ValueError(f"unsupported platform: {platform!r}")
        version = (qq_version or "3.2.36-55723").strip()
        default_qua = "V1_LNX_NQ_" + version.replace("-", "_") + "_GW_B"
        return cls(
            platform="linux",
            qq_version=version,
            qua=(qua or default_qua).strip(),
            app_id=1600001615,
            sub_app_id=537410844,
            app_client_version=_build_number(version, 55723),
            sso_version=19,
            package_name="com.tencent.qq",
            pt_version="2.0.0",
            sdk_version="nt.wtlogin.0.0.1",
            misc_bitmap=32764,
            sub_sig_map=0,
            main_sig_map=169742560,
            os="Linux",
            kernel="Linux",
            vendor_os="linux",
        )


def _build_number(version: str, fallback: int) -> int:
    tail = version.rsplit("-", 1)[-1] if "-" in version else version
    try:
        return int(tail)
    except ValueError:
        return fallback


@dataclasses.dataclass(slots=True)
class SsoRequestInfo:
    protocol: int
    auth_flag: int
    sequence: int
    command: str
    payload: bytes
    uin: str
    uin_value: int
    sub_app_id: int
    a2: bytes
    d2: bytes
    guid: str
    qq_version: str
    reserved: bytes


@dataclasses.dataclass(slots=True)
class SsoResponse:
    protocol: int
    auth_flag: int
    uin: str
    sequence: int
    ret_code: int
    extra: str
    command: str
    payload: bytes
    data_flag: int
    reserved: bytes

    @property
    def ok(self) -> bool:
        return self.ret_code == 0


# ---------------------------------------------------------------------------
# SSO request/response framing
# ---------------------------------------------------------------------------


def frame(packet: bytes) -> bytes:
    """Prefix an SSO packet with the 4-byte TCP length (prefix included)."""

    return ByteWriter().u32(len(packet) + 4).raw(packet).build()


def build_reserved(
    *,
    uid: str = "",
    trace: str | None = None,
    sec_info: object | None = None,
    msg_type: int | None = None,
    nt_core_version: int | None = None,
) -> bytes:
    """Protobuf ``SsoReserveFields`` embedded in an SSO head."""

    if trace is None:
        trace = "01-" + secrets.token_hex(16) + "-" + secrets.token_hex(8) + "-01"
    out = bytearray()
    if trace:
        out += pb_string(15, trace)
    if uid:
        out += pb_string(16, uid)
    if msg_type is not None:
        out += pb_varint(21, msg_type)
    if sec_info is not None:
        secure = secure_info_bytes(sec_info)
        if secure:
            out += pb_message(24, secure)
    if nt_core_version is not None:
        out += pb_varint(26, nt_core_version)
    return bytes(out)


def secure_info_bytes(sec_info: object) -> bytes:
    """``SsoSecureInfo``: field 1 sign, field 2 token, field 3 extra."""

    if isinstance(sec_info, dict):
        sign = sec_info.get("sec_sign", sec_info.get("sign", b""))
        token = sec_info.get("sec_token", sec_info.get("token", b""))
        extra = sec_info.get("sec_extra", sec_info.get("extra", b""))
    else:
        sign = getattr(sec_info, "sign", getattr(sec_info, "sec_sign", b""))
        token = getattr(sec_info, "token", getattr(sec_info, "sec_token", b""))
        extra = getattr(sec_info, "extra", getattr(sec_info, "sec_extra", b""))
    out = bytearray()
    for number, value in ((1, sign), (2, token), (3, extra)):
        if value:
            if not isinstance(value, (bytes, bytearray, memoryview)):
                raise ProtocolError("signature fields must be bytes")
            out += pb_bytes(number, bytes(value))
    return bytes(out)


def _encrypt(sso: bytes, auth: str, d2_key: bytes) -> bytes:
    if auth == "none":
        return sso
    if auth == "empty":
        return tea_encrypt(sso, EMPTY_KEY)
    if auth == "d2":
        if len(d2_key) != 16:
            raise ProtocolError("D2 key must be 16 bytes for encrypted SSO")
        return tea_encrypt(sso, d2_key)
    raise ValueError(f"unknown SSO auth mode: {auth!r}")


def _decrypt(cipher: bytes, auth_flag: int, d2_key: bytes) -> bytes:
    if auth_flag == AUTH_FLAGS["none"]:
        return cipher
    if auth_flag == AUTH_FLAGS["empty"]:
        return tea_decrypt(cipher, EMPTY_KEY)
    if auth_flag == AUTH_FLAGS["d2"]:
        if len(d2_key) != 16:
            raise ProtocolError("cannot decrypt a D2-key SSO packet without the D2 key")
        return tea_decrypt(cipher, d2_key)
    raise ProtocolError(f"unrecognized SSO auth flag: {auth_flag}")


def build_sso_request(
    profile: AppProfile,
    command: str,
    payload: bytes,
    *,
    sequence: int,
    uin: int = 0,
    guid: bytes = b"",
    a2: bytes = b"",
    d2: bytes = b"",
    d2_key: bytes = b"",
    uid: str = "",
    request_type: str = "d2",
    encrypt_type: str = "empty",
    sec_info: object | None = None,
    reserved: bytes | None = None,
    msg_type: int | None = None,
    nt_core_version: int | None = None,
    trace: str | None = None,
) -> bytes:
    """Build one complete TCP frame for an outgoing service packet."""

    if request_type not in REQUEST_TYPES:
        raise ValueError(f"unknown request type: {request_type!r}")
    if encrypt_type not in AUTH_FLAGS:
        raise ValueError(f"unknown encrypt type: {encrypt_type!r}")
    if reserved is None:
        reserved = build_reserved(
            uid=uid,
            trace=trace,
            sec_info=sec_info,
            msg_type=msg_type,
            nt_core_version=nt_core_version,
        )
    auth_flag = AUTH_FLAGS[encrypt_type]
    auth_byte = 2 if encrypt_type == "empty" else 1 if encrypt_type == "d2" else 0

    if request_type == "d2":
        head = ByteWriter()
        head.u32(sequence)  # signed int32 on the wire; sequence stays positive
        head.u32(profile.sub_app_id)
        head.u32(_LOCALE_ID)
        head.raw(_SSO_FIXED)
        head.prefixed(a2, size=4, include_prefix=True)
        head.string(command, size=4, include_prefix=True)
        head.prefixed(b"", size=4, include_prefix=True)
        head.string(guid.hex(), size=4, include_prefix=True)
        head.prefixed(b"", size=4, include_prefix=True)
        head.string(profile.qq_version, size=2, include_prefix=True)
        head.prefixed(reserved, size=4, include_prefix=True)
        inner = ByteWriter()
        inner.prefixed(head.build(), size=4, include_prefix=True)
        inner.prefixed(payload, size=4, include_prefix=True)
        cipher = _encrypt(inner.build(), encrypt_type, d2_key)
        outer = ByteWriter()
        outer.u32(12)
        outer.u8(auth_flag)
        if encrypt_type == "d2":
            outer.prefixed(d2, size=4, include_prefix=True)
        else:
            outer.u32(4)
        outer.u8(0)
        outer.string(str(int(uin)), size=4, include_prefix=True)
        outer.raw(cipher)
        return frame(outer.build())

    # protocol 13 ("simple") carries no SSO head fields beyond command and
    # reserved; used by Heartbeat.Alive.
    head = ByteWriter()
    head.string(command, size=4, include_prefix=True)
    head.prefixed(b"", size=4, include_prefix=True)
    head.prefixed(reserved, size=4, include_prefix=True)
    inner = ByteWriter()
    inner.prefixed(head.build(), size=4, include_prefix=True)
    inner.prefixed(payload, size=4, include_prefix=True)
    cipher = _encrypt(inner.build(), encrypt_type, d2_key)
    outer = ByteWriter()
    outer.u32(13)
    outer.u8(auth_flag)
    outer.u32(sequence)
    outer.u8(0)
    outer.string(str(int(uin)), size=4, include_prefix=True)
    outer.raw(cipher)
    return frame(outer.build())


def decode_response(data: bytes, *, d2_key: bytes = b"") -> SsoResponse:
    """Decode an SSO response frame *without* its 4-byte TCP length prefix."""

    reader = ByteReader(data)
    protocol = reader.u32()
    if protocol not in (12, 13):
        raise ProtocolError(f"unrecognized SSO protocol: {protocol}")
    auth_flag = reader.u8()
    reader.skip(1)  # dummy/zero
    uin = reader.prefixed(size=4, include_prefix=True).decode("ascii", "replace")
    cipher = reader.rest()
    inner = _decrypt(cipher, auth_flag, d2_key)
    inner_reader = ByteReader(inner)
    head = inner_reader.prefixed(size=4, include_prefix=True)
    body = inner_reader.prefixed(size=4, include_prefix=True)
    head_reader = ByteReader(head)
    sequence = head_reader.i32()
    ret_code = head_reader.i32()
    extra = head_reader.prefixed_string(size=4, include_prefix=True)
    command = head_reader.prefixed_string(size=4, include_prefix=True)
    head_reader.prefixed(size=4, include_prefix=True)  # message cookies
    data_flag = head_reader.i32()
    reserved = head_reader.prefixed(size=4, include_prefix=True) if head_reader.remaining >= 4 else b""
    if data_flag == 1:
        try:
            body = zlib.decompress(body)
        except zlib.error as error:  # some builds use raw deflate
            try:
                body = zlib.decompress(body, -zlib.MAX_WBITS)
            except zlib.error:
                raise ProtocolError("cannot decompress SSO payload") from error
    elif data_flag not in (0, 4):
        raise ProtocolError(f"unsupported SSO data flag: {data_flag}")
    return SsoResponse(
        protocol=protocol,
        auth_flag=auth_flag,
        uin=uin,
        sequence=sequence,
        ret_code=ret_code,
        extra=extra,
        command=command,
        payload=body,
        data_flag=data_flag,
        reserved=reserved,
    )


def decode_request(data: bytes, *, d2_key: bytes = b"") -> SsoRequestInfo:
    """Diagnostic helper used by tests and the fake QQ server.

    Accepts a complete TCP frame (length prefix included) or the bare SSO
    packet.  Real QQ never receives this decoder; it exists so protocol tests
    can inspect what the client sent without duplicating the layout.
    """

    body = data
    if len(data) >= 4:
        prefix = int.from_bytes(data[:4], "big")
        if prefix == len(data):
            body = data[4:]
    reader = ByteReader(body)
    protocol = reader.u32()
    auth_flag = reader.u8()
    d2 = b""
    if protocol == 12:
        d2_length = reader.u32()
        if d2_length > 4:
            d2 = reader.raw(d2_length - 4)
        reader.skip(1)
        a2 = b""
        uin_text = reader.prefixed(size=4, include_prefix=True).decode("ascii", "replace")
    elif protocol == 13:
        a2 = b""
        uin_text = ""
    else:
        raise ProtocolError(f"unrecognized SSO protocol: {protocol}")
    if protocol == 13:
        # The sequence/uin block precedes the cipher for request type 13.
        # Rewind and read it properly: the auth byte was already consumed.
        # Rebuild from the original body for clarity.
        r13 = ByteReader(body)
        r13.u32()
        r13.u8()
        sequence = r13.u32()
        r13.skip(1)
        uin_text = r13.prefixed(size=4, include_prefix=True).decode("ascii", "replace")
        cipher = r13.rest()
    else:
        sequence = 0
        cipher = reader.rest()
    inner = _decrypt(cipher, auth_flag, d2_key)
    inner_reader = ByteReader(inner)
    head = inner_reader.prefixed(size=4, include_prefix=True)
    payload = inner_reader.prefixed(size=4, include_prefix=True)
    head_reader = ByteReader(head)
    if protocol == 12:
        sequence = head_reader.i32()
        sub_app_id = head_reader.u32()
        head_reader.u32()  # locale id
        head_reader.skip(12)
        a2 = head_reader.prefixed(size=4, include_prefix=True)
        command = head_reader.prefixed_string(size=4, include_prefix=True)
        head_reader.prefixed(size=4, include_prefix=True)
        guid = head_reader.prefixed_string(size=4, include_prefix=True)
        head_reader.prefixed(size=4, include_prefix=True)
        qq_version = head_reader.prefixed_string(size=2, include_prefix=True)
        reserved = head_reader.prefixed(size=4, include_prefix=True) if head_reader.remaining >= 4 else b""
    else:
        sub_app_id = 0
        command = head_reader.prefixed_string(size=4, include_prefix=True)
        head_reader.prefixed(size=4, include_prefix=True)
        reserved = head_reader.prefixed(size=4, include_prefix=True) if head_reader.remaining >= 4 else b""
        guid = ""
        qq_version = ""
    try:
        uin_value = int(uin_text or 0)
    except ValueError:
        uin_value = 0
    return SsoRequestInfo(
        protocol=protocol,
        auth_flag=auth_flag,
        sequence=sequence,
        command=command,
        payload=payload,
        uin=uin_text,
        uin_value=uin_value,
        sub_app_id=sub_app_id,
        a2=a2,
        d2=d2,
        guid=guid,
        qq_version=qq_version,
        reserved=reserved,
    )


def next_sequence() -> int:
    """A fresh SSO sequence in the range used by the PC client."""

    return random.randrange(5_000_000, 9_900_000)


# ---------------------------------------------------------------------------
# Online services: InfoSync / Register / heartbeat / unregister
# ---------------------------------------------------------------------------


def _device_info(profile: AppProfile, device_name: str) -> bytes:
    out = bytearray()
    if device_name:
        out += pb_string(1, device_name)
    if profile.kernel:
        out += pb_string(2, profile.kernel)
    if profile.vendor_os:
        out += pb_string(5, profile.vendor_os)
    return bytes(out)


def _register_info(
    profile: AppProfile,
    guid_hex: str,
    device_name: str,
    *,
    is_first: bool,
) -> bytes:
    device = _device_info(profile, device_name)
    business = pb_varint(1, 1) + pb_varint(2, 1)
    out = bytearray()
    # InfoSync/Register fields use uppercase hex; the SSO head uses its own
    # lower-case guid separately.
    out += pb_string(1, guid_hex.upper())
    out += pb_varint(2, 0)  # kick PC
    out += pb_string(3, profile.qq_version)
    out += pb_varint(4, 1 if is_first else 0)  # first register proxy online
    out += pb_varint(5, _LOCALE_ID)
    out += pb_message(6, device)
    out += pb_varint(7, 0)
    out += pb_varint(8, 6)
    out += pb_varint(9, 0)
    out += pb_message(10, business)
    out += pb_varint(11, 0)
    out += pb_varint(12, 1)
    return bytes(out)


def build_info_sync(
    profile: AppProfile,
    guid: bytes,
    device_name: str,
    *,
    req_random: int | None = None,
    is_first: bool = True,
) -> bytes:
    """PC online registration request (``RegisterProxy.SsoInfoSync``)."""

    rand = req_random if req_random is not None else random.getrandbits(32)
    c2c_cookie = pb_varint(1, 0)
    c2c = pb_message(1, c2c_cookie) + pb_varint(2, 0) + pb_message(3, c2c_cookie)
    normal_config = b""  # field 8 present, empty map
    register = _register_info(
        profile, guid.hex(), device_name, is_first=is_first
    )
    unknown = pb_varint(1, 0) + pb_varint(2, 2)
    app_state = pb_varint(1, 0) + pb_varint(2, 0) + pb_varint(3, 0)
    out = bytearray()
    out += pb_varint(1, 735)
    out += pb_varint(2, rand)
    out += pb_varint(4, 2)
    out += pb_varint(5, 0)
    out += pb_message(6, c2c)
    out += pb_message(8, normal_config)
    out += pb_message(9, register)
    out += pb_message(10, unknown)
    out += pb_message(11, app_state)
    return bytes(out)


def build_register(
    profile: AppProfile,
    guid: bytes,
    device_name: str,
    *,
    is_first: bool = True,
) -> bytes:
    """PC online registration request (``StatusService.Register``)."""

    return _register_info(profile, guid.hex(), device_name, is_first=is_first)


def build_unregister(profile: AppProfile, device_name: str) -> bytes:
    """Logout notification (``StatusService.UnRegister``)."""

    device = _device_info(profile, device_name)
    return pb_varint(1, 1) + pb_message(2, device) + pb_varint(3, 1)


def build_heartbeat() -> bytes:
    return pb_varint(1, 1)


def parse_heartbeat_interval(payload: bytes) -> int | None:
    field = pb_first(pb_fields(payload), 3)
    return field.as_int() if field is not None else None


def parse_register_message(payload: bytes) -> str:
    """Parse a ``RegisterResponse{msg=2}`` or RegisterInfoResponse{message=2}."""

    field = pb_first(pb_fields(payload), 2)
    return field.as_text() if field is not None else ""


def parse_info_sync_message(payload: bytes) -> str:
    """Parse ``SsoSyncInfoResponse.registerResponse.msg`` (fields 7 and 2)."""

    outer = pb_first(pb_fields(payload), 7)
    if outer is None:
        return ""
    return parse_register_message(outer.as_bytes())


def parse_kick(payload: bytes) -> dict[str, object]:
    """Parse ``StatusService.KickNT``: field 3 tips info, field 4 title."""

    fields = pb_fields(payload)
    info = pb_first(fields, 3)
    title = pb_first(fields, 4)
    uin = pb_first(fields, 1)
    return {
        "uin": uin.as_int() if uin is not None else 0,
        "title": title.as_text() if title is not None else "",
        "info": info.as_text() if info is not None else "",
    }


def decode_reserved(reserved: bytes) -> dict[str, object]:
    """Best-effort diagnostic decode of ``SsoReserveFields`` for tests."""

    out: dict[str, object] = {}
    for field in pb_fields(reserved).values():
        for item in field:
            if item.number == 15:
                out["trace"] = item.as_text()
            elif item.number == 16:
                out["uid"] = item.as_text()
            elif item.number == 21:
                out["msg_type"] = item.as_int()
            elif item.number == 24:
                secure = pb_fields(item.as_bytes())
                out["sec_sign"] = pb_first(secure, 1).as_bytes() if pb_first(secure, 1) else b""
                out["sec_token"] = pb_first(secure, 2).as_bytes() if pb_first(secure, 2) else b""
                out["sec_extra"] = pb_first(secure, 3).as_bytes() if pb_first(secure, 3) else b""
            elif item.number == 26:
                out["nt_core_version"] = item.as_int()
    return out


__all__ = [
    "AppProfile",
    "SsoRequestInfo",
    "SsoResponse",
    "build_heartbeat",
    "build_info_sync",
    "build_register",
    "build_reserved",
    "build_sso_request",
    "build_unregister",
    "decode_request",
    "decode_reserved",
    "decode_response",
    "frame",
    "next_sequence",
    "parse_heartbeat_interval",
    "parse_info_sync_message",
    "parse_kick",
    "parse_register_message",
    "secure_info_bytes",
]
