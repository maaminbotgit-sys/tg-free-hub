"""Background jobs (downloads, clips, AI videos). One heavy job at a time: free hosts have ~512MB RAM."""
import asyncio
import contextlib
import logging
import os
import shutil
import time
import re

from . import features
from . import files as filelib
from . import prefs as dlprefs
from . import tmpclean
from .cards import Frame, about, bar, clock
from .errors_he import friendly
from .ai.router import AllProvidersFailed
from .hub import Hub
from .media import mtproto, net, video
from .media.common import MediaError
from .movies import MovieError
from .telegram import TGError
from .tguser.history import HistoryError
from .tguser.manager import TgUserError, summary_he

log = logging.getLogger("jobs")
BOT_API_LIMIT = 49 * 2**20
BIG_LIMIT = 1900 * 2**20     # MTProto bot uploads: Telegram hard cap is 2GB per file
MAX_PARTS_WITHOUT_MTPROTO = 30
NO_LIMIT_MB = 10**7


KIND_HE = {"download": "הורדה", "clip": "חיתוך קטע", "video": "סרטון AI", "sync": "סריקת קבוצה",
           "catalog": "קטלוג סרטים", "music": "ייבוא שירים", "scan": "סריקת קבצים",
           # 2.51.1: long admin actions that run in the background (start_task)
           "update": "עדכון גרסה", "bots": "יצירת בוטים עוזרים", "join": "הכנסת העוזרים למחסן",
           "anon": "אנונימיות במחסן", "hunt": "חיפוש מבוגרים מ-TMDB"}
STATUS_ICON = {"queued": "🕒", "running": "⏳", "done": "✅", "failed": "❌", "cancelled": "🛑"}
FRACTION = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:MB|GB)?\s*(?:/|מתוך)\s*(\d[\d,]*(?:\.\d+)?)")
REPOST_AFTER = 120          # a job that ran longer than this ends with a NEW message (the phone shows a notification)


def fraction(text: str) -> float | None:
    """'108/26,745' or '35MB מתוך 120MB' -> 0.0..1.0 (None when the text has no progress)."""
    m = FRACTION.search(text or "")
    if not m:
        return None
    try:
        a, b = float(m.group(1).replace(",", "")), float(m.group(2).replace(",", ""))
    except ValueError:
        return None
    return a / b if b > 0 and 0 <= a <= b else None


class Job:
    """One background operation. `detail` is the live status line; every change is also kept in `log`."""

    def __init__(self, id: int, kind: str, user_id: int, label: str):
        self.id, self.kind, self.user_id, self.label = id, kind, user_id, label
        self.status = "queued"       # queued | running | done | failed | cancelled
        self.created = time.time()
        self.started = 0.0
        self.ended = 0.0
        self.task: asyncio.Task | None = None
        self.title = ""              # a nicer name than the label, when known (the group's name)
        self.result = ""             # final summary, shown on the card
        self.actions: list = []      # buttons for the final card
        self.log: list[str] = []
        self.chat: int | None = None
        self.card: int | None = None
        self.fn = None
        self.opts: dict = {}
        self.note = ""               # 2.33.0: one more line for the final card (lyrics / subtitles)
        self._detail = ""
        self._p0: tuple[float, float] | None = None

    @property
    def detail(self) -> str:
        return self._detail

    @detail.setter
    def detail(self, text: str) -> None:
        text = text or ""
        if text != self._detail:
            self._detail = text
            if text:
                t = int(time.time() - self.created)
                self.log.append(f"[{t // 60:02d}:{t % 60:02d}] {text}")
                if len(self.log) > 3000:
                    del self.log[:1000]

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")

    def progress(self) -> float | None:
        return fraction(self._detail) if self.status == "running" else None

    def eta(self) -> float | None:
        p = self.progress()
        if p is None:
            self._p0 = None
            return None
        now = time.time()
        if self._p0 is None or p < self._p0[1]:
            self._p0 = (now, p)
            return None
        t0, p0 = self._p0
        if now - t0 < 20 or p <= p0:
            return None
        return (now - t0) * (1 - p) / (p - p0)

    def elapsed(self) -> float:
        return (self.ended or time.time()) - (self.started or self.created)

    def name(self) -> str:
        return KIND_HE.get(self.kind, self.kind)

    def public(self) -> dict:
        p = self.progress()
        detail = friendly(self.detail, "job") if self.status == "failed" and self.detail else self.detail
        return {"id": self.id, "kind": self.kind, "label": (self.title or self.label)[:80], "status": self.status,
                "detail": detail, "age": int(time.time() - self.created),
                "progress": round(p, 4) if p is not None else None}


def accuracy_reasons(built: dict) -> dict:
    """movie_accuracy: the reasons of refusals, in Hebrew, for the scan report."""
    from .accuracy import SIGNALS
    acc = built.get("accuracy") or {}
    out = {SIGNALS.get(c, (c,))[0]: n for c, n in (acc.get("reasons") or {}).items() if n}
    if acc.get("review"):
        out["🔎 לתור הבדיקה"] = acc["review"]
    return out


class JobError(Exception):
    pass


class Jobs:
    def __init__(self, hub: Hub):
        self.hub = hub
        self.s = hub.s
        self.tg = hub.tg
        # 2.51.3 parallel_jobs: a strong server runs heavy jobs (downloads, clips) side by side; 1 as before when off
        self.sem = asyncio.Semaphore(max(1, int(features.cfg("parallel_jobs", "heavy", 3) or 3)) if features.on("parallel_jobs") else 1)
        self.lanes: dict[str, asyncio.Semaphore] = {}   # background lanes (group scans, movie catalog): one at a time each
        self._lane_size: dict[str, int] = {}
        self.items: dict[int, Job] = {}
        self._n = 0

    # ------------------------------------------------------------ public api
    def list(self, uid: int) -> list[dict]:
        return [dict(j.public(), tries=n) for j, n in self.grouped(self.mine(uid, 30))][:15]

    def mine(self, uid: int, limit: int = 15) -> "list[Job]":
        return [j for j in sorted(self.items.values(), key=lambda j: -j.id) if j.user_id == uid][:limit]

    def retry(self, uid: int, jid: int) -> Job:
        j = self.items.get(jid)
        if not j or j.user_id != uid or j.active or not j.fn:
            raise JobError("אי אפשר להריץ שוב את המשימה הזו. התחל אותה מחדש.")
        if j.kind in ("sync", "catalog", "scan"):
            same = self.active(j.kind, j.label if j.kind in ("sync", "scan") else None)
            if same:
                return same
        return self._start(j.kind, uid, j.label, j.fn, **j.opts)

    def cancel(self, uid: int, jid: int) -> bool:
        j = self.items.get(jid)
        if not j or j.user_id != uid or j.status not in ("queued", "running"):
            return False
        if j.task:
            j.task.cancel()
        return True

    def _daily_limit(self, uid: int) -> None:
        """Switch `daily_dl_limit`: regular users get N downloads per day (Israel time). Admins: no limit."""
        if not features.on("daily_dl_limit") or self.hub.is_admin(uid):
            return
        limit = int(features.cfg("daily_dl_limit", "limit", 5) or 0)
        if limit <= 0:
            return
        cm = getattr(self.hub, "community", None)
        limit += cm.quota_bonus(uid) if cm else 0          # trial_period / referral_rewards
        adm = getattr(self.hub, "admin", None)
        own = adm.quota_override(uid, "downloads") if adm else None
        if own is not None:                                 # personal_quota: this user's own number (0 = no limit)
            if own == 0:
                return
            limit = own
        key = f"dlcount:{uid}:{features.today()}"
        n = int(self.hub.db.meta_get(key, "0") or 0)
        if n >= limit:
            adm = getattr(self.hub, "admin", None)
            raise JobError(adm.text("download_limit", limit=limit) if adm else f"הגעת למגבלה היומית: {limit} הורדות ביום. מחר תוכלו שוב.")
        self.hub.db.meta_set(key, str(n + 1))

    def start_download(self, uid: int, url: str, audio: bool = False, quality: str | None = None,
                       fmt: str | None = None, bitrate: int | None = None, card: int | None = None,
                       fmt_id: str = "", meta: dict | None = None, subs: dict | None = None,
                       label: str | None = None) -> Job:
        """quality / fmt / bitrate: None = the user's default (/dlprefs). Video quality is capped for regular users."""
        if not self.s.enable_downloads:
            raise JobError("ההורדות כבויות בשרת הזה.")
        if self.s.download_admin_only and not self.hub.is_admin(uid):
            raise JobError("הורדה מקישורים זמינה למנהלים בלבד.")
        net.check_url(url)  # fail fast, before queueing
        sec = getattr(self.hub, "sec", None)
        if sec is not None:                                   # wave 8: safe_downloads, audit_download_urls
            try:
                sec.check_download(uid, url, "audio" if audio else "video")
            except ValueError as e:
                raise JobError(str(e)) from None
        self._daily_limit(uid)
        p = dlprefs.get(self.hub, uid)
        opt = {"quality": dlprefs.cap_quality(self.hub, uid, quality), "fmt": fmt if fmt in dlprefs.AUDIO_FORMATS else p["audio"],
               "bitrate": bitrate if bitrate in dlprefs.BITRATES else p["bitrate"]}
        if fmt_id:
            opt["fmt_id"] = str(fmt_id)[:60]
        if meta:
            opt["meta"] = meta
        if subs:
            opt["subs"] = subs
        if label is None:
            label = url + (f" [{dlprefs.audio_label(opt['fmt'], opt['bitrate'])}]" if audio
                           else "" if net.is_direct(url) else f" [{dlprefs.QUALITY_HE[opt['quality']]}]")
        key = net.link_key(url, audio, opt["quality"], opt["fmt"], opt["bitrate"], fmt_id=opt.get("fmt_id", ""),
                           subs=opt.get("subs"))
        opt["key"] = key
        # not "heavy": a link that was already downloaded is sent again at once, without waiting behind other jobs.
        # A link in the cache needs no disk, so the guards are not asked for it.
        return self._start("download", uid, label, lambda j, d: self._do_download(j, url, audio, **opt), heavy=False,
                           card=card, admit=not self.cached_key(key))

    def start_clip(self, uid: int, url: str, start: str, end: str) -> Job:
        if self.s.download_admin_only and not self.hub.is_admin(uid):
            raise JobError("חיתוך קטעים מקישורים זמין למנהלים בלבד.")
        net.check_url(url)
        return self._start("clip", uid, f"{url} [{start}-{end}]", lambda j, d: self._do_clip(j, d, url, start, end))

    def start_video(self, uid: int, topic: str, lang: str = "he", scenes: int = 6, style: str = "") -> Job:
        if self.s.video_admin_only and not self.hub.is_admin(uid):
            raise JobError("יצירת וידאו זמינה למנהלים בלבד.")
        topic = topic.strip()[:300]
        if len(topic) < 3:
            raise JobError("כתוב נושא לוידאו.")
        scenes = min(max(int(scenes), 3), 10)
        return self._start("video", uid, topic, lambda j, d: self._do_video(j, d, topic, lang, scenes, style))

    # ------------------------------------------------------------ plumbing
    def _reader(self, via: str):
        """2.51.2: the account that reads a group's history: the personal one, or the scan account (its own groups)."""
        if via == "scan":
            g2 = getattr(self.hub, "g2", None)
            return getattr(g2, "scan_user", None) if g2 is not None else None
        return self.hub.tguser

    def start_sync(self, uid: int, ref: str, via: str = "me") -> Job:
        if not self.hub.is_admin(uid):
            raise JobError("שליפת היסטוריית קבוצות זמינה למנהלים בלבד.")
        reader = self._reader(via)
        if reader is None or not reader.configured():
            raise JobError("חשבון הסריקה לא מחובר (‎/scanlogin)." if via == "scan" else
                           "חסר חיבור לחשבון הטלגרם שלך (TG_API_ID, TG_API_HASH וסשן). ראה TGUSER_HE.md.")
        # group scans never count against the per-user limit: they wait in their own queue (one scan at a time,
        # Telegram slows down parallel scans anyway), and asking for a group that is already queued is a no-op
        same = self.active("sync", str(ref))
        if same:
            return same
        # 2.51.3 parallel_jobs: each account has its own queue, so the personal account and the scan account each read a
        # group at the same time (one account reading two groups at once only gets slowed down by Telegram)
        lane = "sync:scan" if via == "scan" and features.on("parallel_jobs") else "sync"
        return self._start("sync", uid, str(ref), lambda j, d: self._do_sync(j, ref, via), heavy=False, lane=lane)

    def start_catalog(self, uid: int, full: bool = False, scan: bool = True) -> Job:
        """Movie catalog: read file details from the scanned groups, build the catalog, add posters and genres."""
        if not self.hub.is_admin(uid):
            raise JobError("בניית קטלוג הסרטים זמינה למנהלים בלבד.")
        same = self.active("catalog")
        if same:
            return same
        return self._start("catalog", uid, "קטלוג סרטים" + (" (מלא)" if full else ""),
                           lambda j, d: self._do_catalog(j, full, scan), heavy=False, lane="catalog")

    def start_task(self, uid: int, kind: str, label: str, run, card: bool = False) -> Job:
        """2.51.1: a long admin action in the background. run(say) is awaited; say(text) sets the live line that
        📋 המשימות שלי shows (with a bar when it has "X מתוך Y"); what run returns is the result. No card in the
        chat unless card=True: only one short message when it ends. The same kind runs one at a time."""
        same = self.active(kind)
        if same:
            return same

        async def fn(job, _workdir):
            async def say(text) -> None:
                job.detail = str(text or "")
            try:
                res = await run(say)
            except (JobError, asyncio.CancelledError):
                raise
            except Exception as e:  # noqa: BLE001
                from .errors_he import is_hebrew
                if is_hebrew(str(e)):
                    raise JobError(str(e)) from None                # the action's own Hebrew message
                raise
            job.result = str(res or "").strip()
        return self._start(kind, uid, label, fn, heavy=False, lane=f"task:{kind}", chat=None if card else 0, admit=False)

    def start_music_import(self, uid: int, chat_id: int) -> Job:
        """The songs of a group join the music library (read with the admin's account, nothing is downloaded)."""
        if not self.hub.is_admin(uid):
            raise JobError("ייבוא שירים מקבוצות זמין למנהלים בלבד.")
        if not self.hub.tguser.configured():
            raise JobError("חסר חיבור לחשבון הטלגרם שלך. חבר אותו עם /login.")
        if not self.hub.music.store():
            raise JobError("קודם צריך ערוץ מחסן לשירים (⚙️ ניהול ← 🎬 תוכן ← 📦 ערוצי המחסן).")
        same = self.active("music", str(chat_id))
        if same:
            return same
        return self._start("music", uid, str(chat_id), lambda j, d: self._do_music(j, int(chat_id)), heavy=False,
                           lane="sync")

    def lane_size(self, lane: str) -> int:
        """scan_parallel (2.31.0): how many file scans run together (under the account's governor)."""
        if lane == "scan" and features.on("scan_parallel"):
            return max(1, min(8, int(features.cfg("scan_parallel", "n", 3) or 3)))
        if lane.startswith("task:") and features.on("parallel_jobs"):
            return 1                                   # each kind of task one at a time, every kind side by side
        return 1

    def _lane(self, lane: str) -> asyncio.Semaphore:
        n = self.lane_size(lane)
        sem = self.lanes.get(lane)
        if sem is None or self._lane_size.get(lane) != n:
            sem = self.lanes[lane] = asyncio.Semaphore(n)
            self._lane_size[lane] = n
        return sem

    def start_media_scan(self, uid: int, chat_id: int, title: str = "") -> Job:
        """media_scan_default (2.31.0): only the files of a group (Telegram filters on its side), in parallel with other
        groups. Replaces reading the whole history when a group is switched on for movies."""
        if not self.hub.is_admin(uid):
            raise JobError("סריקת קבוצות זמינה למנהלים בלבד.")
        if not self.hub.tguser.configured():
            raise JobError("חסר חיבור לחשבון הטלגרם שלך. חבר אותו עם /login.")
        same = self.active("scan", str(chat_id))
        if same:
            return same
        job = self._start("scan", uid, str(chat_id), lambda j, d: self._do_media_scan(j, int(chat_id)), heavy=False,
                          lane="scan")
        if title:
            job.title = title
        return job

    async def _do_media_scan(self, job: Job, chat_id: int):
        g2 = getattr(self.hub, "g2", None)
        tgu = g2.scanner() if g2 is not None else self.hub.tguser          # 2.32.0 scan_account
        from .tguser import store as tgstore
        job.detail = "מתחבר לחשבון…"
        if g2 is not None:
            c = await g2.refresh_counts(chat_id)                            # search_counters: the total, for percents
            total = int(c.get("video", 0)) + int(c.get("doc", 0)) if c else 0
        else:
            total = 0
        if not tgstore.group(self.hub.db, chat_id):
            _ent, cid, title = await tgu.resolve(str(chat_id))
            tgstore.upsert_group(self.hub.db, cid, title, getattr(_ent, "username", "") or "")
        g = tgstore.group(self.hub.db, chat_id) or {}
        job.title = g.get("title") or job.title
        prog = (lambda k: setattr(job, "detail", f"נקראו {k:,}/{total:,} קבצים")) if total else \
            (lambda k: setattr(job, "detail", f"נקראו {k:,} קבצים"))
        try:
            n = await tgu.scan_media(chat_id, progress=prog)
        except TgUserError:
            if tgu is self.hub.tguser:
                raise
            tgu = self.hub.tguser                                           # the scan account is not in this group
            n = await tgu.scan_media(chat_id, progress=prog)
        job.detail = "מעדכן את הקטלוג…"
        built = await self.hub.movies.build_async(full=bool(n)) or {}
        tgu.live_chats.add(chat_id)
        try:
            await tgu.enable_live()
        except Exception as e:  # noqa: BLE001
            log.info("live after scan: %s", e)
        job.result = (f"📥 נקראו פרטים של {n:,} קבצים\n🎞 {built.get('new_titles', 0):,} כותרים חדשים בקטלוג")
        acc = built.get("accuracy") or {}
        if acc.get("review"):
            job.result += f"\n🔎 {acc['review']:,} קבצים לא ברורים מחכים בתור הבדיקה (/review)"
        if acc.get("rejected"):
            job.result += "\n🚫 נדחו: " + ", ".join(f"{k} {v:,}" for k, v in accuracy_reasons(built).items() if not k.startswith("🔎"))
        job.detail = f"{n:,} קבצים"
        if chat_id in self.hub.music.music_groups() and self.hub.music.store():
            try:
                res = await self.hub.music.import_group(chat_id)
                if res["added"]:
                    job.result += f"\n🎵 נוספו {res['added']:,} שירים חדשים לספרייה."
            except Exception as e:  # noqa: BLE001
                log.warning("music import after scan failed: %s", e)
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            await v.news(f"📋 סריקה הסתיימה: {job.title or chat_id}\n" + job.result)

    def active(self, kind: str, label: str | None = None) -> Job | None:
        for j in self.items.values():
            if j.kind == kind and j.status in ("queued", "running") and (label is None or j.label == label):
                return j
        return None

    def _start(self, kind, uid, label, fn, heavy: bool = True, lane: str | None = None, card: int | None = None,
               chat: int | None = None, admit: bool = True) -> Job:
        """card: an existing message to turn into the job's live card (else a new one is sent to the user)."""
        perf = getattr(self.hub, "perf", None)
        if perf is not None and admit:                # wave 8: memory_guard, disk_guard, lite_mode_server
            try:
                perf.admit(kind, heavy)
            except ValueError as e:
                raise JobError(str(e)) from None
        if lane is None:
            active = [j for j in self.items.values() if j.user_id == uid and j.status in ("queued", "running")
                      and j.kind not in ("sync", "catalog", "scan")]
            cap = self.s.max_active_jobs
            if cap > 0 and len(active) >= cap:
                raise JobError(f"יש לך כבר {cap} משימות פעילות. המתן שיסתיימו או בטל עם /cancel.")
        self._n += 1
        job = Job(self._n, kind, uid, label)
        job.fn, job.opts = fn, {"heavy": heavy, "lane": lane}
        job.chat = uid if chat is None and uid > 0 else chat
        job.card = card
        self.items[job.id] = job
        for old in sorted(self.items)[:-40]:
            if not self.items[old].active:
                self.items.pop(old, None)
        job.task = asyncio.create_task(self._run(job, fn, heavy, lane))
        return job

    async def _notify(self, uid: int, text: str):
        """Only for jobs without a card (started by the server itself, not from a chat)."""
        try:
            await self.tg.send_message(uid, text)
        except TGError as e:
            log.warning("notify failed: %s", e)

    # ------------------------------------------------------------ the live card
    def frame(self, job: Job) -> Frame:
        icon = STATUS_ICON[job.status]
        end = {"done": " הסתיימה", "failed": " נכשלה", "cancelled": " בוטלה"}.get(job.status, "")
        lines = [f"{icon} {job.name()} · משימה #{job.id}{end}"]
        label = (job.title or self._label(job))[:70]
        if label:
            lines.append(label)
        if job.status == "queued":
            lines.append(job.detail or "ממתין בתור…")
        elif job.status == "running":
            lines.append(job.detail or "מתחיל…")
            p, eta = job.progress(), job.eta()
            tail = [f"⏱ {clock(job.elapsed())}"] + ([f"נשאר בערך {about(eta)}"] if eta else [])
            lines.append((bar(p) + "  ·  " if p is not None else "") + "  ·  ".join(tail))
        else:
            res = (job.result or job.detail or "").strip()
            if res:
                short = res.splitlines()
                lines += short[:6] + (["…"] if len(short) > 6 else [])
            if job.status == "done" or job.elapsed() > 5:
                lines.append(f"⏱ {clock(job.elapsed())}")
        rows = []
        if job.active:
            rows.append([{"text": "🛑 ביטול", "callback_data": f"cj:x:{job.id}"},
                         {"text": "📋 כל המשימות", "callback_data": "cj:all"}])
        else:
            extra = []
            if len(job.log) > 3 or len((job.result or "").splitlines()) > 6:
                extra.append({"text": "📄 הלוג", "callback_data": f"cj:log:{job.id}"})
            if job.status in ("failed", "cancelled") and job.fn:
                extra.append({"text": "🔁 נסה שוב", "callback_data": f"cj:re:{job.id}"})
            if extra:
                rows.append(extra)
            rows += job.actions
        return Frame("\n".join(lines), rows, not job.active)

    def _label(self, job: Job) -> str:
        if job.kind in ("sync", "music", "scan") and job.label.lstrip("-").isdigit():
            row = self.hub.db.one("SELECT title FROM tg_groups WHERE chat_id=?", (int(job.label),))
            if row and row["title"]:
                return row["title"]
        if job.kind == "catalog":
            return ""
        return job.label

    async def _open_card(self, job: Job) -> None:
        cards = getattr(self.hub, "cards", None)
        if not cards or not job.chat:
            return
        fr = self.frame(job)
        mid = None
        if job.card and await cards.edit(job.chat, job.card, fr.text, fr.rows):
            mid = job.card
            cards.record(job.chat, mid, "card")
            cards.db.x("UPDATE bot_msgs SET kind='card' WHERE chat_id=? AND msg_id=?", (job.chat, mid), mark_dirty=False)
            if cards.screens.get(job.chat) == mid:
                cards.screens.pop(job.chat, None)
        else:
            try:
                mid = await cards.send(job.chat, fr.text, fr.rows, kind="card")
            except TGError as e:
                log.warning("job card: %s", e)
        job.card = mid
        if mid:
            cards.live(job.chat, mid, lambda: self.frame(job), key=f"job:{job.id}", title=fr.text.splitlines()[0])

    async def bump(self, job: Job) -> None:
        """An operation asked for again while it runs: its card moves to the bottom of the chat."""
        old = job.card
        job.card = None
        await self._open_card(job)
        if old and old != job.card:
            await self.hub.cards.delete(job.chat, old)

    async def _close_card(self, job: Job) -> bool:
        """The final state of the card. False when the job has no card (then the old notification is sent)."""
        cards = getattr(self.hub, "cards", None)
        if not cards or not job.card:
            return False
        fr = self.frame(job)
        try:
            await cards.finish(f"job:{job.id}", fr.text, fr.rows, repost=job.elapsed() > REPOST_AFTER)
        except TGError:
            return False
        return True

    @staticmethod
    def link_of(job: "Job") -> str:
        """The link of a download job (its label is 'link [quality]')."""
        return job.label.split(" [", 1)[0] if job.kind in ("download", "clip") else ""

    def grouped(self, jobs: "list[Job]") -> "list[tuple[Job, int]]":
        """failed_links_grouped (2.31.0): a link that failed again and again is ONE row (the newest try) with a count."""
        if not features.on("failed_links_grouped"):
            return [(j, 1) for j in jobs]
        out: list = []
        seen: dict[str, int] = {}
        for j in jobs:                                   # newest first
            link = self.link_of(j)
            if link and j.status in ("failed", "cancelled"):
                if link in seen:
                    i = seen[link]
                    out[i] = (out[i][0], out[i][1] + 1)
                    continue
                seen[link] = len(out)
            out.append((j, 1))
        return out

    def list_frame(self, uid: int) -> Frame:
        jobs = self.mine(uid, 30)
        if not jobs:
            return Frame("📋 המשימות שלי\n\nאין משימות כרגע. הורדות, סריקות ובניות שתתחיל יופיעו כאן ויתעדכנו לבד.",
                         [[{"text": "⬇️ הורדה מקישור", "callback_data": "hm:download"},
                           {"text": "🧹 ניקוי הצ'אט", "callback_data": "cj:clean"}]], True)
        lines = ["📋 המשימות שלי", ""]
        rows = []
        for j, n in self.grouped(jobs)[:12]:
            name = (j.title or self._label(j))[:38]
            tries = f" · × {n} ניסיונות" if n > 1 else ""
            lines.append(f"{STATUS_ICON[j.status]} #{j.id} {j.name()} · {name}{tries}".rstrip(" ·"))
            if j.active:
                p = j.progress()
                sub = (j.detail or ("ממתין בתור…" if j.status == "queued" else "מתחיל…"))[:70]
                lines.append(f"     {sub}" + (f"  ·  {int(p * 100)}%" if p is not None else ""))
                if len(rows) < 4:
                    rows.append([{"text": f"🛑 ביטול #{j.id}", "callback_data": f"cj:x:{j.id}"}])
            elif j.status == "failed" and j.detail:
                lines.append(f"     {friendly(j.detail, 'jobs list')[:70]}")
                if n > 1 and j.fn and len(rows) < 6:
                    rows.append([{"text": f"🔁 נסה שוב #{j.id}", "callback_data": f"cj:re:{j.id}"}])
        active = any(j.active for j in jobs)
        rows.append([{"text": "🧹 ניקוי הצ'אט", "callback_data": "cj:clean"}])
        if active:
            lines += ["", "מתעדכן לבד כל 3 שניות."]
        return Frame("\n".join(lines), rows, not active)

    async def _run(self, job: Job, fn, heavy: bool = True, lane: str | None = None):
        workdir = None
        note = ""                                  # the old one-line notification, for jobs without a card
        try:
            await self._open_card(job)
        except Exception as e:  # noqa: BLE001 - the job runs even when its card could not be shown
            log.warning("job card failed: %s", e)
        perf = getattr(self.hub, "perf", None)
        ksem = perf.kind_sem(job.kind) if perf is not None else None       # concurrency_limit (wave 8)
        retry = perf.run_with_retry if perf is not None else (lambda j, call: call())   # job_retry (wave 8)
        try:
            if ksem is not None and ksem.locked():
                job.detail = "ממתין בתור…"
            async with (ksem if ksem is not None else contextlib.nullcontext()):
                if lane:
                    job.detail = "ממתין בתור…"
                    async with self._lane(lane):
                        job.status, job.started = "running", time.time()
                        job.detail = ""
                        await retry(job, lambda: fn(job, None))
                elif heavy:
                    async with self.sem:
                        job.status, job.started = "running", time.time()
                        workdir = tmpclean.make_workdir(self.s, "job")
                        await retry(job, lambda: fn(job, workdir))
                else:                                   # light I/O jobs (group history) never wait behind downloads
                    job.status, job.started = "running", time.time()
                    await retry(job, lambda: fn(job, None))
            job.status = "done"
            note = f"✅ {job.name()} · משימה #{job.id} הסתיימה\n{job.result}".strip() if job.result else ""
        except asyncio.CancelledError:
            job.status = "cancelled"
            job.result = "בוטל לבקשתך."
            note = f"🛑 משימה {job.id} בוטלה."
        except (MediaError, JobError, TgUserError, HistoryError, MovieError) as e:
            job.status, job.result = "failed", friendly(str(e), f"{job.kind} #{job.id}")    # errors_he
            note = f"❌ משימה {job.id} נכשלה: {job.result}"
        except AllProvidersFailed:
            job.status, job.result = "failed", "כל מנועי ה-AI לא זמינים כרגע."
            note = f"❌ משימה {job.id}: כל מנועי ה-AI לא זמינים כרגע."
        except TGError as e:
            he = friendly(e.description, f"{job.kind} #{job.id} telegram")
            job.status, job.result = "failed", f"השליחה לטלגרם נכשלה: {he}"
            note = f"❌ משימה {job.id}: {job.result}"
        except Exception as e:  # noqa: BLE001
            from .tguser.governor import GovernorHalted
            if isinstance(e, GovernorHalted):
                job.status, job.result = "failed", str(e)
                note = f"⛔️ משימה {job.id}: {e}"
            else:
                log.exception("job crashed")
                await self.hub.monitor.report(e, f"משימה {job.kind} #{job.id}")
                job.status, job.result = "failed", "שגיאה פנימית. הדיווח נשלח למנהל."
                note = f"❌ משימה {job.id} נכשלה בגלל שגיאה פנימית."
        finally:
            if workdir:
                shutil.rmtree(workdir, ignore_errors=True)
            job.ended = time.time()
            if job.status in ("failed", "cancelled"):
                job.detail = job.result
        if not await self._close_card(job) and note:
            await self._notify(job.user_id, note)
        elif job.kind not in ("catalog", "sync", "scan") and job.status in ("done", "failed") and getattr(self.hub, "community", None):
            await self.hub.community.job_done(job.user_id, f"{job.name()} #{job.id}", job.ended - (job.started or job.ended),
                                              job.status == "done")

    # ------------------------------------------------------------ upload
    async def _send_one(self, uid, path, caption, as_video, mt, progress=None) -> dict:
        if os.path.getsize(path) <= BOT_API_LIMIT:
            return await self.tg.send_file_path(uid, path, caption, as_video)
        return await mtproto.send_big(self.s.tg_api_id, self.s.tg_api_hash, self.s.bot_token,
                                      uid, path, caption, as_video, progress=progress)

    async def _via_vault(self, uid: int, path: str, caption: str, as_video: bool, kind: str, ref: str) -> dict | None:
        """vault_group (2.31.0): the file goes into its topic in the storage group, and the user gets a copy of it.
        None when there is no storage group (or it refused): then the file goes to the user directly."""
        v = getattr(self.hub, "vault", None)
        if v is None or not v.ready():
            return None
        try:
            m = await v.put_path(path, caption, kind=kind, as_video=as_video, ref=ref)
        except Exception as e:  # noqa: BLE001 - the storage group is a bonus: the user still gets the file
            log.warning("vault upload: %s", e)
            await v.news("⚠️ לא הצלחתי לשמור קובץ במחסן: " + friendly(str(getattr(e, "description", e)), "vault"))
            return None
        if not m:
            return None
        await v.send_to(uid, int(m["chat"]["id"]), int(m["message_id"]), caption)
        return m

    async def deliver(self, uid: int, path: str, caption: str, as_video: bool = False, index: bool = False,
                      kind: str = "document", ref: str = "", progress=None):
        """Any size: <=50MB plain Bot API; <=2GB via MTProto (Telethon with the bot token); bigger is split.
        With a storage group the file is kept there first (by topic), and the user gets a copy."""
        size = os.path.getsize(path)
        mt = mtproto.configured(self.s.tg_api_id, self.s.tg_api_hash)
        is_video = path.lower().endswith((".mp4", ".mkv", ".mov", ".webm", ".avi"))
        limit = BIG_LIMIT if mt else BOT_API_LIMIT
        sent: list[dict] = []
        if size <= limit:
            m = await self._via_vault(uid, path, caption, as_video, kind, ref)
            sent.append(m if m else await self._send_one(uid, path, caption, as_video, mt, progress))
        else:
            if is_video:   # cut by time, no re-encode: every part stays playable on its own
                parts = await net.split_video(path, int(limit * 0.9), limit)
            else:          # binary parts: joined later with  cat name.* > name
                part_bytes = int(limit * 0.95)
                n = -(-size // part_bytes)
                if not mt and n > MAX_PARTS_WITHOUT_MTPROTO:
                    raise MediaError(f"הקובץ ({size // 2**20}MB) יתפצל ליותר מ-{MAX_PARTS_WITHOUT_MTPROTO} חלקים. "
                                     "כדי לשלוח קבצים של עד 2GB בחלק אחד צריך להגדיר TG_API_ID ו-TG_API_HASH.")
                parts = await net.split_file(path, part_bytes)
            for i, p in enumerate(parts, 1):
                note = f"{caption}\n(חלק {i}/{len(parts)})"
                if not is_video:
                    note += f"\nאיחוד: cat {os.path.basename(path)}.* > {os.path.basename(path)}"
                sent.append(await self._send_one(uid, p, note, as_video, mt, progress))
        if index:
            for m in sent:
                filelib.index_message(self.hub.db, m)
        return sent

    async def _do_sync(self, job: Job, ref: str, via: str = "me"):
        job.detail = "מתחבר לחשבון הסריקה…" if via == "scan" else "מתחבר לחשבון שלך…"

        def progress(stats):
            job.detail = f"נשלפו {stats.fetched:,} הודעות (עד {stats.last_date[:10]})"

        async def nap(seconds: float):
            job.detail = f"⏳ טלגרם ביקשה להמתין {int(seconds)} שניות, ממשיך אוטומטית"
            await asyncio.sleep(seconds)

        gx = getattr(self.hub, "groups", None)
        rid = gx.run_start("sync", 0, str(ref)) if gx and (features.on("scan_report") or features.on("scan_history")) else 0
        try:
            stats, g = await (self._reader(via) or self.hub.tguser).sync_group(ref, progress=progress, sleep=nap)
        except BaseException as e:
            if rid:                                   # scan_history: a failed or stopped scan is in the list too
                gx.run_end(rid, error=("נעצרה" if isinstance(e, asyncio.CancelledError) else str(e)) or type(e).__name__)
            raise
        job.title = g.get("title") or job.title
        job.detail = f"{g['total']:,} הודעות במאגר"
        job.result = summary_he(stats, g)
        built = {}
        try:                                          # new files in the group go straight into the movie catalog
            built = await self.hub.movies.build_async() or {}
        except Exception as e:  # noqa: BLE001
            log.warning("catalog update after sync failed: %s", e)
        if rid:                                       # scan_report: what came in, what was refused and why
            rej = max(built.get("processed", 0) - built.get("files", 0), 0)
            reasons = {"לא זוהה כסרט או סדרה": max(rej - built.get("blocked", 0), 0), "ברשימה השחורה": built.get("blocked", 0)}
            reasons.update(accuracy_reasons(built))
            gx.db.x("UPDATE scan_runs SET chat_id=?, title=? WHERE id=?", (g.get("chat_id") or 0, g.get("title") or "", rid), mark_dirty=False)
            gx.run_end(rid, found=stats.fetched, added=built.get("new_titles", 0), rejected=rej, reasons={k: v for k, v in reasons.items() if v})
            if features.on("scan_report"):
                job.result += "\n📋 " + gx.report_text(gx.runs(1)[0])
        cid = g.get("chat_id")
        if cid in self.hub.music.music_groups() and self.hub.music.store():   # a music group: its new songs too
            try:
                res = await self.hub.music.import_group(cid)
                if res["added"]:
                    job.result += f"\n🎵 נוספו {res['added']:,} שירים חדשים לספרייה."
            except Exception as e:  # noqa: BLE001
                log.warning("music import after sync failed: %s", e)

    async def _do_music(self, job: Job, chat_id: int):
        job.detail = "קורא את קובצי השמע של הקבוצה…"
        res = await self.hub.music.import_group(chat_id, progress=lambda t: setattr(job, "detail", t))
        job.detail = f"נוספו {res['added']:,} שירים"
        job.result = (f"🎵 נוספו לספרייה {res['added']:,} שירים חדשים.\n"
                      f"כבר היו בספרייה: {res['same']:,} · לא נראו כמו שירים: {res['skipped']:,}\n"
                      "שיר מהקבוצה נשמר בערוץ המחסן בפעם הראשונה שמנגנים אותו.")
        if res.get("sets"):
            job.result += f"\n🎧 {res['sets']:,} סטים ומחרוזות נכנסו למדף שלהם."
        if res.get("review"):
            job.result += f"\n🔎 {res['review']:,} קבצים לא אומתו מול דיזר ומחכים בתור הבדיקה (/review שירים)."
        if self.s.public_url:
            job.actions = [[{"text": "🎵 פתח את המוזיקה", "web_app": {"url": self.s.public_url + "/music.html"}}]]

    async def _do_catalog(self, job: Job, full: bool, scan: bool):
        mv = self.hub.movies

        def say(text):
            job.detail = text

        report = await mv.run_all(full=full, scan=scan, progress=say)
        cm = getattr(self.hub, "community", None)
        if cm:
            await cm.on_scan_done(report)
        job.detail = report["short"]
        job.result = "\n".join(report["text"].splitlines()[1:]) or report["text"]   # the card already says "done"
        if self.s.public_url:
            job.actions = [[{"text": "🎬 פתח את הסרטים", "web_app": {"url": self.s.public_url + "/movies.html"}}]]

    # ------------------------------------------------------------ job bodies
    async def _send_cached(self, uid: int, row) -> None:
        method, field = {"video": ("sendVideo", "video"), "audio": ("sendAudio", "audio")}.get(
            row["kind"], ("sendDocument", "document"))
        await self.tg.call(method, chat_id=uid, **{field: row["file_id"]}, caption=row["name"][:1000])

    def _remember(self, key: str, sent: "list[dict]") -> None:
        if len(sent) != 1:                      # a file split into parts is not reused
            return
        m = sent[0]
        media = filelib.extract_media(m)
        if not media:
            return
        v = getattr(self.hub, "vault", None)
        if v is not None and v.is_vault((m.get("chat") or {}).get("id")):          # vault_link_cache: kept by message
            v.remember(key, m["chat"]["id"], m["message_id"], media["kind"], media["name"], media["size"])
        if m.get("via_mtproto"):                # a Telethon file id is not a Bot API one: only the copy above is kept
            return
        self.hub.db.x("INSERT INTO dl_cache(key,kind,file_id,file_unique_id,name,size,added) VALUES(?,?,?,?,?,?,?) "
                      "ON CONFLICT(key) DO UPDATE SET kind=excluded.kind, file_id=excluded.file_id, "
                      "file_unique_id=excluded.file_unique_id, name=excluded.name, size=excluded.size, added=excluded.added",
                      (key, media["kind"], media["file_id"], media["file_unique_id"] or "", media["name"], media["size"],
                       time.time()))

    async def from_cache(self, uid: int, key: str) -> str | None:
        """A link downloaded before in the same quality: sent again at once. -> the file name, or None."""
        v = getattr(self.hub, "vault", None)
        hit = v.cached(key) if v is not None else None
        if hit:
            try:
                await v.send_to(uid, hit["chat_id"], hit["msg_id"])
                return hit["name"]
            except TGError:                      # the message was deleted from the storage group
                v.forget(key)
        row = self.hub.db.one("SELECT * FROM dl_cache WHERE key=?", (key,))
        if row:
            try:
                await self._send_cached(uid, row)
                return row["name"]
            except TGError:                      # the old file is gone from Telegram: download again
                self.hub.db.x("DELETE FROM dl_cache WHERE key=?", (key,))
        return None

    def cached_key(self, key: str) -> bool:
        v = getattr(self.hub, "vault", None)
        return bool((v is not None and v.cached(key)) or self.hub.db.one("SELECT 1 FROM dl_cache WHERE key=?", (key,)))

    async def _do_download(self, job: Job, url: str, audio: bool, quality: str = "720", fmt: str = "mp3",
                           bitrate: int = 192, workdir: str | None = None, fmt_id: str = "", meta: dict | None = None,
                           subs: dict | None = None, key: str = ""):
        key = key or net.link_key(url, audio, quality, fmt, bitrate, fmt_id=fmt_id, subs=subs)
        name = await self.from_cache(job.user_id, key)
        if name:                                # the same link in the same quality: no second download
            job.detail = name
            job.result = (f"♻️ הקישור הזה כבר הורד בעבר באותה איכות, אז שלחתי את הקובץ הקיים בלי להוריד שוב: {name}")
            return
        job.detail = "ממתין בתור…"
        async with self.sem:
            workdir = tmpclean.make_workdir(self.s, "dl")
            try:
                job.detail = "מוריד…"

                def progress(done, total):
                    job.detail = f"מוריד… {done // 2**20}MB" + (f" מתוך {total // 2**20}MB" if total else "")

                path = await net.fetch(url, workdir, self.s.max_download_mb or NO_LIMIT_MB, audio, progress,
                                       quality=quality, fmt=fmt, bitrate=bitrate, **({"fmt_id": fmt_id} if fmt_id else {}))
                extra = getattr(self.hub, "dl_extras", None)       # 2.33.0: lyrics in songs, subtitles in videos
                sidecars: list[str] = []
                if extra is not None:
                    job.detail = "מוסיף פרטים לקובץ…"
                    path, sidecars = await extra.finish(job, path, workdir, audio=audio, meta=meta or {}, subs=subs or {},
                                                        url=url)
                job.detail = "מעלה לטלגרם…"
                name = os.path.basename(path)

                def up(done, total):
                    job.detail = f"מעלה לטלגרם… {done // 2**20}MB" + (f" מתוך {total // 2**20}MB" if total else "")

                kind = "audio" if audio else ("video" if path.lower().endswith((".mp4", ".mkv", ".webm", ".mov")) else "document")
                sent = await self.deliver(job.user_id, path, name, as_video=False, index=True, kind=kind, ref=key,
                                          progress=up)
                for sc in sidecars:                                  # a .srt / .lrc next to the file
                    await self.deliver(job.user_id, sc, os.path.basename(sc), kind="document", ref=key + ":side")
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
        self._remember(key, sent)
        job.detail = name
        job.result = f"📥 {name}\nהקובץ נשלח למטה, ונוסף גם לחיפוש הקבצים." + (f"\n{job.note}" if job.note else "")

    async def _do_clip(self, job: Job, workdir: str, url: str, start: str, end: str):
        job.detail = "מוריד את המקור…"
        src = await net.fetch(url, workdir, self.s.max_download_mb or NO_LIMIT_MB)
        job.detail = "חותך…"
        out = await net.cut_clip(src, start, end, os.path.join(workdir, "clip.mp4"))
        job.detail = "מעלה…"
        await self.deliver(job.user_id, out, f"קטע {start}-{end}", as_video=True)
        job.result = "✂️ הקטע מוכן ונשלח למטה."

    async def _do_video(self, job: Job, workdir: str, topic: str, lang: str, scenes: int, style: str):
        job.detail = "כותב תסריט…"
        script = await video.write_script(self.hub.router, topic, lang, scenes, style)
        out = await video.make_video(script, workdir, brand=self.s.video_brand,
                                     progress=lambda m: setattr(job, "detail", m))
        job.detail = "מעלה…"
        await self.deliver(job.user_id, out, video.caption_for(script), as_video=True)
        job.detail = script.title
        job.result = f"🎞 {script.title}\nהסרטון נשלח למטה. הכותרת, התיאור והתגיות נמצאים בכיתוב שלו."
