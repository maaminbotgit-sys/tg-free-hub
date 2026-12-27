"""2.49.0 storage_crew: helper bots made by the personal account, and the whole storage rebuilt with them.

* Making them: the personal account talks to @BotFather (/newbot, a name, a username) the way a person would, one bot at
  a time with a pause between; each token goes straight to the helper bots (2.40.4, kept encrypted) and the new bot is
  made an admin of every storage target by the personal account (post, edit, delete, pin, topics - nothing else). A
  BotFather limit ("too many attempts", 20 bots per account) stops it and says so.
* Why: Telegram lets a bot put about 20 messages a minute into one group, per bot. With 7 helpers the copies of a rebuild
  go about 8 times faster, and the main bot keeps its own share for the new files and the posts.
* Rebuilding everything (/crew -> "🧱 לסדר את כל המחסן מחדש"): every title of every storage target is sent again in
  order (a post per season, episodes in order), each file with its group's own caption without links (orig_captions),
  then the old messages go (deleted 100 at a time); exact twins go in the sweep as before. It runs on the existing
  rebuild runners (one per target, all at the same time), oldest posts first, and goes on after a restart. ⏸ stops it.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time

from . import features

log = logging.getLogger("hub.crew")

KEY = "storage_crew"
TOKEN = re.compile(r"(\d{6,12}:[A-Za-z0-9_-]{30,})")
WAIT = re.compile(r"(\d+)\s*seconds?", re.I)
GAP = 8.0                                     # seconds between two bots (BotFather is talked to like a person)


class CrewError(Exception):
    pass


PER_ACCOUNT = 20          # BotFather lets one account own 20 bots
LONG_WAIT = 6 * 3600      # 2.51.0: the longest single wait for BotFather; then it asks again
NAP = 30                  # the wait is slept in steps of this, so ⏹ stops it soon
ACCOUNTS = {"me": "👤 החשבון האישי", "scan": "🧑‍💻 חשבון הסריקה"}


class BotWait(Exception):
    """BotFather: wait this many seconds before the next bot."""

    def __init__(self, text: str, seconds: int):
        super().__init__(text)
        self.seconds = int(seconds)


class StorageCrew:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.sleep = asyncio.sleep
        self.busy = False
        self.last_skipped = {"done": 0, "adult": 0}
        self._stop = False
        self._task = None
        self._job = None

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------------ names
    async def _main(self) -> dict:
        try:
            me = await self.hub.tg.call("getMe")
        except Exception:  # noqa: BLE001
            me = {}
        return me if isinstance(me, dict) else {}

    @staticmethod
    def names(main: dict, k: int) -> tuple[str, list[str]]:
        """The k-th helper's name and the usernames to try (5-32 letters, digits and _, ending in bot)."""
        first = (main.get("first_name") or "בוט").strip()
        name = f"{first} · עוזר {k}"[:64]
        base = re.sub(r"(?i)_?bot$", "", main.get("username") or "hub") or "hub"
        base = re.sub(r"[^A-Za-z0-9_]", "", base)[:18] or "hub"
        if not base[0].isalpha():
            base = "h" + base
        tries = [f"{base}_h{k}_bot", f"{base}{k}h_bot"]
        tries += [f"{base[:16]}{k}{random.randint(100, 999)}_bot" for _ in range(3)]
        return name, [u[:32] for u in tries if 5 <= len(u[:32])]

    # ------------------------------------------------------------------ BotFather
    async def _newbot(self, c, bf, name: str, usernames: list[str]) -> tuple[str, str]:
        """One bot through BotFather. -> (token, username)."""
        async with c.conversation(bf, timeout=60, exclusive=False) as conv:
            await conv.send_message("/cancel")
            await conv.get_response()
            await conv.send_message("/newbot")
            r = (await conv.get_response()).raw_text or ""
            self._refused(r)
            await conv.send_message(name)
            r = (await conv.get_response()).raw_text or ""
            self._refused(r)
            for u in usernames:
                await conv.send_message(u)
                r = (await conv.get_response()).raw_text or ""
                m = TOKEN.search(r)
                if m:
                    return m.group(1), u
                self._refused(r)                             # taken / invalid: the next name
            await conv.send_message("/cancel")
        raise CrewError("כל שמות המשתמש שניסיתי תפוסים.")

    @staticmethod
    def _refused(text: str) -> None:
        low = text.lower()
        if "too many attempts" in low or "try again in" in low:
            m = WAIT.search(text)
            secs = int(m.group(1)) if m else 600
            e = CrewError(f"BotFather ביקש לחכות {secs // 60 + 1} דקות לפני הבוט הבא.")
            e.wait = BotWait(str(e), secs)                       # 2.51.0: how long, for the make-all run
            raise e
        if "can't add more than" in low or "20 bots" in low:
            e = CrewError("לחשבון יש כבר 20 בוטים, וזה המקסימום של BotFather.")
            e.limit = True
            raise e

    @staticmethod
    def _admin_request(channel, user, anonymous: bool = False):
        from telethon.tl.functions.channels import EditAdminRequest
        from telethon.tl.types import ChatAdminRights
        rights = ChatAdminRights(post_messages=True, edit_messages=True, delete_messages=True, pin_messages=True,
                                 manage_topics=True, other=True, anonymous=anonymous or None)
        return EditAdminRequest(channel=channel, user_id=user, admin_rights=rights, rank="עוזר")

    async def add_to_storage(self, c, username: str, targets: list[dict] | None = None) -> tuple[int, list[str]]:
        """The new bot becomes an admin of every storage target (2.50.0: or of these). -> (how many, the titles
        where it could not)."""
        posts = getattr(self.hub, "vault_posts", None)
        if targets is None:
            targets = posts.targets() if posts is not None else []
        tgu = self.hub.tguser
        user = await c.get_input_entity(username)
        ok, failed = 0, []
        an = getattr(self.hub, "anon", None)
        anon = an is not None and an.on()                          # 2.50.0: anonymous like everyone else there
        for t in targets:
            try:
                await c(self._admin_request(await tgu.peer(int(t["chat_id"])), user, anon))
                ok += 1
            except Exception as e:  # noqa: BLE001
                log.info("crew admin %s in %s: %s", username, t.get("key"), e)
                failed.append(str(t.get("title") or t.get("key")))
            await self.sleep(1.5)
        return ok, failed

    async def join_all(self, places: set[str] | None = None, say=None) -> dict:
        """2.50.0: every helper bot becomes an admin of every storage place (or of these: v, o, a, m), also places
        added after the helpers were made, such as the adult group and the genre groups. The personal account
        does it. -> {"ok", "failed", "helpers", "places"}."""
        tgu = self.hub.tguser
        hb = getattr(self.hub, "helpers", None)
        posts = getattr(self.hub, "vault_posts", None)
        if not tgu.configured():
            raise CrewError("צריך חשבון אישי מחובר (‎/login) כדי להכניס את העוזרים.")
        rows = [r for r in (hb.rows() if hb is not None else []) if r.get("username")]
        if not rows:
            raise CrewError("אין עדיין בוטים עוזרים. קודם \"🤖 ליצור 7 בוטים עוזרים\".")
        targets = [t for t in (posts.targets() if posts is not None else [])
                   if places is None or self.group_of(t["key"]) in places]
        c = await tgu.client()
        ok, failed = 0, []
        for i, r in enumerate(rows):
            if say:
                await say(f"📥 מכניס את @{r['username']} לכל המקומות… {i * 100 // len(rows)}%")
            k, bad = await self.add_to_storage(c, r["username"], targets)
            ok += k
            failed += [f"@{r['username']}: {b}" for b in bad]
            for t in targets:                                        # the helper may send there now: ask again
                getattr(hb, "_member", {}).pop((int(r["bot_id"]), int(t["chat_id"])), None)
        for t in targets:
            self.db.meta_set(f"crew:joined:{t['chat_id']}", str(len(rows)))
        return {"ok": ok, "failed": failed, "helpers": len(rows), "places": len(targets)}

    def missing(self, places: set[str] | None = None) -> bool:
        """Is there a storage place (of these) that the helpers were never put in?"""
        hb = getattr(self.hub, "helpers", None)
        posts = getattr(self.hub, "vault_posts", None)
        n = len([r for r in (hb.rows() if hb is not None else []) if r.get("username")])
        if not n or posts is None:
            return False
        return any(self.db.meta_get(f"crew:joined:{t['chat_id']}", "") != str(n) for t in posts.targets()
                   if places is None or self.group_of(t["key"]) in places)

    # ------------------------------------------------------------------ 2.51.0: both accounts
    def accounts(self) -> list[tuple[str, object]]:
        """The accounts that can talk to BotFather: the personal one and the scan one (each owns up to 20 bots)."""
        out = []
        tgu = getattr(self.hub, "tguser", None)
        if tgu is not None and tgu.configured():
            out.append(("me", tgu))
        g2 = getattr(self.hub, "g2", None)
        su = getattr(g2, "scan_user", None) if g2 is not None else None
        if su is not None and features.on("scan_account") and su.configured():
            out.append(("scan", su))
        return out

    def full(self, acct: str) -> bool:
        return self.db.meta_get(f"crew:full:{acct}", "") == "1"

    def made_by(self, acct: str) -> int:
        return int(self.db.meta_get(f"crew:made:{acct}", "0") or 0)

    async def _nap(self, secs: float) -> bool:
        """Waits, in short steps. -> False when ⏹ stopped it."""
        left = float(secs)
        while left > 0:
            if self._stop:
                return False
            step = min(NAP, left)
            await self.sleep(step)
            left -= step
        return not self._stop

    async def make(self, n: int = 7, say=None, keep_going: bool = False) -> dict:
        """n helper bots (0: as many as BotFather allows), made by the personal account and then by the scan account,
        20 at most each. keep_going: when BotFather asks to wait, it waits and goes on by itself. say(text) gets the
        progress. Every new bot becomes an admin of every storage place (by the personal account when it is there)."""
        if self.busy:
            raise CrewError("כבר יוצר בוטים. חכה שיסתיים.")
        accts = [a for a in self.accounts() if not self.full(a[0])]
        if not self.accounts():
            raise CrewError("צריך חשבון מחובר כדי לדבר עם BotFather: החשבון האישי (‎/login) או חשבון הסריקה (‎/scanlogin).")
        if not accts:
            raise CrewError("לשני החשבונות יש כבר 20 בוטים כל אחד, וזה המקסימום של BotFather.")
        hb = getattr(self.hub, "helpers", None)
        if hb is None:
            raise CrewError("אין בבוט את התכונה של בוטים עוזרים.")
        self.busy, self._stop = True, False
        made: list[str] = []
        problems: list[str] = []
        try:
            tgu = self.hub.tguser
            admin_c = await tgu.client() if tgu.configured() else None
            main = await self._main()
            for acct, user in accts:
                if (n and len(made) >= n) or self._stop:
                    break
                who = ACCOUNTS[acct]
                try:
                    c = await user.client()
                    bf = await c.get_input_entity("BotFather")
                except Exception as e:  # noqa: BLE001
                    problems.append(f"{who}: לא הצליח לפתוח את BotFather ({e}).")
                    continue
                bad = 0
                while (not n or len(made) < n) and not self._stop and bad < 3:
                    k = len(hb.rows(enabled_only=False)) + 1
                    if say is not None:
                        await say(f"🤖 {who} יוצר בוט עוזר {len(made) + 1}" + (f" מתוך {n}" if n else "") + "…"
                                  + (f" {int(len(made) * 100 / n)}%" if n else f" (נוצרו עד עכשיו {len(made)})"))
                    name, usernames = self.names(main, k)
                    try:
                        token, username = await self._newbot(c, bf, name, usernames)
                    except CrewError as e:
                        if getattr(e, "limit", False):
                            self.db.meta_set(f"crew:full:{acct}", "1")
                            problems.append(f"{who}: יש לו כבר 20 בוטים, המקסימום של BotFather.")
                            break                                  # the next account
                        w = getattr(e, "wait", None)
                        if w is not None and keep_going:
                            secs = min(w.seconds + 5, LONG_WAIT)
                            at = time.time() + secs
                            self.db.meta_set("crew:resume_at", str(int(at)))
                            if say is not None:
                                await say(f"⏳ BotFather ביקש מ{who} לחכות {secs // 60 + 1} דקות. נוצרו עד עכשיו {len(made)}. "
                                          f"ממשיך לבד ב-{time.strftime('%H:%M', time.localtime(at))}.")
                            if not await self._nap(secs):
                                break
                            continue
                        problems.append(f"{who}: {e}")
                        break                                      # BotFather said stop: the next account
                    except asyncio.TimeoutError:
                        problems.append(f"{who}: BotFather לא ענה בזמן.")
                        break
                    try:
                        await hb.add(token)
                    except Exception as e:  # noqa: BLE001
                        problems.append(f"@{username}: {e}")
                        bad += 1
                        continue
                    bad = 0
                    self.db.meta_set(f"crew:made:{acct}", str(self.made_by(acct) + 1))
                    ok, failed = await self.add_to_storage(admin_c or c, username)
                    posts = getattr(self.hub, "vault_posts", None)
                    if not failed and posts is not None:           # 2.50.0: this helper is everywhere
                        for t in posts.targets():
                            self.db.meta_set(f"crew:joined:{t['chat_id']}", str(len([r for r in hb.rows() if r.get("username")])))
                    made.append(f"@{username}" + (f" (לא נוסף ל: {', '.join(failed)})" if failed else ""))
                    if failed:
                        problems.append(f"@{username} לא נוסף כמנהל ב: {', '.join(failed)}. אפשר להוסיף אותו שם ידנית.")
                    await self.sleep(GAP)
        finally:
            self.busy = False
            self.db.meta_set("crew:resume_at", "")
        if made and not features.on("helper_bots") and getattr(features, "_current", None) is not None:
            features._current.set_state("helper_bots", "on")
        return {"made": made, "problems": problems}

    # ------------------------------------------------------------------ 2.51.1: long actions as background tasks
    def task(self, uid: int, kind: str, label: str, run) -> bool:
        """Runs run(say) as a task of 📋 המשימות שלי (no progress messages in the chat). False: no task manager here
        (then the caller shows its progress in a message, as before)."""
        jobs = getattr(self.hub, "jobs", None)
        if jobs is None or not hasattr(jobs, "start_task"):
            return False
        job = jobs.start_task(int(uid), kind, label, run)
        if kind == "bots":
            self._job = job
        return True

    async def _tell_task(self, chat: int, what: str) -> None:
        try:
            await self.hub.tg.send_message(chat, f"{what} רץ ברקע. ההתקדמות ב-📋 המשימות שלי, ובסוף תגיע הודעה אחת.")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 2.51.0: as many as possible, in the background
    def running(self) -> bool:
        return bool(self.db.meta_get("crew:max", ""))

    def _max_running(self) -> bool:
        job = getattr(self, "_job", None)
        return bool((self._task is not None and not self._task.done()) or (job is not None and job.active))

    def start_max(self, chat: int) -> bool:
        """The make-all run, in the background (it can take hours: BotFather makes you wait between bots)."""
        if self.busy or self._max_running():
            return False
        for a in ACCOUNTS:                                         # pressed again: BotFather is asked again
            self.db.meta_set(f"crew:full:{a}", "")
        self.db.meta_set("crew:max", str(int(chat)))
        self._launch_max(int(chat), False)
        return True

    def _launch_max(self, chat: int, resumed: bool) -> None:
        self._stop = False
        if not self.task(chat, "bots", "כמה בוטים עוזרים שאפשר, משני החשבונות", lambda say: self._max_body(say, resumed)):
            self._task = asyncio.get_running_loop().create_task(self._run_max(chat, resumed))

    async def _max_body(self, say, resumed: bool = False) -> str:
        """The make-all run itself. -> the summary."""
        if resumed:
            await say("🔁 ממשיך אחרי הפעלה מחדש…")
        try:
            res = await self.make(0, say, keep_going=True)
        except asyncio.CancelledError:                             # 🛑 in 📋 המשימות שלי
            self.stop_max()
            raise
        except CrewError:
            self.db.meta_set("crew:max", "")
            raise
        stopped = self._stop
        self.db.meta_set("crew:max", "")
        rows = self.hub.helpers.rows() if getattr(self.hub, "helpers", None) is not None else []
        text = (("⏹ עצרתי. " if stopped else "") + f"נוצרו עכשיו {len(res['made'])} בוטים עוזרים, ויש בסך הכול {len(rows)}.\n"
                + " · ".join(f"{ACCOUNTS[a]} יצר {self.made_by(a)}" for a in ACCOUNTS))
        if res["problems"]:
            text += "\n" + "\n".join("⚠️ " + p for p in res["problems"][-4:])
        if res["made"]:
            text += "\nעכשיו: \"🧱 לסדר את כל המחסן מחדש\" ב-‎/crew."
        return text

    def stop_max(self) -> None:
        self._stop = True
        self.db.meta_set("crew:max", "")

    async def _run_max(self, chat: int, resumed: bool = False) -> None:
        tg = self.hub.tg
        msg = await tg.send_message(chat, ("🔁 ממשיך ליצור בוטים עוזרים אחרי הפעלה מחדש…" if resumed else
                                           "🤖 יוצר כמה בוטים עוזרים שאפשר, דרך שני החשבונות…"))
        msg_id = int((msg or {}).get("message_id") or 0) if isinstance(msg, dict) else 0

        async def say(text: str):
            if msg_id:
                try:
                    await tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=text,
                                  reply_markup={"inline_keyboard": [[{"text": "⏹ לעצור את יצירת הבוטים", "callback_data": "crew:stopmax"}]]})
                except Exception:  # noqa: BLE001
                    pass
        try:
            res = await self.make(0, say, keep_going=True)
        except CrewError as e:
            self.db.meta_set("crew:max", "")
            await tg.send_message(chat, f"❌ {e}")
            return
        except Exception as e:  # noqa: BLE001
            log.warning("crew max: %s", e)
            await tg.send_message(chat, f"❌ יצירת הבוטים נעצרה: {e}")
            return                                                 # crew:max stays: it goes on after the next start
        stopped = self._stop
        self.db.meta_set("crew:max", "")
        rows = self.hub.helpers.rows() if getattr(self.hub, "helpers", None) is not None else []
        text = (("⏹ עצרתי. " if stopped else "✅ סיימתי. ") + f"נוצרו עכשיו {len(res['made'])} בוטים עוזרים, ויש בסך הכול {len(rows)}.\n"
                + " · ".join(f"{ACCOUNTS[a]} יצר {self.made_by(a)}" for a in ACCOUNTS))
        if res["problems"]:
            text += "\n\n⚠️ " + "\n⚠️ ".join(res["problems"][-6:])
        if res["made"]:
            text += "\n\nעכשיו: \"🧱 לסדר את כל המחסן מחדש\" ב-‎/crew."
        if msg_id:
            try:
                await tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=text)
                return
            except Exception:  # noqa: BLE001
                pass
        await tg.send_message(chat, text)

    async def loop(self) -> None:
        """After a restart, a make-all run that was going goes on."""
        await self.sleep(90)
        while True:
            try:
                chat = self.db.meta_get("crew:max", "")
                if chat and not self.busy and not self._max_running():
                    self._launch_max(int(chat), True)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.info("crew loop: %s", e)
            await self.sleep(600)

    # ------------------------------------------------------------------ rebuild everything
    @staticmethod
    def group_of(tkey: str) -> str:
        """2.50.0: the places of the storage, as the buttons name them: v (main), o (private), a (adult), m (genres)."""
        return "m" if tkey.startswith("m") else tkey[:1]

    PLACES = {"v": "📦 המחסן הראשי", "o": "🔒 הקבוצה הפרטית", "a": "🔞 מבוגרים", "m": "🎭 ז'אנרים", "c": "📢 ערוץ המחסן"}

    def places(self) -> list[dict]:
        """Every storage place: {"g", "label", "groups", "channels", "left", "total"} (channels are not rebuilt)."""
        posts = getattr(self.hub, "vault_posts", None)
        out: dict[str, dict] = {}
        for t in (posts.targets() if posts is not None else []):
            g = self.group_of(t["key"])
            p = out.setdefault(g, {"g": g, "label": self.PLACES.get(g, g), "groups": 0, "channels": 0, "left": 0, "total": 0, "done": 0})
            if t.get("layout") == "stream":
                p["channels"] += 1
                continue
            p["groups"] += 1
            left, total = self.left(t["key"])
            p["left"] += left
            p["total"] += total
            p["done"] += self.done(t["key"])
        return list(out.values())

    def rebuild_all(self, places: set[str] | None = None) -> int:
        """Every post of every flat storage target (2.50.0: or only of these places: v, o, a, m) is marked for the
        rebuild runners. -> how many."""
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None:
            return 0
        n = 0
        self.last_skipped = {"done": 0, "adult": 0}
        moving = self._moving_adults()
        for t in posts.targets():
            if t.get("layout") == "stream":
                continue
            if places is not None and self.group_of(t["key"]) not in places:
                continue
            # 2.51.0: no double work - a post built the current way (rebuilt, or new since) is left as it is, and an adult
            # title in the main storage / private group is not rebuilt there, since it moves to the adult group anyway
            skip_adult = moving if t["key"] in ("v", "o") else set()
            with self.db._lock:
                done = self.db.conn.execute("SELECT COUNT(*) FROM vp_posts p WHERE p.tkey=? AND p.layout>=2 AND EXISTS "
                                            "(SELECT 1 FROM vp_done d WHERE d.tkey=p.tkey AND d.movie_id=p.movie_id)",
                                            (t["key"],)).fetchone()[0]
                ids = [r[0] for r in self.db.conn.execute(
                    "SELECT movie_id FROM vp_posts p WHERE p.tkey=? AND p.layout>=2 AND NOT EXISTS "
                    "(SELECT 1 FROM vp_done d WHERE d.tkey=p.tkey AND d.movie_id=p.movie_id)", (t["key"],)).fetchall()]
                adult = [pid for pid in ids if pid in skip_adult]
                todo = [pid for pid in ids if pid not in skip_adult]
                for k in range(0, len(todo), 500):
                    part = todo[k:k + 500]
                    self.db.conn.execute(f"UPDATE vp_posts SET layout=1 WHERE tkey=? AND movie_id IN ({','.join('?' * len(part))})",
                                         (t["key"], *part))
                self.db.conn.commit()
            n += len(todo)
            self.last_skipped["done"] += int(done or 0)
            self.last_skipped["adult"] += len(adult)
        self.db.meta_set("crew:rebuild", str(time.time()))
        rl = getattr(self.hub, "relayout", None)
        if rl is not None:
            try:
                rl.start()
            except RuntimeError:                               # no running loop (tests): the loop starts it
                pass
        return n

    def _moving_adults(self) -> set[int]:
        """Adult titles that will leave the main storage and the private group (adult_move_purge with an adult group)."""
        am = getattr(self.hub, "adultmove", None)
        ad = getattr(self.hub, "adult", None)
        posts = getattr(self.hub, "vault_posts", None)
        if am is None or ad is None or not am.on() or posts is None or posts.target("a") is None:
            return set()
        try:
            return set(ad.adult_ids())
        except Exception:  # noqa: BLE001
            return set()

    def left(self, tkey: str = "") -> tuple[int, int]:
        where, args = ("WHERE tkey=?", (tkey,)) if tkey else ("", ())
        r = self.db.one("SELECT SUM(CASE WHEN layout<2 AND NOT (layout=1 AND EXISTS (SELECT 1 FROM vp_done d WHERE d.tkey=p.tkey "
                        f"AND d.movie_id=p.movie_id)) THEN 1 ELSE 0 END) l, COUNT(*) t FROM vp_posts p {where.replace('tkey', 'p.tkey')}", args)
        return int(r["l"] or 0), int(r["t"] or 0)

    def done(self, tkey: str) -> int:
        """2.51.0: posts already built the current way, which nobody rebuilds again."""
        return int(self.db.one("SELECT COUNT(*) c FROM vp_done d JOIN vp_posts p ON p.tkey=d.tkey AND p.movie_id=d.movie_id "
                               "WHERE d.tkey=?", (tkey,))["c"] or 0)

    # ------------------------------------------------------------------ the screen
    def load_line(self) -> str:
        """2.51.3: the server's load now: CPU (of all cores), the bot's memory, the database, and the tasks running."""
        import os
        parts = []
        try:
            cores = os.cpu_count() or 1
            la = os.getloadavg()[0]
            parts.append(f"מעבד {min(100, int(la * 100 / cores))}% ({cores} ליבות)")
        except (OSError, AttributeError):
            pass
        try:
            import resource
            parts.append(f"זיכרון הבוט {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:,.0f}MB")
        except Exception:  # noqa: BLE001
            pass
        try:
            path = getattr(self.db, "path", "")
            if path and path != ":memory:":
                parts.append(f"מסד {os.path.getsize(path) / 2**20:,.0f}MB")
        except OSError:
            pass
        jobs = getattr(self.hub, "jobs", None)
        if jobs is not None and hasattr(jobs, "items"):
            parts.append(f"משימות פעילות {sum(1 for j in jobs.items.values() if j.active)}")
        return ("🖥 עומס עכשיו: " + " · ".join(parts)) if parts else ""

    def adult_ok(self, uid: int) -> bool:
        """2.51.0: the adult lines and buttons, only for the one user who sees the adult module (or the owner)."""
        rs = getattr(self.hub, "restrict", None)
        ad = getattr(self.hub, "adult", None)
        return bool(uid) and ((rs is not None and rs.is_owner(uid)) or (ad is not None and ad.visible_uid(uid)))

    def screen(self, uid: int = 0) -> tuple[str, dict]:
        hb = getattr(self.hub, "helpers", None)
        rows = hb.rows() if hb is not None else []
        left, total = self.left()
        lines = ["🤖 צוות המחסן", "",
                 f"בוטים עוזרים: {len(rows)}" + (" · " + ", ".join("@" + (r["username"] or str(r["bot_id"])) for r in rows[:8]) if rows else ""),
                 "כל בוט מכניס בערך 20 קבצים בדקה לכל קבוצה, אז כל עוזר מוסיף עוד 20. העוזרים נהיים מנהלים בכל המקומות: "
                 "המחסן הראשי, הקבוצה הפרטית, המבוגרים והז'אנרים.",
                 " · ".join(f"{ACCOUNTS[a]} יצר {self.made_by(a)}" + (" (מלא, 20)" if self.full(a) else "") for a, _u in self.accounts())
                 + (" · כל חשבון יכול ליצור עד 20 בוטים." if self.accounts() else ""),
                 "",
                 (f"🧱 סידור מחדש: נשארו {left:,} פוסטים מתוך {total:,}" if left else "🧱 כל הפוסטים מסודרים."),
                 "הסידור מעתיק כל כותר מחדש לפי הסדר, עם הכיתוב המקורי בלי קישורים, ומוחק את הישן."]
        places = self.places()                                       # 2.50.0: each place on its own
        for p in places:
            if p["groups"]:
                lines.append(f"• {p['label']}: " + (f"נשארו {p['left']:,} מתוך {p['total']:,}" if p["left"] else f"{p['total']:,} פוסטים מסודרים")
                             + (f" · ✅ {p['done']:,} כבר בנויים נכון ולא ייגעו בהם שוב" if p["done"] else "")
                             + (f" ({p['groups']} קבוצות)" if p["groups"] > 1 else ""))
            if p["channels"]:
                lines.append(f"• {p['label']}: {p['channels']} ערוצים. בערוץ אין סידור מחדש, רק תיקון כיתובים.")
        if self.running():                                            # 2.51.0
            at = int(self.db.meta_get("crew:resume_at", "0") or 0)
            lines += ["", "⏳ יוצר עכשיו כמה בוטים שאפשר" + (f", ממשיך ב-{time.strftime('%H:%M', time.localtime(at))}"
                                                             if at > time.time() else "") + "."]
        ad = self.adult_counts() if self.adult_ok(uid) else None      # 2.51.0
        if ad is not None:
            lines += ["", f"🔞 בקבוצת המבוגרים: {ad['there']:,} כותרים מתוך {ad['all']:,} למבוגרים"
                      + (f" · בתור: {ad['queued']:,}" if ad["queued"] else "")]
            hunt = getattr(self.hub, "adulthunt", None)
            if hunt is not None and hunt.line():
                lines.append(hunt.line())
        tr = getattr(self.hub, "trusted", None)
        if tr is not None and tr.line():
            lines += ["", tr.line()]                                 # 2.51.6: the safe groups
        load = self.load_line()                                      # 2.51.3: how much the server is working
        if load:
            lines += ["", load]
        an = getattr(self.hub, "anon", None)
        anon = an is not None and an.on()
        lines += ["", "🕶 במחסן הקבצים נשלחים בשם הקבוצה (אנונימי)." if anon
                  else "👤 במחסן רואים איזה חשבון או בוט שלח כל קובץ."]
        each = [{"text": f"🧱 {p['label']}", "callback_data": f"crew:t:{p['g']}"} for p in places if p["groups"]]
        accts = [a for a, _u in self.accounts()]                       # 2.51.0: both accounts, 20 bots each
        open_ = [a for a in accts if not self.full(a)]
        if self.running():
            kb = [[{"text": "⏹ לעצור את יצירת הבוטים", "callback_data": "crew:stopmax"}]]
        elif open_ or not accts:
            kb = [[{"text": "🤖 ליצור כמה שאפשר", "callback_data": "crew:max"},
                   {"text": "🤖 עוד 7" if rows else "🤖 ליצור 7", "callback_data": "crew:make:7"}]]
        else:
            kb = []
        if rows:
            kb += [[{"text": "📥 להכניס את העוזרים לכל המקומות", "callback_data": "crew:join"}]]
        kb += [
              [{"text": "🧱 לסדר את כל המחסן מחדש", "callback_data": "crew:all"}]]
        kb += [each[i:i + 2] for i in range(0, len(each), 2)] if len(each) > 1 else []
        if ad is not None:
            kb += [[{"text": "🔞 לשלוח את כל המבוגרים למבוגרים", "callback_data": "crew:adult"}]]
            kb += [[{"text": "🔞 למה לא נשלח למבוגרים?", "callback_data": "crew:why"}]]
            hunt = getattr(self.hub, "adulthunt", None)
            if hunt is not None and hunt.ready():
                kb += [[{"text": "🔎 לחפש מבוגרים מ-TMDB עכשיו", "callback_data": "crew:hunt"},
                        {"text": "📄 רשימת השמות", "callback_data": "crew:huntlist"}]]
        kb += [[{"text": "👤 לבטל אנונימיות" if anon else "🕶 להפוך את כולם לאנונימיים במחסן",
                 "callback_data": "crew:unanon" if anon else "crew:anon"}]]
        bl = getattr(self.hub, "botlinks", None)
        if bl is not None:
            kb += [[{"text": "🔗 קישורים לקבוצות של הבוט", "callback_data": "crew:links"},
                    {"text": "🗂 התפקיד של כל קבוצה", "callback_data": "gr:all"}]]
        return "\n".join(lines), {"inline_keyboard": kb}

    async def show(self, chat: int) -> None:
        text, kb = self.screen(chat)                                 # a private chat: its id is the user's
        await self.hub.tg.send_message(chat, text, reply_markup=kb)

    # ------------------------------------------------------------------ 2.51.0: 🔞 every adult title to the adult group
    def adult_counts(self) -> dict | None:
        posts = getattr(self.hub, "vault_posts", None)
        ad = getattr(self.hub, "adult", None)
        if posts is None or ad is None or not features.on("adult_module") or posts.target("a") is None:
            return None
        return {"all": len(ad.adult_ids()),
                "there": int(self.db.one("SELECT COUNT(DISTINCT movie_id) c FROM vp_files WHERE tkey='a'")["c"] or 0),
                "queued": int(self.db.one("SELECT COUNT(*) c FROM vp_queue WHERE tkey='a' AND prio>=0")["c"] or 0)}

    def adult_why(self) -> str:
        """2.51.1: why nothing (or little) goes to the adult group, checked one by one. The first ❌ is the reason."""
        posts = getattr(self.hub, "vault_posts", None)
        vc = getattr(self.hub, "vault_copy", None)
        sp = getattr(self.hub, "speed", None)
        ad = getattr(self.hub, "adult", None)
        rows: list[tuple[bool, str]] = []

        def check(ok: bool, good: str, bad: str):
            rows.append((ok, good if ok else bad))
        on = features.on
        check(on("adult_module"), "המודול למבוגרים פועל", "המודול למבוגרים כבוי: ‎/feat adult_module on")
        av = ad.vault() if ad is not None else None
        check(bool(av), f"קבוצת המבוגרים: {(av or {}).get('title') or ''}", "אין קבוצת מבוגרים מוגדרת: ‎/adult")
        t = posts.target("a") if posts is not None else None
        if av:
            check(av.get("chat_type") != "channel", "קבוצת המבוגרים היא קבוצה, אז החשבונות יכולים להעביר אליה",
                  "קבוצת המבוגרים היא ערוץ: לערוץ החשבונות לא מעבירים ישר, רק הבוט מעתיק מה שכבר אצלו")
        if vc is not None:
            check(not vc.paused(), "השליחה למחסן לא עצורה", "השליחה למחסן עצורה (⏸): ‎\"▶️ להמשיך לשלוח\" בהודעה הנעוצה")
        for k, name in (("vault_bg_copy", "העתקה ברקע"), ("vault_bulk_forward", "העברה ישירה של החשבונות"),
                        ("fwd_all_places", "החשבונות מעבירים לכל מקום")):
            check(on(k), f"{name} פועלת", f"{name} כבויה: ‎/feat {k} on")
        if sp is not None:
            p = sp.preset()
            check(p in ("fast", "max"), f"המהירות {sp.label()}",
                  "המהירות היא 🐢: בה חשבון הסריקה והחשבון האישי לא מעבירים ישר, ולמבוגרים כמעט כלום לא זז. ‎/speed ← ⚡ או 🚀")
            if p == "fast":
                check(on("scan_direct_fast"), "ב-⚡ חשבון הסריקה מעביר ישר",
                      "ב-⚡ חשבון הסריקה לא מעביר ישר (scan_direct_fast כבוי): ‎/feat scan_direct_fast on, או 🚀")
            check(not sp.halted(), "הבלם לא עצר את החשבונות", f"🛑 הבלם עצר את החשבונות לעוד {sp.halt_left_h()} שעות")
        if vc is not None:
            scan = vc.scan_ok()
            me = vc.personal_ok()
            g2 = getattr(self.hub, "g2", None)
            su = getattr(g2, "scan_user", None) if g2 is not None else None
            connected = su is not None and su.configured()
            check(connected, "חשבון הסריקה מחובר", "חשבון הסריקה לא מחובר: ‎/scanlogin או ‎/scanqr")
            if connected:
                check(vc.fwd_left_today() > 0, f"לחשבון הסריקה נשארו היום {vc.fwd_left_today():,} העברות",
                      "חשבון הסריקה גמר את התקרה של היום, וממשיך מחר")
                if t is not None:
                    joined = self.db.meta_get(f"scanfollow:place:{t['chat_id']}", "").startswith(f"{t['chat_id']}:")
                    blocked = float(self.db.meta_get(f"bulk:noto:{t['chat_id']}", "0") or 0) > time.time()
                    check(joined and not blocked, "חשבון הסריקה נמצא בקבוצת המבוגרים ויכול לשלוח בה",
                          "חשבון הסריקה עוד לא בקבוצת המבוגרים (או בלי הרשאת שליחה). הבוט מכניס אותו לבד, וצריך שלבוט תהיה שם "
                          "הרשאת \"הזמנת משתמשים\" ו\"הוספת מנהלים\". אפשר גם להוסיף אותו ידנית כמנהל")
            check(me or scan, "יש חשבון שיכול להעביר עכשיו" + (" (" + ", ".join(
                x for x, ok in (("חשבון הסריקה", scan), ("החשבון האישי", me)) if ok) + ")" if (me or scan) else ""),
                  "אף חשבון לא יכול להעביר עכשיו")
            check(vc.left_today() > 0 or me or scan, f"דרך הבוט נשארו היום {vc.left_today():,} שליחות של החשבון האישי",
                  "גם השליחה דרך הבוט גמרה את התקרה של היום")
        if t is not None and vc is not None:
            waiting = len(vc.waiting_in(t, 500))
            today = int(self.db.one("SELECT COUNT(*) c FROM vp_files WHERE tkey='a' AND added>=?",
                                    (time.time() - 86400,))["c"] or 0)
            queued = int(self.db.one("SELECT COUNT(*) c FROM vp_queue WHERE tkey='a' AND prio>=0")["c"] or 0)
            rows.append((True, f"ממתינים לקבוצת המבוגרים: {waiting:,}{'+' if waiting >= 500 else ''} כותרים · בתור: {queued:,} · "
                               f"הגיעו ב-24 השעות האחרונות: {today:,} קבצים"))
        bad = [r for ok, r in rows if not ok]
        head = ("🔞 למה לא נשלח למבוגרים\n\n" + (f"❗ הסיבה העיקרית: {bad[0]}\n\n" if bad else "✅ אין שום דבר שעוצר. "
                "הקבצים עוברים בקצב של החשבונות (תקרה יומית והפסקות), ושומרים מקום לכל השאר במחסן.\n\n"))
        return head + "\n".join(("✅ " if ok else "❌ ") + r for ok, r in rows)

    def push_adults(self) -> int:
        """Every adult title that is not whole in the adult group goes into its queue first (prio 1). -> how many."""
        am = getattr(self.hub, "adultmove", None)
        if am is not None:
            return am.fill(force=True)
        return 0

    async def _hunt_body(self, say) -> str:
        hunt = self.hub.adulthunt
        await say("🔎 קורא עוד כותרים למבוגרים מ-TMDB ואת השמות שלהם…")

        async def step(o: dict):
            await say(f"🔎 מחפש בטלגרם: {o['titles']} כותרים נבדקו, {o['queries']} חיפושים, נמצאו {o['files']} קבצים")
        r = await hunt.round(say=step, force_full=True)
        return (f"{r.get('tmdb', 0)} כותרים חדשים למבוגרים מ-TMDB, {r['names']} עם שמות חדשים, {r['local']} קבצים במה שכבר נסרק, "
                f"{r['queries']} חיפושים בטלגרם, {r['files']} קבצים חדשים בדרך לקבוצת המבוגרים.\n"
                "החיפוש ממשיך לבד כל 20 דקות.\n" + hunt.line())

    async def _hunt_and_report(self, chat: int) -> None:
        tg = self.hub.tg
        hunt = self.hub.adulthunt
        msg = await tg.send_message(chat, "🔎 מחפש כותרים למבוגרים מ-TMDB בעברית, באנגלית ובשם שלהם בישראל…")
        msg_id = int((msg or {}).get("message_id") or 0) if isinstance(msg, dict) else 0
        last = [0.0]

        async def say(o: dict):
            if msg_id and time.monotonic() - last[0] > 5:
                last[0] = time.monotonic()
                try:
                    await tg.call("editMessageText", chat_id=chat, message_id=msg_id,
                                  text=f"🔎 מחפש בטלגרם… נבדקו {o['titles']} כותרים, {o['queries']} חיפושים, נמצאו {o['files']} קבצים")
                except Exception:  # noqa: BLE001
                    pass
        try:
            r = await hunt.round(say=say, force_full=True)
        except Exception as e:  # noqa: BLE001
            r = None
            log.warning("hunt now: %s", e)
        text = ("❌ החיפוש נעצר. אפשר לנסות שוב בעוד כמה דקות." if r is None else
                f"🔎 סיימתי סבב: {r.get('tmdb', 0)} כותרים חדשים למבוגרים מ-TMDB, {r['names']} עם שמות חדשים, "
                f"{r['local']} קבצים נמצאו במה שכבר נסרק, "
                f"{r['queries']} חיפושים בטלגרם, ובסך הכול {r['files']} קבצים חדשים בדרך לקבוצת המבוגרים.\n"
                "החיפוש ממשיך לבד כל 20 דקות, עד 150 חיפושים ביום לכל חשבון.\n" + hunt.line())
        if msg_id:
            try:
                await tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=text)
                return
            except Exception:  # noqa: BLE001
                pass
        await tg.send_message(chat, text)

    async def _join_body(self, say, places: set[str] | None) -> str:
        res = await self.join_all(places, say)
        text = f"{res['helpers']} בוטים עוזרים נכנסו כמנהלים ל-{res['places']} מקומות במחסן."
        if res["failed"]:
            text += "\n⚠️ לא הצליח ב: " + ", ".join(res["failed"][:6]) + "\nבדרך כלל כי לחשבון האישי אין שם הרשאה להוסיף מנהלים."
        return text

    async def _join_and_report(self, chat: int, places: set[str] | None) -> None:
        if self.task(chat, "join", "הבוטים העוזרים לכל המקומות במחסן", lambda say: self._join_body(say, places)):
            return await self._tell_task(chat, "📥 הכנסת העוזרים")
        tg = self.hub.tg
        msg = await tg.send_message(chat, "📥 מכניס את הבוטים העוזרים לכל המקומות במחסן… 0%")
        msg_id = int((msg or {}).get("message_id") or 0) if isinstance(msg, dict) else 0

        async def say(text: str):
            if msg_id:
                try:
                    await tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=text)
                except Exception:  # noqa: BLE001
                    pass
        try:
            res = await self.join_all(places, say)
        except CrewError as e:
            return await say(f"❌ {e}")
        text = (f"✅ {res['helpers']} בוטים עוזרים נכנסו כמנהלים ל-{res['places']} מקומות במחסן "
                "(המחסן הראשי, הקבוצה הפרטית, המבוגרים והז'אנרים, מה שקיים). מעכשיו הם מסדרים גם שם.")
        if res["failed"]:
            text += "\n\n⚠️ לא הצליח ב:\n" + "\n".join(res["failed"][:8])
            text += "\n\nבדרך כלל זה כי החשבון האישי לא מנהל עם הרשאה להוסיף מנהלים באותה קבוצה."
        await say(text)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, mid: int | None) -> None:
        tg = self.hub.tg
        parts = data.split(":")
        act = parts[1] if len(parts) > 1 else ""
        if act in ("anon", "unanon"):                            # 2.50.0
            an = getattr(self.hub, "anon", None)
            if an is None:
                return
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🕶 מתחיל")
            want0 = act == "anon"

            async def anon_body(say):
                return an.report(await an.apply(want0, say), want0)
            if self.task(uid, "anon", "כולם אנונימיים במחסן" if want0 else "ביטול האנונימיות במחסן", anon_body):
                return await self._tell_task(chat, "🕶 עדכון ההרשאות")
            msg = await tg.send_message(chat, "🕶 מעדכן הרשאות במחסן… 0%")
            msg_id = int((msg or {}).get("message_id") or 0) if isinstance(msg, dict) else 0

            async def say_anon(text: str):
                if msg_id:
                    try:
                        await tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=text)
                    except Exception:  # noqa: BLE001
                        pass
            want = act == "anon"
            try:
                res = await an.apply(want, say_anon)
            except Exception as e:  # noqa: BLE001
                return await say_anon(f"❌ {e}")
            return await say_anon(an.report(res, want))
        if act == "max":                                          # 2.51.0: as many bots as possible, both accounts
            if not self.accounts():
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, show_alert=True,
                                     text="צריך חשבון מחובר: ‎/login או ‎/scanlogin.")
            ok = self.start_max(chat)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id,
                          text="🤖 מתחיל. זה ממשיך לבד גם כש-BotFather מבקש לחכות." if ok else "כבר יוצר בוטים.")
            if ok and self._job is not None:
                await self._tell_task(chat, "🤖 יצירת הבוטים")
            return
        if act == "stopmax":
            self.stop_max()
            return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="⏹ עוצר אחרי הבוט הנוכחי")
        if act == "adult":                                        # 2.51.0
            rs = getattr(self.hub, "restrict", None)
            if rs is not None and not rs.is_owner(uid):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
            if self.adult_counts() is None:
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, show_alert=True,
                                     text="אין קבוצת מבוגרים מוגדרת. מגדירים אותה ב-‎/adult.")
            n = await asyncio.to_thread(self.push_adults)
            ss = getattr(self.hub, "scansetup", None)                 # 2.51.1: the scan account into the adult group now
            if ss is not None and hasattr(ss, "in_places"):
                asyncio.get_running_loop().create_task(ss.in_places(force=True))
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"🔞 {n:,} כותרים בתור")
            am = getattr(self.hub, "adultmove", None)
            gone = am is not None and am.on()
            await tg.send_message(chat, f"🔞 {n:,} כותרים למבוגרים נכנסו לתור של קבוצת המבוגרים, לפני כל השאר.\n"
                                        "• מה שכבר במחסן, הבוטים מעתיקים משם.\n"
                                        "• מה שרק בקבוצות, חשבון הסריקה והחשבון האישי מעבירים ישר מהקבוצות.\n"
                                        + ("• 5 דקות אחרי שכותר שלם בקבוצת המבוגרים, הוא נמחק מהמחסן הראשי ומהקבוצה הפרטית."
                                           if gone else "• הם נשארים גם במקומות הקודמים. למחוק משם: ‎/feat adult_move_purge on")
                                        + "\nההתקדמות ב-📣 וב-‎/crew.")
            return
        if act == "why":                                          # 2.51.1
            if not self.adult_ok(uid):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔞 בודק")
            await tg.send_message(chat, await asyncio.to_thread(self.adult_why))
            return
        if act == "huntlist":                                     # 2.51.4: what it looks for, by which names
            if not self.adult_ok(uid):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
            hunt = getattr(self.hub, "adulthunt", None)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="📄 מכין")
            if hunt is None:
                return
            head, body = await asyncio.to_thread(hunt.report)
            await tg.send_message(chat, head)
            try:
                await tg.send_document_bytes(chat, "adult-hunt.txt", body.encode("utf-8"), caption="🔎 כל הכותרים והשמות שהבוט מחפש")
            except Exception as e:  # noqa: BLE001
                log.info("hunt list file: %s", e)
                await tg.send_message(chat, body[:3800])
            return
        if act == "hunt":                                         # 2.51.0: adult titles from TMDB, looked for now
            if not self.adult_ok(uid):
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
            hunt = getattr(self.hub, "adulthunt", None)
            if hunt is None or not hunt.ready():
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, show_alert=True,
                                     text="צריך את המודול למבוגרים ואת קבוצת המבוגרים (‎/adult), ואת המתג adult_hunt.")
            if hunt.lock.locked():
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔎 כבר מחפש עכשיו.")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔎 מתחיל לחפש")
            if self.task(uid, "hunt", "כותרים למבוגרים מ-TMDB, בעברית, באנגלית ובשם בישראל", self._hunt_body):
                return await self._tell_task(chat, "🔎 החיפוש")
            asyncio.get_running_loop().create_task(self._hunt_and_report(chat))
            return
        if act == "links":                                        # 2.51.0
            bl = getattr(self.hub, "botlinks", None)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔗 אוסף")
            if bl is not None:
                await bl.send(chat)
            return
        if act == "join":                                         # 2.50.0
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="📥 מתחיל")
            await self._join_and_report(chat, None)
            return
        if act in ("all", "t"):
            only = {parts[2]} if act == "t" and len(parts) > 2 else None   # 2.50.0: one place (v / o / a / m)
            n = self.rebuild_all(only)
            sk = getattr(self, "last_skipped", {"done": 0, "adult": 0})
            where = self.PLACES.get(parts[2], parts[2]) if only else "כל המחסן"
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"🧱 {n:,} פוסטים בתור לסידור")
            await tg.send_message(chat, f"🧱 {where}: {n:,} פוסטים יסודרו מחדש, לפי הסדר ועם הכיתוב המקורי. "
                                        "ההתקדמות ב-📣. ⏸ בהודעה הנעוצה עוצר את זה."
                                        + (f"\n✅ {sk['done']:,} פוסטים כבר מסודרים לפי הכללים של עכשיו, אז אף בוט לא נוגע בהם "
                                           "שוב. מה שסודר לפי כללים ישנים יותר מסודר שוב." if sk["done"] else "")
                                        + (f"\n🔞 {sk['adult']:,} כותרים למבוגרים לא מסודרים כאן, כי הם עוברים לקבוצת המבוגרים."
                                           if sk["adult"] else ""))
            if self.missing(only) and self.hub.tguser.configured():   # 2.50.0: the helpers go there first
                await self._join_and_report(chat, only)
            return
        if act == "make":
            n = max(1, min(10, int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 7))
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🤖 מתחיל")

            async def make_body(say):
                res = await self.make(n, say)
                text = (f"נוצרו {len(res['made'])} בוטים עוזרים, וכולם מנהלים במחסן: " + ", ".join(res["made"])
                        if res["made"] else "לא נוצר אף בוט.")
                if res["problems"]:
                    text += "\n" + "\n".join("⚠️ " + p for p in res["problems"][:4])
                return text
            if not self.busy and self.task(uid, "bots", f"{n} בוטים עוזרים", make_body):
                return await self._tell_task(chat, "🤖 יצירת הבוטים")
            msg = await tg.send_message(chat, "🤖 מתחיל ליצור בוטים עוזרים… 0%")
            msg_id = int((msg or {}).get("message_id") or 0) if isinstance(msg, dict) else 0

            async def say(text: str):
                if msg_id:
                    try:
                        await tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=text)
                    except Exception:  # noqa: BLE001
                        pass
            try:
                res = await self.make(n, say)
            except CrewError as e:
                await say(f"❌ {e}")
                return
            text = (f"✅ נוצרו {len(res['made'])} בוטים עוזרים, וכולם מנהלים במחסן: " + ", ".join(res["made"])
                    if res["made"] else "❌ לא נוצר אף בוט.")
            if res["problems"]:
                text += "\n\n⚠️ " + "\n⚠️ ".join(res["problems"][:5])
            if res["made"]:
                text += "\n\nעכשיו: \"🧱 לסדר את כל המחסן מחדש\" ב-‎/crew."
            await say(text)
