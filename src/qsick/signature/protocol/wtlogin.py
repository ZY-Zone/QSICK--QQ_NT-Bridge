"""WTLogin code2d / login packets and the QR-login exchange.

The flow implemented here is the PC (Linux/Windows) QR flow:

1. ``wtlogin.trans_emp`` sub-command 0x31 asks QQ for a QR URL/token/image;
2. sub-command 0x12 is polled for the scan state (48/53/0/17/54/144);
3. after confirmation, ``wtlogin.login`` internal command 0x09 exchanges the
   temporary A1/tgtgt/no-pic signature for A2/D2/D2-key;
4. :mod:`sso` then registers the client online and keeps it alive.

The server public key and curve are protocol constants.  For tests, the codec
accepts another server key so a local fake QQ server can decrypt requests.
"""

from __future__ import annotations

import dataclasses
import time

from . import tlv as tlvcodec
from .crypto import Secp192K1, tea_decrypt, tea_encrypt
from .errors import ProtocolError, WtLoginError
from .proto import (
    ByteReader,
    ByteWriter,
    pb_fields,
    pb_first,
    pb_message,
    pb_string,
    pb_varint,
)
from .sso import AppProfile

SERVER_PUBLIC_KEY = bytes.fromhex(
    "04928D8850673088B343264E0C6BACB8496D697799F37211DEB25BB73906CB08"
    "9FEA9639B4E0260498B51A992D50813DA8"
)

WTLOGIN_VERSION = 8001
TRANS_EMP_COMMAND = 0x812
LOGIN_COMMAND = 0x810
TRANS_EMP_FETCH_QR = 0x31
TRANS_EMP_QUERY_QR = 0x12
LOGIN_TGTGT = 0x09

QR_STATES = {
    0: "confirmed",
    17: "expired",
    48: "waiting_scan",
    53: "waiting_confirm",
    54: "cancelled",
    144: "invalid",
}


@dataclasses.dataclass(slots=True)
class WtLoginPacket:
    command: int
    sequence: int
    uin: int
    version: int
    flag: int
    encrypt_type: int
    state: int
    payload: bytes


@dataclasses.dataclass(slots=True)
class QrCodeInfo:
    url: str
    token: bytes
    image_png: bytes | None = None
    qr_string: str = ""


@dataclasses.dataclass(slots=True)
class QrStateInfo:
    state: str
    raw_state: int
    uin: int = 0
    tgtgt_key: bytes = b""
    temp_password: bytes = b""
    no_pic_sig: bytes = b""

    @property
    def waiting(self) -> bool:
        return self.state in ("waiting_scan", "waiting_confirm", "unknown")

    @property
    def terminal(self) -> bool:
        return self.state in ("confirmed", "expired", "cancelled", "invalid")


@dataclasses.dataclass(slots=True)
class LoginCredentials:
    uin: int
    uid: str
    nickname: str | None
    a2: bytes
    d2: bytes
    d2_key: bytes
    a1: bytes
    tgtgt_key: bytes
    no_pic_sig: bytes


class WtLoginCodec:
    """Builds/parses WTLogin packets for one client session."""

    def __init__(
        self,
        profile: AppProfile,
        *,
        server_public_key: bytes = SERVER_PUBLIC_KEY,
        ecdh: Secp192K1 | None = None,
        random_key: bytes | None = None,
    ) -> None:
        self.profile = profile
        self._ecdh = ecdh or Secp192K1()
        self._server_public_key = server_public_key
        self._share_key = self._ecdh.shared_secret(server_public_key, hashed=True)
        self.random_key = random_key if random_key is not None else _random_bytes(16)
        if len(self.random_key) != 16:
            raise ValueError("WTLogin random key must be 16 bytes")

    @property
    def share_key(self) -> bytes:
        return self._share_key

    @property
    def client_public_key(self) -> bytes:
        return self._ecdh.pack_public(compressed=True)

    # -------------------------------------------------------------- packets
    def build_packet(self, command: int, payload: bytes, *, uin: int = 0) -> bytes:
        """Outer WTLogin request packet (command 0x810/0x812, ECDH_ST)."""

        body = ByteWriter()
        body.u16(WTLOGIN_VERSION)
        body.u16(command)
        body.u16(0)  # sequence
        body.u32(uin)
        body.u8(3)  # ext version
        body.u8(0x87)  # EM_ECDH_ST
        body.u32(0)  # unknown constant
        body.u8(2)  # public id / platform marker
        body.u16(0)  # ins id
        body.u16(self.profile.app_client_version & 0xFFFF)
        body.u32(0)  # retry time
        body.u8(1)  # encrypt head start
        body.u8(1)
        body.raw(self.random_key)
        body.u16(0x102)
        body.prefixed(self._ecdh.pack_public(compressed=True), size=2, include_prefix=False)
        body.raw(tea_encrypt(payload, self._share_key))
        body.u8(3)
        inner = body.build()
        packet = ByteWriter()
        packet.u8(2)
        packet.u16(len(inner) + 3)  # total packet length, including the 0x02 byte
        packet.raw(inner)
        return packet.build()

    def parse_packet(self, data: bytes, *, wt_session_key: bytes = b"") -> WtLoginPacket:
        reader = ByteReader(data)
        header = reader.u8()
        if header != 2:
            raise ProtocolError(f"unexpected WTLogin packet header: {header:#x}")
        length = reader.u16()
        version = reader.u16()
        command = reader.u16()
        sequence = reader.u16()
        uin = reader.u32()
        flag = reader.u8()
        encrypt_type = reader.u8()
        state = reader.u8()
        if reader.remaining < 1:
            raise ProtocolError("WTLogin packet has no ciphertext or terminator")
        encrypted = reader.raw(reader.remaining - 1)
        trailing = reader.u8()
        if trailing != 3:
            raise ProtocolError(f"unexpected WTLogin packet terminator: {trailing:#x}")
        if encrypt_type == 0:
            key = self.random_key if state == 180 else self._share_key
        elif encrypt_type == 3:
            if len(wt_session_key) != 16:
                raise ProtocolError("WTLogin response needs an unavailable WT session key")
            key = wt_session_key
        elif encrypt_type == 4:
            raw = tea_decrypt(encrypted, self._share_key)
            key_reader = ByteReader(raw)
            peer = key_reader.raw(key_reader.u16())
            encrypted = key_reader.rest()
            key = self._ecdh.shared_secret(peer, hashed=True)
        else:
            raise ProtocolError(f"unsupported WTLogin encrypt type: {encrypt_type}")
        payload = tea_decrypt(encrypted, key)
        return WtLoginPacket(
            command=command,
            sequence=sequence,
            uin=uin,
            version=version,
            flag=flag,
            encrypt_type=encrypt_type,
            state=state,
            payload=payload,
        )

    # -------------------------------------------------------------- QR fetch
    def build_trans_emp_fetch(
        self,
        guid: bytes,
        device_name: str,
        *,
        unusual_sig: bytes | None = None,
        timestamp: int | None = None,
    ) -> bytes:
        qr_tlvs = _build_qr_tlvs(self.profile, guid, device_name, unusual_sig=unusual_sig)
        body = ByteWriter()
        body.u16(0)
        body.u32(self.profile.app_id)
        body.u64(0)  # uin
        body.u8(0)  # empty TGT (raw, no length prefix)
        body.u16(0)  # empty TLV prefix
        body.raw(qr_tlvs)
        code2d = _build_code2d_request(
            self.profile,
            TRANS_EMP_FETCH_QR,
            body.build(),
            timestamp=timestamp,
        )
        return self.build_packet(TRANS_EMP_COMMAND, code2d, uin=0)

    def build_trans_emp_query(
        self, qr_token: bytes, *, timestamp: int | None = None
    ) -> bytes:
        body = ByteWriter()
        body.u16(0)
        body.u32(self.profile.app_id)
        body.prefixed(qr_token, size=2, include_prefix=False)
        body.u64(0)  # uin
        body.u8(0)  # empty TGT (raw, no length prefix)
        body.u16(0)  # empty TLV
        body.u16(0)  # TLV count
        code2d = _build_code2d_request(
            self.profile,
            TRANS_EMP_QUERY_QR,
            body.build(),
            timestamp=timestamp,
        )
        return self.build_packet(TRANS_EMP_COMMAND, code2d, uin=0)

    # ------------------------------------------------------------ QR parsing
    def parse_qr_fetch(self, packet: bytes) -> QrCodeInfo:
        response = self.parse_packet(packet)
        if response.command != TRANS_EMP_COMMAND:
            raise ProtocolError(f"unexpected QR response command: {response.command:#x}")
        command, body = parse_code2d_body(response.payload)
        if command != TRANS_EMP_FETCH_QR:
            raise ProtocolError(f"unexpected trans_emp sub-command: {command:#x}")
        reader = ByteReader(body)
        reader.u16()  # dummy
        reader.u32()  # app id
        ret_code = reader.u8()
        if ret_code != 0:
            raise WtLoginError(f"QR request failed with code {ret_code}", code=ret_code, stage="qr_fetch")
        token = reader.prefixed(size=2, include_prefix=False)
        tlvs = tlvcodec.read(reader)
        qr_tlv = tlvs.get(0xD1)
        if qr_tlv is None:
            raise ProtocolError("QR response has no 0xD1 TLV")
        fields = pb_fields(qr_tlv)
        url_field = pb_first(fields, 2)
        if url_field is None:
            raise ProtocolError("QR response has no QR URL")
        qr_string_field = pb_first(fields, 3)
        return QrCodeInfo(
            url=url_field.as_text(),
            token=token,
            image_png=tlvs.get(0x17),
            qr_string=qr_string_field.as_text() if qr_string_field is not None else "",
        )

    def parse_qr_state(self, packet: bytes) -> QrStateInfo:
        response = self.parse_packet(packet)
        if response.command != TRANS_EMP_COMMAND:
            raise ProtocolError(f"unexpected QR state response command: {response.command:#x}")
        command, body = parse_code2d_body(response.payload)
        if command != TRANS_EMP_QUERY_QR:
            raise ProtocolError(f"unexpected trans_emp sub-command: {command:#x}")
        reader = ByteReader(body)
        reader.u16()  # dummy
        reader.u32()  # app id
        raw_state = reader.u8()
        state = QR_STATES.get(raw_state, "unknown")
        if raw_state != 0:
            return QrStateInfo(state=state, raw_state=raw_state)
        uin = reader.u64()
        reader.u32()  # retry time
        tlvs = tlvcodec.read(reader)
        return QrStateInfo(
            state=state,
            raw_state=raw_state,
            uin=uin,
            tgtgt_key=tlvs.get(0x1E, b""),
            temp_password=tlvs.get(0x18, b""),
            no_pic_sig=tlvs.get(0x19, b""),
        )

    # -------------------------------------------------------------- login
    def build_login_tgtgt(
        self,
        *,
        uin: int,
        guid: bytes,
        device_name: str,
        a1: bytes,
        tgtgt_key: bytes,
        no_pic_sig: bytes,
    ) -> bytes:
        tlvs = _build_login_tlvs(
            self.profile,
            uin=uin,
            guid=guid,
            device_name=device_name,
            a1=a1,
            tgtgt_key=tgtgt_key,
            no_pic_sig=no_pic_sig,
        )
        payload = ByteWriter().u16(LOGIN_TGTGT).raw(tlvs).build()
        return self.build_packet(LOGIN_COMMAND, payload, uin=uin)

    def parse_login(self, packet: bytes, *, tgtgt_key: bytes) -> LoginCredentials:
        response = self.parse_packet(packet)
        if response.command != LOGIN_COMMAND:
            raise ProtocolError(f"unexpected login response command: {response.command:#x}")
        reader = ByteReader(response.payload)
        internal = reader.u16()
        state = reader.u8()
        tlvs = tlvcodec.read(reader)
        # The reference parser checks TLV 0x146 before looking at the state:
        # it carries the real error even when the state byte alone is vague.
        error_tlv = tlvs.get(0x146)
        if error_tlv:
            code, title, message = _parse_error_tlv(error_tlv)
            raise WtLoginError(message or title or f"login failed ({state})", code=code, title=title, stage="login")
        if state != 0:
            raise WtLoginError(f"login failed with state {state}", code=state, stage="login")
        wrapped = tlvs.get(0x119)
        if wrapped is None:
            raise WtLoginError("login response is missing TLV 0x119", stage="login")
        inner = tlvcodec.unpack(tea_decrypt(wrapped, tgtgt_key))
        merged = dict(tlvs)
        merged.update(inner)
        a2 = merged.get(0x10A, b"")
        d2 = merged.get(0x143, b"")
        d2_key = merged.get(0x305, b"")
        a1 = merged.get(0x106, b"")
        no_pic_sig = merged.get(0x16A, b"")
        if not (a2 and d2 and len(d2_key) == 16):
            raise WtLoginError("login response did not include A2/D2/D2-key", stage="login")
        uid = _parse_uid(merged.get(0x543, b""))
        return LoginCredentials(
            uin=response.uin,
            uid=uid,
            nickname=_parse_nickname(merged.get(0x11A)),
            a2=a2,
            d2=d2,
            d2_key=d2_key,
            a1=a1,
            tgtgt_key=tgtgt_key,
            no_pic_sig=no_pic_sig,
        )


# ---------------------------------------------------------------------------
# Request builders
# ---------------------------------------------------------------------------


def _random_bytes(count: int) -> bytes:
    import secrets

    return secrets.token_bytes(count)


def _build_qr_tlvs(
    profile: AppProfile,
    guid: bytes,
    device_name: str,
    *,
    unusual_sig: bytes | None = None,
) -> bytes:
    items: list[tuple[int, bytes]] = []
    if unusual_sig:
        items.append((0x11, unusual_sig))

    w = ByteWriter()
    w.u32(0)
    w.u32(profile.app_id)
    w.u32(profile.sub_app_id)
    w.raw(guid)
    w.string(profile.package_name, size=2, include_prefix=False)
    w.string(profile.pt_version, size=2, include_prefix=False)
    w.string(profile.package_name, size=2, include_prefix=False)
    items.append((0x16, w.build()))

    w = ByteWriter()
    for value in (0, 0, 3, 4, 72, 2, 2):
        w.u32(value)
    w.u16(0)
    items.append((0x1B, w.build()))

    w = ByteWriter()
    w.u8(1)
    w.u32(profile.misc_bitmap)
    w.u32(0)
    w.u8(0)
    items.append((0x1D, w.build()))

    items.append((0x33, guid))

    w = ByteWriter()
    w.u32(profile.sso_version)
    items.append((0x35, w.build()))
    items.append((0x66, w.build()))

    device = pb_string(1, profile.os) + pb_string(2, device_name)
    generation = pb_varint(6, 1)
    items.append((0xD1, pb_message(1, device) + pb_message(4, generation)))
    return tlvcodec.pack(items)


def _build_login_tlvs(
    profile: AppProfile,
    *,
    uin: int,
    guid: bytes,
    device_name: str,
    a1: bytes,
    tgtgt_key: bytes,
    no_pic_sig: bytes,
) -> bytes:
    items: list[tuple[int, bytes]] = []

    items.append((0x106, a1))  # encrypted A1

    # TLV 0x144 wraps report TLVs encrypted with the TGTGT key.
    report: list[tuple[int, bytes]] = []
    report.append((0x16E, device_name.encode("utf-8")))
    w = ByteWriter()
    w.u32(profile.app_id)
    w.string(profile.pt_version, size=2, include_prefix=False)
    w.prefixed(profile.package_name.encode("utf-8"), size=2, include_prefix=False)
    report.append((0x147, w.build()))
    w = ByteWriter()
    w.u16(0)
    w.u8(0)
    w.u8(0)
    w.u8(0)
    w.u32(0)
    w.string(profile.os, size=2, include_prefix=False)
    w.prefixed(guid, size=2, include_prefix=False)
    w.string("", size=2, include_prefix=False)
    report.append((0x128, w.build()))
    report.append((0x124, b"\x00" * 12))
    items.append((0x144, tea_encrypt(tlvcodec.pack(report), tgtgt_key)))

    w = ByteWriter()
    w.u8(0)
    w.u32(profile.misc_bitmap)
    w.u32(profile.sub_sig_map)
    w.u8(0)
    items.append((0x116, w.build()))

    w = ByteWriter()
    w.u16(0)
    w.string(profile.package_name, size=2, include_prefix=False)
    items.append((0x142, w.build()))

    items.append((0x145, guid))

    w = ByteWriter()
    w.u16(0)
    w.u32(5)
    w.u32(0)
    w.u32(WTLOGIN_VERSION)
    w.u32(uin)
    w.u16(0)
    w.u16(0)
    items.append((0x18, w.build()))

    w = ByteWriter()
    w.u16(0)
    w.string("Unknown", size=2, include_prefix=False)
    w.u32(0)
    items.append((0x141, w.build()))

    w = ByteWriter()
    w.u8(1)
    w.u32(0)
    w.string(profile.sdk_version, size=2, include_prefix=False)
    items.append((0x177, w.build()))

    items.append((0x191, b"\x00"))

    w = ByteWriter()
    w.u16(0)
    w.u32(5)
    w.u32(profile.app_id)
    w.u32(profile.sub_app_id)
    w.u32(profile.app_client_version)
    w.u32(profile.main_sig_map)
    items.append((0x100, w.build()))

    w = ByteWriter()
    w.u16(1)
    w.u8(0x0D)
    w.u16(0)
    w.u8(1)
    items.append((0x107, w.build()))

    items.append((0x318, b""))
    items.append((0x16A, no_pic_sig))
    items.append((0x166, b"\x05"))

    w = ByteWriter()
    w.u32(0x13)
    w.string("basicim", size=2, include_prefix=False)
    items.append((0x521, w.build()))
    return tlvcodec.pack(items)


def _build_code2d_request(
    profile: AppProfile,
    sub_command: int,
    body: bytes,
    *,
    timestamp: int | None = None,
    uin: int = 0,
) -> bytes:
    """Code2d request envelope: outer ECDH_ST payload for WTLogin 0x812."""

    request = ByteWriter()
    request.u32(int(timestamp if timestamp is not None else time.time()))
    request.u8(2)
    request.u16(43 + len(body) + 1)
    request.u16(sub_command)
    request.zeros(21)
    request.u8(3)
    request.u16(0)
    request.u16(0x32)
    request.u32(0)
    request.u64(uin)
    request.raw(body)
    request.u8(3)
    request_bytes = request.build()
    wrapper = ByteWriter()
    wrapper.u8(0)  # code2d encrypt flag: plaintext code2d payload
    wrapper.u16(len(request_bytes))
    wrapper.u32(profile.app_id)
    wrapper.u32(0x72)
    wrapper.prefixed(b"", size=2, include_prefix=False)
    wrapper.prefixed(b"", size=1, include_prefix=False)
    wrapper.raw(request_bytes)
    return wrapper.build()


def parse_code2d_body(payload: bytes, *, st_key: bytes = b"") -> tuple[int, bytes]:
    """Return ``(command, body)`` from a WTLogin 0x812 response payload.

    Real responses start with a 4-byte inner length and a flag byte inside the
    outer WTLogin payload; the visible region may be sliced in slightly
    different ways.  This parser follows the length field when it is sane and
    falls back to the visible remainder, then validates the 43-byte code2d
    header and returns its trailing body.
    """

    if len(payload) < 5:
        raise ProtocolError("code2d payload is too short")
    declared = int.from_bytes(payload[0:4], "big")
    layer = int.from_bytes(payload[2:4], "big")
    remaining = len(payload) - 5
    # The reference parser slices with the low 16 bits at [1:4]; prefer that
    # exact view.  Fall back to the full 32-bit prefix (or the remainder) only
    # when the 16-bit view is unusable, e.g. a response larger than 64 KiB.
    if 0 < layer <= remaining:
        inner_length = layer
    elif 0 < declared <= remaining:
        inner_length = declared
    else:
        inner_length = remaining
    # The encrypt flag sits in the high byte of the length field on real
    # responses (normally 0).  When a caller supplies the ST key, honour the
    # reference parser's flag byte as well.
    flagged = payload[1] == 1 and st_key
    raw_inner = payload[5 : 5 + inner_length]
    inner = tea_decrypt(raw_inner, st_key) if flagged else raw_inner
    if len(inner) < 43:
        raise ProtocolError("code2d inner header is too short")
    command = int.from_bytes(inner[3:5], "big")
    return command, inner[43:]


def _parse_error_tlv(data: bytes) -> tuple[int, str, str]:
    reader = ByteReader(data)
    code = reader.u32()
    title = reader.prefixed_string(size=2, include_prefix=False)
    message = reader.prefixed_string(size=2, include_prefix=False)
    return code, title, message


def _parse_uid(data: bytes) -> str:
    if not data:
        return ""
    fields = pb_fields(data)
    common = pb_first(fields, 9)
    if common is None:
        return ""
    rsp = pb_first(pb_fields(common.as_bytes()), 11)
    if rsp is None:
        return ""
    uid_field = pb_first(pb_fields(rsp.as_bytes()), 1)
    return uid_field.as_text() if uid_field is not None else ""


def _parse_nickname(data: bytes | None) -> str | None:
    if not data:
        return None
    try:
        reader = ByteReader(data)
        reader.u16()  # face id
        reader.u8()  # age
        reader.u8()  # gender
        length = reader.u8()
        return reader.raw(length).decode("utf-8")
    except (ProtocolError, UnicodeDecodeError):
        return None


__all__ = [
    "LOGIN_COMMAND",
    "LOGIN_TGTGT",
    "QR_STATES",
    "SERVER_PUBLIC_KEY",
    "TRANS_EMP_COMMAND",
    "TRANS_EMP_FETCH_QR",
    "TRANS_EMP_QUERY_QR",
    "WTLOGIN_VERSION",
    "LoginCredentials",
    "QrCodeInfo",
    "QrStateInfo",
    "WtLoginCodec",
    "WtLoginPacket",
    "parse_code2d_body",
]
