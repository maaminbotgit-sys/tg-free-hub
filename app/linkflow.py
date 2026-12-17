"""Links sent to the bot (2.31.0).

link_ask      any link sent in a private chat without a command gets "⬇️ להוריד?" [כן] [לא] [🔍 בדיקת איכויות].
link_probe    after "כן" the link is read without downloading, and only what it really has is offered: video
              qualities with an estimated size, audio only in the source's own formats and bit rates (plus one MP3
              conversion, marked as such), and the subtitle languages it has.
link_routing  by the kind of link: Spotify / Deezer / Apple Music -> the song from YouTube (music_links_youtube);
              a t.me group -> add it as a source and join; TMDB / IMDb -> open the title.
"""
from __future__ import annotations

import logging
import re
import secrets
import time

from . import features
from . import prefs as P
from .errors_he import friendly
from .media.common import MediaError
from .telegram import TGError

log = logging.getLogger("linkflow")

URL = re.compile(r"https?://[^\s<>\"']+", re.I)
TME_GROUP = re.compile(r"(?:https?://)?t\.me/(?:joinchat/|\+)[\w-]+|(?:https?://)?t\.me/(?:s/)?[A-Za-z][A-Za-z0-9_]{3,}/?$", re.I)
TME_POST = re.compile(r"t\.me/(?:c/)?[\w]+/\d+", re.I)
TMDB = re.compile(r"themoviedb\.org/(movie|tv)/(\d+)", re.I)
IMDB = re.compile(r"imdb\.com/(?:[a-z]{2}/)?title/(tt\d{5,10})", re.I)
TTL = 3600


def first_link(text: str) -> str:
    m = URL.search(text or "")
    return m.group(0).rstrip(").,!?;:»”'") if m else ""


def kind_of(url: str) -> str:
    from .music.resolve import parse as music_parse
    if music_parse(url):
        return "music"
    if TME_POST.search(url):
        return "tg_post"
    if re.search(r"(?:^|//)t\.me/", url, re.I) and TME_GROUP.search(url):
        return "tg_group"
    if TMDB.search(url) or IMDB.search(url):
        return "title"
    return "media"


def _b(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


class LinkFlow:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.items: dict[str, dict] = {}

    # ------------------------------------------------------------------ helpers
    def _keep(self, uid: int, url: str, **extra) -> str:
        now = time.time()
        for k in [k for k, v in self.items.items() if now - v["t"] > TTL]:
            self.items.pop(k, None)
        tok = secrets.token_urlsafe(6)
        self.items[tok] = {"uid": uid, "url": url, "t": now, **extra}
        return tok

    def _get(self, uid: int, tok: str) -> dict | None:
        it = self.items.get(tok)
        return it if it and it["uid"] == uid else None

    async def _show(self, chat: int, mid: int | None, text: str, rows: list) -> int | None:
        kb = {"inline_keyboard": rows}
        if mid:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text, reply_markup=kb,
                                       disable_web_page_preview=True)
                return mid
            except TGError as e:
                if "not modified" in e.description:
                    return mid
        r = await self.bot._send(chat, text, reply_markup=kb, disable_web_page_preview=True)
        return (r or {}).get("message_id") if isinstance(r, dict) else None

    # ------------------------------------------------------------------ a link arrived
    def wants(self, uid: int, text: str) -> bool:
        if not features.on("link_ask") or not text or text.startswith("/"):
            return False
        link = first_link(text)
        if not link:
            return False
        rest = text.replace(link, "").strip()
        return len(rest) <= 40                    # a link with a short note; a long message is a question for the AI

    async def ask(self, uid: int, chat: int, text: str) -> None:
        url = first_link(text)
        kind = kind_of(url)
        tok = self._keep(uid, url, kind=kind)
        q = {"music": "🎵 קישור לשיר. להוריד?", "tg_group": "👥 קישור לקבוצה בטלגרם. להמשיך?",
             "title": "🎬 קישור לכותר. לפתוח אותו?", "tg_post": "📨 קישור להודעה בטלגרם.",
             "media": "⬇️ להוריד?"}[kind]
        rows = [[_b("✅ כן", f"lk:y:{tok}"), _b("❌ לא", f"lk:n:{tok}")]]
        if kind in ("media", "music") and features.on("link_probe"):
            rows.append([_b("🔍 בדיקת איכויות", f"lk:q:{tok}")])
        if kind == "tg_post":
            rows = [[_b("👌 הבנתי", f"lk:n:{tok}")]]
            q += "\nאת ההודעה עצמה פותחים בטלגרם. כדי להוסיף את הקבוצה כמקור, שלחו קישור לקבוצה עצמה."
        await self.bot._send(chat, f"{q}\n{url[:200]}", reply_markup={"inline_keyboard": rows}, disable_web_page_preview=True)

    # ------------------------------------------------------------------ buttons
    async def on_callback(self, uid: int, chat: int, data: str, mid: int | None) -> str:
        p = data.split(":")
        act, tok = (p + ["", ""])[1:3]
        it = self._get(uid, tok)
        if not it:
            return "הבחירה כבר לא בתוקף. שלחו את הקישור שוב."
        if act == "n":
            self.items.pop(tok, None)
            if mid:
                await self.hub.cards.delete(chat, mid)
            return "בסדר"
        try:
            if act == "y":
                return await self._yes(uid, chat, tok, it, mid)
            if act == "q":
                return await self._report(uid, chat, tok, it, mid)
            if act in ("v", "a", "m"):
                return await self._start(uid, chat, tok, it, mid, act, p[3] if len(p) > 3 else "")
            if act == "t":
                return await self._music_track(uid, chat, tok, it, mid, int(p[3]) if len(p) > 3 and p[3].isdigit() else 0)
            if act == "g":
                return await self._group(uid, chat, tok, it, mid, p[3] if len(p) > 3 else "")
            if act == "s":
                it["subs"] = None if (len(p) < 4 or p[3] == "-") else {"lang": p[3], "mode": p[4] if len(p) > 4 else "file"}
                return await self._choices(uid, chat, tok, it, mid)
            if act == "l":                                   # 2.33.0: another subtitle language (kept for this user)
                pr = await self._probe(it)
                langs = self.sub_langs(pr)
                if langs:
                    cur = (it.get("subs") or {}).get("lang") or self.hub.db.meta_get(f"subs_lang:{uid}", "he") or "he"
                    nxt = langs[(langs.index(cur) + 1) % len(langs)] if cur in langs else langs[0]
                    it["subs"] = {"lang": nxt, "mode": (it.get("subs") or {}).get("mode") or "file"}
                    self.hub.db.meta_set(f"subs_lang:{uid}", nxt.split("-")[0][:5])
                return await self._choices(uid, chat, tok, it, mid)
        except MediaError as e:
            await self._show(chat, mid, "❌ " + friendly(str(e), "link"), [[_b("🔁 נסה שוב", f"lk:y:{tok}")]])
            return ""
        return ""

    async def _yes(self, uid: int, chat: int, tok: str, it: dict, mid: int | None) -> str:
        kind = it["kind"]
        if kind == "tg_group":
            return await self._group_ask(uid, chat, tok, it, mid)
        if kind == "title":
            return await self._title(uid, chat, it, mid)
        if kind == "music":
            return await self._music(uid, chat, tok, it, mid)
        if not features.on("link_probe"):                     # the old way: the quality buttons of /dl
            if mid:
                await self.hub.cards.delete(chat, mid)
            await self.bot.dl_ui.ask_or_start(uid, chat, it["url"])
            return ""
        return await self._choices(uid, chat, tok, it, mid)

    async def _probe(self, it: dict, mid_chat: tuple | None = None) -> dict:
        if "probe" not in it:
            from .media.probe import probe
            it["probe"] = await probe(it["url"])
        return it["probe"]

    async def _choices(self, uid: int, chat: int, tok: str, it: dict, mid: int | None) -> str:
        from .media.probe import audio_label, human, video_label
        mid = await self._show(chat, mid, "🔍 קורא את הקישור (בלי להוריד)…", [])
        try:
            pr = await self._probe(it)
        except MediaError as e:
            if not re.search(r"no module named .?yt_dlp|not installed|could not read the link", str(e), re.I):
                raise
            if mid:                                           # no way to read the link here: the usual quality buttons
                await self.hub.cards.delete(chat, mid)
            await self.bot.dl_ui.ask_or_start(uid, chat, it["url"])
            return ""
        if pr.get("live"):
            await self._show(chat, mid, "🔴 זה שידור חי. אפשר להוריד אותו רק אחרי שהוא מסתיים.", [])
            return ""
        if pr.get("direct"):
            if mid:
                await self.hub.cards.delete(chat, mid)
            await self.bot.dl_ui.start(uid, chat, it["url"])
            return "מתחיל"
        allowed = set(P.allowed_qualities(self.hub, uid))
        top = max((int(q) for q in allowed if q.isdigit()), default=720) if "best" not in allowed else 10**5
        rows, line = [], []
        for i, v in enumerate(pr["videos"][:8]):
            if v["height"] > top:
                continue
            line.append(_b(f"🎬 {video_label(v)} · {human(v['size'])}", f"lk:v:{tok}:{i}"))
            if len(line) == 2:
                rows.append(line)
                line = []
        if line:
            rows.append(line)
        for i, a in enumerate(pr["audios"][:4]):
            rows.append([_b(f"🎵 {audio_label(a)} (מקורי) · {human(a['size'])}", f"lk:a:{tok}:{i}")])
        if pr["audios"]:
            br = P.get(self.hub, uid)["bitrate"]
            rows.append([_b(f"🔄 המרה ל-MP3 {br} (לא משפרת איכות)", f"lk:m:{tok}")])
        lines = [f"⬇️ {pr['title'][:90]}"]
        if pr.get("duration"):
            d = pr["duration"]
            lines.append(f"⏱ {d // 3600}:{d % 3600 // 60:02d}:{d % 60:02d}" if d >= 3600 else f"⏱ {d // 60}:{d % 60:02d}")
        if pr["subs"] or pr["auto_subs"]:
            subs = ", ".join(pr["subs"][:12]) or "—"
            lines.append(f"💬 כתוביות: {subs}" + (f" · אוטומטיות: {len(pr['auto_subs'])} שפות" if pr["auto_subs"] else ""))
            if features.on("video_subs_dl") and pr["videos"]:
                if "subs" not in it:                      # the first look: the user's language (Hebrew) as a file
                    pref = self.hub.db.meta_get(f"subs_lang:{uid}", "he") or "he"
                    have = [x for x in self.sub_langs(pr) if x == pref or x.startswith(pref + "-")]
                    it["subs"] = {"lang": have[0], "mode": "file"} if have and pr["subs"] and have[0] in pr["subs"] else None
                sub = it.get("subs")
                cur = f"{sub['lang']} ({'מחוברות' if sub.get('mode') == 'embed' else 'קובץ'})" if sub else "בלי"
                row = [_b(f"💬 כתוביות: {cur} ⟲", f"lk:s:{tok}:{self._next_sub(uid, it, pr)}")]
                if len(self.sub_langs(pr)) > 1:
                    row.append(_b("🌐 שפה אחרת", f"lk:l:{tok}"))
                rows.append(row)
        if not rows:
            lines.append("לא מצאתי בקישור משהו להורדה.")
        lines.append("\nבחרו מה להוריד:")
        await self._show(chat, mid, "\n".join(lines), rows)
        return ""

    @staticmethod
    def sub_langs(pr: dict) -> list[str]:
        """The languages the link has, Hebrew first, then English, Arabic, Russian, then the rest (up to 12)."""
        have = list(dict.fromkeys((pr.get("subs") or []) + (pr.get("auto_subs") or [])))
        first = [x for k in ("he", "iw", "en", "ar", "ru") for x in have if x == k or x.startswith(k + "-")]
        return list(dict.fromkeys(first + have))[:12]

    def _next_sub(self, uid: int, it: dict, pr: dict) -> str:
        """The subtitle button cycles: none -> the user's language (file) -> embedded -> none."""
        langs = pr["subs"] or pr["auto_subs"]
        pref = self.hub.db.meta_get(f"subs_lang:{uid}", "he") or "he"
        lang = pref if pref in langs else (langs[0] if langs else "")
        cur = it.get("subs")
        if not lang:
            return "-"
        if not cur:
            return f"{lang}:file"
        if cur.get("mode") == "file":
            return f"{cur['lang']}:embed"
        return "-"

    async def _report(self, uid: int, chat: int, tok: str, it: dict, mid: int | None) -> str:
        from .media.probe import audio_label, human, video_label
        if it["kind"] == "music":
            await self._music(uid, chat, tok, it, mid, report=True)
            return ""
        pr = await self._probe(it)
        lines = [f"🔍 בדיקת איכויות · {pr['title'][:80]}", ""]
        if pr["videos"]:
            lines.append("🎬 וידאו:")
            for v in pr["videos"][:10]:
                lines.append(f"   {video_label(v)} · {v['vcodec'] or v['ext']} · {human(v['size'])}")
        if pr["audios"]:
            lines.append("🎵 שמע (כמו במקור):")
            for a in pr["audios"]:
                lines.append(f"   {audio_label(a)} · {a['ext']} · {human(a['size'])}")
        lines.append("💬 כתוביות: " + (", ".join(pr["subs"]) or "אין") +
                     (f" · אוטומטיות: {len(pr['auto_subs'])} שפות" if pr["auto_subs"] else ""))
        lines.append("\nהמרה של שמע לפורמט אחר לא משפרת את האיכות שלו.")
        await self._show(chat, mid, "\n".join(lines), [[_b("⬇️ לבחירת הורדה", f"lk:y:{tok}")]])
        return ""

    async def _start(self, uid: int, chat: int, tok: str, it: dict, mid: int | None, act: str, arg: str) -> str:
        pr = it.get("probe") or {}
        jobs = self.hub.jobs
        meta = it.get("meta")
        label_url = it.get("yt_url") or it["url"]
        kw: dict = {"card": mid, "meta": meta}
        if act == "v":
            v = (pr.get("videos") or [])[int(arg)] if arg.isdigit() and int(arg) < len(pr.get("videos") or []) else None
            if not v:
                return "האפשרות לא נמצאה"
            q = str(v["height"]) if str(v["height"]) in P.QUALITY_HE else None
            kw.update(quality=q, fmt_id=v["fmt"], subs=it.get("subs"),
                      label=f"{label_url} [{v['height']}p]")
            audio = False
        elif act == "a":
            a = (pr.get("audios") or [])[int(arg)] if arg.isdigit() and int(arg) < len(pr.get("audios") or []) else None
            if not a:
                return "האפשרות לא נמצאה"
            from .media.probe import audio_label
            kw.update(fmt_id=a["fmt"], label=f"{label_url} [{audio_label(a)}]")
            audio = True
        else:
            audio = True
            kw.update(fmt="mp3")
        self.items.pop(tok, None)
        try:
            jobs.start_download(uid, label_url, audio=audio, **{k: v for k, v in kw.items() if v is not None})
        except Exception as e:  # noqa: BLE001 - JobError / MediaError: said in Hebrew
            from .jobs import JobError
            if not isinstance(e, (JobError, MediaError)):
                raise
            await self.bot.home.error(uid, chat, friendly(str(e), "link"))
            return ""
        return "מתחיל"

    # ------------------------------------------------------------------ music links -> YouTube
    async def _music(self, uid: int, chat: int, tok: str, it: dict, mid: int | None, report: bool = False) -> str:
        from .music.resolve import ResolveError, parse, tracks_of
        if not features.on("music_links_youtube"):
            await self._show(chat, mid, "❌ " + friendly("[DRM]", "music link"), [])
            return ""
        mid = await self._show(chat, mid, "🎵 קורא את הקישור…", [])
        try:
            info = it.get("music") or await tracks_of(self.hub.music, parse(it["url"]))
        except ResolveError as e:
            await self._show(chat, mid, f"❌ {e}", [])
            return ""
        it["music"] = info
        tracks = info["tracks"]
        if len(tracks) == 1:
            return await self._music_track(uid, chat, tok, it, mid, 0, report=report)
        rows = [[_b(f"⬇️ {t['artist'][:20]} – {t['title'][:28]}".strip(" –"), f"lk:t:{tok}:{i}")] for i, t in enumerate(tracks[:12])]
        more = f"\n(מוצגים 12 מתוך {len(tracks)})" if len(tracks) > 12 else ""
        await self._show(chat, mid, f"💿 {info.get('title') or 'אלבום'} · {len(tracks)} שירים\nבחרו שיר להורדה:{more}", rows)
        return ""

    async def _music_track(self, uid: int, chat: int, tok: str, it: dict, mid: int | None, i: int, report: bool = False) -> str:
        from .music.resolve import ResolveError, youtube_for
        tracks = (it.get("music") or {}).get("tracks") or []
        if i >= len(tracks):
            return "השיר לא נמצא"
        t = tracks[i]
        mid = await self._show(chat, mid, f"🔎 מחפש ביוטיוב את «{t['title']}» באורך הנכון…", [])
        try:
            yt = await youtube_for(t)
        except (ResolveError, MediaError) as e:
            await self._show(chat, mid, "❌ " + friendly(str(e), "music link"), [])
            return ""
        url = f"https://www.youtube.com/watch?v={yt['id']}"
        tok2 = self._keep(uid, url, kind="media", yt_url=url,
                          meta={"title": t["title"], "artist": t["artist"], "album": t.get("album", ""),
                                "cover": t.get("cover", ""), "duration": t.get("duration", 0)})
        nit = self.items[tok2]
        pr = await self._probe(nit)
        pr["videos"] = []                                      # a song: audio only
        pr["subs"], pr["auto_subs"] = [], []
        pr["title"] = f"{t['artist']} – {t['title']}".strip(" –")
        if report:
            return await self._report(uid, chat, tok2, nit, mid)
        return await self._choices(uid, chat, tok2, nit, mid)

    # ------------------------------------------------------------------ t.me groups
    async def _group_ask(self, uid: int, chat: int, tok: str, it: dict, mid: int | None) -> str:
        if not self.hub.is_admin(uid):
            await self._show(chat, mid, "👥 זה קישור לקבוצה. רק מנהל הבוט יכול להוסיף קבוצות כמקור.", [])
            return ""
        if not self.hub.tguser.configured():
            await self._show(chat, mid, "👥 כדי להצטרף לקבוצה צריך לחבר את חשבון הטלגרם שלך (/login).", [])
            return ""
        rows = [[_b("🎬 להוסיף כמקור סרטים", f"lk:g:{tok}:mv")], [_b("🎵 להוסיף כמקור מוזיקה", f"lk:g:{tok}:mu")],
                [_b("👥 רק להצטרף", f"lk:g:{tok}:j"), _b("❌ ביטול", f"lk:n:{tok}")]]
        await self._show(chat, mid, f"👥 להצטרף לקבוצה ולהוסיף אותה כמקור?\n{it['url'][:120]}", rows)
        return ""

    async def _group(self, uid: int, chat: int, tok: str, it: dict, mid: int | None, what: str) -> str:
        from .jobs import JobError
        from .sources import SourcesError
        from .tguser.manager import TgUserError
        if not self.hub.is_admin(uid):
            return "רק מנהל יכול להוסיף מקורות"
        mid = await self._show(chat, mid, "👥 מצטרף לקבוצה…", [])
        try:
            cid, title = await self.hub.tguser.join(it["url"])
            text = f"✅ הצטרפתי לקבוצה «{title or cid}»."
            if what == "mv":
                r = await self.hub.sources.set_movies(uid, cid, True)
                text += "\n🎬 " + r.get("text", "")
            elif what == "mu":
                r = await self.hub.sources.set_music(uid, cid, True)
                text += "\n🎵 " + r.get("text", "")
        except (TgUserError, SourcesError, JobError) as e:
            text = "❌ " + friendly(str(e), "join")
        self.items.pop(tok, None)
        await self._show(chat, mid, text, [])
        return ""

    # ------------------------------------------------------------------ TMDB / IMDb
    async def _title(self, uid: int, chat: int, it: dict, mid: int | None) -> str:
        mv = self.hub.movies
        url = it["url"]
        tm, im = TMDB.search(url), IMDB.search(url)
        kind, tid = None, 0
        if tm:
            kind, tid = ("series" if tm.group(1).lower() == "tv" else "movie"), int(tm.group(2))
        elif im and mv.tmdb():
            try:
                d = await mv.tmdb().get(f"/find/{im.group(1)}", external_source="imdb_id", language="he-IL")
            except Exception:  # noqa: BLE001
                d = {}
            for k, kk in (("movie_results", "movie"), ("tv_results", "series")):
                if d.get(k):
                    kind, tid = kk, int(d[k][0]["id"])
                    break
        if tid:
            row = self.hub.db.one("SELECT id FROM movies WHERE tmdb_id=? AND type=? AND hidden=0 AND rvis(id)", (tid, kind))
            if row:
                if mid:
                    await self.hub.cards.delete(chat, mid)
                await self.bot.movie_callback(uid, chat, f"mv:{row['id']}", "")
                return ""
        await self._show(chat, mid, "🎬 הכותר הזה עוד לא במאגר." + (" אפשר לבקש אותו מ-🎬 הסרטים ← 🙋 בקשות." if tid else
                                                                    " (לא הצלחתי לזהות אותו)"), [])
        return ""
