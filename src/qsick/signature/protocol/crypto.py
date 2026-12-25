"""QQ TEA and secp192k1 ECDH primitives used by WTLogin.

The implementation is written from the public description of the algorithms:
QQ's TEA is standard 16-round TEA wrapped in a block-chaining layer, and
WTLogin's outer packets use an ephemeral secp192k1 key exchange whose shared
secret is MD5(x).  No third-party crypto package is required.
"""

from __future__ import annotations

import hashlib
import secrets

from .errors import ProtocolError

_MASK32 = 0xFFFFFFFF
_MASK64 = 0xFFFFFFFFFFFFFFFF
_DELTA = 0x9E3779B9


def md5(data: bytes) -> bytes:
    try:
        return hashlib.md5(data, usedforsecurity=False).digest()
    except TypeError:  # pragma: no cover - Python < 3.9
        return hashlib.md5(data).digest()


# ---------------------------------------------------------------------------
# TEA
# ---------------------------------------------------------------------------


def _key_words(key: bytes) -> tuple[int, int, int, int]:
    if len(key) != 16:
        raise ValueError("TEA key must be 16 bytes")
    return (
        int.from_bytes(key[0:4], "big"),
        int.from_bytes(key[4:8], "big"),
        int.from_bytes(key[8:12], "big"),
        int.from_bytes(key[12:16], "big"),
    )


def _encrypt_block(x: int, y: int, words: tuple[int, int, int, int]) -> tuple[int, int]:
    a, b, c, d = words
    total = 0
    for _ in range(16):
        total = (total + _DELTA) & _MASK32
        x = (x + ((((y << 4) & _MASK32) + a) ^ ((y + total) & _MASK32) ^ ((y >> 5) + b))) & _MASK32
        y = (y + ((((x << 4) & _MASK32) + c) ^ ((x + total) & _MASK32) ^ ((x >> 5) + d))) & _MASK32
    return x, y


def _decrypt_block(x: int, y: int, words: tuple[int, int, int, int]) -> tuple[int, int]:
    a, b, c, d = words
    total = (_DELTA * 16) & _MASK32
    for _ in range(16):
        y = (y - ((((x << 4) & _MASK32) + c) ^ ((x + total) & _MASK32) ^ ((x >> 5) + d))) & _MASK32
        x = (x - ((((y << 4) & _MASK32) + a) ^ ((y + total) & _MASK32) ^ ((y >> 5) + b))) & _MASK32
        total = (total - _DELTA) & _MASK32
    return x, y


def _chain_encrypt(blocks: bytes, words: tuple[int, int, int, int]) -> bytes:
    out = bytearray(len(blocks))
    previous_cipher = 0
    previous_plain = 0
    for offset in range(0, len(blocks), 8):
        block = int.from_bytes(blocks[offset : offset + 8], "big")
        plain = block ^ previous_cipher
        x, y = _encrypt_block(plain >> 32, plain & _MASK32, words)
        result = (x << 32) | y
        cipher = result ^ previous_plain
        out[offset : offset + 8] = cipher.to_bytes(8, "big")
        previous_cipher = cipher
        previous_plain = plain
    return bytes(out)


def _chain_decrypt(blocks: bytes, words: tuple[int, int, int, int]) -> bytes:
    out = bytearray(len(blocks))
    previous_cipher = 0
    previous_plain = 0
    for offset in range(0, len(blocks), 8):
        cipher = int.from_bytes(blocks[offset : offset + 8], "big")
        mixed = cipher ^ previous_plain
        x, y = _decrypt_block(mixed >> 32, mixed & _MASK32, words)
        plain = (x << 32) | y
        clear = plain ^ previous_cipher
        out[offset : offset + 8] = clear.to_bytes(8, "big")
        previous_cipher = cipher
        previous_plain = plain
    return bytes(out)


def tea_encrypt(data: bytes, key: bytes) -> bytes:
    """Encrypt with QQ TEA, including its 1-byte length header and padding."""

    if not data:
        data = b""
    fill = 10 - ((len(data) + 1) & 7)
    header = bytearray(secrets.token_bytes(fill))
    header[0] = ((fill - 3) | 0xF8) & 0xFF
    plain = bytes(header) + data + b"\x00" * 7
    return _chain_encrypt(plain, _key_words(key))


def tea_decrypt(data: bytes, key: bytes) -> bytes:
    """Decrypt QQ TEA produced by either the Lagrange-style or classic padding."""

    if len(data) < 16 or len(data) % 8:
        raise ProtocolError(f"invalid TEA ciphertext length: {len(data)}")
    plain = _chain_decrypt(data, _key_words(key))
    fill = (plain[0] & 7) + 3
    if fill + 7 > len(plain):
        raise ProtocolError("invalid TEA padding")
    return plain[fill : len(plain) - 7]


# ---------------------------------------------------------------------------
# secp192k1 ECDH
# ---------------------------------------------------------------------------


class Curve:
    __slots__ = ("p", "a", "b", "gx", "gy", "n", "size", "pack_size")

    def __init__(
        self,
        p: int,
        a: int,
        b: int,
        gx: int,
        gy: int,
        n: int,
        size: int,
        pack_size: int,
    ) -> None:
        self.p = p
        self.a = a
        self.b = b
        self.gx = gx
        self.gy = gy
        self.n = n
        self.size = size
        self.pack_size = pack_size


SECP192K1 = Curve(
    p=0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFEE37,
    a=0,
    b=3,
    gx=0xDB4FF10EC057E9AE26B07D0280B7F4341DA5D1B1EAE06C7D,
    gy=0x9B2F2F6D9C5628A7844163D015BE86344082AA88D95E2F9D,
    n=0xFFFFFFFFFFFFFFFFFFFFFFFEFB4239CE6A74DEFD8D,
    size=24,
    pack_size=24,
)


def _mod(value: int, p: int) -> int:
    return value % p


def _is_on_curve(x: int, y: int, curve: Curve) -> bool:
    if x < 0 or x >= curve.p or y < 0 or y >= curve.p:
        return False
    return (y * y - (x * x * x + curve.a * x + curve.b)) % curve.p == 0


def _jacobian_double(point: tuple[int, int, int], curve: Curve) -> tuple[int, int, int]:
    x, y, z = point
    if z == 0 or y == 0:
        return (0, 1, 0)
    p = curve.p
    yy = y * y % p
    s = 4 * x * yy % p
    zz = z * z % p
    m = (3 * x * x + curve.a * zz * zz) % p
    x3 = (m * m - 2 * s) % p
    y3 = (m * (s - x3) - 8 * yy * yy) % p
    z3 = 2 * y * z % p
    return (x3, y3, z3)


def _jacobian_add(
    left: tuple[int, int, int], right: tuple[int, int, int], curve: Curve
) -> tuple[int, int, int]:
    if left[2] == 0:
        return right
    if right[2] == 0:
        return left
    p = curve.p
    x1, y1, z1 = left
    x2, y2, z2 = right
    z1z1 = z1 * z1 % p
    z2z2 = z2 * z2 % p
    u1 = x1 * z2z2 % p
    u2 = x2 * z1z1 % p
    s1 = y1 * z2 * z2z2 % p
    s2 = y2 * z1 * z1z1 % p
    if u1 == u2:
        if s1 == s2:
            return _jacobian_double(left, curve)
        return (0, 1, 0)
    h = (u2 - u1) % p
    r = (s2 - s1) % p
    h2 = h * h % p
    h3 = h * h2 % p
    u1h2 = u1 * h2 % p
    x3 = (r * r - h3 - 2 * u1h2) % p
    y3 = (r * (u1h2 - x3) - s1 * h3) % p
    z3 = h * z1 * z2 % p
    return (x3, y3, z3)


def _to_affine(point: tuple[int, int, int], curve: Curve) -> tuple[int, int]:
    x, y, z = point
    if z == 0:
        raise ProtocolError("ECDH produced the point at infinity")
    z_inv = pow(z, -1, curve.p)
    z_inv2 = z_inv * z_inv % curve.p
    return (x * z_inv2 % curve.p, y * z_inv2 * z_inv % curve.p)


def scalar_mult(scalar: int, point: tuple[int, int], curve: Curve) -> tuple[int, int]:
    if not _is_on_curve(point[0], point[1], curve):
        raise ProtocolError("public key is not on secp192k1")
    if scalar % curve.n == 0:
        raise ProtocolError("invalid ECDH scalar")
    result: tuple[int, int, int] = (0, 1, 0)
    addend: tuple[int, int, int] = (point[0], point[1], 1)
    value = scalar
    while value:
        if value & 1:
            result = _jacobian_add(result, addend, curve)
        addend = _jacobian_double(addend, curve)
        value >>= 1
    return _to_affine(result, curve)


def unpack_public_key(encoded: bytes, curve: Curve = SECP192K1) -> tuple[int, int]:
    if len(encoded) == curve.size * 2 + 1 and encoded[0] == 0x04:
        x = int.from_bytes(encoded[1 : curve.size + 1], "big")
        y = int.from_bytes(encoded[curve.size + 1 :], "big")
        point = (x, y)
    elif len(encoded) == curve.size + 1 and encoded[0] in (0x02, 0x03):
        x = int.from_bytes(encoded[1:], "big")
        p = curve.p
        rhs = (x * x * x + curve.a * x + curve.b) % p
        y = pow(rhs, (p + 1) // 4, p)
        if y * y % p != rhs:
            raise ProtocolError("compressed public key has no curve point")
        if (y & 1) != (encoded[0] & 1):
            y = p - y
        point = (x, y)
    else:
        raise ProtocolError(f"unsupported public key encoding ({len(encoded)} bytes)")
    if not _is_on_curve(point[0], point[1], curve):
        raise ProtocolError("public key is not on secp192k1")
    return point


def pack_public_key(point: tuple[int, int], curve: Curve = SECP192K1, *, compressed: bool = True) -> bytes:
    x, y = point
    if compressed:
        prefix = 0x02 if y % 2 == 0 else 0x03
        return bytes([prefix]) + x.to_bytes(curve.size, "big")
    return b"\x04" + x.to_bytes(curve.size, "big") + y.to_bytes(curve.size, "big")


class Secp192K1:
    """One ephemeral secp192k1 key pair plus its WTLogin shared key."""

    def __init__(self, secret: int | None = None) -> None:
        self.curve = SECP192K1
        self._secret = secret if secret is not None else secrets.randbelow(self.curve.n - 1) + 1
        self._public = scalar_mult(self._secret, (self.curve.gx, self.curve.gy), self.curve)

    def pack_public(self, *, compressed: bool = True) -> bytes:
        return pack_public_key(self._public, self.curve, compressed=compressed)

    def public_point(self) -> tuple[int, int]:
        return self._public

    def shared_secret(self, peer_public: bytes, *, hashed: bool) -> bytes:
        """Return the WTLogin key: MD5(x) for hashed, otherwise the fixed x."""

        point = unpack_public_key(peer_public, self.curve)
        shared = scalar_mult(self._secret, point, self.curve)
        x = shared[0].to_bytes(self.curve.size, "big")
        if hashed:
            return md5(x[: self.curve.pack_size])
        return x

    def shared_x(self, peer_public: bytes) -> bytes:
        return self.shared_secret(peer_public, hashed=False)


def ecdh_shared_key(private_scalar: int, peer_public: bytes, curve: Curve = SECP192K1) -> bytes:
    """Server/test helper: MD5(x) for a known private scalar and peer public key."""

    point = unpack_public_key(peer_public, curve)
    shared = scalar_mult(private_scalar, point, curve)
    return md5(shared[0].to_bytes(curve.size, "big")[: curve.pack_size])


__all__ = [
    "Curve",
    "SECP192K1",
    "Secp192K1",
    "ecdh_shared_key",
    "md5",
    "pack_public_key",
    "scalar_mult",
    "tea_decrypt",
    "tea_encrypt",
    "unpack_public_key",
]
