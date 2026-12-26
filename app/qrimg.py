"""2.48.0: a QR code as a PNG, with no package (the bot shows the Telegram login QR; nothing is sent to an outside site).

Byte mode, versions 1-10, error correction M (L if it does not fit), the standard eight masks with the usual penalty
rules, and a small PNG writer (zlib). Enough for a tg://login link; checked against OpenCV's decoder in the tests.
After the public description of the format (ISO/IEC 18004) and Project Nayuki's reference implementation.
"""
from __future__ import annotations

import struct
import zlib

# per version 1..10 (index 0 unused): error correction codewords per block, and number of blocks
_ECC = {"L": (0, 7, 10, 15, 20, 26, 18, 20, 24, 30, 18), "M": (0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26)}
_BLOCKS = {"L": (0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 4), "M": (0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5)}
_FORMAT = {"L": 1, "M": 0}
MAX_VERSION = 10


def _raw_modules(ver: int) -> int:
    n = (16 * ver + 128) * ver + 64
    if ver >= 2:
        k = ver // 7 + 2
        n -= (25 * k - 10) * k - 55
        if ver >= 7:
            n -= 36
    return n


def _data_codewords(ver: int, ecl: str) -> int:
    return _raw_modules(ver) // 8 - _ECC[ecl][ver] * _BLOCKS[ecl][ver]


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    out = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            out[j] = _gf_mul(out[j], root)
            if j + 1 < degree:
                out[j] ^= out[j + 1]
        root = _gf_mul(root, 0x02)
    return out


def _rs_remainder(data: list[int], div: list[int]) -> list[int]:
    out = [0] * len(div)
    for b in data:
        f = b ^ out.pop(0)
        out.append(0)
        for i, c in enumerate(div):
            out[i] ^= _gf_mul(c, f)
    return out


class _Qr:
    def __init__(self, ver: int, ecl: str, codewords: list[int]):
        self.ver, self.ecl = ver, ecl
        self.size = ver * 4 + 17
        self.mod = [[False] * self.size for _ in range(self.size)]
        self.fn = [[False] * self.size for _ in range(self.size)]
        self._function_patterns()
        self._draw(self._interleave(codewords))
        best, best_p = 0, None
        for m in range(8):
            self._mask(m)
            self._format(m)
            p = self._penalty()
            if best_p is None or p < best_p:
                best, best_p = m, p
            self._mask(m)                                     # undo (XOR)
        self._mask(best)
        self._format(best)

    def _set(self, x: int, y: int, dark: bool) -> None:
        self.mod[y][x] = dark
        self.fn[y][x] = True

    def _function_patterns(self) -> None:
        n = self.size
        for i in range(n):
            self._set(6, i, i % 2 == 0)
            self._set(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < n and 0 <= y < n:
                        self._set(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        pos = self._align_positions()
        k = len(pos)
        for i in range(k):
            for j in range(k):
                if (i == 0 and j == 0) or (i == 0 and j == k - 1) or (i == k - 1 and j == 0):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self._set(pos[i] + dx, pos[j] + dy, max(abs(dx), abs(dy)) != 1)
        self._format(0)
        if self.ver >= 7:
            rem = self.ver
            for _ in range(12):
                rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
            bits = self.ver << 12 | rem
            for i in range(18):
                bit = (bits >> i) & 1 != 0
                a, b = n - 11 + i % 3, i // 3
                self._set(a, b, bit)
                self._set(b, a, bit)

    def _align_positions(self) -> list[int]:
        if self.ver == 1:
            return []
        k = self.ver // 7 + 2
        step = (self.ver * 8 + k * 3 + 5) // (k * 4 - 4) * 2
        return list(reversed([self.size - 7 - i * step for i in range(k - 1)] + [6]))

    def _format(self, mask: int) -> None:
        data = _FORMAT[self.ecl] << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        n = self.size

        def bit(i):
            return (bits >> i) & 1 != 0
        for i in range(6):
            self._set(8, i, bit(i))
        self._set(8, 7, bit(6))
        self._set(8, 8, bit(7))
        self._set(7, 8, bit(8))
        for i in range(9, 15):
            self._set(14 - i, 8, bit(i))
        for i in range(8):
            self._set(n - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self._set(8, n - 15 + i, bit(i))
        self._set(8, n - 8, True)

    def _interleave(self, data: list[int]) -> list[int]:
        nb, ecc = _BLOCKS[self.ecl][self.ver], _ECC[self.ecl][self.ver]
        raw = _raw_modules(self.ver) // 8
        short = nb - raw % nb
        short_len = raw // nb
        div = _rs_divisor(ecc)
        blocks, k = [], 0
        for i in range(nb):
            dat = data[k:k + short_len - ecc + (0 if i < short else 1)]
            k += len(dat)
            e = _rs_remainder(dat, div)
            if i < short:
                dat = dat + [0]
            blocks.append(dat + e)
        out = []
        for i in range(len(blocks[0])):
            for j, b in enumerate(blocks):
                if i != short_len - ecc or j >= short:
                    out.append(b[i])
        return out

    def _draw(self, data: list[int]) -> None:
        n, i = self.size, 0
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    up = ((right + 1) & 2) == 0
                    y = n - 1 - vert if up else vert
                    if not self.fn[y][x] and i < len(data) * 8:
                        self.mod[y][x] = (data[i >> 3] >> (7 - (i & 7))) & 1 != 0
                        i += 1
            right -= 2

    _MASKS = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
              lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
              lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
              lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)

    def _mask(self, m: int) -> None:
        f = self._MASKS[m]
        for y in range(self.size):
            for x in range(self.size):
                if not self.fn[y][x] and f(x, y):
                    self.mod[y][x] = not self.mod[y][x]

    def _penalty(self) -> int:
        n, p = self.size, 0
        lines = self.mod + [[self.mod[y][x] for y in range(n)] for x in range(n)]
        for line in lines:                                    # runs of 5+ alike
            run, prev = 0, None
            for c in line:
                if c == prev:
                    run += 1
                else:
                    if run >= 5:
                        p += run - 2
                    run, prev = 1, c
            if run >= 5:
                p += run - 2
            s = "".join("1" if c else "0" for c in line)      # finder-like
            p += 40 * (s.count("00001011101") + s.count("10111010000"))
        for y in range(n - 1):                                # 2x2 boxes
            for x in range(n - 1):
                c = self.mod[y][x]
                if c == self.mod[y][x + 1] == self.mod[y + 1][x] == self.mod[y + 1][x + 1]:
                    p += 3
        dark = sum(c for row in self.mod for c in row)
        total = n * n
        p += (abs(dark * 20 - total * 10) + total - 1) // total * 10 - 10 if total else 0
        return p


def encode(text: str | bytes) -> list[list[bool]]:
    """-> the modules (True = dark), row by row."""
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    for ecl in ("M", "L"):
        for ver in range(1, MAX_VERSION + 1):
            cap = _data_codewords(ver, ecl) * 8
            count_bits = 8 if ver <= 9 else 16
            need = 4 + count_bits + len(data) * 8
            if need <= cap and len(data) < (1 << count_bits):
                bits = [0, 1, 0, 0]
                bits += [(len(data) >> i) & 1 for i in reversed(range(count_bits))]
                for b in data:
                    bits += [(b >> i) & 1 for i in reversed(range(8))]
                bits += [0] * min(4, cap - len(bits))
                bits += [0] * (-len(bits) % 8)
                words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
                pad = 0xEC
                while len(words) < cap // 8:
                    words.append(pad)
                    pad ^= 0xEC ^ 0x11
                return _Qr(ver, ecl, words).mod
    raise ValueError("too long for a QR code here")


def png(text: str | bytes, scale: int = 10, border: int = 4) -> bytes:
    """A black-on-white PNG of the QR code."""
    mod = encode(text)
    n = len(mod) + border * 2
    w = n * scale
    rows = []
    for y in range(n):
        line = bytearray()
        for x in range(n):
            my, mx = y - border, x - border
            dark = 0 <= my < len(mod) and 0 <= mx < len(mod) and mod[my][mx]
            line += (b"\x00" if dark else b"\xff") * scale
        rows.extend([b"\x00" + bytes(line)] * scale)          # filter 0, grayscale 8-bit
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, w, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", raw) + chunk(b"IEND", b""))
