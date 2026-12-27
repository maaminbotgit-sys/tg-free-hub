"""2.34.0 copying into the storage group (section 10.8-10.9).

vault_bg_copy  what someone asked for or watched is copied at once (TitlePosts.touch, prio 1). Everything else is copied
               in the background: the popular and the new first, with a daily ceiling (settings: per_day), from where
               it stopped (what was placed is in the database), with a progress card in 📣 edited in place. Files from
               groups the bot isn't in go through the account (bridge), slowly and under the governor.
vault_songs    every song found in the music groups goes to 🎵 with its cover, artist and album (and year when known);
               what was played first, the rest in the background. Sets and mixes get a thread of their own in 🎵.
2.40.0         twins (vault_dedupe) count as placed. The round's size and pace follow the speed (🐢 / ⚡ / 🚀) and 📣 shows
               the real rate. vault_bulk_forward (🚀 only): the SEPARATE scanning account forwards up to 100 files from
               a source group straight into the storage group's topic in one request (messages.forwardMessages with
               top_msg_id, drop_author, drop_media_captions); it starts at a medium pace and goes up while Telegram is
               quiet, slows down on FloodWait and stops everything on PEER_FLOOD (app/speed.py). Its captions (title,
               episode, quality, name, without links) are written afterwards by the same account, at an editing pace.
               Nothing is deleted or changed in the source groups.
2.46.0         personal_forward: BOTH accounts forward straight into the storage. Each group goes to the account that
               is in it and free soonest (its own pause), so the two take turns; the personal account more gently (a
               batch of 20, 45 seconds between its batches, 3,000 a day; never at 🐢), and a restriction stops only it
               (3 days). Each account writes the captions of the files it forwarded.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time

from . import features
from .telegram import TGError

log = logging.getLogger("vault.copy")
SLOW_ADULT_BATCH = 10           # 2.51.1: files a round into the adult group at 🐢, by the scan account

SCHEMA = """
CREATE TABLE IF NOT EXISTS vault_songs(track_id INTEGER PRIMARY KEY, msg_id INTEGER NOT NULL, added REAL NOT NULL);
"""


class VaultCopy:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._task: asyncio.Task | None = None
        self._fwd_miss: set[int] = set()        # 🚀: sources that didn't arrive by forwarding (the usual way for them)

    # ------------------------------------------------------------------ the daily ceiling
    def _day(self) -> str:
        return time.strftime("%Y%m%d")

    def used_today(self) -> int:
        return int(self.db.meta_get(f"vcopy:{self._day()}", "0") or 0)

    def _use(self, n: int) -> None:
        self.db.meta_set(f"vcopy:{self._day()}", str(self.used_today() + n))

    def per_day(self) -> int:
        """The daily ceiling of files the PERSONAL account sends to the bot (bridges). 2.40.2: only those count;
        files the bot can already see (its library, the storage group's copies, songs) go on all day, at Telegram's
        pace. The scanning account's batches (🚀) have a ceiling of their own (fwd_*)."""
        return int(features.cfg("vault_bg_copy", "per_day", 300) or 300)

    def left_today(self) -> int:
        return max(0, self.per_day() - self.used_today())

    def fwd_used_today(self) -> int:
        return int(self.db.meta_get(f"vfwd:{self._day()}", "0") or 0)

    def fwd_left_today(self) -> int:
        sp = getattr(self.hub, "speed", None)
        cap = sp.max_per_day() if sp is not None else 0
        return max(0, cap - self.fwd_used_today())

    # ------------------------------------------------------------------ 2.46.0: both accounts forward
    PERSONAL = "personal_forward"

    def p_used_today(self) -> int:
        return int(self.db.meta_get(f"pfwd:{self._day()}", "0") or 0)

    def p_per_day(self) -> int:
        return int(features.cfg(self.PERSONAL, "per_day", 3000) or 0)

    def p_left_today(self) -> int:
        return max(0, self.p_per_day() - self.p_used_today())

    def _meta_time(self, key: str) -> float:
        try:
            return float(self.db.meta_get(key, "0") or 0)
        except ValueError:
            return 0.0

    def personal_ok(self) -> bool:
        """The personal account forwards too (⚡ / 🚀 only, under its own ceiling, not while it waits or is stopped)."""
        if not features.on(self.PERSONAL):
            return False
        sp = getattr(self.hub, "speed", None)
        if sp is None or not features.on("vault_speed") or sp.preset() not in ("fast", "max") or sp.halted():
            return False
        tgu = getattr(self.hub, "tguser", None)
        if tgu is None or not tgu.configured():
            return False
        now = time.time()
        if self._meta_time("pfwd:stop") > now or self._meta_time("pfwd:until") > now:
            return False
        return self.p_left_today() > 0

    def scan_ok(self) -> bool:
        sp = getattr(self.hub, "speed", None)
        if getattr(self, "_slow_adult", False) and sp is not None and not sp.halted():   # 2.51.1: 🐢, the adult group only
            g2 = getattr(self.hub, "g2", None)
            return bool(g2 is not None and features.on("scan_account") and g2.scan_user.configured()) and self.fwd_left_today() > 0
        return sp is not None and sp.bulk_forward_ok() and self.fwd_left_today() > 0

    def accounts_for(self, chat: int) -> list[str]:
        """The accounts that may forward from this group now: "scan" (it is in the group, or nobody knows yet) and/or
        "me" (the personal account scanned it, so it is there)."""
        out = []
        unknown = False
        if self.scan_ok() and self.can_forward_from(chat):
            ss = getattr(self.hub, "scansetup", None)
            st = ss.state(chat) if ss is not None and ss.on() else "in"
            if st in ("in", "joined"):
                out.append("scan")
            elif not st:
                unknown = True
        if self.personal_ok() and self.can_forward_from(chat, "me"):
            out.append("me")
        if unknown and "me" not in out:
            out.append("scan")                                 # nobody knows: it tries (and learns)
        return out

    def _pause(self, acct: str) -> float:
        if acct == "scan":
            return float(self.hub.speed.ramp().get("pause", 20))
        pause = float(features.cfg(self.PERSONAL, "pause", 45) or 45)
        return max(20.0, pause * 2 / 3) if self.hub.speed.preset() == "max" else pause

    def _next_free(self, acct: str) -> float:
        return self.__dict__.setdefault("_last_fwd", {}).get(acct, 0.0) + self._pause(acct)

    def pick_account(self, chat: int) -> str:
        """Of the accounts that may forward from this group, the one free soonest (the scan account on a tie)."""
        accts = self.accounts_for(chat)
        if not accts:
            return ""
        return min(accts, key=lambda a: (self._next_free(a), 0 if a == "scan" else 1))

    def batch_for(self, acct: str) -> int:
        if getattr(self, "_slow_adult", False) and acct == "scan":
            return max(1, min(SLOW_ADULT_BATCH, self.fwd_left_today()))
        if acct == "me":
            return max(1, min(int(features.cfg(self.PERSONAL, "batch", 20) or 20), 100, self.p_left_today()))
        return max(1, min(100, int(self.hub.speed.ramp().get("batch", 20)), self.fwd_left_today()))

    def placed_v(self) -> set[int]:
        """What is in the storage group, and twins of it (never sent: 2.40.0)."""
        placed = {r["source_id"] for r in self.db.q_side("SELECT source_id FROM vp_files WHERE tkey='v'")}
        dd = getattr(self.hub, "dedupe", None)
        if dd is not None:
            placed |= dd.twins("v")
            placed |= dd.samples()                     # 2.40.4: samples / trailers are never sent
        return placed

    def pace(self) -> dict:
        """How big a background round is and how long between rounds, by the speed."""
        per_round = int(features.cfg("vault_bg_copy", "per_round", 20) or 20)
        every = float(features.cfg("vault_bg_copy", "every_min", 10) or 10)
        sp = getattr(self.hub, "speed", None)
        p = sp.preset() if sp is not None and features.on("vault_speed") else "slow"
        if p == "max":
            return {"per_round": max(per_round, 600), "every_min": 1.0, "gap": 1.0}
        if p == "fast":
            return {"per_round": max(per_round, 120), "every_min": max(1.0, every / 4), "gap": 2.0}
        return {"per_round": per_round, "every_min": every, "gap": float(features.cfg("vault_bg_copy", "gap", 4) or 4)}

    WAIT_TTL = 300                     # 2.40.4: the count is worked out in the database, at most every 5 minutes

    def waiting(self, fresh: bool = False) -> dict:
        """How many titles and songs still wait to be copied into the storage group. 2.40.4: counted inside the
        database (2.40.2 loaded every source into memory, every round) and kept for 5 minutes."""
        posts = self.hub.vault_posts
        t = posts.target("v")
        if t is None:
            return {"titles": 0, "songs": 0}
        cached = getattr(self, "_wait_cache", None)
        if cached and not fresh:
            if time.monotonic() - cached[0] >= self.WAIT_TTL:
                self._recount()                         # 2.40.6: counted again in a thread; this once the last count
            return dict(cached[1])
        twins = "AND NOT EXISTS (SELECT 1 FROM vp_twins w WHERE w.tkey='v' AND w.source_id=s.id) " if self._has("vp_twins") else ""
        samples = "AND NOT EXISTS (SELECT 1 FROM sample_sources x WHERE x.source_id=s.id) " if self._has("sample_sources") else ""
        row = self.db.q_side("SELECT COUNT(DISTINCT s.movie_id) c, COUNT(*) f FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                             "WHERE m.hidden=0 AND m.rflags=0 AND NOT EXISTS (SELECT 1 FROM vp_files f WHERE f.tkey='v' "
                             "AND f.source_id=s.id) " + twins + samples)[0]
        titles, files = row["c"], row["f"]
        songs = self.db.one("SELECT COUNT(*) c FROM music_tracks WHERE status='ready' AND file_id!='' AND id NOT IN "
                            "(SELECT track_id FROM vault_songs)")["c"]
        out = {"titles": int(titles or 0), "songs": int(songs or 0), "files": int(files or 0)}
        self._wait_cache = (time.monotonic(), out)
        return dict(out)

    def _recount(self) -> None:
        t = getattr(self, "_wait_task", None)
        if t is not None and not t.done():
            return
        try:
            self._wait_task = asyncio.get_running_loop().create_task(asyncio.to_thread(self.waiting, True))
        except RuntimeError:                            # no loop (a script): counted here
            self._wait_cache = None

    def _has(self, table: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))

    # ------------------------------------------------------------------ one batch
    async def run_batch(self, limit: int = 40, progress=None) -> int:
        """Up to `limit` files (and the daily ceiling). -> how many were copied."""
        if not features.on("vault_bg_copy"):
            return 0
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None or posts.target("v") is None:
            return 0
        limit = int(limit)
        done = 0
        t_v = posts.target("v")
        personal = self.hub.tguser.configured()
        b0 = posts.bridged
        posts.bridge_cap = self.left_today()             # 2.40.2: only the personal account's sends count
        self.last_bridged = 0
        try:
            r = await posts.run_queue(limit=50, bridge=personal and posts.bridge_cap > 0)   # asked-for and changed first
            done += r["files"]
            placed = await asyncio.to_thread(self.placed_v)
            account = (personal and posts.bridge_cap > 0) or self.bulk_ok(t_v)
            if account:
                sql = ("SELECT m.id FROM movies m WHERE m.hidden=0 AND m.rflags=0 AND EXISTS (SELECT 1 FROM movie_sources s "
                       "WHERE s.movie_id=m.id) ORDER BY m.send_count DESC, m.added DESC LIMIT 2000")
            else:                                        # no account sends left today: what the bot can copy by itself
                sql = ("SELECT m.id FROM movies m WHERE m.hidden=0 AND m.rflags=0 AND m.id IN (SELECT s.movie_id FROM movie_sources s "
                       "WHERE (s.file_row>0 OR s.chat_id IN (SELECT chat_id FROM bot_groups WHERE member=1)) "      # 2.44.0
                       "AND NOT EXISTS (SELECT 1 FROM vp_files f WHERE f.tkey='v' AND f.source_id=s.id)) "
                       "ORDER BY m.send_count DESC, m.added DESC LIMIT 2000")
            rows = await asyncio.to_thread(self.db.q_side, sql)
            for row in rows:
                if done >= limit:
                    break
                if posts.huge(row["id"]):
                    continue
                srcs = self.db.q("SELECT id, file_row, src, chat_id FROM movie_sources WHERE movie_id=?", (row["id"],))
                left = [s for s in srcs if s["id"] not in placed]
                if not left:
                    continue
                can_bridge = personal and posts.bridge_cap > 0
                bulk = self.bulk_ok(t_v)
                bj = getattr(self.hub, "botjoin", None)
                direct = bj is not None and bj.on() and any(s["src"] == "grp" and bj.member(int(s["chat_id"] or 0)) for s in left)
                if not (can_bridge or bulk or direct) and not any(s["file_row"] for s in left):
                    continue
                before = posts.bridged
                try:
                    n = await posts.place_title("v", row["id"], bridge=can_bridge, bulk=bulk)
                except Exception as e:  # noqa: BLE001 - the next title; this one waits for the next round
                    log.info("bg copy %s: %s", row["id"], e)
                    continue
                done += n
                if progress and n:
                    progress(done)
                if posts.bridged > before:
                    await asyncio.sleep(self.pace()["gap"])                          # gentle on the account
            if done < limit and features.on("vault_songs"):
                done += await self.songs(limit - done)
        finally:
            posts.bridge_cap = None
            self.last_bridged = posts.bridged - b0
            self._use(self.last_bridged)
        return done

    # ------------------------------------------------------------------ songs (🎵)
    async def songs(self, limit: int = 20) -> int:
        v = self.hub.vault
        cid, thread = v.chat_id(), v.topic("music")
        if not cid or not thread:
            return 0
        posts = self.hub.vault_posts
        cols = {r[1] for r in self.db.conn.execute("PRAGMA table_info(music_tracks)").fetchall()}
        shelf = "shelf" if "shelf" in cols else "''"
        rows = self.db.q(f"SELECT *, {shelf} AS shelf_ FROM music_tracks WHERE status='ready' AND file_id!='' AND id NOT IN "
                         "(SELECT track_id FROM vault_songs) ORDER BY plays DESC, ready_at DESC LIMIT ?", (int(limit),))
        n = 0
        for t in rows:
            cap = "🎵 " + " – ".join(x for x in (t["artist"], t["title"]) if x)
            if t["album"]:
                cap += f"\n💿 {t['album']}"
            year = t["year"] if "year" in t.keys() and t["year"] else 0
            if year:
                cap += f" ({year})"
            p = {"message_thread_id": thread, "disable_notification": True, "caption": cap[:1000]}
            if t["shelf_"] == "sets":
                p["reply_parameters"] = {"message_id": await self._sets_head(cid, thread), "allow_sending_without_reply": True}
            try:
                if t["chat_id"] and t["message_id"]:
                    m = await posts.send(cid, "copyMessage", from_chat_id=t["chat_id"], message_id=t["message_id"], **p)
                else:
                    m = await posts.send(cid, "sendAudio", audio=t["file_id"], title=t["title"][:64], performer=t["artist"][:64], **p)
            except TGError as e:
                try:
                    m = await posts.send(cid, "sendAudio", audio=t["file_id"], **p)
                except TGError:
                    log.info("song %s: %s", t["id"], e)
                    continue
            mid = int((m or {}).get("message_id") or 0)
            if mid:
                self.db.x("INSERT OR REPLACE INTO vault_songs(track_id,msg_id,added) VALUES(?,?,?)", (t["id"], mid, time.time()),
                          mark_dirty=False)
                v._record("music", cid, mid, f"{t['artist']} - {t['title']}", t["size"], f"song:{t['id']}")
                n += 1
        return n

    async def _sets_head(self, cid: int, thread: int) -> int:
        k = "vault_sets_head"
        mid = int(self.db.meta_get(k, "0") or 0)
        if mid:
            return mid
        m = await self.hub.vault_posts.send(cid, "sendMessage", text="🎧 <b>סטים ומחרוזות</b>\nכל הסטים, המיקסים והמחרוזות, כתשובות להודעה הזו.",
                                            parse_mode="HTML", message_thread_id=thread, disable_notification=True)
        mid = int((m or {}).get("message_id") or 0)
        self.db.meta_set(k, str(mid))
        return mid

    # ------------------------------------------------------------------ the background loop
    async def loop(self) -> None:
        await asyncio.sleep(90)
        while True:
            got = 0
            try:
                got = await self.round()
            except Exception as e:  # noqa: BLE001
                log.warning("bg copy round: %s", e)
            await self.nap(self.rest(got))

    async def nap(self, seconds: float) -> bool:
        """The break between rounds; a new file that arrived live (wake) ends it at once. -> True when woken."""
        ev = self.__dict__.get("_wake_ev")
        if ev is None:
            ev = self._wake_ev = asyncio.Event()
        try:
            await asyncio.wait_for(ev.wait(), timeout=max(0.0, seconds))
            woke = True
        except asyncio.TimeoutError:
            woke = False
        ev.clear()
        return woke

    def wake(self) -> None:
        """2.40.4: new files came in live (the personal account or the scan account): the next round starts now."""
        ev = self.__dict__.get("_wake_ev")
        if ev is not None:
            ev.set()

    def rest(self, got: int) -> float:
        """Seconds until the next round. 2.40.2: with ⚡ / 🚀 the next round starts at once while there is work (the
        pace of every group still holds); with 🐢, or when nothing moved, the usual break."""
        sp = getattr(self.hub, "speed", None)
        fast = sp is not None and features.on("vault_speed") and sp.preset() in ("fast", "max")
        return 5.0 if got and fast else self.pace()["every_min"] * 60

    # ------------------------------------------------------------------ 2.49.0: ⏸ stop sending to the storage
    def paused(self) -> bool:
        return self.db.meta_get("vcopy:paused", "") == "1"

    def set_paused(self, on: bool) -> None:
        self.db.meta_set("vcopy:paused", "1" if on else "")
        if not on:
            self.wake()

    def pause_button(self) -> dict:
        return ({"text": "▶️ להמשיך לשלוח למחסן", "callback_data": "vc:resume"} if self.paused()
                else {"text": "⏸ לעצור שליחה למחסן", "callback_data": "vc:pause"})

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, mid: int | None) -> None:
        tg = self.hub.tg
        on = data == "vc:pause"
        self.set_paused(on)
        try:
            await tg.call("answerCallbackQuery", callback_query_id=cb_id,
                          text="⏸ השליחה למחסן נעצרה" if on else "▶️ השליחה למחסן ממשיכה")
        except Exception:  # noqa: BLE001
            pass
        vault = getattr(self.hub, "vault", None)
        if vault is not None:
            try:
                await vault.control_message()                     # the pinned banner shows the other button now
            except Exception as e:  # noqa: BLE001
                log.info("pause banner: %s", e)
        if mid and chat != (vault.chat_id() if vault is not None else 0):
            try:
                await tg.call("editMessageText", chat_id=chat, message_id=mid, text=self.status_text(),
                              reply_markup={"inline_keyboard": [[self.pause_button()]]})
            except Exception:  # noqa: BLE001
                pass

    async def round(self) -> int:
        """One background round: changed titles in every group, then the next files for the storage group."""
        try:                                                             # 2.36.0: the pinned banner is always there
            await self.hub.vault.ensure_control()
        except Exception as e:  # noqa: BLE001
            log.info("vault banner: %s", e)
        if self.paused():                                                # 2.49.0: ⏸ - nothing goes to the storage
            return 0
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None or not features.on("vault_posts"):
            return 0
        try:                                                             # 2.36.0: old posts put in quality order, a few a round
            await posts.quality_sweep()
        except Exception as e:  # noqa: BLE001
            log.info("quality sweep: %s", e)
        if not (features.on("vault_bg_copy") and posts.target("v") is not None):
            r = await posts.run_queue(limit=30, bridge=False)            # only what the bot can already copy
            return r["files"]
        t0 = time.monotonic()
        got = await self.run_batch(self.pace()["per_round"])
        try:                                                             # 2.50.0: the adult and private groups too
            got += await self.run_places(max(10, self.pace()["per_round"] // 2))
        except Exception as e:  # noqa: BLE001
            log.info("places copy: %s", e)
        v = self.hub.vault
        if got:
            mins = max(time.monotonic() - t0, 1.0) / 60
            self._rate = got / mins
            await v.news(self.status_text(), key="bgcopy")
        if self.left_today() <= 0 and self.hub.tguser.configured():
            await self._tell_once(f"bgcap:{self._day()}", self.cap_text())
        return got

    def status_text(self) -> str:
        w = self.waiting()
        sp = getattr(self.hub, "speed", None)
        speed = f" · מהירות {sp.label()}" if sp is not None and features.on("vault_speed") else ""
        rate = getattr(self, "_rate", 0.0)
        lines = (["⏸ השליחה למחסן עצורה. ‎\"▶️ להמשיך לשלוח למחסן\" כדי להמשיך."] if self.paused() else []) + [
                 f"📥 העתקה למחסנים{speed}" + (f" · קצב אמיתי {rate:,.0f} קבצים בדקה" if rate else ""),
                 f"דרך החשבון האישי היום: {self.used_today():,} מתוך {self.per_day():,} (שליחה לבוט)"]
        if self.scan_ok() or self.fwd_used_today():
            lines.append(f"🚀 חשבון הסריקה ישר למחסן היום: {self.fwd_used_today():,}")
        if self.personal_ok() or self.p_used_today():                # 2.46.0: the personal account forwards too
            lines.append(f"👤 החשבון האישי ישר למחסן היום: {self.p_used_today():,} מתוך {self.p_per_day():,}")
        lines.append(f"ממתינים: {w['titles']:,} כותרים · {w['songs']:,} שירים")
        eta = self.eta_line(w.get("files", 0))
        if eta:
            lines.append(eta)                                    # 2.45.0: how long the rest takes, at the real pace
        oc = getattr(self.hub, "origrecap", None)
        oc_line = oc.line() if oc is not None else ""
        if oc_line:
            lines.append(oc_line)                                # 2.49.0
        pl = self.places_line()
        if pl:
            lines.append(pl)                                     # 2.50.0
        hb = getattr(self.hub, "helpers", None)
        if hb is not None and hb.stats_line():
            lines.append(hb.stats_line())                        # 2.40.4: how much each bot sent today
        bj = getattr(self.hub, "botjoin", None)
        if bj is not None and bj.on():                           # 2.44.0: groups the bot copies from by itself
            c = bj.counts()
            lines.append(f"🤖 הבוט בתוך {c['member']:,} קבוצות מקור ומעתיק מהן בעצמו · נוסף היום ל-{c['today']} · לא אפשרו {c['refused']:,}")
        return "\n".join(lines)

    def placed_since(self, secs: float) -> int:
        r = self.db.q_side("SELECT COUNT(*) c FROM vp_files WHERE tkey='v' AND added>?", (time.time() - secs,))
        return int(r[0]["c"] or 0) if r else 0

    @staticmethod
    def _span(days: float) -> str:
        if days < 1:
            h = max(1, round(days * 24))
            return "שעה" if h == 1 else f"{h} שעות"
        d = round(days) if days >= 2 else round(days, 1)
        return "יום" if d == 1 else f"{d:g} ימים"

    def eta_line(self, files: int) -> str:
        """2.45.0: the files still waiting at the pace of the last day (every way they go: the bot, the scan account, the
        personal account), and at the last 3 hours' pace when that is clearly different (a new speed or account)."""
        if files <= 0:
            return ""
        day = self.placed_since(86400)
        if not day:
            return f"⏱ {files:,} קבצים ממתינים, וביממה האחרונה לא עברו קבצים, אז אין עדיין הערכה."
        out = f"⏱ {files:,} קבצים ממתינים · בקצב של היממה האחרונה ({day:,} קבצים): עוד בערך {self._span(files / day)}"
        h3 = self.placed_since(3 * 3600) * 8
        if h3 and (h3 > day * 1.5 or h3 < day / 1.5):
            out += f" · בקצב של 3 השעות האחרונות: עוד בערך {self._span(files / h3)}"
        return out

    def hours_to_new_day(self) -> int:
        lt = time.localtime()
        left = 24 * 3600 - (lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec)
        return max(1, round(left / 3600))

    def cap_text(self) -> str:
        return (f"⏸ החשבון האישי הגיע היום לתקרה ({self.per_day():,} קבצים שהוא מעביר לבוט). זה כדי לשמור עליו מחסימה של "
                "טלגרם.\n"
                "• קבצים שהבוט כבר רואה ממשיכים לעבור כל היום.\n"
                f"• השאר ממשיכים בעוד כ-{self.hours_to_new_day()} שעות (כשמתחיל יום חדש בשרת), מאיפה שעצרו.\n"
                "• מהר יותר: חשבון סריקה נפרד (/scanlogin) שמעביר ישר למחסן ב-⚡ וב-🚀, או להגדיל את התקרה ב-⚙️ ניהול ← 🧩 תכונות ← "
                "vault_bg_copy (יותר סיכון לחשבון).")

    # ------------------------------------------------------------------ 🚀 the scanning account forwards in batches
    def bulk_ok(self, t: dict | None) -> bool:
        """The scanning account forwards straight into the storage (2.44.0: at ⚡ too, not only at 🚀)."""
        sp = getattr(self.hub, "speed", None)
        key = t.get("key") if t is not None else None
        place = key == "v" or (key in self.OWN_PLACES and features.on("fwd_all_places"))     # 2.50.0
        return (t is not None and place and t.get("layout") != "stream" and features.on("vault_bulk_forward")
                and sp is not None and (self.scan_ok() or self.personal_ok()))

    # 2.50.0 fwd_all_places: the places whose titles never come through the main storage (adult titles go only to
    # the adult group, restricted ones only to the private group), so the accounts forward them there directly. The
    # genre groups take normal titles, which reach the main storage anyway; the bots copy them from there.
    OWN_PLACES = ("a", "o")
    _slow_adult = False

    def waiting_in(self, t: dict, n: int = 40) -> list[int]:
        """Up to n titles that this place wants and still lacks files from a source group."""
        posts = self.hub.vault_posts
        rows = self.db.q_side("SELECT DISTINCT s.movie_id FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
                              "WHERE m.hidden=0 AND s.src='grp' AND NOT EXISTS (SELECT 1 FROM vp_files f WHERE f.tkey=? "
                              "AND f.source_id=s.id) ORDER BY m.send_count DESC, m.added DESC LIMIT 3000", (t["key"],))
        out = []
        for r in rows:
            if posts.wants(t, int(r["movie_id"])):
                out.append(int(r["movie_id"]))
                if len(out) >= n:
                    break
        return out

    async def run_places(self, limit: int = 40) -> int:
        """2.50.0: the accounts forward the next files straight into the adult group and the private group, each
        title only where it belongs. -> how many files arrived."""
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None or not features.on("fwd_all_places") or self.paused():
            return 0
        done = 0
        sp = getattr(self.hub, "speed", None)
        for t in posts.targets():
            # 2.51.1 adult_slow_forward: at 🐢 the scan account still forwards into the adult group, 10 files a round
            slow = (t["key"] == "a" and sp is not None and sp.preset() == "slow" and features.on("adult_slow_forward"))
            self._slow_adult = slow
            try:
                if t["key"] not in self.OWN_PLACES or not self.bulk_ok(t) or done >= limit:
                    continue
                cap = min(limit, SLOW_ADULT_BATCH) if slow else limit
                got = 0
                for mid in await asyncio.to_thread(self.waiting_in, t, cap):
                    if got >= cap or done >= limit or self.paused():
                        break
                    if posts.huge(mid):
                        continue
                    try:
                        n = await posts.place_title(t["key"], mid, bridge=False, bulk=True)
                    except Exception as e:  # noqa: BLE001 - the next title
                        log.info("places copy %s %s: %s", t["key"], mid, e)
                        continue
                    done += n
                    got += n
            finally:
                self._slow_adult = False
        if done:
            k = f"fwdplaces:{self._day()}"
            self.db.meta_set(k, str(int(self.db.meta_get(k, "0") or 0) + done))
        return done

    def places_line(self) -> str:
        n = int(self.db.meta_get(f"fwdplaces:{self._day()}", "0") or 0)
        return f"🔞🔒 למבוגרים ולקבוצה הפרטית הועברו היום {n:,} קבצים ישר מהקבוצות." if n else ""

    @staticmethod
    def _skip_key(chat: int, acct: str = "scan") -> str:
        return f"bulk:skip:{chat}" if acct == "scan" else f"bulk:skip:{acct}:{chat}"

    def _skip_until(self, chat: int, acct: str = "scan") -> float:
        return self._meta_time(self._skip_key(chat, acct))

    async def _scan_cannot_post(self, t: dict, run: list[dict], thread: int, captions: list[str], src_chat: int):
        """2.51.1: the scan account can't post in this storage place (yet): the personal account forwards instead, when it
        may; otherwise the files go the usual way."""
        if self.personal_ok() and self.can_forward_from(src_chat, "me"):
            return await self._forward_personal(t, run, thread, captions, src_chat)
        return None

    def skip_chat(self, chat: int, hours: float = 6, acct: str = "scan") -> None:
        self.db.meta_set(self._skip_key(chat, acct), str(time.time() + hours * 3600))

    def unskip(self, chat: int) -> None:
        """2.46.0: the scan account just got into this group: it forwards from it at once."""
        self.db.meta_set(self._skip_key(chat), "")

    def can_forward_from(self, chat: int, acct: str = "scan") -> bool:
        return self._skip_until(chat, acct) < time.time()

    @staticmethod
    def _forward_request(**kw):
        from telethon.tl.functions.messages import ForwardMessagesRequest
        return ForwardMessagesRequest(**kw)

    async def forward_run(self, t: dict, run: list[dict], thread: int, captions: list[str], acct: str | None = None) -> list[tuple] | None:
        """Up to 100 files of ONE source group (rising message ids) into the storage group's topic, in one request of
        one account (2.46.0: the scan account or the personal one, whichever is in the group and free soonest).
        -> [(source, new message id)] for what arrived, or None (the files go the usual way)."""
        sp = self.hub.speed
        src_chat = int(run[0]["chat_id"])
        acct = acct or self.pick_account(src_chat)
        if not acct:
            return None
        if acct == "me":
            return await self._forward_personal(t, run, thread, captions, src_chat)
        su = self.hub.g2.scan_user
        noto = f"bulk:noto:{t['chat_id']}"
        if float(self.db.meta_get(noto, "0") or 0) > time.time():      # 2.51.1: it is not in that storage place yet
            return await self._scan_cannot_post(t, run, thread, captions, src_chat)
        try:
            c = await su.client()
            to_peer = await su.peer(t["chat_id"])
        except Exception as e:  # noqa: BLE001 - 2.51.1: the storage place, not the source group: the source is not skipped
            log.info("bulk forward: scan account not in %s: %s", t.get("key"), e)
            self.db.meta_set(noto, str(time.time() + 1800))
            ss = getattr(self.hub, "scansetup", None)
            if ss is not None and hasattr(ss, "in_places"):
                try:
                    asyncio.get_running_loop().create_task(ss.in_places(force=True) if t.get("key") != "v" else ss.in_vault(force=True))
                except RuntimeError:
                    pass
            return await self._scan_cannot_post(t, run, thread, captions, src_chat)
        try:
            from_peer = await su.peer(src_chat)
        except Exception as e:  # noqa: BLE001 - the scanning account isn't in one of the groups
            log.info("bulk forward: no access (%s): %s", src_chat, e)
            self.skip_chat(src_chat)
            ss = getattr(self.hub, "scansetup", None)
            if ss is not None:                                     # 2.45.0: it goes there by itself (scan_follow)
                ss.lost(src_chat)
            if ss is None or not ss.on():
                await self._tell_once(f"bulk_access:{t['chat_id']}",
                                      "🚀 חשבון הסריקה לא נמצא בקבוצת המחסן או בקבוצת המקור, ולכן הקבצים עוברים בדרך הרגילה. "
                                      "כדי להעביר בבת אחת, צריך להוסיף את חשבון הסריקה לקבוצת המחסן כחבר שיכול לשלוח הודעות.")
            return None
        await self._wait_turn("scan")
        keep = self._keep_captions(run)
        ids = [int(s["msg_id"]) for s in run]
        rnd = [random.getrandbits(62) for _ in ids]
        kw = {"from_peer": from_peer, "id": ids, "to_peer": to_peer, "random_id": rnd, "silent": True,
              "drop_author": True, "drop_media_captions": not keep}
        if thread:
            kw["top_msg_id"] = int(thread)
        try:
            res = await c(self._forward_request(**kw))
        except Exception as e:  # noqa: BLE001
            from .speed import is_restricted
            from .tguser.governor import flood_of
            self._last_fwd["scan"] = time.monotonic()
            secs = flood_of(e)
            if secs is not None:
                sp.ramp_flood(int(secs))
                log.info("bulk forward: FloodWait %ss", secs)
                return None
            if is_restricted(e):
                await sp.restricted("העברה מרובה מחשבון הסריקה")
                return None
            name = type(e).__name__
            if "Forward" in name or "Protected" in name or "noforwards" in str(e).lower():
                self.skip_chat(src_chat, hours=24 * 30)               # protected content: never by forwarding
                self.skip_chat(src_chat, hours=24 * 30, acct="me")
            else:
                self.skip_chat(src_chat, hours=1)
            log.info("bulk forward %s: %s", src_chat, e)
            return None
        self._last_fwd["scan"] = time.monotonic()
        sp.ramp_ok()
        out = self._arrived(t, run, rnd, captions, res, "scan", keep)
        self._use_fwd(len(out))
        return out

    async def _wait_turn(self, acct: str) -> None:
        """Each account keeps its own pause between its batches, so while one waits the other forwards."""
        last = self.__dict__.setdefault("_last_fwd", {})
        wait = last.get(acct, 0.0) + self._pause(acct) - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        last[acct] = time.monotonic()

    def _keep_captions(self, run: list[dict]) -> bool:
        """2.49.0 orig_captions: the files keep their own captions on the way (then only one with a link is edited)."""
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None or not features.on("orig_captions") or not hasattr(posts, "orig_caption"):
            return False
        return any(posts.orig_caption(dict(s)) for s in run)

    def _arrived(self, t: dict, run: list[dict], rnd: list[int], captions: list[str], res, acct: str,
                 kept: bool = False) -> list[tuple]:
        mapping: dict[int, int] = {}
        msgs: dict[int, object] = {}
        for u in getattr(res, "updates", None) or []:
            if type(u).__name__ == "UpdateMessageID":
                mapping[int(getattr(u, "random_id", 0))] = int(getattr(u, "id", 0))
            m = getattr(u, "message", None)
            if m is not None and getattr(m, "id", None) is not None and not isinstance(m, str):
                msgs[int(m.id)] = m                       # the forwarded message itself: its caption as it arrived
        out = []
        dd = getattr(self.hub, "dedupe", None)
        from .caption_clean import has_links, strip_links
        for s, r, cap in zip(run, rnd, captions):
            mid = mapping.get(r, 0)
            if not mid:
                continue                                  # gone from the source group: the usual way next round
            out.append((s, mid))
            an = getattr(self.hub, "anon", None)
            if an is not None:
                an.record(t["chat_id"], mid, acct)            # 2.50.0: who forwarded it (anonymous messages hide it)
            if dd is None:
                continue
            if kept:                                      # 2.49.0: its own caption came along - edited only if it must be
                m = msgs.get(mid)
                if m is not None:
                    text = getattr(m, "message", "") or ""
                    if text.strip() and not has_links(text, getattr(m, "entities", None) or []):
                        continue                          # clean already: nothing to edit
                    cap = strip_links(text) if text.strip() else cap
            if cap:
                dd.queue_caption(t["chat_id"], mid, cap, by=acct)   # only the account that sent it can edit it
        if dd is not None and out:
            dd.start()
        return out

    async def _forward_personal(self, t: dict, run: list[dict], thread: int, captions: list[str], src_chat: int):
        """2.46.0: the same forward, by the personal account (gently; a restriction stops only it, for 3 days)."""
        tgu = self.hub.tguser
        try:
            c = await tgu.client()
            from_peer = await tgu.peer(src_chat)
            to_peer = await tgu.peer(t["chat_id"])
        except Exception as e:  # noqa: BLE001 - not in the group any more, or not in the storage
            log.info("personal forward: no access (%s): %s", src_chat, e)
            self.skip_chat(src_chat, hours=24, acct="me")
            await self._tell_once(f"pfwd_access:{t['chat_id']}",
                                  "👤 החשבון האישי לא הצליח להגיע למחסן או לקבוצת מקור, אז הקבצים משם עוברים בדרך אחרת. "
                                  "אם הוא לא נמצא במחסן, צריך להוסיף אותו לשם.")
            return None
        await self._wait_turn("me")
        keep = self._keep_captions(run)
        ids = [int(s["msg_id"]) for s in run]
        rnd = [random.getrandbits(62) for _ in ids]
        kw = {"from_peer": from_peer, "id": ids, "to_peer": to_peer, "random_id": rnd, "silent": True,
              "drop_author": True, "drop_media_captions": not keep}
        if thread:
            kw["top_msg_id"] = int(thread)
        try:
            res = await c(self._forward_request(**kw))
        except Exception as e:  # noqa: BLE001
            from .speed import is_restricted
            from .tguser.governor import flood_of
            self._last_fwd["me"] = time.monotonic()
            secs = flood_of(e)
            if secs is not None:
                self.db.meta_set("pfwd:until", str(time.time() + int(secs) + 60))
                log.info("personal forward: FloodWait %ss", secs)
                return None
            if is_restricted(e):
                self.db.meta_set("pfwd:stop", str(time.time() + 3 * 86400))
                await self._tell_once(f"pfwd_stop:{self._day()}", "👤 טלגרם הגבילה את החשבון האישי, אז הוא הפסיק להעביר ישר "
                                                                    "למחסן ל-3 ימים. חשבון הסריקה והבוט ממשיכים.")
                return None
            name = type(e).__name__
            if "Forward" in name or "Protected" in name or "noforwards" in str(e).lower():
                self.skip_chat(src_chat, hours=24 * 30)
                self.skip_chat(src_chat, hours=24 * 30, acct="me")
            else:
                self.skip_chat(src_chat, hours=1, acct="me")
            log.info("personal forward %s: %s", src_chat, e)
            return None
        self._last_fwd["me"] = time.monotonic()
        out = self._arrived(t, run, rnd, captions, res, "me", keep)
        k = f"pfwd:{self._day()}"
        self.db.meta_set(k, str(self.p_used_today() + len(out)))
        return out

    def fwd_missed(self, ids) -> None:
        self._fwd_miss |= {int(i) for i in ids}

    def was_missed(self, sid: int) -> bool:
        return int(sid) in self._fwd_miss

    def _use_fwd(self, n: int) -> None:
        k = f"vfwd:{self._day()}"
        self.db.meta_set(k, str(int(self.db.meta_get(k, "0") or 0) + n))

    async def _tell_once(self, key: str, text: str) -> None:
        if self.db.meta_get(f"told:{key}", ""):
            return
        self.db.meta_set(f"told:{key}", str(time.time()))
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            try:
                await v.news(text, key=key)
            except Exception:  # noqa: BLE001
                pass

