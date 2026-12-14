"""libsodium "sealed box" (crypto_box_seal) - the encryption GitHub requires for repository secrets.

Uses PyNaCl when it is installed; otherwise a small pure-Python implementation
(X25519 from `cryptography` + XSalsa20-Poly1305). The tests check it against the real libsodium.
"""
import base64
import hashlib
import os
import struct

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

_SIGMA = b"expand 32-byte k"
_MASK = 0xFFFFFFFF


def _rotl(v: int, c: int) -> int:
    return ((v << c) & _MASK) | (v >> (32 - c))


def _rounds(x: list[int]) -> list[int]:
    x = list(x)
    for _ in range(10):
        # columns
        x[4] ^= _rotl((x[0] + x[12]) & _MASK, 7); x[8] ^= _rotl((x[4] + x[0]) & _MASK, 9)          # noqa: E702
        x[12] ^= _rotl((x[8] + x[4]) & _MASK, 13); x[0] ^= _rotl((x[12] + x[8]) & _MASK, 18)        # noqa: E702
        x[9] ^= _rotl((x[5] + x[1]) & _MASK, 7); x[13] ^= _rotl((x[9] + x[5]) & _MASK, 9)          # noqa: E702
        x[1] ^= _rotl((x[13] + x[9]) & _MASK, 13); x[5] ^= _rotl((x[1] + x[13]) & _MASK, 18)        # noqa: E702
        x[14] ^= _rotl((x[10] + x[6]) & _MASK, 7); x[2] ^= _rotl((x[14] + x[10]) & _MASK, 9)       # noqa: E702
        x[6] ^= _rotl((x[2] + x[14]) & _MASK, 13); x[10] ^= _rotl((x[6] + x[2]) & _MASK, 18)        # noqa: E702
        x[3] ^= _rotl((x[15] + x[11]) & _MASK, 7); x[7] ^= _rotl((x[3] + x[15]) & _MASK, 9)        # noqa: E702
        x[11] ^= _rotl((x[7] + x[3]) & _MASK, 13); x[15] ^= _rotl((x[11] + x[7]) & _MASK, 18)       # noqa: E702
        # rows
        x[1] ^= _rotl((x[0] + x[3]) & _MASK, 7); x[2] ^= _rotl((x[1] + x[0]) & _MASK, 9)           # noqa: E702
        x[3] ^= _rotl((x[2] + x[1]) & _MASK, 13); x[0] ^= _rotl((x[3] + x[2]) & _MASK, 18)          # noqa: E702
        x[6] ^= _rotl((x[5] + x[4]) & _MASK, 7); x[7] ^= _rotl((x[6] + x[5]) & _MASK, 9)           # noqa: E702
        x[4] ^= _rotl((x[7] + x[6]) & _MASK, 13); x[5] ^= _rotl((x[4] + x[7]) & _MASK, 18)          # noqa: E702
        x[11] ^= _rotl((x[10] + x[9]) & _MASK, 7); x[8] ^= _rotl((x[11] + x[10]) & _MASK, 9)       # noqa: E702
        x[9] ^= _rotl((x[8] + x[11]) & _MASK, 13); x[10] ^= _rotl((x[9] + x[8]) & _MASK, 18)        # noqa: E702
        x[12] ^= _rotl((x[15] + x[14]) & _MASK, 7); x[13] ^= _rotl((x[12] + x[15]) & _MASK, 9)     # noqa: E702
        x[14] ^= _rotl((x[13] + x[12]) & _MASK, 13); x[15] ^= _rotl((x[14] + x[13]) & _MASK, 18)    # noqa: E702
    return x


def _state(key: bytes, sixteen: bytes) -> list[int]:
    c = struct.unpack("<4I", _SIGMA)
    k = struct.unpack("<8I", key)
    n = struct.unpack("<4I", sixteen)
    return [c[0], k[0], k[1], k[2], k[3], c[1], n[0], n[1], n[2], n[3], c[2], k[4], k[5], k[6], k[7], c[3]]


def hsalsa20(key: bytes, nonce16: bytes) -> bytes:
    x = _rounds(_state(key, nonce16))
    return struct.pack("<8I", x[0], x[5], x[10], x[15], x[6], x[7], x[8], x[9])


def salsa20_stream(key: bytes, nonce8: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        init = _state(key, nonce8 + struct.pack("<Q", counter))
        x = _rounds(init)
        out += struct.pack("<16I", *[(a + b) & _MASK for a, b in zip(x, init, strict=True)])
        counter += 1
    return bytes(out[:length])


def poly1305(key: bytes, msg: bytes) -> bytes:
    r = int.from_bytes(key[:16], "little") & 0x0FFFFFFC0FFFFFFC0FFFFFFC0FFFFFFF
    s = int.from_bytes(key[16:32], "little")
    p = (1 << 130) - 5
    acc = 0
    for i in range(0, len(msg), 16):
        block = msg[i:i + 16] + b"\x01"
        acc = ((acc + int.from_bytes(block, "little")) * r) % p
    return ((acc + s) & ((1 << 128) - 1)).to_bytes(16, "little")


def _secretbox(msg: bytes, nonce24: bytes, key: bytes) -> bytes:
    sub = hsalsa20(key, nonce24[:16])
    stream = salsa20_stream(sub, nonce24[16:], 32 + len(msg))
    ct = bytes(a ^ b for a, b in zip(msg, stream[32:], strict=True))
    return poly1305(stream[:32], ct) + ct


def seal_pure(msg: bytes, public_key: bytes) -> bytes:
    esk = X25519PrivateKey.from_private_bytes(os.urandom(32))
    epk = esk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    shared = esk.exchange(X25519PublicKey.from_public_bytes(public_key))
    k = hsalsa20(shared, b"\x00" * 16)                     # crypto_box_beforenm
    nonce = hashlib.blake2b(epk + public_key, digest_size=24).digest()
    return epk + _secretbox(msg, nonce, k)


def seal(msg: bytes, public_key: bytes) -> bytes:
    try:
        from nacl.public import PublicKey, SealedBox   # type: ignore
        return SealedBox(PublicKey(public_key)).encrypt(msg)
    except ImportError:
        return seal_pure(msg, public_key)


def encrypt_secret(public_key_b64: str, value: str) -> str:
    """The `encrypted_value` GitHub's 'create or update a repository secret' endpoint expects."""
    return base64.b64encode(seal(value.encode("utf-8"), base64.b64decode(public_key_b64))).decode()
