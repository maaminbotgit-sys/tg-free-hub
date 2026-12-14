"""Serving a song in pieces (the player asks for byte ranges when you seek) and naming downloaded files."""
import re
import urllib.parse


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """'bytes=a-b' -> (start, end) inclusive. None = whole file. ValueError = cannot be satisfied (416)."""
    m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", header or "")
    if not m or (m.group(1) == "" and m.group(2) == ""):
        return None
    a, b = m.groups()
    if a == "":
        n = int(b)
        if n == 0:
            raise ValueError("empty")
        return max(size - n, 0), size - 1
    start = int(a)
    end = min(int(b) if b else size - 1, size - 1)
    if start >= size or start > end:
        raise ValueError("out of range")
    return start, end


async def sliced(chunks, skip: int, length: int):
    """Skip the first bytes and stop after `length` (Telegram answered the whole file to a range request)."""
    async for c in chunks:
        if skip:
            if len(c) <= skip:
                skip -= len(c)
                continue
            c, skip = c[skip:], 0
        if length <= 0:
            break
        if len(c) > length:
            c = c[:length]
        length -= len(c)
        yield c
        if length <= 0:
            break


def disposition(name: str) -> str:
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip("_ ") or "song"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{urllib.parse.quote(name)}"
