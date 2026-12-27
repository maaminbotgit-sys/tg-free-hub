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


MAX_HELPERS = 20          # BotFather lets one account own 20 bots


class StorageCrew:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.sleep = asyncio.sleep
        self.busy = False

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
            raise CrewError("BotFather ביקש לחכות" + (f" {int(m.group(1)) // 60 + 1} דקות" if m else "") + " לפני הבוט הבא.")
        if "can't add more than" in low or "20 bots" in low:
            raise CrewError("לחשבון יש כבר 20 בוטים, וזה המקסימום של BotFather.")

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

    async def make(self, n: int = 7, say=None) -> dict:
        """n helper bots, made by the personal account. say(text) gets the progress (in percent)."""
        if self.busy:
            raise CrewError("כבר יוצר בוטים. חכה שיסתיים.")
        tgu = self.hub.tguser
        if not tgu.configured():
            raise CrewError("צריך חשבון אישי מחובר (‎/login) כדי לדבר עם BotFather.")
        hb = getattr(self.hub, "helpers", None)
        if hb is None:
            raise CrewError("אין בבוט את התכונה של בוטים עוזרים.")
        self.busy = True
        made: list[str] = []
        problems: list[str] = []
        try:
            c = await tgu.client()
            bf = await c.get_input_entity("BotFather")
            main = await self._main()
            have = len(hb.rows(enabled_only=False))
            for i in range(n):
                k = have + i + 1
                if say is not None:
                    await say(f"🤖 יוצר בוט עוזר {i + 1} מתוך {n}… {int(i * 100 / n)}%")
                name, usernames = self.names(main, k)
                try:
                    token, username = await self._newbot(c, bf, name, usernames)
                except CrewError as e:
                    problems.append(str(e))
                    break                                          # BotFather said stop: the rest another time
                except asyncio.TimeoutError:
                    problems.append("BotFather לא ענה בזמן.")
                    break
                try:
                    await hb.add(token)
                except Exception as e:  # noqa: BLE001
                    problems.append(f"@{username}: {e}")
                    continue
                ok, failed = await self.add_to_storage(c, username)
                posts = getattr(self.hub, "vault_posts", None)
                if not failed and posts is not None and hb is not None:   # 2.50.0: this helper is everywhere
                    for t in posts.targets():
                        self.db.meta_set(f"crew:joined:{t['chat_id']}", str(len([r for r in hb.rows() if r.get("username")])))
                made.append(f"@{username}" + (f" (לא נוסף ל: {', '.join(failed)})" if failed else ""))
                if failed:
                    problems.append(f"@{username} לא נוסף כמנהל ב: {', '.join(failed)}. אפשר להוסיף אותו שם ידנית.")
                if i + 1 < n:
                    await self.sleep(GAP)
        finally:
            self.busy = False
        if made and not features.on("helper_bots") and getattr(features, "_current", None) is not None:
            features._current.set_state("helper_bots", "on")
        return {"made": made, "problems": problems}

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
            p = out.setdefault(g, {"g": g, "label": self.PLACES.get(g, g), "groups": 0, "channels": 0, "left": 0, "total": 0})
            if t.get("layout") == "stream":
                p["channels"] += 1
                continue
            p["groups"] += 1
            left, total = self.left(t["key"])
            p["left"] += left
            p["total"] += total
        return list(out.values())

    def rebuild_all(self, places: set[str] | None = None) -> int:
        """Every post of every flat storage target (2.50.0: or only of these places: v, o, a, m) is marked for the
        rebuild runners. -> how many."""
        posts = getattr(self.hub, "vault_posts", None)
        if posts is None:
            return 0
        n = 0
        for t in posts.targets():
            if t.get("layout") == "stream":
                continue
            if places is not None and self.group_of(t["key"]) not in places:
                continue
            with self.db._lock:
                cur = self.db.conn.execute("UPDATE vp_posts SET layout=1 WHERE tkey=? AND layout>=2", (t["key"],))
                self.db.conn.commit()
            n += cur.rowcount or 0
        self.db.meta_set("crew:rebuild", str(time.time()))
        rl = getattr(self.hub, "relayout", None)
        if rl is not None:
            try:
                rl.start()
            except RuntimeError:                               # no running loop (tests): the loop starts it
                pass
        return n

    def left(self, tkey: str = "") -> tuple[int, int]:
        where, args = ("WHERE tkey=?", (tkey,)) if tkey else ("", ())
        r = self.db.one(f"SELECT SUM(CASE WHEN layout<2 THEN 1 ELSE 0 END) l, COUNT(*) t FROM vp_posts {where}", args)
        return int(r["l"] or 0), int(r["t"] or 0)

    # ------------------------------------------------------------------ the screen
    def screen(self) -> tuple[str, dict]:
        hb = getattr(self.hub, "helpers", None)
        rows = hb.rows() if hb is not None else []
        left, total = self.left()
        lines = ["🤖 צוות המחסן", "",
                 f"בוטים עוזרים: {len(rows)}" + (" · " + ", ".join("@" + (r["username"] or str(r["bot_id"])) for r in rows[:8]) if rows else ""),
                 "כל בוט מכניס בערך 20 קבצים בדקה לכל קבוצה, אז כל עוזר מוסיף עוד 20. העוזרים נהיים מנהלים בכל המקומות: "
                 "המחסן הראשי, הקבוצה הפרטית, המבוגרים והז'אנרים.",
                 "",
                 (f"🧱 סידור מחדש: נשארו {left:,} פוסטים מתוך {total:,}" if left else "🧱 כל הפוסטים מסודרים."),
                 "הסידור מעתיק כל כותר מחדש לפי הסדר, עם הכיתוב המקורי בלי קישורים, ומוחק את הישן."]
        places = self.places()                                       # 2.50.0: each place on its own
        for p in places:
            if p["groups"]:
                lines.append(f"• {p['label']}: " + (f"נשארו {p['left']:,} מתוך {p['total']:,}" if p["left"] else f"{p['total']:,} פוסטים מסודרים")
                             + (f" ({p['groups']} קבוצות)" if p["groups"] > 1 else ""))
            if p["channels"]:
                lines.append(f"• {p['label']}: {p['channels']} ערוצים. בערוץ אין סידור מחדש, רק תיקון כיתובים.")
        an = getattr(self.hub, "anon", None)
        anon = an is not None and an.on()
        lines += ["", "🕶 במחסן הקבצים נשלחים בשם הקבוצה (אנונימי)." if anon
                  else "👤 במחסן רואים איזה חשבון או בוט שלח כל קובץ."]
        each = [{"text": f"🧱 {p['label']}", "callback_data": f"crew:t:{p['g']}"} for p in places if p["groups"]]
        more = min(7, max(0, MAX_HELPERS - len(rows)))                 # 2.50.0: more bots, up to BotFather's 20
        kb = [[{"text": ("🤖 ליצור עוד " if rows else "🤖 ליצור ") + f"{more} בוטים עוזרים", "callback_data": f"crew:make:{more}"}]] if more else []
        if rows:
            kb += [[{"text": "📥 להכניס את העוזרים לכל המקומות", "callback_data": "crew:join"}]]
        kb += [
              [{"text": "🧱 לסדר את כל המחסן מחדש", "callback_data": "crew:all"}]]
        kb += [each[i:i + 2] for i in range(0, len(each), 2)] if len(each) > 1 else []
        kb += [[{"text": "👤 לבטל אנונימיות" if anon else "🕶 להפוך את כולם לאנונימיים במחסן",
                 "callback_data": "crew:unanon" if anon else "crew:anon"}]]
        return "\n".join(lines), {"inline_keyboard": kb}

    async def show(self, chat: int) -> None:
        text, kb = self.screen()
        await self.hub.tg.send_message(chat, text, reply_markup=kb)

    async def _join_and_report(self, chat: int, places: set[str] | None) -> None:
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
        if act == "join":                                         # 2.50.0
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="📥 מתחיל")
            await self._join_and_report(chat, None)
            return
        if act in ("all", "t"):
            only = {parts[2]} if act == "t" and len(parts) > 2 else None   # 2.50.0: one place (v / o / a / m)
            n = self.rebuild_all(only)
            where = self.PLACES.get(parts[2], parts[2]) if only else "כל המחסן"
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"🧱 {n:,} פוסטים בתור לסידור")
            await tg.send_message(chat, f"🧱 {where}: {n:,} פוסטים יסודרו מחדש, לפי הסדר ועם הכיתוב המקורי. "
                                        "ההתקדמות ב-📣. ⏸ בהודעה הנעוצה עוצר את זה.")
            if self.missing(only) and self.hub.tguser.configured():   # 2.50.0: the helpers go there first
                await self._join_and_report(chat, only)
            return
        if act == "make":
            n = max(1, min(10, int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 7))
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🤖 מתחיל")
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
