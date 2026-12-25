"""2.40.0 vault_smart_dedupe: when are two files in a storage target the same file.

Three cases (the owner's rules):
  1. the same Telegram file: the same document id (MTProto), or the same file_unique_id (the bot's library)
  2. the very same name (case and the spaces at the edges aside) AND the very same size in bytes
  3. the very same size in bytes, and the name a little different or missing - only when ALL of these hold:
     the same title (movie id), the same season and episode when both have them (the same part, too), lengths within
     2 seconds when both are known, the file is at least 20MB (a small file can share a size by chance), and the names
     are similar after cleaning (extension, case, dots / underscores / dashes / brackets, @tags, links, "הועלה על
     ידי ...") - or one of the names is missing or generic (video.mp4, a number, a camera date).
Never a duplicate: the same name with a different size (another encode), or the same size with another season,
episode, part or length.
The copy that stays: the one whose name says more (not generic, season/episode, year, quality, a longer clean name);
when they say the same, the one that was placed first.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from .caption_clean import strip_links

MIN_FUZZY = 20 * 1024 * 1024
DEFAULT_THRESHOLD = 0.6
EXT = re.compile(r"\.[A-Za-z0-9]{2,5}$")
SEPS = re.compile(r"[._\-\[\]\(\)\{\}|+~#,;:!'\"“”׳״]+")
NOISE = re.compile(r"(?<!\w)(?:הועלה|וקודד|קודד|תורגם|על\s+ידי|ע\"י|עבור|קבוצת|ערוץ|uploaded|encoded|by|join|channel|telegram|טלגרם)(?!\w)",
                   re.IGNORECASE)
GENERIC = re.compile(r"^(?:video|movie|file|document|vid|clip|img|image|untitled|new|output|download|סרט|סרטון|קובץ)?\s*\d*$")
CAMERA = re.compile(r"^(?:vid|img|pxl|mvimg|video|screen ?recording|rpreplay)?[ _-]?\d{8}[ _-]?\d{4,9}", re.IGNORECASE)
EP = re.compile(r"(?i)\bs\d{1,2}\s*e\d{1,3}\b|\b\d{1,2}x\d{2}\b|עונה\s*\d+|פרק\s*\d+")
YEAR = re.compile(r"\b(?:19[2-9]\d|20[0-4]\d)\b")
QUAL = re.compile(r"(?i)\b(?:2160p|4k|uhd|1440p|1080p|1080i|720p|576p|480p|360p|hdtv|web-?dl|webrip|bluray|brrip|hdrip|dvdrip)\b")


def exact_key(name: str) -> str:
    return (name or "").strip().lower()


def norm_name(name: str) -> str:
    n = strip_links(name or "")
    n = EXT.sub("", n.strip())
    n = SEPS.sub(" ", n.lower())
    n = NOISE.sub(" ", n)
    return re.sub(r"\s+", " ", n).strip()


def is_generic(name: str) -> bool:
    raw = (name or "").strip()
    if not raw:
        return True
    n = norm_name(raw)
    if len(n.replace(" ", "")) < 3:
        return True
    return bool(GENERIC.match(n) or CAMERA.match(EXT.sub("", raw)))


def similar(a: str, b: str) -> float:
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq = SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    jac = len(ta & tb) / len(ta | tb) if ta | tb else 0.0
    return max(seq, jac)


def _num(x) -> int:
    try:
        return int(x or 0)
    except (TypeError, ValueError):
        return 0


def ids_of(f: dict) -> set[str]:
    out = set()
    if _num(f.get("doc")):
        out.add(f"d:{_num(f['doc'])}")
    if f.get("uid"):
        out.add(f"u:{f['uid']}")
    return out


def same_file(a: dict, b: dict, threshold: float = DEFAULT_THRESHOLD) -> str:
    """-> why they are the same file ("doc", "name_size", "size_fuzzy"), or "" when they are not."""
    if ids_of(a) & ids_of(b):
        return "doc"
    sa, sb = _num(a.get("size")), _num(b.get("size"))
    if sa <= 0 or sa != sb:
        return ""
    if exact_key(a.get("name", "")) and exact_key(a.get("name", "")) == exact_key(b.get("name", "")):
        return "name_size"
    if sa < MIN_FUZZY:
        return ""
    if _num(a.get("movie_id")) and _num(b.get("movie_id")) and _num(a["movie_id"]) != _num(b["movie_id"]):
        return ""
    if _num(a.get("episode")) and _num(b.get("episode")) and \
            (_num(a.get("season")), _num(a["episode"])) != (_num(b.get("season")), _num(b["episode"])):
        return ""
    if _num(a.get("part")) and _num(b.get("part")) and _num(a["part"]) != _num(b["part"]):
        return ""
    da, db_ = _num(a.get("duration")), _num(b.get("duration"))
    if da and db_ and abs(da - db_) > 2:
        return ""
    if is_generic(a.get("name", "")) or is_generic(b.get("name", "")):
        return "size_fuzzy"
    if similar(a.get("name", ""), b.get("name", "")) >= threshold:
        return "size_fuzzy"
    return ""


def richness(f: dict) -> float:
    name = f.get("name") or ""
    if is_generic(name):
        return 0.0
    s = 3.0
    if EP.search(name) or _num(f.get("episode")) and re.search(r"\d", name):
        s += 2
    if YEAR.search(name):
        s += 1
    if QUAL.search(name):
        s += 1
    return s + min(len(norm_name(name)), 80) / 80


def pick_keeper(items: list[dict]) -> dict:
    """The copy that stays: the richest name; a tie -> the one placed first (the smaller message id / earlier)."""
    return max(items, key=lambda f: (richness(f), -_num(f.get("msg_id") or 0), -float(f.get("added") or 0)))


def clusters(items: list[dict], threshold: float = DEFAULT_THRESHOLD) -> list[list[dict]]:
    """Groups of the same file (each group has 2+ items). Only items that can match are compared: by id, by size."""
    n = len(items)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i, j):
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    buckets: dict[str, list[int]] = {}
    for i, f in enumerate(items):
        for k in ids_of(f):
            buckets.setdefault(k, []).append(i)
        if _num(f.get("size")) > 0:
            buckets.setdefault(f"s:{_num(f['size'])}", []).append(i)
    for idx in buckets.values():
        for x in range(len(idx)):
            for y in range(x + 1, len(idx)):
                i, j = idx[x], idx[y]
                if find(i) != find(j) and same_file(items[i], items[j], threshold):
                    union(i, j)
    groups: dict[int, list[dict]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(items[i])
    return [g for g in groups.values() if len(g) > 1]


def twin_of(cand: dict, others: list[dict], threshold: float = DEFAULT_THRESHOLD) -> tuple[dict | None, str]:
    for o in others:
        why = same_file(cand, o, threshold)
        if why:
            return o, why
    return None, ""


class Pool:
    """2.40.6: the same answer as twin_of over a growing list, but a file is compared only with files that can be its twin
    (the same Telegram id, or exactly the same size) - not with all of them."""

    def __init__(self, items: list[dict], threshold: float = DEFAULT_THRESHOLD):
        self.threshold = threshold
        self.items: list[dict] = []
        self.by: dict[str, list[int]] = {}
        for f in items:
            self.add(f)

    @staticmethod
    def _keys(f: dict) -> list[str]:
        size = _num(f.get("size"))
        return sorted(ids_of(f)) + ([f"s:{size}"] if size > 0 else [])

    def add(self, f: dict) -> None:
        self.items.append(f)
        for k in self._keys(f):
            self.by.setdefault(k, []).append(len(self.items) - 1)

    def twin_of(self, cand: dict) -> tuple[dict | None, str]:
        for i in sorted({i for k in self._keys(cand) for i in self.by.get(k, ())}):      # the first one, as in twin_of
            why = same_file(cand, self.items[i], self.threshold)
            if why:
                return self.items[i], why
        return None, ""


def quality_from_dims(width, height) -> str:
    """The quality a video really has, from its size in pixels (a wide 1920x800 movie is 1080p too)."""
    w, h = _num(width), _num(height)
    if w <= 0 and h <= 0:
        return ""
    if w < h:                                   # a portrait video: the long side is the "width"
        w, h = h, w
    if w >= 3400 or h >= 2000:
        return "4K"
    if w >= 2400 or h >= 1400:
        return "1440p"
    if w >= 1700 or h >= 1000:
        return "1080p"
    if w >= 1200 or h >= 700:
        return "720p"
    if w >= 1000 or h >= 560:
        return "576p"
    if w >= 800 or h >= 450:
        return "480p"
    if w >= 600 or h >= 340:
        return "360p"
    return "240p"
