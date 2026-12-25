"""2.35.0 identify_media (section 13): which movie is this picture or video from?

1. The user sends a picture or a short video -> "🔎 לבדוק איזה סרט זה?".
2. Yes -> a post: poster, name, year, cast, genres, overview. Not sure -> "אולי אחד מאלה" with a few options.
3. "לחפש במאגר?" -> every matching file, each with: the name in the catalog; the name written on the file (file name and
   caption); the name inside the file (the title in its metadata: only the first megabytes are read); season and
   episode; size and quality. Then: get the file, or ▶️ watch it.

The order of identification: the caption and the file name (and a video's own title tag) -> text in the picture (OCR,
tesseract) -> an AI model that understands pictures (the router) -> checked against TMDB.

No face database and no recognition by faces: the owner decided not to have it (section 13.3 and 19).
What a viewer may not see never shows (20.5-20.7): adult titles for nobody, Asian titles for the owner only, and the
catalog's results through the same restrict filter as everywhere else."""
from __future__ import annotations

import asyncio
import difflib
import html
import json
import logging
import os
import re
import secrets
import shutil
import time

from . import features
from .telegram import TGError

log = logging.getLogger("identify")

SCHEMA = """
CREATE TABLE IF NOT EXISTS src_meta(source_id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT '', at REAL NOT NULL);
"""
ASIA_LANGS = {"ko", "zh", "cn", "ja", "th", "vi", "id", "ms", "tl", "fil", "hi", "ta", "te", "ml", "kn", "bn", "mr", "pa",
              "ur", "my", "km", "lo", "mn", "ne", "si", "gu"}
MAX_VIDEO_S = 15 * 60          # a longer video is a movie for the library, not a clip to identify


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def norm(s: str) -> str:
    s = re.sub(r"[\u0591-\u05C7'\"׳״`:!?.,\-–—_()\[\]]+", " ", (s or "").lower())
    return re.sub(r"\s+", " ", s).strip()


def similar(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def ocr_lines(data: bytes) -> list[str]:
    """Text in a picture (tesseract, Hebrew + English). The longest few lines that look like a name."""
    exe = shutil.which("tesseract")
    if not exe or not data:
        return []
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
        f.write(data)
        path = f.name
    try:
        langs = "heb+eng"
        r = subprocess.run([exe, path, "stdout", "-l", langs, "--psm", "11"], capture_output=True, text=True, timeout=40)
        if r.returncode != 0 and "heb" in langs:
            r = subprocess.run([exe, path, "stdout", "-l", "eng", "--psm", "11"], capture_output=True, text=True, timeout=40)
        text = r.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return []
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    lines = []
    for ln in text.splitlines():
        ln = re.sub(r"[^\w\s'\-:&א-ת]", " ", ln).strip()
        ln = re.sub(r"\s+", " ", ln)
        words = [w for w in ln.split() if len(w) > 1]
        if len(words) >= 1 and len(ln) >= 3 and sum(c.isalpha() for c in ln) >= 3:
            lines.append(ln)
    lines.sort(key=lambda x: -len(x))
    return lines[:4]


class Identify:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.items: dict[str, dict] = {}

    # ------------------------------------------------------------------ 1. the question
    def wants(self, m: dict, uid: int) -> bool:
        if not features.on("identify_media") or (m.get("chat") or {}).get("type", "private") != "private":
            return False
        cap = (m.get("caption") or "").strip()
        if cap.startswith("/") or "⟦" in cap or m.get("forward_origin") or m.get("forward_from_chat"):
            return False                                     # commands, files the account bridged, forwards from channels
        if m.get("photo"):
            return True
        if self.hub.is_admin(uid):                           # an admin's video goes to the library, as before
            return False
        v = m.get("video") or m.get("animation") or ((m.get("document") or {}) if str((m.get("document") or {}).get("mime_type", "")).startswith("video/") else None)
        return bool(v) and 0 < int(v.get("duration") or 0) <= MAX_VIDEO_S

    def _keep(self, uid: int, it: dict) -> str:
        now = time.time()
        for k in [k for k, v in self.items.items() if now - v["at"] > 3600]:
            self.items.pop(k, None)
        tok = secrets.token_urlsafe(6)
        self.items[tok] = {**it, "uid": uid, "at": now}
        return tok

    async def offer(self, uid: int, chat: int, m: dict) -> bool:
        if not self.wants(m, uid):
            return False
        if m.get("photo"):
            it = {"kind": "photo", "file_id": m["photo"][-1]["file_id"], "caption": m.get("caption") or "", "name": ""}
        else:
            v = m.get("video") or m.get("animation") or m.get("document")
            th = v.get("thumbnail") or v.get("thumb") or {}
            it = {"kind": "video", "file_id": v.get("file_id"), "thumb": th.get("file_id", ""), "caption": m.get("caption") or "",
                  "name": v.get("file_name") or "", "chat": chat, "msg": m.get("message_id"), "size": int(v.get("file_size") or 0)}
        tok = self._keep(uid, it)
        await self.hub.tg.send_message(chat, "🔎 לבדוק איזה סרט זה?", reply_to_message_id=m.get("message_id"),
                                       reply_markup={"inline_keyboard": [[{"text": "✅ כן", "callback_data": f"idm:y:{tok}"},
                                                                          {"text": "❌ לא", "callback_data": f"idm:n:{tok}"}]]})
        return True

    # ------------------------------------------------------------------ 2. identifying
    async def guesses(self, it: dict) -> tuple[list[str], str]:
        """-> (names to look up, how they were found)."""
        from .movies import parse as P
        names: list[str] = []
        p = P.parse(it.get("name") or "", it.get("caption") or "")
        if p:
            names += [x for x in (p.get("title_he"), p.get("title_en"), p.get("title")) if x]
        if it["kind"] == "video":
            meta = await self.video_title(it)
            if meta:
                names.insert(0, meta)
        if names:
            return list(dict.fromkeys(names))[:4], "caption"
        img = await self.picture(it)
        if img:
            lines = await asyncio.to_thread(ocr_lines, img)
            if lines:
                return lines, "ocr"
            from .movies.search_web import poster_title
            t = await poster_title(self.hub, "image/jpeg", img)
            if t:
                return [t], "ai"
        return [], ""

    async def picture(self, it: dict) -> bytes:
        fid = it["file_id"] if it["kind"] == "photo" else it.get("thumb")
        if not fid:
            return b""
        try:
            return await self.hub.tg.download(fid)
        except Exception as e:  # noqa: BLE001
            log.info("identify picture: %s", e)
            return b""

    async def video_title(self, it: dict) -> str:
        """The title in a video's own metadata, from its first megabytes (read with the bot's own client)."""
        st = self.hub.s
        from .media import mtproto
        if not it.get("chat") or not mtproto.configured(st.tg_api_id, st.tg_api_hash):
            return ""
        try:
            c = await mtproto.client(st.tg_api_id, st.tg_api_hash, st.bot_token)
            msg = await mtproto.message_media(c, it["chat"], it["msg"])
            head = b"".join([b async for b in mtproto.iter_range(c, msg.media, 0, min(int(it.get("size") or 3 * 2**20), 3 * 2**20) - 1)])
            return await meta_title(head)
        except Exception as e:  # noqa: BLE001
            log.info("video title: %s", e)
            return ""

    async def candidates(self, names: list[str], uid: int) -> list[dict]:
        t = self.hub.movies.tmdb()
        if not t:
            return []
        owner = self.hub.restrict.is_owner(uid)
        seen, out = set(), []
        for q in names[:4]:
            year = 0
            my = re.search(r"\b(19[2-9]\d|20[0-4]\d)\b", q)
            if my:
                year = int(my.group(1))
                q = q.replace(my.group(1), " ").strip()
            try:
                r = await t.get("/search/multi", query=q[:80], language="he-IL", include_adult="false")
            except Exception as e:  # noqa: BLE001
                log.info("identify tmdb: %s", e)
                continue
            for x in (r.get("results") or [])[:8]:
                if x.get("media_type") not in ("movie", "tv") or x.get("adult"):
                    continue                                          # 20.5: nothing adult, for anyone
                if not owner and (x.get("original_language") or "").lower() in ASIA_LANGS:
                    continue                                          # 20.7: Asian titles for the owner only
                key = (x["media_type"], x["id"])
                if key in seen:
                    continue
                seen.add(key)
                names_x = [x.get("title") or x.get("name") or "", x.get("original_title") or x.get("original_name") or ""]
                date = x.get("release_date") or x.get("first_air_date") or ""
                y = int(date[:4]) if date[:4].isdigit() else 0
                sim = max(similar(q, n) for n in names_x if n) if any(names_x) else 0
                score = sim + (0.15 if year and y == year else 0) + min(float(x.get("popularity") or 0), 200) / 2000
                out.append({"tmdb": x["id"], "type": "series" if x["media_type"] == "tv" else "movie", "title": names_x[0],
                            "orig": names_x[1], "year": y, "overview": x.get("overview") or "", "poster": x.get("poster_path") or "",
                            "genres": x.get("genre_ids") or [], "rating": float(x.get("vote_average") or 0), "score": round(score, 3),
                            "sim": round(sim, 3)})
        out.sort(key=lambda c: -c["score"])
        return out[:6]

    @staticmethod
    def sure(cands: list[dict]) -> bool:
        if not cands:
            return False
        a = cands[0]
        return a["sim"] >= 0.82 and (len(cands) == 1 or a["score"] - cands[1]["score"] >= 0.12)

    # ------------------------------------------------------------------ 3. the post and the search
    async def cast(self, c: dict) -> list[str]:
        t = self.hub.movies.tmdb()
        if not t:
            return []
        try:
            r = await t.get(f"/{'tv' if c['type'] == 'series' else 'movie'}/{c['tmdb']}/credits", language="he-IL")
            return [p.get("name", "") for p in (r.get("cast") or [])[:5]]
        except Exception:  # noqa: BLE001
            return []

    async def post(self, chat: int, uid: int, c: dict, tok: str) -> None:
        from .movies import genres as G
        from .movies.tmdb import img
        cast = await self.cast(c)
        gs = [G.name(g) for gid in c["genres"] for g in G.TV_MAP.get(gid, (gid,)) if G.name(g) and g != G.ADULT_ID]
        lines = [f"{'📺' if c['type'] == 'series' else '🎬'} <b>{esc(c['title'])}</b>" + (f" ({c['year']})" if c["year"] else "")]
        if c["orig"] and c["orig"] != c["title"]:
            lines.append(esc(c["orig"]))
        meta = " · ".join(x for x in ((f"⭐ {c['rating']:.1f}" if c["rating"] else ""), ", ".join(dict.fromkeys(gs[:4]))) if x)
        if meta:
            lines.append(meta)
        if cast:
            lines.append("🎭 " + esc(", ".join(cast)))
        if c["overview"]:
            lines += ["", esc(c["overview"][:600])]
        lines += ["", "לחפש במאגר?"]
        kb = {"inline_keyboard": [[{"text": "🔎 לחפש במאגר", "callback_data": f"idm:s:{tok}:{c['type'][0]}{c['tmdb']}"},
                                   {"text": "❌ לא", "callback_data": f"idm:n:{tok}"}]]}
        text = "\n".join(lines)[:1000]
        if c["poster"]:
            try:
                await self.hub.tg.call("sendPhoto", chat_id=chat, photo=img(c["poster"], "w500"), caption=text, parse_mode="HTML",
                                       reply_markup=kb)
                return
            except TGError as e:
                log.info("identify poster: %s", e)
        await self.hub.tg.send_message(chat, text, parse_mode="HTML", reply_markup=kb)

    def results(self, uid: int, kind: str, tmdb_id: int, title: str = "") -> list[dict]:
        rs = self.hub.restrict
        rows = self.db.q("SELECT id FROM movies WHERE tmdb_id=? AND type=? AND hidden=0", (tmdb_id, kind))
        mids = [r["id"] for r in rows if rs.visible(r["id"], uid)]
        if not mids and title:
            found = self.hub.movies.search(title, 3)
            mids = [f["id"] for f in found if rs.visible(f["id"], uid)][:2]
        out = []
        for mid in mids:
            m = self.db.one("SELECT title, year FROM movies WHERE id=?", (mid,))
            for s in self.db.q("SELECT s.*, COALESCE(t.text, k.cap, '') cap FROM movie_sources s LEFT JOIN tg_messages t ON t.chat_id=s.chat_id "
                               "AND t.msg_id=s.msg_id LEFT JOIN src_keep k ON k.chat_id=s.chat_id AND k.msg_id=s.msg_id WHERE s.movie_id=? ORDER BY s.season, s.episode, s.size DESC LIMIT 12", (mid,)):
                meta = self.db.one("SELECT title FROM src_meta WHERE source_id=?", (s["id"],))
                out.append({"source_id": s["id"], "movie_id": mid, "catalog": m["title"] + (f" ({m['year']})" if m["year"] else ""),
                            "file": s["name"], "caption": (s["cap"] or "").strip().splitlines()[0][:80] if s["cap"] else "",
                            "meta": meta["title"] if meta else None, "season": s["season"], "episode": s["episode"],
                            "size": s["size"], "quality": s["quality"]})
        return out[:12]

    async def fill_meta(self, results: list[dict], limit: int = 4) -> None:
        """The name inside the file: read once per file (the first megabytes), with the bot's client or the account."""
        st = self.hub.streamer
        for r in [x for x in results if x["meta"] is None][:limit]:
            title = ""
            try:
                c, msg, size, _name = await asyncio.wait_for(st.locate(r["source_id"]), 20)
                from .media import mtproto
                head = b"".join([b async for b in mtproto.iter_range(c, msg.media, 0, min(size, 3 * 2**20) - 1)])
                title = await meta_title(head)
            except Exception as e:  # noqa: BLE001 - not readable now: shown without it
                log.info("file meta %s: %s", r["source_id"], e)
                continue
            self.db.x("INSERT OR REPLACE INTO src_meta(source_id,title,at) VALUES(?,?,?)", (r["source_id"], title[:200], time.time()),
                      mark_dirty=False)
            r["meta"] = title

    async def show_results(self, chat: int, uid: int, kind: str, tmdb_id: int, title: str) -> None:
        res = await asyncio.to_thread(self.results, uid, kind, tmdb_id, title)
        if not res:
            kb = None
            if features.on("movie_requests"):
                kb = {"inline_keyboard": [[{"text": "🙋 לבקש את הכותר", "callback_data": f"idm:r:{kind[0]}{tmdb_id}"}]]}
                self.items[f"r{kind[0]}{tmdb_id}"] = {"title": title, "at": time.time(), "uid": uid}
            await self.hub.tg.send_message(chat, f"🔎 «{title}» עוד לא במאגר.", **({"reply_markup": kb} if kb else {}))
            return
        await self.fill_meta(res)
        from .movies.catalog import _hsize
        lines, rows = [f"🔎 נמצאו {len(res)} קבצים:"], []
        for i, r in enumerate(res, 1):
            se = f"עונה {r['season']} פרק {r['episode']}" if r["episode"] else ""
            bits = " · ".join(x for x in (se, _hsize(r["size"]) if r["size"] else "", r["quality"]) if x)
            lines.append(f"\n<b>{i}. {esc(r['catalog'])}</b>")
            lines.append(f"📄 {esc(r['file'])}" + (f"\n💬 {esc(r['caption'])}" if r["caption"] else ""))
            if r["meta"]:
                lines.append(f"🏷 בתוך הקובץ: {esc(r['meta'])}")
            if bits:
                lines.append(bits)
            row = [{"text": f"📥 {i}", "callback_data": f"mvs:{r['source_id']}"}]
            if features.on("stream_api") and self.hub.s.public_url:
                row.append({"text": f"▶️ {i}", "web_app": {"url": f"{self.hub.s.public_url}/movies.html#play={r['source_id']}"}})
            rows.append(row)
        await self.hub.tg.send_message(chat, "\n".join(lines)[:4000], parse_mode="HTML", reply_markup={"inline_keyboard": rows[:12]})

    # ------------------------------------------------------------------ callbacks (idm:...)
    async def on_callback(self, uid: int, chat: int, data: str, cb_id: str) -> None:
        tg = self.hub.tg
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        tok = p[2] if len(p) > 2 else ""
        if act == "r":                                               # a title that isn't in the catalog: a request
            it = self.items.get(f"r{tok}")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            if not it:
                return await tg.send_message(chat, "הבקשה פגה. שלחו את התמונה שוב.")
            try:
                r = self.hub.movies.personal.request(uid, it["title"])
                return await tg.send_message(chat, "✅ כבר במאגר." if r.get("exists") else "✅ הבקשה נשלחה למנהלים.")
            except ValueError as e:
                return await tg.send_message(chat, f"❌ {e}")
        it = self.items.get(tok)
        if not it or it["uid"] != uid:
            return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="הבקשה פגה. שלחו את התמונה שוב.")
        if act == "n":
            self.items.pop(tok, None)
            return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="בסדר.")
        if act == "y":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔎 בודק…")
            try:
                await tg.call("sendChatAction", chat_id=chat, action="typing")
            except TGError:
                pass
            names, how = await self.guesses(it)
            cands = await self.candidates(names, uid) if names else []
            it["cands"] = cands
            if not cands:
                return await tg.send_message(chat, "🤔 לא הצלחתי לזהות את הסרט. אפשר לנסות תמונה ברורה יותר, עם השם או הפוסטר.")
            if self.sure(cands):
                return await self.post(chat, uid, cands[0], tok)
            kb = [[{"text": f"{c['title']}" + (f" ({c['year']})" if c["year"] else ""), "callback_data": f"idm:p:{tok}:{i}"}]
                  for i, c in enumerate(cands[:4])]
            return await tg.send_message(chat, "🤔 אולי אחד מאלה:", reply_markup={"inline_keyboard": kb})
        if act == "p" and len(p) > 3:
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            i = int(p[3]) if p[3].isdigit() else 0
            cands = it.get("cands") or []
            if i < len(cands):
                return await self.post(chat, uid, cands[i], tok)
            return
        if act == "s" and len(p) > 3:
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔎 מחפש במאגר…")
            kind = "series" if p[3][:1] == "s" else "movie"
            tid = int(p[3][1:]) if p[3][1:].isdigit() else 0
            c = next((x for x in it.get("cands") or [] if x["tmdb"] == tid), None)
            return await self.show_results(chat, uid, kind, tid, c["title"] if c else "")
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)

    # ------------------------------------------------------------------ the app (a picture from the search screen)
    async def from_picture(self, uid: int, data: bytes, mime: str = "image/jpeg") -> dict:
        lines = await asyncio.to_thread(ocr_lines, data)
        names, how = (lines, "ocr") if lines else ([], "")
        if not names:
            from .movies.search_web import poster_title
            t = await poster_title(self.hub, mime, data)
            names, how = ([t], "ai") if t else ([], "")
        cands = await self.candidates(names, uid) if names else []
        best = cands[0] if self.sure(cands) else None
        res = await asyncio.to_thread(self.results, uid, best["type"], best["tmdb"], best["title"]) if best else []
        return {"best": best, "maybe": [] if best else cands[:4], "how": how, "results": res}


async def meta_title(head: bytes) -> str:
    """The title tag of a video, from its first bytes (ffprobe from stdin)."""
    try:
        proc = await asyncio.create_subprocess_exec("ffprobe", "-v", "error", "-show_entries", "format_tags=title", "-of", "json",
                                                    "-i", "pipe:0", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(head), 30)
        d = json.loads(out.decode() or "{}")
    except (OSError, asyncio.TimeoutError, ValueError):
        return ""
    return ((d.get("format") or {}).get("tags") or {}).get("title", "").strip()[:200]
