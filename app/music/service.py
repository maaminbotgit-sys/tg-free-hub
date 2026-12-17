"""Music: a library that builds itself.

* Names, covers, charts and playlists come from Deezer's public catalog (no key).
* The first time anyone plays a song, the bot finds it on YouTube (matched by length), downloads the original audio
  once, writes the name/artist/cover into it and uploads it to the bot's private storage channel on Telegram.
  From then on it plays at once, for everybody. Nothing stays on the server's disk.
* The same song is never stored twice: before downloading, the library is checked by catalog id, by YouTube video
  and by artist + name + length.
* Nothing reaches the phone unless the user presses "download" (the player streams without saving)."""
import asyncio
import hashlib
import hmac
import io
import json
import logging
import os
import re
import shutil
import time
import uuid

from .. import tmpclean
from ..media.common import MediaError
from ..telegram import TGError
from . import links, match, youtube
from .deezer import Deezer, DeezerError
from .lyrics import Lyrics

log = logging.getLogger("music")
STORE_META = "music_store"
GROUPS_META = "music_groups"                 # groups whose songs join the library (scanned with the admin's account)
BRIDGE_TAG = re.compile(r"⟦mu:(\d+)⟧")
NAME_SPLIT = re.compile(r"^\s*(.+?)\s+[-–—]\s+(.+?)\s*$")
AUDIO_EXT = re.compile(r"\.(mp3|m4a|aac|ogg|opus|flac|wav|wma)$", re.I)


def song_from_file(title: str, performer: str, duration: int, name: str = "") -> dict | None:
    """A song file (from a group or the storage channel) -> {title, artist, duration}, or None when it does not look
    like a song: no length, longer than 15 minutes, a recording / lesson / podcast, or no song and artist names."""
    duration = int(duration or 0)
    if duration <= 0 or duration > match.MAX_SONG_SECONDS:
        return None
    title, artist = (title or "").strip(), (performer or "").strip()
    if not (title and artist):                        # "Artist - Song.mp3"
        base = AUDIO_EXT.sub("", (name or "").strip()).replace("_", " ")
        m = NAME_SPLIT.match(base)
        if not m:
            return None
        artist, title = (artist or m.group(1)), (title or m.group(2))
    if re.match(r"^(track|audio|voice|rec|הקלטה|קובץ)[\s_-]*\d*$", title, re.I):
        return None
    for text in (title, name or ""):
        if match.SPEECH.search(text):
            return None
    return {"title": title[:200], "artist": artist[:200], "duration": duration}
SIG_TTL = 6 * 3600
MAX_SONG_MB = 45                     # longer audio (a 3-hour mix) is not a song
URL_TTL = 50 * 60                    # Telegram download links live about an hour
RECENT_KEEP = 100


class MusicError(Exception):
    pass


def human_size(n: int) -> str:
    return f"{n / 2**20:.1f}MB" if n >= 2**20 else f"{max(n, 0) // 1024}KB"


class Music:
    def __init__(self, hub, http=None):
        self.hub = hub
        self.db = hub.db
        self._http = http
        self.dz = Deezer(http)
        self._fetching: dict[int, asyncio.Task] = {}
        self._sem = asyncio.Semaphore(1)        # one YouTube download at a time: light on the server
        self.convert_sem = asyncio.Semaphore(2)
        self._urls: dict[str, tuple[float, str, int]] = {}
        self.tasks: dict[str, dict] = {}        # imports from links, followed by the app
        self.lyrics = Lyrics(self.db, lambda: self.http)
        self._bridges: dict[int, asyncio.Future] = {}
        from .extras import MusicExtras
        self.x = MusicExtras(self)             # wave 5: playlists, discovery, tags, admin tools
        from .accuracy import MusicAccuracy
        self.acc = MusicAccuracy(self)         # 2.32.0: Deezer verification, recordings, sets, the review queue

    @property
    def http(self):
        if self._http is None:
            self._http = getattr(self.hub.tg, "client", None)
            self.dz._http = self._http
        return self._http

    # ================================================================== storage channel
    def store(self) -> dict | None:
        try:
            st = json.loads(self.db.meta_get(STORE_META, "") or "null")
        except ValueError:
            return None
        return st if st and st.get("id") else None

    def set_store(self, chat_id: int, title: str) -> None:
        self.db.meta_set(STORE_META, json.dumps({"id": int(chat_id), "title": title[:80], "at": time.time()}))
        self.db.x("DELETE FROM files WHERE chat_id=?", (int(chat_id),))     # the storage channel is not a file library

    def is_store(self, chat_id) -> bool:
        st = self.store()
        return bool(st) and st["id"] == chat_id

    def clear_store(self) -> None:
        self.db.x("DELETE FROM meta WHERE k=?", (STORE_META,), mark_dirty=False)

    # ================================================================== own songs
    def _ready_from(self, t: dict, file: dict, chat_id: int, message_id: int, src: str) -> tuple[str, int]:
        """A song file that is already on Telegram -> a ready row (or the row it duplicates).
        Returns ("added" | "same" | "filled", track id)."""
        fu = file.get("file_unique_id") or ""
        if fu:
            r = self.db.one("SELECT id FROM music_tracks WHERE file_unique_id=? LIMIT 1", (fu,))
            if r:
                return "same", r["id"]
        same = self._same(t)
        cols = (file.get("file_id") or "", fu, chat_id, message_id, int(file.get("file_size") or 0),
                (file.get("mime_type") or "")[:60], os.path.splitext(file.get("file_name") or "")[1].lstrip(".")[:8] or "m4a")
        if same and same["status"] == "ready":
            return "same", same["id"]
        if same:                                      # known by name (a search, an import): now it has a file
            self.db.x("UPDATE music_tracks SET status='ready', error='', file_id=?, file_unique_id=?, chat_id=?, message_id=?, "
                      "size=?, mime=?, ext=?, ready_at=? WHERE id=?", (*cols, time.time(), same["id"]))
            return "filled", same["id"]
        tid = self._insert({**t, "deezer_id": None})
        self.db.x("UPDATE music_tracks SET status='ready', file_id=?, file_unique_id=?, chat_id=?, message_id=?, size=?, "
                  "mime=?, ext=?, ready_at=?, src=? WHERE id=?", (*cols, time.time(), src, tid))
        return "added", tid

    async def on_store_post(self, post: dict) -> bool:
        """A song the admin posted or forwarded to the storage channel joins the library (only real songs: a file
        with a song name and an artist, up to 15 minutes; voice messages and recordings are skipped)."""
        a = post.get("audio")
        if not a:
            return False
        t = song_from_file(a.get("title", ""), a.get("performer", ""), a.get("duration", 0), a.get("file_name", ""))
        if not t:
            return False
        how, tid = self._ready_from(t, a, post["chat"]["id"], post["message_id"], "store")
        if how == "added":
            asyncio.create_task(self._add_cover(tid))
        return how != "same"

    async def _add_cover(self, tid: int) -> None:
        """A song without a cover: the catalog's cover, when the catalog knows the same song."""
        try:
            r = self.row(tid)
            if r["cover"]:
                return
            d = await self.dz.find(r["artist"], r["title"], r["duration"])
            if d and match.same_song(dict(r), d, tolerance=6):
                self.db.x("UPDATE music_tracks SET cover=?, album=CASE WHEN album='' THEN ? ELSE album END, "
                          "deezer_id=CASE WHEN deezer_id IS NULL AND NOT EXISTS(SELECT 1 FROM music_tracks WHERE deezer_id=?) "
                          "THEN ? ELSE deezer_id END WHERE id=?",
                          (d.get("cover", ""), d.get("album", ""), d["deezer_id"], d["deezer_id"], tid))
        except Exception as e:  # noqa: BLE001 - a song without a cover still plays
            log.info("cover for %s: %s", tid, e)

    def music_groups(self) -> list[int]:
        try:
            return [int(x) for x in json.loads(self.db.meta_get(GROUPS_META, "[]") or "[]")]
        except (ValueError, TypeError):
            return []

    def set_music_group(self, chat_id: int, on: bool = True) -> None:
        cur = set(self.music_groups())
        cur = cur | {int(chat_id)} if on else cur - {int(chat_id)}
        self.db.meta_set(GROUPS_META, json.dumps(sorted(cur)))

    async def import_group(self, chat_id: int, progress=None) -> dict:
        """Songs of a group (read with the admin's account): every new real song joins the library. Nothing is
        downloaded now: a song is brought from the group to the storage channel the first time someone plays it."""
        tgu = self.hub.tguser
        found = await tgu.scan_music(chat_id, progress=progress)
        added = same = skipped = 0
        if self.acc.enabled():                                   # 2.32.0 music_accuracy
            sets = review = 0
            for i, f in enumerate(found, 1):
                what, _tid = await self.acc.take(chat_id, f)
                added += what == "added"
                same += what == "same"
                skipped += what == "skipped"
                sets += what == "set"
                review += what == "review"
                if progress and i % 50 == 0:
                    progress(f"בודק מול דיזר ומוסיף: {i:,}/{len(found):,}")
            self.set_music_group(chat_id, True)
            if added:
                asyncio.create_task(self._covers_for_new())
            return {"found": len(found), "added": added, "same": same, "skipped": skipped, "sets": sets, "review": review}
        for i, f in enumerate(found, 1):
            t = song_from_file(f.get("title", ""), f.get("performer", ""), f.get("duration", 0), f.get("name", ""))
            if not t:
                skipped += 1
                continue
            src = f"grp:{chat_id}:{f['msg_id']}"
            if self.db.one("SELECT 1 FROM music_tracks WHERE src=?", (src,)) or self._same(t):
                same += 1
                continue
            tid = self._insert({**t, "deezer_id": None})
            self.db.x("UPDATE music_tracks SET src=?, size=? WHERE id=?", (src, int(f.get("size") or 0), tid))
            added += 1
            if progress and i % 50 == 0:
                progress(f"מוסיף לספרייה: {i:,}/{len(found):,}")
        self.set_music_group(chat_id, True)
        if added:
            asyncio.create_task(self._covers_for_new())
        return {"found": len(found), "added": added, "same": same, "skipped": skipped}

    async def _covers_for_new(self, limit: int = 400) -> None:
        for r in self.db.q("SELECT id FROM music_tracks WHERE cover='' AND src!='' ORDER BY id DESC LIMIT ?", (limit,)):
            await self._add_cover(r["id"])

    async def _from_group(self, r) -> None:
        """Brings a group song to the storage channel through the admin's account (by reference: nothing is
        downloaded to the server). The bot receives it with a tag and keeps it."""
        _, chat_id, msg_id = r["src"].split(":")
        tgu = self.hub.tguser
        fut = asyncio.get_running_loop().create_future()
        self._bridges[r["id"]] = fut
        try:
            own = await tgu.bridge(int(chat_id), int(msg_id), f"⟦mu:{r['id']}⟧")
            await asyncio.wait_for(fut, 120)
            if own:
                asyncio.create_task(tgu.hide_own(own))
        except asyncio.TimeoutError:
            self._fail(r["id"], "השיר לא הגיע מהקבוצה בזמן. נסו שוב בעוד דקה.")
        except Exception as e:  # noqa: BLE001 - TgUserError and friends: shown on the song
            self._fail(r["id"], str(e)[:200] or "לא הצלחתי להביא את השיר מהקבוצה.")
        finally:
            self._bridges.pop(r["id"], None)

    async def on_bridge(self, m: dict) -> bool:
        """The admin's account just sent a group song to the bot: keep it in the storage channel."""
        t = BRIDGE_TAG.search(m.get("caption") or "")
        a = m.get("audio") or m.get("document")
        if not t or not a:
            return False
        tid = int(t.group(1))
        fut = self._bridges.get(tid)
        st = self.store()
        try:
            r = self.row(tid)
            res = await self.hub.tg.call("sendAudio", chat_id=st["id"], audio=a["file_id"], title=r["title"][:60],
                                         performer=r["artist"][:60], disable_notification=True) if st else None
            keep = (res or {}).get("audio") or a
            self.db.x("UPDATE music_tracks SET status='ready', error='', file_id=?, file_unique_id=?, chat_id=?, "
                      "message_id=?, size=?, mime=?, ext=?, ready_at=? WHERE id=?",
                      (keep.get("file_id", a["file_id"]), keep.get("file_unique_id", a.get("file_unique_id", "")),
                       (res or {}).get("chat", {}).get("id", m["chat"]["id"]), (res or {}).get("message_id", m["message_id"]),
                       int(keep.get("file_size") or a.get("file_size") or 0), (keep.get("mime_type") or "")[:60],
                       os.path.splitext(a.get("file_name") or "")[1].lstrip(".")[:8] or "mp3", time.time(), tid))
            if fut and not fut.done():
                fut.set_result(True)
        except (TGError, MusicError) as e:
            if fut and not fut.done():
                fut.set_exception(MusicError(f"שמירת השיר במחסן נכשלה: {e}"))
        return True

    # ================================================================== who may bring new songs from YouTube
    @staticmethod
    def today() -> str:
        from .. import features
        return features.today()                              # bug_music_quota_reset: the day starts at midnight in Israel

    def used_today(self, uid: int) -> int:
        r = self.db.one("SELECT fetches FROM music_usage WHERE user_id=? AND day=?", (uid, self.today()))
        return int(r["fetches"]) if r else 0

    def _count(self, uid: int) -> None:
        self.db.x("INSERT INTO music_usage(user_id,day,fetches) VALUES(?,?,1) ON CONFLICT(user_id,day) "
                  "DO UPDATE SET fetches=fetches+1", (uid, self.today()), mark_dirty=False)
        self.db.x("DELETE FROM music_usage WHERE day<?", (time.strftime("%Y-%m-%d", time.localtime(time.time() - 8 * 86400)),),
                  mark_dirty=False)

    def access(self, uid: int) -> dict:
        s = self.hub.s
        admin = self.hub.is_admin(uid)
        mode = getattr(s, "music_youtube", "all")
        quota = 0 if admin else int(getattr(s, "music_daily_quota", 20) or 0)
        cm = getattr(self.hub, "community", None)
        if quota and cm:
            quota += cm.quota_bonus(uid)                     # trial_period / referral_rewards
        adm = getattr(self.hub, "admin", None)
        own = adm.quota_override(uid, "songs") if adm and not admin else None
        if own is not None:                                  # personal_quota (0 = no limit)
            quota = own
        allowed = mode == "all" or (mode == "admins" and admin)
        used = self.used_today(uid)
        return {"youtube": allowed, "mode": mode, "quota": quota, "used": used,
                "left": None if not quota else max(quota - used, 0), "store": bool(self.store()), "admin": admin}

    def _check_fetch(self, uid: int) -> None:
        a = self.access(uid)
        if not a["store"]:
            raise MusicError("עוד לא הוגדר ערוץ מחסן לשירים. צרו ערוץ פרטי בטלגרם, הוסיפו אליו את הבוט כמנהל, "
                             "ואשאל אתכם אם להשתמש בו." if a["admin"] else "המוזיקה עוד לא הוגדרה אצל המנהל.")
        if not a["youtube"]:
            raise MusicError("השיר עוד לא בספרייה, והבאת שירים חדשים כבויה כרגע."
                             if a["mode"] == "off" else "השיר עוד לא בספרייה, ורק מנהלים יכולים להוסיף שירים חדשים.")
        if a["left"] == 0:
            raise MusicError(f"הגעת למכסה של {a['quota']} שירים חדשים היום. שירים שכבר בספרייה ממשיכים לעבוד; "
                             "המכסה מתחדשת מחר.")

    # ================================================================== rows
    def row(self, tid: int):
        r = self.db.one("SELECT * FROM music_tracks WHERE id=?", (int(tid),))
        if not r:
            raise MusicError("השיר לא נמצא.")
        return r

    def _insert(self, t: dict) -> int:
        return self.db.x(
            "INSERT INTO music_tracks(deezer_id,yt_id,title,artist,album,duration,cover,key,status,added) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (t.get("deezer_id"), t.get("yt_id") or "", (t.get("title") or "")[:200], (t.get("artist") or "")[:200],
             (t.get("album") or "")[:200], int(t.get("duration") or 0), t.get("cover") or "",
             match.key(t.get("artist", ""), t.get("title", "")), "new", time.time()))

    def _same(self, t: dict, ready_only: bool = False):
        k = match.key(t.get("artist", ""), t.get("title", ""))
        for r in self.db.q("SELECT * FROM music_tracks WHERE key=?" + (" AND status='ready'" if ready_only else "")
                           + " ORDER BY status='ready' DESC, id", (k,)):
            if match.same_song(dict(r), t):
                return r
        return None

    def upsert_deezer(self, t: dict):
        r = self.db.one("SELECT * FROM music_tracks WHERE deezer_id=?", (int(t["deezer_id"]),))
        if r:
            if not r["cover"] and t.get("cover"):
                self.db.x("UPDATE music_tracks SET cover=? WHERE id=?", (t["cover"], r["id"]))
            return self.row(r["id"])
        same = self._same(t)
        if same and same["deezer_id"] is None:          # known by name (import / YouTube): now it has a catalog id
            self.db.x("UPDATE music_tracks SET deezer_id=?, title=?, artist=?, album=?, cover=CASE WHEN cover='' THEN ? "
                      "ELSE cover END WHERE id=?", (int(t["deezer_id"]), t["title"], t["artist"], t.get("album", ""),
                                                    t.get("cover", ""), same["id"]))
            return self.row(same["id"])
        return self.row(self._insert(t))

    def upsert_text(self, t: dict):
        same = self._same(t)
        if same:
            return same
        return self.row(self._insert({**t, "deezer_id": None}))

    def upsert_youtube(self, info: dict):
        r = self.db.one("SELECT * FROM music_tracks WHERE yt_id=? ORDER BY status='ready' DESC LIMIT 1", (info["id"],))
        if r:
            return r
        title, artist = info.get("title", ""), info.get("artist", "")
        m = re.match(r"^\s*(.+?)\s+[-–]\s+(.+)$", title)
        if m and (not artist or artist == info.get("channel")):        # "Artist - Song" in the video name
            artist, title = m.group(1), m.group(2)
        artist = re.sub(r"\s+-\s+Topic$", "", artist or "")
        title = re.sub(r"\s*[\(\[](official|lyric|video|audio|music|קליפ|רשמי)[^\)\]]*[\)\]]", "", title, flags=re.I).strip()
        return self.row(self._insert({"yt_id": info["id"], "title": title or info.get("title", ""), "artist": artist,
                                      "duration": info.get("duration", 0), "cover": info.get("thumb", ""), "deezer_id": None}))

    async def resolve(self, deezer_id: int | None = None, yt_id: str | None = None, track_id: int | None = None):
        if track_id:
            return self.row(track_id)
        if deezer_id:
            r = self.db.one("SELECT * FROM music_tracks WHERE deezer_id=?", (int(deezer_id),))
            if r:
                return r
            try:
                return self.upsert_deezer(await self.dz.track(int(deezer_id)))
            except DeezerError as e:
                raise MusicError(str(e)) from None
        if yt_id:
            r = self.db.one("SELECT * FROM music_tracks WHERE yt_id=? ORDER BY status='ready' DESC LIMIT 1", (yt_id,))
            if r:
                return r
            try:
                return self.upsert_youtube(await youtube.info(yt_id))
            except MediaError as e:
                raise MusicError(str(e)) from None
        raise MusicError("חסר שיר.")

    # ================================================================== views
    def view(self, r, uid: int | None = None) -> dict:
        liked = downloaded = False
        if uid:
            liked = bool(self.db.one("SELECT 1 FROM music_likes WHERE user_id=? AND track_id=?", (uid, r["id"])))
            downloaded = [x["fmt"] for x in self.db.q("SELECT fmt FROM music_downloads WHERE user_id=? AND track_id=?",
                                                     (uid, r["id"]))]
        status = r["status"]
        if status == "fetching" and r["id"] not in self._fetching:
            status = "new"                              # a fetch that was cut by a restart
        from .extras import clean_title
        return {"id": r["id"], "deezer_id": r["deezer_id"], "title": clean_title(r["title"]), "artist": r["artist"], "album": r["album"],
                "duration": r["duration"], "cover": r["cover"], "status": status, "ready": status == "ready",
                "error": r["error"] if status == "failed" else "", "size": r["size"], "liked": liked,
                "downloaded": downloaded or [], "yt": bool(r["yt_id"])}

    def views(self, rows, uid: int | None = None) -> list[dict]:
        return [self.view(r, uid) for r in rows]

    def annotate(self, tracks: list[dict], uid: int | None = None) -> list[dict]:
        """Catalog results: mark the songs that are already in the library (they play at once)."""
        ids = [t["deezer_id"] for t in tracks if t.get("deezer_id")]
        known = {}
        if ids:
            marks = ",".join("?" * len(ids))
            for r in self.db.q(f"SELECT * FROM music_tracks WHERE deezer_id IN ({marks})", tuple(ids)):
                known[r["deezer_id"]] = r
        out = []
        for t in tracks:
            r = known.get(t.get("deezer_id"))
            if r:
                v = self.view(r, uid)
                out.append({**t, **{k: v[k] for k in ("id", "status", "ready", "liked", "downloaded")}})
            else:
                out.append({**t, "id": None, "status": "new", "ready": False, "liked": False, "downloaded": []})
        return out

    # ================================================================== bringing a song into the library
    def _alias(self, r):
        """The same song is already stored under another row: share its Telegram file (no download, no upload)."""
        cands = []
        if r["yt_id"]:
            cands += self.db.q("SELECT * FROM music_tracks WHERE yt_id=? AND status='ready' AND id<>?", (r["yt_id"], r["id"]))
        same = self._same(dict(r), ready_only=True)
        if same and same["id"] != r["id"]:
            cands.append(same)
        if not cands:
            return None
        src = cands[0]
        self.db.x("UPDATE music_tracks SET status='ready', error='', file_id=?, file_unique_id=?, chat_id=?, message_id=?, "
                  "size=?, mime=?, ext=?, yt_id=CASE WHEN yt_id='' THEN ? ELSE yt_id END, ready_at=? WHERE id=?",
                  (src["file_id"], src["file_unique_id"], src["chat_id"], src["message_id"], src["size"], src["mime"],
                   src["ext"], src["yt_id"], time.time(), r["id"]))
        return self.row(r["id"])

    async def ensure(self, uid: int, tid: int) -> dict:
        """Make sure the song is (or is becoming) playable. Returns its view right away; the app polls until ready."""
        r = self.row(tid)
        if r["status"] == "ready":
            return self.view(r, uid)
        if r["id"] in self._fetching:
            return self.view(r, uid)
        al = self._alias(r)
        if al:
            return self.view(al, uid)
        if (r["src"] or "").startswith("grp:"):              # a song from a music group: no YouTube, no quota
            if not self.store():
                raise MusicError("עוד לא הוגדר ערוץ מחסן לשירים.")
            if not self.hub.tguser.configured():
                raise MusicError("השיר נמצא בקבוצה שנסרקה מחשבון הטלגרם של המנהל, ואין כרגע חיבור לחשבון.")
            job = self._from_group(r)
        else:
            self._check_fetch(uid)
            job = self._fetch(r["id"], uid)
        self.db.x("UPDATE music_tracks SET status='fetching', error='' WHERE id=?", (r["id"],), mark_dirty=False)
        task = asyncio.create_task(job)
        self._fetching[r["id"]] = task
        task.add_done_callback(lambda _t, i=r["id"]: self._fetching.pop(i, None))
        return self.view(self.row(r["id"]), uid)

    def _fail(self, tid: int, text: str) -> None:
        self.db.x("UPDATE music_tracks SET status='failed', error=? WHERE id=?", (text[:300], tid), mark_dirty=False)

    async def _cover_bytes(self, url: str) -> bytes | None:
        if not url or not url.startswith("https://"):
            return None
        try:
            r = await self.http.get(url, timeout=20)
            if r.status_code == 200 and 0 < len(r.content) < 3 * 2**20:
                return r.content
        except Exception:  # noqa: BLE001 - a song without a cover is still a song
            pass
        return None

    @staticmethod
    def _thumb(data: bytes | None) -> bytes | None:
        if not data:
            return None
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(data)).convert("RGB")
            im.thumbnail((320, 320))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=85)
            return out.getvalue() if out.tell() < 200_000 else None
        except Exception:  # noqa: BLE001
            return None

    def _workdir(self) -> str:
        return tmpclean.make_workdir(self.hub.s, "music")

    async def _fetch(self, tid: int, uid: int) -> None:
        work = None
        try:
            async with self._sem:
                r = self.row(tid)
                if r["status"] == "ready":
                    return
                if r["yt_id"] and r["duration"] > match.MAX_SONG_SECONDS:
                    return self._fail(tid, "זה לא נראה כמו שיר (ארוך מ-15 דקות), אז הוא לא נכנס לספרייה.")
                if not r["yt_id"]:
                    want = {"title": r["title"], "artist": r["artist"], "duration": r["duration"]}
                    cands = await youtube.search(match.query(r["artist"], r["title"]))
                    best, _sc = match.pick(want, cands)
                    if not best:
                        return self._fail(tid, "לא מצאתי ביוטיוב גרסה שמתאימה לשיר הזה (באורך הנכון). "
                                               "נסו לחפש אותו ישירות ביוטיוב מהחיפוש.")
                    self.db.x("UPDATE music_tracks SET yt_id=? WHERE id=?", (best["id"], tid), mark_dirty=False)
                    r = self.row(tid)
                    if self._alias(r):
                        return
                store = self.store()
                if not store:
                    return self._fail(tid, "עוד לא הוגדר ערוץ מחסן לשירים.")
                work = self._workdir()
                src = await youtube.download_audio(r["yt_id"], work, MAX_SONG_MB)
                cover_raw = await self._cover_bytes(r["cover"])
                cover_path = None
                if cover_raw:
                    cover_path = os.path.join(work, "cover.jpg")
                    with open(cover_path, "wb") as f:
                        f.write(cover_raw)
                name = re.sub(r'[\\/:*?"<>|]+', " ", f"{r['artist']} - {r['title']}".strip(" -"))[:90] or r["yt_id"]
                out = await youtube.tag(src, os.path.join(work, name + ".m4a"), {"title": r["title"], "artist": r["artist"],
                                                                                 "album": r["album"]}, cover_path)
                msg = await self.hub.tg.send_audio_path(store["id"], out, title=r["title"], performer=r["artist"],
                                                        duration=r["duration"], thumb=self._thumb(cover_raw),
                                                        caption=f"🎵 {r['artist']} – {r['title']}".strip(" –"))
                a = msg.get("audio") or msg.get("document") or {}
                if not a.get("file_id"):
                    return self._fail(tid, "טלגרם לא החזירה את הקובץ אחרי ההעלאה.")
                self.db.x("UPDATE music_tracks SET status='ready', error='', file_id=?, file_unique_id=?, chat_id=?, "
                          "message_id=?, size=?, mime=?, ext='m4a', ready_at=? WHERE id=?",
                          (a["file_id"], a.get("file_unique_id", ""), msg["chat"]["id"], msg["message_id"],
                           int(a.get("file_size") or os.path.getsize(out)), a.get("mime_type") or "audio/mp4",
                           time.time(), tid))
                self._count(uid)
        except MediaError as e:
            self._fail(tid, str(e))
        except TGError as e:
            if "chat not found" in e.description.lower() or "not enough rights" in e.description.lower() \
                    or "kicked" in e.description.lower():
                self._fail(tid, "הבוט לא יכול לכתוב לערוץ המחסן (הוסר או שאין לו הרשאת פרסום).")
            else:
                self._fail(tid, f"ההעלאה לטלגרם נכשלה: {e.description[:120]}")
        except asyncio.CancelledError:
            self._fail(tid, "ההורדה הופסקה.")
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("music fetch crashed")
            self._fail(tid, "שגיאה פנימית בהבאת השיר.")
            try:
                await self.hub.monitor.report(e, "מוזיקה: הבאת שיר")
            except Exception:  # noqa: BLE001
                pass
        finally:
            if work:
                shutil.rmtree(work, ignore_errors=True)

    # ================================================================== listening
    def played(self, uid: int, tid: int) -> None:
        self.db.x("UPDATE music_tracks SET plays=plays+1 WHERE id=?", (tid,), mark_dirty=False)
        self.x.record_play(uid, tid)
        self.db.x("INSERT INTO music_recent(user_id,track_id,at) VALUES(?,?,?) ON CONFLICT(user_id,track_id) "
                  "DO UPDATE SET at=excluded.at", (uid, tid, time.time()), mark_dirty=False)
        self.db.x("DELETE FROM music_recent WHERE user_id=? AND track_id NOT IN (SELECT track_id FROM music_recent "
                  "WHERE user_id=? ORDER BY at DESC LIMIT ?)", (uid, uid, RECENT_KEEP), mark_dirty=False)

    def sig(self, kind: str, tid: int, uid: int, exp: int, extra: str = "") -> str:
        body = f"{kind}:{tid}:{uid}:{exp}:{extra}"
        return hmac.new(("music:" + self.hub.s.secret_key).encode(), body.encode(), hashlib.sha256).hexdigest()[:32]

    def check_sig(self, kind: str, tid: int, uid: int, exp: int, t: str, extra: str = "") -> bool:
        return bool(t) and exp > time.time() and hmac.compare_digest(t, self.sig(kind, tid, uid, exp, extra)) \
            and self.hub.is_allowed(uid)

    def stream_url(self, tid: int, uid: int) -> str:
        from .. import features
        exp = int(time.time()) + (1800 if features.on("signed_urls") else SIG_TTL)       # signed_urls (wave 8): shorter-lived links
        return f"/api/music/stream/{tid}?u={uid}&e={exp}&t={self.sig('s', tid, uid, exp)}"

    def download_url(self, tid: int, uid: int, fmt: str, bitrate: int) -> str:
        exp = int(time.time()) + 900
        extra = f"{fmt}-{bitrate}"
        return f"/api/music/dl/{tid}?u={uid}&e={exp}&f={fmt}&b={bitrate}&t={self.sig('d', tid, uid, exp, extra)}"

    async def tg_url(self, r) -> tuple[str, int]:
        hit = self._urls.get(r["file_id"])
        if hit and hit[0] > time.time():
            return hit[1], hit[2]
        try:
            url, size = await self.hub.tg.file_url(r["file_id"])
        except TGError as e:
            if "too big" in e.description.lower():
                raise MusicError("הקובץ גדול מ-20MB, ואי אפשר לנגן אותו מכאן. אפשר לשלוח אותו לצ'אט.") from None
            raise MusicError("טלגרם לא מצאה את הקובץ של השיר.") from None
        self._urls[r["file_id"]] = (time.time() + URL_TTL, url, size or r["size"])
        if len(self._urls) > 500:
            for k in sorted(self._urls, key=lambda k: self._urls[k][0])[:200]:
                self._urls.pop(k, None)
        return url, size or r["size"]

    async def send_to_chat(self, uid: int, tid: int) -> None:
        r = self.row(tid)
        if r["status"] != "ready":
            raise MusicError("השיר עוד לא מוכן.")
        try:
            await self.hub.tg.call("copyMessage", chat_id=uid, from_chat_id=r["chat_id"], message_id=r["message_id"])
        except TGError:
            try:
                await self.hub.tg.call("sendAudio", chat_id=uid, audio=r["file_id"], title=r["title"], performer=r["artist"])
            except TGError:
                raise MusicError("השליחה נכשלה. ודאו שהתחלתם שיחה עם הבוט (/start).") from None

    def downloaded(self, uid: int, tid: int, fmt: str) -> None:
        self.db.x("INSERT INTO music_downloads(user_id,track_id,fmt,at) VALUES(?,?,?,?) ON CONFLICT(user_id,track_id,fmt) "
                  "DO UPDATE SET at=excluded.at", (uid, tid, fmt, time.time()), mark_dirty=False)

    def file_name(self, r, fmt: str) -> str:
        base = re.sub(r'[\\/:*?"<>|]+', " ", f"{r['artist']} - {r['title']}".strip(" -"))[:90].strip() or f"song-{r['id']}"
        return f"{base}.{fmt}"

    # ================================================================== likes, history, library
    def toggle_like(self, uid: int, tid: int) -> bool:
        self.row(tid)
        if self.db.one("SELECT 1 FROM music_likes WHERE user_id=? AND track_id=?", (uid, tid)):
            self.db.x("DELETE FROM music_likes WHERE user_id=? AND track_id=?", (uid, tid))
            return False
        self.db.x("INSERT INTO music_likes(user_id,track_id,added) VALUES(?,?,?)", (uid, tid, time.time()))
        return True

    def likes(self, uid: int) -> list[dict]:
        return self.views(self.db.q("SELECT t.* FROM music_likes l JOIN music_tracks t ON t.id=l.track_id "
                                    "WHERE l.user_id=? ORDER BY l.added DESC", (uid,)), uid)

    def recents(self, uid: int, n: int = 20) -> list[dict]:
        return self.views(self.db.q("SELECT t.* FROM music_recent r JOIN music_tracks t ON t.id=r.track_id "
                                    "WHERE r.user_id=? ORDER BY r.at DESC LIMIT ?", (uid, n)), uid)

    def fresh(self, uid: int | None = None, n: int = 20) -> list[dict]:
        return self.views(self.db.q("SELECT * FROM music_tracks WHERE status='ready' AND shelf!='sets' GROUP BY file_unique_id "
                                    "ORDER BY ready_at DESC LIMIT ?", (n,)), uid)

    def library_search(self, q: str, uid: int | None = None, n: int = 20) -> list[dict]:
        words = [w for w in match.norm(q).split() if w][:5]
        if not words:
            return []
        sql = "SELECT * FROM music_tracks WHERE status='ready' AND shelf!='sets'" + " AND (key LIKE ?)" * len(words) \
            + " GROUP BY file_unique_id ORDER BY plays DESC LIMIT ?"
        return self.views(self.db.q(sql, tuple(f"%{w}%" for w in words) + (n,)), uid)

    def stats(self) -> dict:
        r = self.db.one("SELECT COUNT(DISTINCT file_unique_id) n, COALESCE(SUM(size),0) b FROM (SELECT file_unique_id, "
                        "MAX(size) size FROM music_tracks WHERE status='ready' GROUP BY file_unique_id)")
        return {"songs": int(r["n"] or 0), "bytes": int(r["b"] or 0), "size": human_size(int(r["b"] or 0))}

    # ================================================================== playlists (imported from links)
    def playlists(self, uid: int) -> list[dict]:
        rows = self.db.q("SELECT p.*, COUNT(i.track_id) n, SUM(t.status='ready') ready FROM music_playlists p "
                         "LEFT JOIN music_playlist_items i ON i.playlist_id=p.id LEFT JOIN music_tracks t ON t.id=i.track_id "
                         "WHERE p.user_id=? GROUP BY p.id ORDER BY p.created DESC", (uid,))
        return [{"id": r["id"], "name": r["name"], "cover": r["cover"], "source": r["source"], "tracks": int(r["n"] or 0),
                 "ready": int(r["ready"] or 0)} for r in rows]

    def playlist(self, uid: int, pid: int) -> dict:
        p = self.db.one("SELECT * FROM music_playlists WHERE id=? AND user_id=?", (int(pid), uid))
        if not p:
            raise MusicError("הפלייליסט לא נמצא.")
        rows = self.db.q("SELECT t.* FROM music_playlist_items i JOIN music_tracks t ON t.id=i.track_id "
                         "WHERE i.playlist_id=? ORDER BY i.pos", (p["id"],))
        return {"id": p["id"], "name": p["name"], "cover": p["cover"], "source": p["source"], "tracks": self.views(rows, uid)}

    def delete_playlist(self, uid: int, pid: int) -> None:
        self.db.x("DELETE FROM music_playlists WHERE id=? AND user_id=?", (int(pid), uid))

    def _save_playlist(self, uid: int, name: str, cover: str, source: str, source_id: str, rows: list) -> int:
        old = self.db.one("SELECT id FROM music_playlists WHERE user_id=? AND source=? AND source_id=?", (uid, source, source_id)) \
            if source_id else None
        if old:
            pid = old["id"]
            self.db.x("UPDATE music_playlists SET name=?, cover=? WHERE id=?", (name[:120], cover, pid))
            self.db.x("DELETE FROM music_playlist_items WHERE playlist_id=?", (pid,))
        else:
            pid = self.db.x("INSERT INTO music_playlists(user_id,name,source,source_id,cover,created) VALUES(?,?,?,?,?,?)",
                            (uid, name[:120] or "פלייליסט", source, source_id, cover, time.time()))
        seen = set()
        pos = 0
        for r in rows:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            self.db.x("INSERT INTO music_playlist_items(playlist_id,pos,track_id) VALUES(?,?,?)", (pid, pos, r["id"]))
            pos += 1
        return pid

    async def import_link(self, uid: int, text: str, progress=None) -> dict:
        say = progress or (lambda _t: None)
        ln = links.parse(text)
        if not ln:
            raise MusicError("זה לא נראה כמו קישור של דיזר או ספוטיפיי.")
        if ln["source"] == "deezer_short":
            ln = await links.resolve_short(self.http, ln["id"])
            if not ln:
                raise MusicError("לא הצלחתי לפתוח את הקישור המקוצר של דיזר.")
        try:
            if ln["source"] == "deezer":
                if ln["kind"] == "track":
                    r = self.upsert_deezer(await self.dz.track(int(ln["id"])))
                    return {"kind": "track", "track": self.view(r, uid)}
                say("קורא את הרשימה מדיזר…")
                if ln["kind"] == "album":
                    d = await self.dz.album(int(ln["id"]))
                    name, cover = f"{d['title']} · {d['artist']}", d["cover"]
                elif ln["kind"] == "artist":
                    d = await self.dz.artist_top(int(ln["id"]))
                    name, cover = d["title"], d["cover"]
                else:
                    d = await self.dz.playlist(int(ln["id"]))
                    name, cover = d["title"], d["cover"]
                rows = [self.upsert_deezer(t) for t in d["tracks"]]
                pid = self._save_playlist(uid, name, cover, "deezer", f"{ln['kind']}:{ln['id']}", rows)
                return {"kind": "playlist", "playlist": self.playlist(uid, pid), "matched": len(rows), "total": len(rows),
                        "source": "deezer"}
            # Spotify: names and lengths only; each song is looked up in the catalog for its cover and exact length
            say("קורא את הרשימה מספוטיפיי…")
            sp = await links.spotify(self.http, ln["kind"], ln["id"])
            rows, matched = [], 0
            total = len(sp["tracks"])
            for i, t in enumerate(sp["tracks"], 1):
                if i == 1 or i % 5 == 0:
                    say(f"מתאים שירים לקטלוג… {i} מתוך {total}")
                try:
                    found = await self.dz.find(t["artist"].split(",")[0].strip(), t["title"], t["duration"])
                except DeezerError:
                    found = None
                if found:
                    matched += 1
                    rows.append(self.upsert_deezer(found))
                else:
                    rows.append(self.upsert_text({**t, "cover": sp.get("cover", "")}))
            if ln["kind"] == "track" and rows:
                return {"kind": "track", "track": self.view(rows[0], uid)}
            pid = self._save_playlist(uid, sp["title"] or "פלייליסט מספוטיפיי", sp.get("cover") or
                                      (rows[0]["cover"] if rows else ""), "spotify", f"{ln['kind']}:{ln['id']}", rows)
            return {"kind": "playlist", "playlist": self.playlist(uid, pid), "matched": matched, "total": total,
                    "source": "spotify"}
        except (DeezerError, links.LinkError) as e:
            raise MusicError(str(e)) from None

    def start_import(self, uid: int, text: str) -> str:
        tid = uuid.uuid4().hex[:12]
        t = {"uid": uid, "status": "running", "text": "מתחיל…", "result": None, "error": "", "at": time.time()}
        self.tasks[tid] = t

        def say(x):
            t["text"] = x

        async def run():
            try:
                t["result"] = await self.import_link(uid, text, say)
                t["status"] = "done"
            except MusicError as e:
                t.update(status="failed", error=str(e))
            except Exception as e:  # noqa: BLE001
                log.exception("music import crashed")
                t.update(status="failed", error="הייבוא נכשל בגלל שגיאה פנימית.")
                try:
                    await self.hub.monitor.report(e, "מוזיקה: ייבוא")
                except Exception:  # noqa: BLE001
                    pass
        asyncio.create_task(run())
        for k in [k for k, v in self.tasks.items() if time.time() - v["at"] > 3600]:
            self.tasks.pop(k, None)
        return tid

    def task(self, uid: int, tid: str) -> dict:
        t = self.tasks.get(tid)
        if not t or t["uid"] != uid:
            raise MusicError("המשימה לא נמצאה.")
        return {k: t[k] for k in ("status", "text", "result", "error")}

    # ================================================================== home
    async def home(self, uid: int) -> dict:
        out = {"recent": self.recents(uid, 12), "fresh": self.fresh(uid, 16), "stats": self.stats(),
               "access": self.access(uid), "chart": [], "playlists": [], "genres": [], "israel": None, "catalog": True}
        try:
            ch = await self.dz.chart(0, 30)
            out["chart"] = self.annotate(ch["tracks"][:20], uid)
            out["playlists"] = ch["playlists"][:12]
            out["genres"] = (await self.dz.genres())[:18]
            out["israel"] = await self.dz.israel_top()
        except DeezerError:
            out["catalog"] = False
        return out
