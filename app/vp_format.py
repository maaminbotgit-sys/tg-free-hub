"""2.39.0 (section ח): one formatter for every title post - the storage group, the storage channel, the owner's group,
genre groups / channels, the adult vault and "📤 שלח את כל הקטלוג".

banner      a picture made with Pillow: TMDB's backdrop darkened bit by bit, the title's official logo in the middle.
            Without a TMDB logo, in this order until one is found:
              1. tmdb_logo     TMDB logo + backdrop
              2. group_photo   a poster / logo photo next to the file in its source group (same album, a reply, or a
                               photo of the same sender just before / after with a caption that names the title)
              3. group_thumb   the video's own thumbnail
              4. text          the title as text (web/fonts/Assistant.ttf) on the backdrop / poster, or on a gradient
            Restricted titles never use a group picture in a public target. An admin's poster_locked always wins.
caption     name · original name · year · rating · length, the genres as hashtags (#מדע_בדיוני), 🌍 countries in
            Hebrew, 🎭 five actors, 📖 the overview. At most 1024 characters after entities: the overview is cut with
            "…" first; when too long it goes as its own message right after the banner, before the files.
order       files from the LOWEST quality up (240p, 360p ... 4K), files without a known quality first, then the smaller
            file first. `quality_order_dir` = asc (default) / desc (the 2.36 order, 4K first).
"""
from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import os
import re
import time

from . import features

log = logging.getLogger("vp.format")

CAPTION_MAX = 1024
ASC_RANK = {"240p": 1, "360p": 2, "480p": 3, "576p": 4, "720p": 5, "1080p": 6, "1080i": 6, "1440p": 7, "2160p": 8, "4k": 8,
            "uhd": 8, "4k uhd": 8, "fhd": 6, "fullhd": 6, "hd": 5, "sd": 3}
DESC_RANK = {"4K": 8, "2160p": 8, "1440p": 7, "1080p": 6, "1080i": 6, "720p": 5, "576p": 4, "480p": 3, "360p": 2, "240p": 2}
FONT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "fonts", "Assistant.ttf")
BANNER_W, BANNER_H = 1280, 720
SOURCES = ("tmdb_logo", "group_photo", "group_thumb", "text")

# a small fallback for country names (the full map comes from TMDB /configuration/countries?language=he)
COUNTRY_HE = {"US": "ארצות הברית", "GB": "בריטניה", "IL": "ישראל", "FR": "צרפת", "DE": "גרמניה", "IT": "איטליה", "ES": "ספרד",
              "CA": "קנדה", "AU": "אוסטרליה", "JP": "יפן", "KR": "דרום קוריאה", "CN": "סין", "IN": "הודו", "TR": "טורקיה",
              "RU": "רוסיה", "MX": "מקסיקו", "BR": "ברזיל", "SE": "שוודיה", "DK": "דנמרק", "NO": "נורווגיה", "NL": "הולנד",
              "BE": "בלגיה", "IE": "אירלנד", "NZ": "ניו זילנד", "HK": "הונג קונג", "TW": "טייוואן", "AR": "ארגנטינה",
              "PL": "פולין", "CZ": "צ'כיה", "HU": "הונגריה", "AT": "אוסטריה", "CH": "שווייץ", "FI": "פינלנד", "TH": "תאילנד"}


# ====================================================================== the order of files
def direction() -> str:
    try:
        d = str(features.cfg("quality_order_dir", "dir", "asc") or "asc").lower()
    except Exception:  # noqa: BLE001
        d = "asc"
    return d if d in ("asc", "desc") else "asc"


def asc_rank(q) -> int:
    """0 = no known quality (those come first), then 240p=1 ... 4K=8."""
    return ASC_RANK.get((q or "").strip().lower(), 0)


def desc_rank(q) -> int:
    s = (q or "").strip()
    if not s:
        return 0
    return DESC_RANK.get(s) or ASC_RANK.get(s.lower()) or 1


def quality_key(s: dict, d: str | None = None):
    """The order of files inside one movie / episode."""
    d = d or direction()
    if d == "desc":
        return (-desc_rank(s.get("quality")), s.get("id") or 0)
    return (asc_rank(s.get("quality")), int(s.get("size") or 0), s.get("id") or 0)


def file_key(s: dict, order: dict, d: str | None = None):
    """movie of a collection / season / episode / part, then the quality order."""
    return (order.get(s.get("movie_id"), 0), s.get("season") or 0, s.get("episode") or 0, s.get("part") or 0, *quality_key(s, d))


# ====================================================================== the caption
def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def visible_len(text_html: str) -> int:
    """What Telegram counts against 1024: the text after entities are parsed (tags gone, &amp; one character), in
    UTF-16 units (an emoji is two)."""
    t = html.unescape(re.sub(r"<[^>]+>", "", text_html or ""))
    return len(t.encode("utf-16-le")) // 2


def hashtags(gids, name_of) -> str:
    from .movies import genres as G
    out = []
    for g in gids:
        tag = G.hashtag(name_of(g) or "")
        if tag and tag not in out:
            out.append(tag)
    return " ".join(out)


def countries_he(codes, table: dict | None = None) -> list[str]:
    table = table or {}
    out = []
    for c in codes or []:
        n = table.get(c) or COUNTRY_HE.get(c) or c
        if n and n not in out:
            out.append(n)
    return out


def length_text(minutes: int) -> str:
    m = int(minutes or 0)
    if m <= 0:
        return ""
    return f"{m // 60}:{m % 60:02d} ש׳" if m >= 60 else f"{m} דק׳"


def build_caption(m: dict, *, genres: list[str], tags: str, countries: list[str], cast: list[str], overview: str,
                  collection: str = "", extra_tag: str = "", head_icon: str = "", limit: int = 0,
                  force_cut: bool = False) -> tuple[str, str]:
    """-> (caption HTML ≤ limit visible (1024), overflow overview text or ''). 2.40.3: limit leaves room for the table
    of contents inside the post; force_cut: the overview is cut to fit (or left out), never a message of its own."""
    cap_max = int(limit) if limit else CAPTION_MAX
    icon = head_icon or ("📺" if m.get("type") == "series" else "🎬")
    first = [f"{icon} <b>{esc(m.get('title'))}</b>"]
    orig = m.get("title_en") or ""
    if orig and orig != m.get("title"):
        first.append(esc(orig))
    if m.get("year"):
        first.append(str(m["year"]))
    if m.get("rating"):
        first.append(f"⭐ {float(m['rating']):.1f}")
    ln = length_text(m.get("runtime") or 0)
    if ln:
        first.append(ln)
    lines = [" · ".join(first)]
    tag_line = " ".join(x for x in (tags, extra_tag) if x)
    if tag_line:
        lines.append(tag_line)
    if collection:
        lines.append(collection)
    if countries:
        lines.append("🌍 " + esc(", ".join(countries)))
    if cast:
        lines.append("🎭 " + esc(", ".join(cast[:5])))
    head = "\n".join(lines)
    ov = (overview or "").strip()
    if not ov:
        return head, ""
    full = head + "\n\n📖 " + esc(ov)
    if visible_len(full) <= cap_max:
        return full, ""
    room = cap_max - visible_len(head) - len("\n\n📖 ") - 2
    if (room >= 120 and room >= len(ov) * 0.6) or (force_cut and room >= 60):     # most of it fits: cut with "…"
        cut = ov[:room]
        cut = cut[:cut.rfind(" ")] if " " in cut[room // 2:] else cut
        return head + "\n\n📖 " + esc(cut.rstrip(" ,.;:") + "…"), ""
    if visible_len(head) > cap_max:                           # (never in practice: a very long cast / title)
        head = head[:cap_max - 1] + "…"
    if force_cut:
        return head, ""
    return head, "📖 " + esc(ov)                                   # the overview as its own message after the banner


# ====================================================================== pictures
def _font(size: int):
    from PIL import ImageFont
    try:
        return ImageFont.truetype(FONT, size)
    except OSError:
        return ImageFont.load_default()


def _rtl(text: str) -> str:
    """Pillow has no bidi without raqm: Hebrew words are reversed for display (a simple visual order)."""
    if not re.search(r"[֐-׿]", text or ""):
        return text
    try:
        from PIL import features as pf
        if pf.check("raqm"):
            return text
    except Exception:  # noqa: BLE001
        pass
    parts = re.split(r"(\s+)", text)
    return "".join(p[::-1] if re.search(r"[֐-׿]", p) else p for p in reversed(parts))


def _open(data: bytes):
    from PIL import Image
    im = Image.open(io.BytesIO(data))
    im.load()
    return im


def _cover(im, w: int, h: int):
    from PIL import Image
    im = im.convert("RGB")
    r = max(w / im.width, h / im.height)
    im = im.resize((max(1, int(im.width * r)), max(1, int(im.height * r))), Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))


def _darken(im):
    """The backdrop gets darker toward the middle and the bottom, so a logo on it always reads."""
    from PIL import Image
    w, h = im.size
    grad = Image.new("L", (1, h))
    for y in range(h):
        grad.putpixel((0, y), int(110 + 110 * (y / max(1, h - 1))))
    mask = grad.resize((w, h))
    black = Image.new("RGB", (w, h), (0, 0, 0))
    return Image.composite(black, im, mask)


def gradient(w: int = BANNER_W, h: int = BANNER_H, seed: str = ""):
    from PIL import Image
    import hashlib
    hsh = hashlib.md5((seed or "x").encode()).digest()
    c1 = (20 + hsh[0] % 60, 20 + hsh[1] % 50, 50 + hsh[2] % 80)
    c2 = (5, 5, 12)
    col = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        col.putpixel((0, y), tuple(int(c1[i] * (1 - t) + c2[i] * t) for i in range(3)))
    return col.resize((w, h))


def banner(*, backdrop: bytes | None = None, logo: bytes | None = None, title: str = "", poster: bytes | None = None,
           group_photo: bytes | None = None) -> bytes:
    """A JPEG banner. logo on the darkened backdrop; else a group photo (as is when it is already a logo banner, else
    fitted on the backdrop); else the title as text on the backdrop / poster / a gradient."""
    from PIL import Image, ImageDraw
    W, H = BANNER_W, BANNER_H
    base = None
    for raw in (backdrop, poster):
        if raw:
            try:
                base = _cover(_open(raw), W, H)
                break
            except Exception:  # noqa: BLE001 - a broken picture: the next one
                base = None
    if group_photo and not logo:
        try:
            gp = _open(group_photo).convert("RGB")
            if gp.width >= gp.height * 1.3:                       # already a wide banner: use it as it is
                return _jpeg(_cover(gp, W, H))
            canvas = _darken(base) if base is not None else gradient(W, H, title)
            r = min((H * 0.9) / gp.height, (W * 0.5) / gp.width)
            gp = gp.resize((max(1, int(gp.width * r)), max(1, int(gp.height * r))), Image.LANCZOS)
            canvas.paste(gp, ((W - gp.width) // 2, (H - gp.height) // 2))
            return _jpeg(canvas)
        except Exception:  # noqa: BLE001
            pass
    canvas = _darken(base) if base is not None else gradient(W, H, title)
    if logo:
        try:
            lg = _open(logo).convert("RGBA")
            r = min((W * 0.7) / lg.width, (H * 0.45) / lg.height)
            lg = lg.resize((max(1, int(lg.width * r)), max(1, int(lg.height * r))), Image.LANCZOS)
            canvas.paste(lg, ((W - lg.width) // 2, (H - lg.height) // 2), lg)
            return _jpeg(canvas)
        except Exception:  # noqa: BLE001
            pass
    d = ImageDraw.Draw(canvas)
    text = _rtl(title or "")
    size = 96
    while size > 28:
        f = _font(size)
        box = d.textbbox((0, 0), text, font=f)
        if box[2] - box[0] <= W * 0.86:
            break
        size -= 8
    f = _font(size)
    box = d.textbbox((0, 0), text, font=f)
    x, y = (W - (box[2] - box[0])) // 2 - box[0], (H - (box[3] - box[1])) // 2 - box[1]
    d.text((x + 3, y + 3), text, font=f, fill=(0, 0, 0))
    d.text((x, y), text, font=f, fill=(255, 255, 255))
    return _jpeg(canvas)


def _jpeg(im) -> bytes:
    b = io.BytesIO()
    im.convert("RGB").save(b, "JPEG", quality=86)
    return b.getvalue()


def card_bytes(title: str) -> bytes:
    """The plain gradient card (no poster, no backdrop) - the adult screens use it too."""
    return banner(title=title)


# ====================================================================== the chain of sources (h.1)
class Banners:
    """Picks the banner source of a title, builds it once, keeps it on disk and its Telegram file_id."""

    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.fail: dict[tuple, float] = {}
        self._sem = None

    def dir(self) -> str:
        if self.db.path == ":memory:":                     # (tests) a folder of its own, never shared
            if not getattr(self, "_tmp", ""):
                import tempfile
                self._tmp = tempfile.mkdtemp(prefix="banners-")
            return self._tmp
        d = os.path.join(os.path.dirname(os.path.abspath(self.db.path)), "banners")
        os.makedirs(d, exist_ok=True)
        return d

    def _path(self, mid: int, sig: str) -> str:
        return os.path.join(self.dir(), f"{int(mid)}_{sig}.jpg")

    def file_id(self, key: str) -> str:
        r = self.db.one("SELECT file_id FROM tg_file_ids WHERE key=?", (key,))
        return r["file_id"] if r else ""

    def keep_file_id(self, key: str, file_id: str) -> None:
        if key and file_id:
            self.db.x("INSERT OR REPLACE INTO tg_file_ids(key,file_id,at) VALUES(?,?,?)", (key, file_id, time.time()), mark_dirty=False)

    async def _get(self, path: str, size: str = "w1280") -> bytes | None:
        from .movies.tmdb import img
        if not path:
            return None
        url = path if path.startswith("http") else img(path, size)
        pool = getattr(self.hub, "images", None)
        if pool is not None:
            return await pool.fetch(url, keep_png=size == "logo")
        try:
            r = await self.hub.router.client.get(url, timeout=20)
            return r.content if getattr(r, "status_code", 0) == 200 else None
        except Exception:  # noqa: BLE001
            return None

    async def group_photo(self, mid: int, public: bool) -> bytes | None:
        """2. A picture in the title's source groups (newest first): same album, a reply, or a photo of the same
        sender right before / after the file with a caption that names the title."""
        if public:
            r = self.db.one("SELECT rflags FROM movies WHERE id=?", (mid,))
            if r and r["rflags"]:
                return None                                      # restricted: no group picture in a public target
        tgu = getattr(self.hub, "tguser", None)
        if tgu is None or not tgu.configured():
            return None
        m = self.db.one("SELECT title, title_en FROM movies WHERE id=?", (mid,))
        if not m:
            return None
        names = [n for n in (m["title"], m["title_en"]) if n]
        best, best_px = None, 0
        tries = 0                                               # at most 3 downloads a title (the account's limits)
        for s in self.db.q("SELECT chat_id, msg_id FROM movie_sources WHERE movie_id=? AND src='grp' ORDER BY ts DESC LIMIT 6", (mid,)):
            if tries >= 3:
                break
            if self.fail.get(("gp", s["chat_id"], s["msg_id"]), 0) > time.time():
                continue
            row = self.db.one("SELECT * FROM tg_messages WHERE chat_id=? AND msg_id=?", (s["chat_id"], s["msg_id"]))
            if not row:                                    # 2.41.0: a placed file keeps its album / reply links
                row = self.db.one("SELECT chat_id, msg_id, cap AS text, grouped AS grouped_id, reply AS reply_to, 0 AS sender_id, "
                                  "'video' AS kind FROM src_keep WHERE chat_id=? AND msg_id=?", (s["chat_id"], s["msg_id"]))
            if not row:
                continue
            cands = photo_candidates(self.db, dict(row), names)
            for c in cands[:2]:
                px = (c.get("width") or 0) * (c.get("height") or 0)
                if px <= best_px and best is not None:
                    continue
                tries += 1
                try:
                    data = await asyncio.wait_for(tgu.thumb(c["chat_id"], c["msg_id"]), timeout=20)
                except Exception:  # noqa: BLE001 - a timeout or a deleted message: the next source
                    data = None
                if data:
                    best, best_px = data, px or len(data)
                else:
                    self.fail[("gp", s["chat_id"], s["msg_id"])] = time.time() + 3600
            if best is not None and best_px > 600 * 600:
                break
        return best

    async def group_thumb(self, mid: int, public: bool) -> bytes | None:
        """3. The video's own thumbnail."""
        if public:
            r = self.db.one("SELECT rflags FROM movies WHERE id=?", (mid,))
            if r and r["rflags"]:
                return None
        mv = getattr(self.hub, "movies", None)
        if mv is None:
            return None
        try:
            return await asyncio.wait_for(mv.thumb(mid), timeout=25)
        except Exception:  # noqa: BLE001
            return None

    async def make(self, m: dict, public: bool = True) -> tuple[bytes | None, str]:
        """-> (JPEG bytes or None when the admin's own poster is locked, source). Kept on disk by a signature."""
        sig = f"{(m.get('logo') or '')}{m.get('backdrop') or ''}{m.get('poster') or ''}{int(public)}"
        import hashlib
        sig = hashlib.sha1(sig.encode()).hexdigest()[:10]
        path = self._path(m["id"], sig)
        if os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    r = self.db.one("SELECT banner_src FROM movies WHERE id=?", (m["id"],))
                    return f.read(), (r["banner_src"] if r else "") or "text"
            except OSError:
                pass
        backdrop = await self._get(m.get("backdrop") or "", "w1280") if m.get("backdrop") else None
        poster = None
        logo = await self._get(m.get("logo") or "", "w500") if m.get("logo") else None
        data, src = None, ""
        if logo:
            data, src = banner(backdrop=backdrop, logo=logo, title=m.get("title") or ""), "tmdb_logo"
        if data is None:
            gp = await self.group_photo(m["id"], public)
            if gp:
                data, src = banner(backdrop=backdrop, group_photo=gp, title=m.get("title") or ""), "group_photo"
        if data is None:
            th = await self.group_thumb(m["id"], public)
            if th:
                data, src = banner(backdrop=backdrop, group_photo=th, title=m.get("title") or ""), "group_thumb"
        if data is None:
            if not backdrop and m.get("poster"):
                poster = await self._get(m["poster"], "w500")
            data, src = banner(backdrop=backdrop, poster=poster, title=m.get("title") or ""), "text"
        try:
            with open(path, "wb") as f:
                f.write(data)
        except OSError:
            pass
        self.db.x("UPDATE movies SET banner_src=? WHERE id=?", (src, m["id"]), mark_dirty=False)
        return data, src

    def stats(self) -> dict:
        out = {k: 0 for k in SOURCES}
        for r in self.db.q("SELECT banner_src s, COUNT(*) n FROM movies WHERE banner_src!='' GROUP BY banner_src"):
            if r["s"] in out:
                out[r["s"]] = r["n"]
        return out


def photo_candidates(db, row: dict, names: list[str]) -> list[dict]:
    """Photos that belong to a file message: the same album (grouped_id), the message it replies to, and photos of the
    same sender within 3 messages before / after it whose caption names the title. Best (biggest) first."""
    from .movies.parse import norm
    chat, mid = row["chat_id"], row["msg_id"]
    out = []
    if row.get("grouped_id"):
        out += [dict(r) for r in db.q("SELECT * FROM tg_messages WHERE chat_id=? AND grouped_id=? AND kind='photo' AND msg_id!=?",
                                      (chat, row["grouped_id"], mid))]
    if row.get("reply_to"):
        r = db.one("SELECT * FROM tg_messages WHERE chat_id=? AND msg_id=? AND kind='photo'", (chat, row["reply_to"]))
        if r:
            out.append(dict(r))
    keys = [norm(n) for n in names if n and len(norm(n)) >= 2]
    for r in db.q("SELECT * FROM tg_messages WHERE chat_id=? AND msg_id BETWEEN ? AND ? AND kind='photo' AND msg_id!=? "
                  "ORDER BY ABS(msg_id-?)", (chat, mid - 3, mid + 3, mid, mid)):
        if row.get("sender_id") and r["sender_id"] and r["sender_id"] != row["sender_id"]:
            continue
        cap = norm(r["text"] or "")
        if keys and any(k in cap for k in keys):
            out.append(dict(r))
    seen, uniq = set(), []
    for c in out:
        if c["msg_id"] in seen:
            continue
        seen.add(c["msg_id"])
        uniq.append(c)
    uniq.sort(key=lambda c: -((c.get("width") or 0) * (c.get("height") or 0)))
    return uniq


def countries_table(db) -> dict:
    try:
        return json.loads(db.meta_get("tmdb:countries_he", "") or "{}")
    except ValueError:
        return {}


async def load_countries(hub) -> int:
    """TMDB's country names in Hebrew, kept (a week)."""
    db = hub.db
    try:
        at = float(db.meta_get("tmdb:countries_at", "0") or 0)
    except ValueError:
        at = 0
    if time.time() - at < 7 * 86400 and countries_table(db):
        return len(countries_table(db))
    t = hub.movies.tmdb() if getattr(hub, "movies", None) else None
    if t is None:
        return 0
    try:
        data = await t.get("/configuration/countries", language="he")
    except Exception:  # noqa: BLE001
        return 0
    table = {c["iso_3166_1"]: (c.get("native_name") if re.search(r"[֐-׿]", c.get("native_name") or "") else "")
             or c.get("english_name") or "" for c in (data or []) if c.get("iso_3166_1")}
    db.meta_set("tmdb:countries_he", json.dumps(table, ensure_ascii=False))
    db.meta_set("tmdb:countries_at", str(time.time()))
    return len(table)
