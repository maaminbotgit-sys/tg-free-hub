"""Admin screens inside the bot. Every button label is Hebrew. Callback data is `ad:<action>[:<arg>]`."""
import time

from . import conversations, features, insights
from .ai.smart import MODE_HE, MODES, TIER_HE
from .tguser import store as tgstore
from .telegram import TGError
from .tguser.manager import TgUserError
from .jobs import JobError
from .sources import SourcesError
from .movies import MovieError


def _kb(rows):
    return {"inline_keyboard": rows}


def _b(text, data):
    return {"text": text, "callback_data": data}


BACK = [_b("⬅️ חזרה", "ad:back")]

# the admin screen: five topics, each with its own short menu
TOPICS = {
    "content": ("🎬 תוכן", "סרטים, מוזיקה, קבוצות וערוצי המחסן.", [
        [("🎬 קטלוג הסרטים", "ad:movies"), ("🎵 מוזיקה", "ad:music")],
        [("📚 בחירת קבוצות לסרטים ולמוזיקה", "ad:src")],
        [("👥 קבוצות טלגרם", "ad:groups"), ("📦 ערוצי המחסן", "ad:stores")],
        [("🔍 סריקה מלאה", "ad:scansel")],
        [("⬇️ איכות הורדות", "ad:dlprefs")]]),
    "build": ("🛠 בנייה ועדכונים", "גרסאות, אפליקציות, גיבויים ובדיקות.", [
        [("⬆️ עדכון גרסה", "ad:update"), ("🧪 בדיקה אמיתית", "st:run")],
        [("📱 מפעל APK", "ad:apk"), ("💾 הקוד ב-GitHub", "ad:coderepo")],
        [("💾 גיבוי עכשיו", "ad:backup"), ("🧬 שדרוגים וגרסאות", "ad:selfdev")]]),
    "ai": ("🧠 מודלים ו-AI", "מודלים, מפתחות, עלויות ושיחות.", [
        [("🧠 מודלים ומפתחות", "ad:models"), ("🎯 בחירת מודל לשיחה", "ad:pick")],
        [("🔀 מצב ניתוב", "ad:routing"), ("📈 שימוש ועלויות", "ad:usage")],
        [("🧪 בדיקת חיבורי AI", "ad:testai"), ("💬 שיחות משתמשים", "ad:convs")]]),
    "people": ("👤 משתמשים והגדרות", "מי משתמש בבוט, הגדרות וחיבור החשבון.", [
        [("👤 משתמשים", "ad:users"), ("🔧 הגדרות", "ad:settings")],
        [("🔑 חיבור חשבון טלגרם", "ad:login")]]),
    "system": ("🩺 מערכת ותקלות", "כשמשהו לא עובד: בדיקות, לוגים והפעלה מחדש.", [
        [("📊 סקירה כללית", "ad:overview"), ("🩺 בדיקת תקינות", "ad:doctor")],
        [("🐞 בדיקת באגים", "ad:check"), ("📜 לוג אחרון", "ad:logs")],
        [("🧾 קובץ אבחון", "ad:diag"), ("🔄 הפעלה מחדש", "ad:restart")],
        [("🧩 תכונות ורעיונות", "ad:feat"), ("✨ הרעיונות החדשים", "ad:new")]]),
}
TOPIC_OF = {data: t for t, (_n, _d, rows) in TOPICS.items() for row in rows for _l, data in row}


class AdminUI:
    def __init__(self, hub, bot):
        self.hub = hub
        self.bot = bot
        self.topic: dict[int, str] = {}          # admin chat -> the topic menu that "⬅️ חזרה" returns to

    async def say(self, chat, text, rows=None):
        await self.bot._send(chat, text, **({"reply_markup": _kb(rows)} if rows else {}))

    # ------------------------------------------------------------------ entry
    async def home(self, chat: int) -> None:
        from .version import APP_VERSION
        self.topic.pop(chat, None)
        hub = self.hub
        lines = [f"⚙️ ניהול · גרסה {APP_VERSION}"]
        try:
            active = sum(1 for j in hub.jobs.items.values() if j.active)
            users = len(set(hub.s.allowed_ids) | set(hub.s.admin_ids) | set(self.bot.remote._dyn_users()))
            lines.append(f"👥 {users:,} משתמשים מורשים" + (f" · ⏳ {active} משימות רצות" if active else " · אין משימות רצות"))
            st, songs = hub.movies.stats_soon(), hub.music.stats()["songs"]       # 2.36.0: never waits
            lines.append((f"🎬 {st['movies']:,} סרטים · {st['series']:,} סדרות" if st else "🎬 ⏳ טוען…") + f" · 🎵 {songs:,} שירים")
        except Exception:  # noqa: BLE001 - the numbers are a bonus
            pass
        lines.append("\nבחרו נושא:")
        rows = [[_b(TOPICS["content"][0], "ad:t:content"), _b(TOPICS["build"][0], "ad:t:build")],
                [_b(TOPICS["ai"][0], "ad:t:ai"), _b(TOPICS["people"][0], "ad:t:people")],
                [_b(TOPICS["system"][0], "ad:t:system")] + ([_b("📱 שליטה בטלפון", "ad:phone")] if hub.s.phone_enabled else []),
                [_b("📋 המשימות שלי", "cj:all"), _b("🧹 ניקוי הצ'אט", "cj:clean")]]
        if hub.s.public_url:
            rows.append([{"text": "🖥 לוח הניהול המלא", "web_app": {"url": hub.s.public_url}}])
        await self.say(chat, "\n".join(lines), rows)

    async def a_t(self, uid, chat, arg):
        if arg not in TOPICS:
            return await self.home(chat)
        self.topic[chat] = arg
        name, desc, rows = TOPICS[arg]
        await self.say(chat, f"{name}\n{desc}", [[_b(t, d) for t, d in row] for row in rows]
                       + [[_b("⬅️ לכל הנושאים", "ad:home")]])

    async def a_stores(self, uid, chat, arg):
        self.topic[chat] = "content"
        await self.bot.stores.screen(uid, chat)

    async def a_back(self, uid, chat, arg):
        t = self.topic.get(chat)
        return await (self.a_t(uid, chat, t) if t else self.home(chat))

    async def on_callback(self, uid: int, chat: int, data: str) -> str:
        parts = data.split(":", 2)
        action, arg = parts[1], (parts[2] if len(parts) > 2 else "")
        if data in TOPIC_OF:                    # remember where "⬅️ חזרה" leads
            self.topic[chat] = TOPIC_OF[data]
        fn = getattr(self, "a_" + action, None)
        if not fn:
            return "פעולה לא מוכרת"
        try:
            return await fn(uid, chat, arg) or ""
        except TgUserError as e:
            await self.say(chat, f"❌ {e}", [BACK])
            return "שגיאה"
        except TGError as e:
            await self.say(chat, f"❌ טלגרם: {e.description[:120]}", [BACK])
            return "שגיאה"
        except (JobError, MovieError, SourcesError) as e:
            await self.say(chat, f"❌ {e}", [BACK])
            return "לא בוצע"

    # ------------------------------------------------------------------ feature switches (registry, 2.7.0)
    PAGE = 8
    LV_ICON = {"locked": "🔒", "hide": "👁", "arrange": "🎛"}

    def _reg(self):
        return self.hub.core.reg

    async def a_feat(self, uid, chat, arg):
        """Every idea is a switch. Topics -> list -> one idea with on / off / cancel, its user-control level and
        dependencies. Cancelled ideas live only in "🚫 בטלים"."""
        reg = self._reg()
        c = reg.counts()
        rows, cur = [], []
        for cid, (title, _e) in features.CATS.items():
            ids = [f.id for f in features.CATALOG.values() if f.cat == cid and reg.has(f.id)
                   and reg.state(f.id) != "cancelled"]
            if not ids:
                continue
            on = sum(1 for i in ids if reg.state(i) == "on")
            cur.append(_b(f"{title} ({on}/{len(ids)})"[:60], f"ad:fc:{cid}:0"))
            if len(cur) == 2:
                rows.append(cur)
                cur = []
        if cur:
            rows.append(cur)
        rows.append([_b(f"🚫 בטלים ({c['cancelled']})", "ad:fx:0"), _b("🩺 בריאות", "ad:fh")])
        rows.append([_b("👤 שליטת משתמש", "ad:uc"), _b("📜 יומן שינויים", "ad:fl")])
        h = reg.health()
        warn = "" if h["ok"] else "\n⚠️ יש בעיות: לחצו 🩺 בריאות."
        await self.say(chat, f"🧩 תכונות ורעיונות\n{c['total']} רעיונות, כל אחד עם מתג. ⚡ {c['built']} כבר נבנו.\n"
                             f"✅ {c['on']} פעילים · ⬜ {c['off']} כבויים · 🚫 {c['cancelled']} בטלים\n"
                             "🔧 = ממתין לבנייה: המתג רשום, והוא ישפיע ברגע שהרעיון ייבנה." + warn,
                       rows + [BACK])

    async def a_fc(self, uid, chat, arg):
        cid, _, page = arg.partition(":")
        if cid not in features.CATS:
            return await self.a_feat(uid, chat, "")
        reg = self._reg()
        items = [f for f in features.CATALOG.values() if f.cat == cid and reg.has(f.id)
                 and reg.state(f.id) != "cancelled"]
        n = max(0, min(int(page) if page.isdigit() else 0, max(0, (len(items) - 1) // self.PAGE)))
        part = items[n * self.PAGE:(n + 1) * self.PAGE]
        rows = [[_b(self._label(f.id), f"ad:fd:{f.id}")] for f in part]
        nav = []
        if n > 0:
            nav.append(_b("◀️", f"ad:fc:{cid}:{n - 1}"))
        if (n + 1) * self.PAGE < len(items):
            nav.append(_b("▶️", f"ad:fc:{cid}:{n + 1}"))
        bulk = [_b("✅ הפעל הכל", f"ad:fb:{cid}:on"), _b("⬜ כבה הכל", f"ad:fb:{cid}:off")]
        await self.say(chat, f"{features.CATS[cid][0]}\nעמוד {n + 1} מתוך {max(1, (len(items) - 1) // self.PAGE + 1)}. "
                             "לחצו על רעיון.", rows + ([nav] if nav else []) + [bulk, [_b("⬅️ לנושאים", "ad:feat")]])

    def _label(self, fid: str) -> str:
        reg = self._reg()
        f = features.CATALOG[fid]
        r = reg.get(fid)
        tag = "🛠" if f.fixed else "⚡" if r["build_status"] == "built" else "🔧"
        warn = "⚠️" if r["state"] == "on" and not reg.is_on(fid) else ""
        return f"{features.STATE_ICON[r['state']]} {tag}{warn} {f.name}"[:60]

    async def a_fd(self, uid, chat, arg, note: str = "", extra=None):
        fid = arg
        reg = self._reg()
        if fid not in features.CATALOG or not reg.has(fid):
            return await self.a_feat(uid, chat, "")
        f, flags = features.CATALOG[fid], self.hub.features
        r = reg.get(fid)
        st = r["state"]
        built = "תוקן בקוד 🛠" if f.fixed else "⚡ נבנה" if r["build_status"] == "built" else "🔧 ממתין לבנייה"
        lines = [f"{features.STATE_ICON[st]} {f.name}", f"מצב: {features.STATE_HE[st]} · {built}",
                 f"שליטת משתמש: {self.LV_ICON[r['user_control']]} " + {"locked": "נעול", "hide": "הסתרה אישית",
                                                                       "arrange": "הסתרה וסידור"}[r["user_control"]]]
        if st == "on" and not reg.is_on(fid):
            lines.append("⚠️ פעיל אבל לא רץ: תכונה שהוא תלוי בה כבויה.")
        if r["requires"]:
            lines.append("תלוי ב: " + ", ".join(f"{features.STATE_ICON[reg.state(k)]}{k}" for k in r["requires"] if reg.has(k)))
        deps = reg.dependents(fid, only_on=False)
        if deps:
            lines.append("תלויים בו: " + ", ".join(deps[:8]) + ("…" if len(deps) > 8 else ""))
        if r["surfaces"]:
            lines.append("משטחים: " + " · ".join({"bot": "🤖 בוט", "app": "📱 אפליקציה", "mini": "🧩 מיני",
                                                  "server": "🖥 שרת"}.get(x, x) for x in r["surfaces"]))
        if r.get("fail_streak"):
            lines.append(f"🩺 נכשל {r['fail_streak']} פעמים ברצף: {r['last_error'][:120]}")
        lines += ["", f.desc, "", "איך בונים: " + f.how[:600]]
        cfg = features.CFG_DEFAULTS.get(fid)
        if cfg:
            lines += ["", "הגדרות: " + ", ".join(f"{k}={flags.cfg(fid, k)}" for k in cfg),
                      f"לשינוי: /feat {fid} <שם> <ערך>"]
        if note:
            lines = [note, ""] + lines
        rows = list(extra or [])
        if not f.fixed:
            rows += [[_b("✅ הפעל", f"ad:fs:{fid}:on"), _b("⬜ כבה", f"ad:fs:{fid}:off"), _b("🚫 בטל", f"ad:fs:{fid}:cancelled")],
                     [_b(("• " if r["user_control"] == lv else "") + ic, f"ad:fv:{fid}:{lv}") for lv, ic in self.LV_ICON.items()]
                     + [_b("↩️ ברירת מחדל", f"ad:fs:{fid}:reset")]]
        rows.append([_b("⬅️ לרשימה", f"ad:fc:{f.cat}:0" if st != "cancelled" else "ad:fx:0")])
        await self.say(chat, "\n".join(lines)[:4000], rows)

    async def a_fs(self, uid, chat, arg):
        """on | off | cancelled | reset, and the follow-ups: ondeps (switch on what it needs too), <state>force
        (switch off even though others depend on it)."""
        from .registry import Conflict, HasDependents, NeedsDeps
        fid, _, state = arg.partition(":")
        reg = self._reg()
        if fid not in features.CATALOG or not reg.has(fid):
            return "לא נמצא"
        with_deps, force = state == "ondeps", state.endswith("force")
        state = "on" if with_deps else state[:-5] if force else state
        try:
            if state == "reset":
                self.hub.features.reset(fid, uid)
                await self.a_fd(uid, chat, fid)
                return "חזר לברירת המחדל"
            res = reg.set_state(fid, state, uid, with_deps=with_deps, force=force)
        except NeedsDeps as e:
            await self.a_fd(uid, chat, fid, f"⚠️ להפעלה צריך להפעיל גם: {', '.join(e.needs)}",
                            [[_b("✅ הפעל יחד עם התלויות", f"ad:fs:{fid}:ondeps")]])
            return "צריך תלויות"
        except HasDependents as e:
            await self.a_fd(uid, chat, fid, f"⚠️ {len(e.dependents)} רעיונות תלויים בו ויפסיקו לרוץ: "
                                            f"{', '.join(e.dependents[:8])}",
                            [[_b("כן, לשנות בכל זאת", f"ad:fs:{fid}:{state}force")]])
            return "יש תלויים"
        except Conflict as e:
            await self.a_fd(uid, chat, fid, f"⚠️ {e}")
            return "התנגשות"
        except ValueError as e:
            return str(e)[:150]
        undo = [[_b("↩️ ביטול השינוי (30 שניות)", f"ad:fu:{res['batch']}")]] if res["changes"] else None
        note = ""
        if len(res["changes"]) > 1:
            note = "✅ הופעלו גם: " + ", ".join(k for k, _, _ in res["changes"] if k != fid)
        await self.a_fd(uid, chat, fid, note, undo)
        return features.STATE_HE[reg.state(fid)]

    async def a_fu(self, uid, chat, arg):
        from .registry import RegistryError
        try:
            res = self._reg().undo(arg, uid)
        except RegistryError as e:
            return str(e)[:150]
        if len(res["reverted"]) == 1:
            await self.a_fd(uid, chat, res["reverted"][0], "↩️ השינוי בוטל")
        else:
            await self.a_feat(uid, chat, "")
        return "בוטל"

    async def a_fv(self, uid, chat, arg):
        fid, _, lv = arg.partition(":")
        from .registry import RegistryError
        try:
            self._reg().set_level([fid], lv, uid)
        except RegistryError as e:
            return str(e)[:150]
        await self.a_fd(uid, chat, fid)
        return "הרמה עודכנה"

    async def a_fb(self, uid, chat, arg):
        """A whole topic on / off (atomic, dependencies switched on with it, undo for 30 seconds)."""
        from .registry import RegistryError
        cid, _, state = arg.partition(":")
        reg = self._reg()
        keys = [f.id for f in features.CATALOG.values() if f.cat == cid and reg.has(f.id)
                and reg.state(f.id) != "cancelled" and not f.fixed]
        try:
            res = reg.set_many(keys, state, uid, with_deps=True, force=True)
        except RegistryError as e:
            return str(e)[:150]
        await self.say(chat, f"{'✅ הופעלו' if state == 'on' else '⬜ כובו'} {len(res['changes'])} רעיונות ב{features.CATS[cid][0]}.",
                       [[_b("↩️ ביטול (30 שניות)", f"ad:fu:{res['batch']}")], [_b("⬅️ לרשימה", f"ad:fc:{cid}:0")]])
        return "בוצע"

    async def a_fx(self, uid, chat, arg):
        reg = self._reg()
        items = [f for f in features.CATALOG.values() if reg.has(f.id) and reg.state(f.id) == "cancelled"]
        n = int(arg) if arg.isdigit() else 0
        part = items[n * self.PAGE:(n + 1) * self.PAGE]
        rows = [[_b(f"🚫 {f.name}"[:60], f"ad:fd:{f.id}")] for f in part]
        nav = []
        if n > 0:
            nav.append(_b("◀️", f"ad:fx:{n - 1}"))
        if (n + 1) * self.PAGE < len(items):
            nav.append(_b("▶️", f"ad:fx:{n + 1}"))
        text = (f"🚫 בטלים ({len(items)})\nלא מופיעים ברשימות ולא רצים. שום נתון לא נמחק. לחצו על רעיון כדי להחזיר אותו."
                if items else "🚫 אין רעיונות בטלים.")
        await self.say(chat, text, rows + ([nav] if nav else []) + [[_b("⬅️ לנושאים", "ad:feat")]])

    async def a_fh(self, uid, chat, arg):
        h = self._reg().health()
        lines = ["🩺 בריאות התכונות", "✅ הכל תקין" if h["ok"] else "⚠️ נמצאו בעיות"]
        if h["broken_deps"]:
            lines.append("פעילים בלי התלויות שלהם: " + ", ".join(h["broken_deps"][:10]))
        if h["conflicts"]:
            lines.append("התנגשויות: " + ", ".join(f"{a}↔{b}" for a, b in h["conflicts"][:5]))
        if h["cycles"]:
            lines.append("מעגלי תלות: " + "; ".join(" → ".join(c) for c in h["cycles"][:3]))
        for f in h["failing"][:8]:
            lines.append(f"• {f['key']}: {f['streak']} קריסות ברצף ({f['error'][:80]})")
        bad = [k for k, ok in h["self_tests"].items() if not ok]
        if bad:
            lines.append("בדיקה עצמית נכשלה: " + ", ".join(bad))
        await self.say(chat, "\n".join(lines), [[_b("🔄 בדוק שוב", "ad:fh"), _b("⬅️ לנושאים", "ad:feat")]])

    async def a_fl(self, uid, chat, arg):
        rows = self._reg().audit(15)
        if not rows:
            return await self.say(chat, "📜 עוד אין שינויים ביומן.", [[_b("⬅️ לנושאים", "ad:feat")]])
        lines = ["📜 15 השינויים האחרונים"]
        for r in rows:
            from . import wave3
            t = wave3.ago_he(r["ts"])
            undone = " (בוטל)" if r["undone"] else ""
            lines.append(f"{t} · {r['kind']} · {r['key']}: {r['old'][:20]} → {r['new'][:20]}{undone}")
        await self.say(chat, "\n".join(lines)[:4000], [[_b("⬅️ לנושאים", "ad:feat")]])

    async def a_uc(self, uid, chat, arg):
        """The second layer: may users personalize at all (master, per surface), and the levels."""
        core = self.hub.core
        p, lv = core.policy.get(), core.reg.level_counts()
        onoff = lambda v: "✅" if v == "on" else "⬜"  # noqa: E731
        lines = ["👤 שליטת משתמש",
                 f"{onoff(p['master'])} מתג ראשי: {'פתוח' if p['master'] == 'on' else 'סגור (אף משתמש לא יכול להתאים כלום)'}",
                 f"🔒 {lv['locked']} נעולים · 👁 {lv['hide']} הסתרה · 🎛 {lv['arrange']} הסתרה וסידור", ""]
        lines += [f"💡 {t}" for t in core.policy.suggestions(3)]
        sname = {"bot": "🤖 בוט", "app": "📱 אפליקציה", "mini": "🧩 מיני"}
        rows = [[_b(f"{onoff(p['master'])} מתג ראשי", "ad:ucm:" + ("off" if p["master"] == "on" else "on"))],
                [_b(f"{onoff(p['per_surface'][s])} {n}", f"ad:ucs:{s}:" + ("off" if p['per_surface'][s] == "on" else "on"))
                 for s, n in sname.items()],
                [_b("🔒 נעול הכל", "ad:ucp:locked"), _b("👁 מתון", "ad:ucp:moderate")],
                [_b("🎛 חופשי", "ad:ucp:free"), _b("↩️ ההצעה", "ad:ucp:suggested")]]
        ucx = core.ucx
        if core.reg.is_on("adv_uc_request_access"):
            n = len(ucx.requests())
            rows.append([_b(f"🙋 בקשות שליטה ({n})", "ad:ucr")])
        if core.reg.is_on("adv_uc_presets") and any(p_["name"] == "_before" for p_ in ucx.presets()):
            rows.append([_b("↩️ חזרה למצב שלפני הפריסט", "ad:ucp:_before")])
        rows.append([_b("⬅️ לנושאים", "ad:feat")])
        await self.say(chat, "\n".join(lines), rows)

    async def a_ucm(self, uid, chat, arg):
        self.hub.core.policy.set(uid, master=arg)
        await self.a_uc(uid, chat, "")
        return "עודכן"

    async def a_ucs(self, uid, chat, arg):
        s, _, v = arg.partition(":")
        from .registry import RegistryError
        try:
            self.hub.core.policy.set(uid, per_surface={s: v})
        except RegistryError as e:
            return str(e)[:150]
        await self.a_uc(uid, chat, "")
        return "עודכן"

    async def a_ucr(self, uid, chat, arg):
        reqs = self.hub.core.ucx.requests()
        if not reqs:
            return await self.say(chat, "🙋 אין בקשות שליטה ממתינות.", [[_b("⬅️ חזרה", "ad:uc")]])
        rows = []
        for r in reqs[:8]:
            rows.append([_b(f"👁 {r['user_id']} · {r['name']}"[:60], f"uca:{r['id']}:y"), _b("✋", f"uca:{r['id']}:n")])
        await self.say(chat, f"🙋 {len(reqs)} בקשות שליטה. 👁 מאשר הסתרה, ✋ דוחה.", rows + [[_b("⬅️ חזרה", "ad:uc")]])

    async def a_ucp(self, uid, chat, arg):
        from .registry import RegistryError
        try:
            res = self.hub.core.ucx.apply(arg, uid)
        except RegistryError as e:
            return str(e)[:150]
        await self.say(chat, f"✅ הפריסט הוחל: {res['changed']} רעיונות שינו רמה.",
                       [[_b("↩️ ביטול (30 שניות)", f"ad:fu:{res['batch']}")], [_b("⬅️ חזרה", "ad:uc")]])
        return "הוחל"

    async def feat_command(self, uid, chat, rest):
        """/feat | /feat <id> | /feat <id> on|off|cancel|reset | /feat <id> <setting> <value>"""
        parts = rest.split(None, 2)
        if not parts:
            return await self.a_feat(uid, chat, "")
        fid = parts[0]
        if fid not in features.CATALOG:
            hits = [f for f in features.CATALOG.values() if fid.lower() in f.id or fid in f.name]
            if not hits:
                return await self.say(chat, "לא מצאתי רעיון כזה. /feat בלי כלום פותח את הרשימה.")
            return await self.say(chat, "\n".join(f"{features.STATE_ICON[self.hub.features.state(f.id)]} {f.id} · {f.name}"
                                                  for f in hits[:25]) + "\n\n/feat מזהה פותח את הרעיון.")
        if len(parts) == 1:
            return await self.a_fd(uid, chat, fid)
        arg = parts[1].lower()
        alias = {"on": "on", "off": "off", "cancel": "cancelled", "cancelled": "cancelled", "פעיל": "on", "כבוי": "off", "בטל": "cancelled"}
        try:
            if arg in alias:
                return await self.a_fs(uid, chat, f"{fid}:{alias[arg]}")
            elif arg == "reset":
                self.hub.features.reset(fid, uid)
            elif len(parts) == 3:
                self.hub.features.set_cfg(fid, **{parts[1]: parts[2]})
            else:
                return await self.say(chat, "שימוש: /feat מזהה on|off|cancel|reset  או  /feat מזהה הגדרה ערך")
        except ValueError as e:
            return await self.say(chat, f"❌ {e}")
        await self.a_fd(uid, chat, fid)

    # ------------------------------------------------------------------ server chores from the chat
    async def a_login(self, uid, chat, arg):
        st = await self.hub.tguser.status() if self.hub.tguser.configured() else None
        if st and st["connected"]:
            await self.say(chat, f"🔗 מחובר כ-{st['name']} @{st['username']}",
                           [[_b("🔁 חבר חשבון אחר", "lg:re0"), _b("🚪 נתק", "lg:out")], BACK])
        else:
            await self.bot.remote.login_start(uid, chat)

    async def a_settings(self, uid, chat, arg):
        text, kb = self.bot.remote.settings_screen()
        await self.bot._send(chat, text, reply_markup=kb)

    async def a_tog(self, uid, chat, arg):
        res = self.bot.remote.toggle(arg)
        text, kb = self.bot.remote.settings_screen()
        await self.bot._send(chat, text, reply_markup=kb)
        return res

    async def a_users(self, uid, chat, arg):
        await self.say(chat, self.bot.remote.users_text(), [BACK])

    async def a_allow(self, uid, chat, arg):
        if arg.lstrip("-").isdigit():
            self.bot.remote.allow(int(arg))
            if int(arg) > 0:
                try:
                    await self.hub.tg.send_message(int(arg), "✅ אושרה לך גישה לבוט. שלח /start")
                except TGError:
                    pass
        return "אושר"

    async def a_deny(self, uid, chat, arg):
        if arg.lstrip("-").isdigit():
            self.bot.remote.deny(int(arg))
        return "נחסם"

    async def a_logs(self, uid, chat, arg):
        await self.say(chat, self.bot.remote.logs_text(40), [[_b("🔄 רענן", "ad:logs")], BACK])

    async def a_diag(self, uid, chat, arg):
        await self.bot.remote.send_diag(chat)
        return "נשלח"

    async def a_restart(self, uid, chat, arg):
        await self.bot.command(uid, chat, "/restart")

    async def a_restartyes(self, uid, chat, arg):
        await self.bot.remote.restart(chat)

    # ------------------------------------------------------------------ screens
    async def a_home(self, uid, chat, arg):
        await self.home(chat)

    async def a_overview(self, uid, chat, arg):
        await self.say(chat, insights.render_text(insights.dashboard(self.hub)),
                       [[_b("🔄 רענן", "ad:overview")], BACK])

    async def a_models(self, uid, chat, arg):
        provs = self.hub.router.list_providers()
        if not provs:
            await self.say(chat, "אין עדיין ספקי AI.\n\nלהוספה: /addkey gemini המפתח-שלך\nאו חבר שער LiteLLM: "
                                 "/addlitellm כתובת מפתח מודל", [BACK])
            return
        lines = ["🧠 מודלים ומפתחות\n"]
        for p in provs:
            state = "🟢" if p["enabled"] else "⚪"
            if p["breaker"]:
                state = "🟠"
            lines.append(f"{state} {p['name']} · {p['model']} · רמה: {TIER_HE.get(p['tier'], p['tier'])} · עדיפות {p['priority']}")
            for k in p["keys"]:
                st = "⏸ בהמתנה" if k["cooldown"] else ("✅ פעיל" if k["enabled"] else "⚪ כבוי")
                lines.append(f"    {k['hint']} {k['label']} · {st} · {k['uses']} שימושים")
        auto = self.hub.router.auto_upgrade_on()
        lines.append("\nלהוספת מפתח: /addkey ספק מפתח   ·   מחיר/מגבלה/רמה: /setprice /setlimit /settier")
        lines.append("ספקים בתשלום מוכנים: anthropic (Claude), openai (GPT), xai (Grok), deepseek. למשל: /addkey anthropic sk-ant-...")
        lines.append(f"מעבר אוטומטי לגרסאות חדשות: {'פעיל' if auto else 'כבוי'}")
        await self.say(chat, "\n".join(lines), [[_b("🧪 בדיקת חיבורים", "ad:testai"), _b("🔀 מצב ניתוב", "ad:routing")],
                                                [_b("🔄 בדוק מודלים חדשים עכשיו", "ad:refreshm"),
                                                 _b(("⏸ כבה" if auto else "▶️ הפעל") + " עדכון אוטומטי", "ad:autom")], BACK])

    async def a_refreshm(self, uid, chat, arg):
        ch = await self.hub.router.refresh_models()
        await self.say(chat, "✅ הכול מעודכן." if not ch else "✅ עודכנו: " + ", ".join(f"{c['provider']} → {c['new']}" for c in ch),
                       [[_b("🧠 למודלים", "ad:models")], BACK])
        return "נבדק"

    async def a_autom(self, uid, chat, arg):
        r = self.hub.router
        r.set_auto_upgrade(not r.auto_upgrade_on())
        await self.a_models(uid, chat, "")
        return "עודכן"

    async def a_mdlundo(self, uid, chat, arg):
        res = self.hub.router.undo_model(int(arg)) if arg.isdigit() else None
        if not res:
            return "אין מה להחזיר"
        await self.say(chat, f"↩️ הוחזר: {res[0]} → {res[1]}. כדי שהבוט לא יחליף שוב לבד: /automodel off", [BACK])
        return "הוחזר"

    async def a_pick(self, uid, chat, arg):
        await self.bot.model_menu(uid, chat)

    async def a_coderepo(self, uid, chat, arg):
        await self.bot.coderepo_ui.screen(chat)

    async def a_update(self, uid, chat, arg):
        await self.bot.update_ui.screen(chat)

    async def a_apk(self, uid, chat, arg):
        await self.bot.apk_ui.home(uid, chat)
        who = "כל המשתמשים המורשים" if self.hub.s.apk_access == "users" else "מנהלים בלבד"
        await self.say(chat, f"🔐 מי יכול לבנות APK: {who}. כל משתמש מחבר GitHub משלו, והבנייה רצה בחשבון שלו.",
                       [[_b("👥 לפתוח לכל המשתמשים" if self.hub.s.apk_access != "users" else "🔒 רק מנהלים",
                            "ad:apkaccess")], BACK])

    async def a_apkaccess(self, uid, chat, arg):
        new = "admins" if self.hub.s.apk_access == "users" else "users"
        self.bot.remote.apply_setting("apk_access", new)
        await self.say(chat, "✅ מפעל ה-APK פתוח עכשיו לכל המשתמשים המורשים (כל אחד עם GitHub משלו)." if new == "users"
                       else "✅ מפעל ה-APK זמין עכשיו רק למנהלים.", [BACK])
        return "עודכן"

    async def a_movies(self, uid, chat, arg):
        mv = self.hub.movies
        import asyncio
        st = await asyncio.to_thread(mv.stats)                     # 2.36.0: a big catalog never stops the bot
        job = self.hub.jobs.active("catalog")
        lines = ["🎬 קטלוג הסרטים", "",
                 f"{st['movies']:,} סרטים · {st['series']:,} סדרות · {st['sources']:,} קבצים · {st['groups']} מקורות",
                 f"עם פוסטר: {st['with_poster']:,}" + (f" · ממתינים ל-TMDB: {st['pending']:,}" if st["tmdb"] else ""),
                 "TMDB: " + ("מחובר ✅" if st["tmdb"] else "לא מחובר (פוסטרים, תקצירים וז'אנרים בעברית). /settmdb המפתח"),
                 "חשבון טלגרם: " + ("מחובר ✅ (שליחת סרטים מהקבוצות עובדת)" if self.hub.tguser.configured()
                                    else "לא מחובר: סרטים מהקבוצות לא יישלחו עד /login")]
        if job:
            lines.append(f"\n⏳ עדכון רץ עכשיו: {job.detail}")
        rows = [[_b("🛠 עדכון הקטלוג", "ad:cat"), _b("♻️ בנייה מחדש", "ad:catfull")]]
        rows.append([_b("🔄 עדכן ז'אנרים", "ad:tgen"), _b("🖼 פוסטים חכמים", "ad:smart")])     # 2.39.0
        from .movies.adult import visible as _adult_visible
        if features.on("adult_module") and _adult_visible(getattr(self.bot, "_from", None) or {}):   # @yy15yy26 only
            rows.append([_b("📼 המחסן שלי", "adl:vault"), _b("🔄 רענן תגיות מבוגרים", "adl:refresh")])
        if self.hub.s.public_url:
            rows.append([{"text": "🎬 פתח את אפליקציית הסרטים", "web_app": {"url": self.hub.s.public_url + "/movies.html"}}])
        await self.say(chat, "\n".join(lines), rows + [BACK])

    async def a_cat(self, uid, chat, arg):
        job = self.hub.jobs.start_catalog(uid, full=arg == "full")
        if job.card and job.active:               # already running: its card comes down to the bottom
            await self.hub.jobs.bump(job)
            return "העדכון כבר רץ: הכרטיס שלו למטה"
        return "התחיל: ההתקדמות בכרטיס למטה"

    async def a_catfull(self, uid, chat, arg):
        return await self.a_cat(uid, chat, "full")

    # ------------------------------------------------------------------ 2.39.0
    async def a_scansel(self, uid, chat, arg):
        await self.hub.scan_select.screen(chat)

    async def a_tgen(self, uid, chat, arg):
        """🔄 עדכן ז'אנרים (section א.2)."""
        from .movies import genres as G
        r = await self.hub.genre_sync.safe_refresh("admin")
        if r.get("skipped"):
            text = "⚠️ אין חיבור ל-TMDB (מפתח חסר או שגיאה). הז'אנרים הקיימים נשארים: " + f"{len(G.ALL_TMDB)}."
        else:
            text = (f"🎭 ז'אנרי TMDB עודכנו: {r['total']} ז'אנרים" + (f" · חדשים: {', '.join(G.name(g) for g in r['added'])}" if r["added"] else "")
                    + (f" · שמות שהשתנו: {', '.join(G.name(g) for g in r['renamed'])}" if r["renamed"] else ""))
        await self.say(chat, text, [BACK])
        return "עודכן"

    async def a_smart(self, uid, chat, arg):
        """Smart posts (section ח): where the banners came from, the one-time sweep, the storage channel, send all."""
        vp = self.hub.vault_posts
        if arg == "chan":
            on = self.hub.db.meta_get("vp:store_channel", "") == "1"
            self.hub.db.meta_set("vp:store_channel", "" if on else "1")
        if arg == "stopsweep":
            self.hub.v239.stop_sweep()
        st = vp.banners.stats()
        done, total, stopped = self.hub.v239.sweep_progress()
        on = vp.store_channel() is not None
        lines = ["🖼 פוסטים חכמים", "",
                 "מקור הבאנרים: " + " · ".join(f"{k} {v:,}" for k, v in (("לוגו TMDB", st["tmdb_logo"]), ("תמונה מהקבוצה", st["group_photo"]),
                                                                       ("thumbnail", st["group_thumb"]), ("טקסט", st["text"]))),
                 "סדר איכויות: " + ("מהנמוכה ועולה" if self._qdir() == "asc" else "מ-4K ויורד"),
                 f"סידור פוסטים ישנים: {done:,}/{total:,}" + (" (נעצר)" if stopped else ""),
                 "ערוץ המחסן: " + ("פוסטים חכמים פעילים ✅" if on else "כבוי")]
        im = getattr(self.hub, "images", None)
        if im is not None:
            lines.append("תמונות (פוסטר, רקע, לוגו): " + im.counter() + (f" · 429 מה-CDN: {im.hits_429}" if im.hits_429 else ""))
        rows = [[_b(("🔴 לכבות" if on else "📣 להפעיל") + " פוסטים חכמים בערוץ המחסן", "ad:smart:chan")]]
        if not stopped and total:
            rows.append([_b("⏹ לעצור את סידור הישנים", "ad:smart:stopsweep")])
        targets = [t for t in vp.targets() if t["key"] in ("v", "c")]
        for t in targets:
            name = "קבוצת המחסן" if t["key"] == "v" else "ערוץ המחסן"
            rows.append([_b(f"📤 שלח את כל הקטלוג ל{name}", f"sa:ask:{t['key']}")])
            if t["key"] == "c":
                rows.append([_b("🔁 בנה את כל הערוץ מחדש לפי הסדר", "ad:rebuild:c")])
        await self.say(chat, "\n".join(lines), rows + [BACK])

    def _qdir(self) -> str:
        from .vp_format import direction
        return direction()

    async def a_rebuild(self, uid, chat, arg):
        """🔁 the whole channel again, in order (with a confirmation and a real time estimate)."""
        cs = self.hub.catalog_send
        if arg.endswith(":ok"):
            tkey = arg.split(":")[0]
            ids = [r["movie_id"] for r in self.hub.db.q("SELECT movie_id FROM vp_posts WHERE tkey=?", (tkey,))]
            t = self.hub.vault_posts.target(tkey)
            old = []
            for pid in ids:
                old += self.hub.vault_posts._block_msgs(tkey, pid)
                self.hub.vault_posts._forget_block(tkey, pid)
            if t is not None and old:
                await self.hub.vault_posts._delete_many(t["chat_id"], old)
            cs.start(tkey, "genre", chat)
            await cs.card(tkey)
            return "התחיל"
        pv = cs.preview(arg or "c")
        await self.say(chat, f"🔁 לבנות את כל הערוץ מחדש לפי הסדר?\nכל הפוסטים הקיימים יימחקו ויישלחו מחדש.\n"
                             f"{pv['titles'] + pv['already']:,} כותרים · {pv['text']}",
                       [[_b("✅ כן, לבנות מחדש", f"ad:rebuild:{arg or 'c'}:ok")], BACK])

    async def a_routing(self, uid, chat, arg):
        cur = self.hub.router.mode()
        rows = [[_b(("✅ " if m == cur else "") + MODE_HE[m], f"ad:mode:{m}")] for m in MODES]
        await self.say(chat, "🔀 איך הבוט בוחר איזה מודל לנסות קודם?\n\n"
                             "• חכם: שאלות פשוטות למודלים מהירים וזולים, שאלות מורכבות (קוד, ניתוח) לחזקים\n"
                             "• לפי עדיפות: הסדר שהגדרת\n• הכי מהיר / הכי זול: לפי המדידות והמחירים\n"
                             "• פיזור עומסים: מחלק את העבודה בין הספקים\n\nמצב נוכחי מסומן ב-✅.", rows + [BACK])

    async def a_mode(self, uid, chat, arg):
        self.hub.router.set_mode(arg)
        await self.a_routing(uid, chat, "")
        return f"מצב: {MODE_HE[arg]}"

    async def a_usage(self, uid, chat, arg):
        rep = self.hub.router.usage_report()
        if not rep:
            await self.say(chat, "אין נתוני שימוש עדיין.", [BACK])
            return
        lines = ["📈 שימוש ועלויות\n"]
        for r in rep:
            lim = f" · מגבלה יומית {r['daily_limit']:,}" if r["daily_limit"] else ""
            lat = f" · ~{r['lat_ms']}ms" if r["lat_ms"] else ""
            lines.append(f"• {r['name']}: היום {r['today_calls']} קריאות, {r['today_tokens']:,} טוקנים, ${r['today_cost']}"
                         f"  |  סה״כ {r['total_calls']} קריאות, ${r['total_cost']}{lat}{lim}")
        await self.say(chat, "\n".join(lines), [[_b("🔄 רענן", "ad:usage")], BACK])

    async def a_testai(self, uid, chat, arg):
        provs = self.hub.router.list_providers()
        if not provs:
            await self.say(chat, "אין ספקים לבדיקה.", [BACK])
            return
        out = []
        for p in provs:
            r = await self.hub.router.test_provider(p["id"])
            out.append(f"{'✅' if r['ok'] else '❌'} {p['name']}: " +
                       (f"{r['model']} · {r['ms']}ms" + (f"\n   🔁 {r['note']}" if r.get("note") else "") if r["ok"] else r["error"]))
        await self.say(chat, "\n".join(out), [BACK])

    async def a_phone(self, uid, chat, arg):
        await self.bot.phone_ui.menu(chat)

    async def a_dlprefs(self, uid, chat, arg):
        await self.bot.dl_ui.prefs_screen(uid, chat)

    async def a_music(self, uid, chat, arg):
        await self.bot.music_ui.home(uid, chat)

    async def a_doctor(self, uid, chat, arg):
        from .doctor import run_doctor
        await self.say(chat, await run_doctor(self.hub.s, self.hub.tg, online=True), [BACK])

    async def a_backup(self, uid, chat, arg):
        return "💾 הגיבוי מתחיל — הוא יגיע לכאן" if await self.bot.send_backup(chat) else "⏳ גיבוי כבר רץ"

    async def a_check(self, uid, chat, arg):
        await self.hub.selfdev.cmd_check(chat, quick=True)

    async def a_selfdev(self, uid, chat, arg):
        sd = self.hub.selfdev
        await self.say(chat, f"🧬 שדרוג עצמי · גרסה פעילה: {sd.active_label()}\n"
                             "כדי להוסיף יכולת: /upgrade מה להוסיף\nאו שלח קוד עם /addcode שם",
                       [[_b("📦 כל הגרסאות", "ad:versions"), _b("↩️ חזרה לגרסה קודמת", "ad:rollback")], BACK])

    async def a_versions(self, uid, chat, arg):
        await self.hub.selfdev.cmd_versions(chat)

    async def a_rollback(self, uid, chat, arg):
        await self.hub.selfdev.rollback(chat, "")

    # ------------------------------------------------------------------ conversations
    async def a_convs(self, uid, chat, arg):
        us = conversations.users(self.hub.db, 8)
        if not us:
            await self.say(chat, "עדיין אין שיחות שמורות.", [BACK])
            return
        rows = []
        for u in us:
            when = time.strftime("%d/%m %H:%M", time.localtime(u["last_ts"]))
            rows.append([_b(f"👤 {u['user_id']} · {u['n']} הודעות · {when}", f"ad:conv:{u['user_id']}")])
        await self.say(chat, f"💬 שיחות משתמשים ({conversations.count(self.hub.db):,} הודעות שמורות). בחר משתמש:", rows + [BACK])

    async def a_conv(self, uid, chat, arg):
        target = int(arg)
        rows = conversations.messages(self.hub.db, target, 12)
        await self.say(chat, f"💬 השיחה האחרונה עם {target}:\n\n" + conversations.render(rows, 200),
                       [[_b("📤 ייצוא הכול לקובץ", f"ad:convexp:{target}"), _b("🗑 מחיקת השיחות שלו", f"ad:convdel:{target}")],
                        [_b("⬅️ לרשימת המשתמשים", "ad:convs")]])

    async def a_convexp(self, uid, chat, arg):
        data = conversations.export_json(self.hub.db, int(arg))
        await self.hub.tg.send_document_bytes(chat, f"chat_{arg}.json", data, "היסטוריית שיחה")
        return "נשלח"

    async def a_convdel(self, uid, chat, arg):
        n = conversations.forget(self.hub.db, int(arg))
        await self.say(chat, f"🗑 נמחקו {n} הודעות של {arg}.", [[_b("⬅️ לרשימת המשתמשים", "ad:convs")]])

    # ------------------------------------------------------------------ telegram groups
    async def a_groups(self, uid, chat, arg):
        gs = tgstore.groups(self.hub.db)
        tgu = self.hub.tguser
        lines = ["👥 קבוצות טלגרם (היסטוריה מלאה)\n"]
        rows = []
        if not tgu.configured():
            lines.append("⚠️ עדיין אין חיבור לחשבון הטלגרם שלך.\nלחיבור לחץ על 🔑 חיבור חשבון טלגרם או שלח /login "
                         "ושולחים /setsession).")
        else:
            st = await tgu.status()
            lines.append(f"🔗 מחובר כ: {st.get('name', '')} @{st.get('username', '')}" if st["connected"]
                         else f"❌ לא מחובר: {st['error']}")
        for g in gs:
            first = time.strftime("%d/%m/%Y", time.localtime(g["first_ts"])) if g["first_ts"] else "?"
            lines.append(f"• {g['title'] or g['chat_id']}: {g['total']:,} הודעות מ-{first}" + ("" if g["complete"] else " (חלקי)"))
            rows.append([_b(f"🔄 עדכן: {g['title'][:22] or g['chat_id']}", f"ad:gsync:{g['chat_id']}"),
                         _b("📊 נתונים", f"ad:gstats:{g['chat_id']}")])
        if tgu.configured():
            rows.append([_b("➕ בחירת קבוצה חדשה לסריקה", "ad:gpick")])
        rows.append([_b("🔗 קישורים לכל הקבוצות והערוצים", "ad:glinks")])   # 2.47.0
        await self.say(chat, "\n".join(lines), rows + [BACK])

    async def a_glinks(self, uid, chat, arg):
        """2.47.0: a link to every scanned group and channel (also /grouplinks)."""
        gl = getattr(self.hub, "grouplinks", None)
        if gl is not None:
            await gl.send(chat)

    # ------------------------------------------------------------------ content_sources: where movies and songs come from
    SRC_PAGE = 8
    SRC_FILTERS = {"": "הכול", "movies": "🎬 סרטים", "music": "🎵 מוזיקה", "groups": "👥 קבוצות", "channels": "📣 ערוצים"}

    async def a_src(self, uid, chat, arg):
        """ad:src[:page[:filter]] - the account's groups, eight to a screen, each with its 🎬 / 🎵 marks."""
        src = self.hub.sources
        if not src.enabled():
            return await self.a_gpick(uid, chat, arg)
        page, _, kind = (arg or "0").partition(":")
        page = int(page) if page.isdigit() else 0
        q = getattr(self, "_src_q", {}).get(chat, "")
        st = await src.state(q, kind)
        if not st["configured"]:
            await self.say(chat, "📚 בחירת קבוצות\n\nכדי לראות את הקבוצות שלך צריך לחבר את חשבון הטלגרם: /login", [BACK])
            return
        gs = st["groups"]
        pages = max(1, (len(gs) + self.SRC_PAGE - 1) // self.SRC_PAGE)
        page = min(page, pages - 1)
        lines = ["📚 בחירת קבוצות לסרטים ולמוזיקה",
                 f"🎬 {st['totals']['movies']} קבוצות סרטים · 🎵 {st['totals']['music']} קבוצות מוזיקה · {st['totals']['all']} בחשבון"]
        if q:
            lines.append(f"🔎 חיפוש: {q}  (לחיפוש אחר: /sources מילה)")
        else:
            lines.append("לחיפוש: /sources ושם הקבוצה")
        if st["error"]:
            lines.append("⚠️ " + st["error"])
        lines.append("\nלחצו על קבוצה כדי לבחור אם הבוט לוקח ממנה סרטים, שירים או שניהם.")
        rows = []
        for g in gs[page * self.SRC_PAGE:(page + 1) * self.SRC_PAGE]:
            mark = ("🎬" if g["movies"] else "") + ("🎵" if g["music"] else "") or ("⏳" if g["busy"] else "▫️")
            rows.append([_b(f"{mark} {('📣 ' if g['channel'] else '')}{g['title'][:30]}", f"ad:srcg:{g['id']}")])
        if not gs:
            lines.append("\nלא נמצאו קבוצות" + (" בחיפוש הזה." if q else "."))
        nav = []
        if page > 0:
            nav.append(_b("◀️", f"ad:src:{page - 1}:{kind}"))
        if pages > 1:
            nav.append(_b(f"{page + 1}/{pages}", f"ad:src:{page}:{kind}"))
        if page < pages - 1:
            nav.append(_b("▶️", f"ad:src:{page + 1}:{kind}"))
        if nav:
            rows.append(nav)
        rows.append([_b(("• " if k == kind else "") + t, f"ad:src:0:{k}") for k, t in list(self.SRC_FILTERS.items())[:3]])
        rows.append([_b(("• " if k == kind else "") + t, f"ad:src:0:{k}") for k, t in list(self.SRC_FILTERS.items())[3:]]
                    + ([_b("✖️ ניקוי החיפוש", "ad:srcq:")] if q else []))
        if self.hub.s.public_url:
            rows.append([{"text": "🖥 פתיחה במסך מלא", "web_app": {"url": self.hub.s.public_url + "/index.html#sources"}}])
        await self.say(chat, "\n".join(lines), rows + [BACK])

    async def a_srcq(self, uid, chat, arg):
        self.__dict__.setdefault("_src_q", {})[chat] = arg[:60]
        return await self.a_src(uid, chat, "0:")

    async def a_srcg(self, uid, chat, arg):
        cid = int(arg)
        st = await self.hub.sources.state()
        g = next((x for x in st["groups"] if x["id"] == cid), None)
        if not g:
            return "הקבוצה לא נמצאה"
        lines = [f"{'📣' if g['channel'] else '👥'} {g['title']}"]
        if g["username"]:
            lines.append("@" + g["username"])
        info = []
        if g["read"]:
            info.append(f"{g['messages']:,} הודעות נקראו" + ("" if g["complete"] else " (חלקי)"))
        if g["videos"] is not None:
            info.append(f"{g['videos']:,} סרטונים")
        if info:
            lines.append(" · ".join(info))
        lines.append("")
        lines.append(f"🎬 סרטים: {'כן' if g['movies'] else 'לא'}" + (f" ({g['movie_titles']:,} כותרים בקטלוג)" if g["movies"] else ""))
        lines.append(f"🎵 מוזיקה: {'כן' if g['music'] else 'לא'}" + (f" ({g['songs']:,} שירים בספרייה)" if g["music"] else ""))
        if g["busy"]:
            lines.append("⏳ הבוט קורא את הקבוצה עכשיו.")
        rows = [[_b("✅ סרטים: מופעל" if g["movies"] else "🎬 להוסיף לסרטים", f"ad:srcm:{cid}:{0 if g['movies'] else 1}")],
                [_b("✅ מוזיקה: מופעל" if g["music"] else "🎵 להוסיף למוזיקה", f"ad:srcu:{cid}:{0 if g['music'] else 1}")],
                [_b("⬅️ לרשימת הקבוצות", "ad:src")]]
        await self.say(chat, "\n".join(lines), rows)

    # ------------------------------------------------------------------ ✨ the recent ideas (2.30.0)
    NEW_PAGE = 8

    async def a_new(self, uid, chat, arg):
        """ad:new -> three groups; ad:new:<group>[:page] -> the ideas of a group, each one tap on / off."""
        from . import newdefaults
        d = newdefaults.quick(self.hub)
        gid, _, page = arg.partition(":")
        g = next((x for x in d["groups"] if x["id"] == gid), None)
        if not g:
            lines = ["✨ הרעיונות החדשים", "כל מתג נכנס לתוקף מיד, ואפשר להחזיר אותו בכל רגע.", ""]
            lines += [f"{x['title']}: {x['on']} פעילים מתוך {len(x['items'])}" for x in d["groups"]]
            if d.get("native_changed"):
                lines += ["", "📱 יש שינויים בחלקים המובנים שעוד לא נכנסו לאפליקציות. הם ייכנסו אחרי בנייה מחדש (📱 מפעל APK)."]
            rows = [[_b(f"{x['title']} ({x['on']}/{len(x['items'])})", f"ad:new:{x['id']}")] for x in d["groups"]]
            return await self.say(chat, "\n".join(lines), rows + [[_b("⬅️ חזרה", "ad:back")]])
        items = g["items"]
        pages = max(1, -(-len(items) // self.NEW_PAGE))
        p = min(max(int(page or 0), 0), pages - 1)
        chunk = items[p * self.NEW_PAGE:(p + 1) * self.NEW_PAGE]
        lines = [g["title"], g["sub"], ""]
        for it in chunk:
            lines.append(f"{'✅' if it['state'] == 'on' else '⬜'} {it['name']}" + (" 📱" if it["native"] else ""))
            if it["off_reason"] and it["state"] != "on":
                lines.append(f"   ⚠️ כבוי בכוונה: {it['off_reason']}")
        rows = [[_b(f"{'✅' if it['state'] == 'on' else '⬜'} {it['name'][:34]}", f"ad:newt:{gid}:{p}:{it['key']}")] for it in chunk]
        nav = []
        if p > 0:
            nav.append(_b("◀️", f"ad:new:{gid}:{p - 1}"))
        if pages > 1:
            nav.append(_b(f"{p + 1}/{pages}", f"ad:new:{gid}:{p}"))
        if p < pages - 1:
            nav.append(_b("▶️", f"ad:new:{gid}:{p + 1}"))
        if nav:
            rows.append(nav)
        rows.append([_b("✅ הפעל הכל", f"ad:newa:{gid}:1"), _b("⬜ כבה הכל", f"ad:newa:{gid}:0")])
        rows.append([_b("⬅️ לקבוצות", "ad:new")])
        await self.say(chat, "\n".join(lines)[:4000], rows)

    async def a_newt(self, uid, chat, arg):
        from .registry import RegistryError
        gid, page, key = (arg.split(":", 2) + ["", "", ""])[:3]
        reg = self._reg()
        if not reg.has(key):
            return "לא נמצא"
        want = "off" if reg.get(key)["state"] == "on" else "on"
        try:
            reg.set_many([key], want, uid, with_deps=True, force=True)
        except RegistryError as e:
            return str(e)[:190]
        await self.a_new(uid, chat, f"{gid}:{page}")
        return "הופעל" if want == "on" else "כובה"

    async def a_newa(self, uid, chat, arg):
        from . import newdefaults
        from .registry import RegistryError
        gid, _, v = arg.partition(":")
        g = next((x for x in newdefaults.GROUPS if x[0] == gid), None)
        if not g:
            return "לא נמצא"
        reg = self._reg()
        keys = [k for k in g[3] if reg.has(k) and (v != "1" or k not in newdefaults.KEEP_OFF)]
        try:
            r = reg.set_many(keys, "on" if v == "1" else "off", uid, with_deps=True, force=True)
        except RegistryError as e:
            return str(e)[:190]
        await self.a_new(uid, chat, gid)
        return f"שונו {len(r.get('changes', []))}"

    async def a_srcm(self, uid, chat, arg):
        cid, _, v = arg.partition(":")
        r = await self.hub.sources.set_movies(uid, int(cid), v == "1")
        await self.a_srcg(uid, chat, cid)
        return r["text"][:190]

    async def a_srcu(self, uid, chat, arg):
        cid, _, v = arg.partition(":")
        from .sources import SourcesError
        try:
            r = await self.hub.sources.set_music(uid, int(cid), v == "1")
        except SourcesError as e:
            return str(e)[:190]
        await self.a_srcg(uid, chat, cid)
        return r["text"][:190]

    async def a_gpick(self, uid, chat, arg):
        gl = await self.hub.tguser.list_groups(24)
        if not gl:
            await self.say(chat, "לא נמצאו קבוצות בחשבון שלך.", [BACK])
            return
        rows = [[_b(("📣 " if g["channel"] else "👥 ") + (g["title"][:34] or str(g["id"])), f"ad:gsync:{g['id']}")] for g in gl]
        await self.say(chat, "בחר קבוצה לסריקה מלאה (מההודעה הראשונה עד היום):", rows + [BACK])

    async def a_gsync(self, uid, chat, arg):
        job = self.hub.jobs.start_sync(uid, arg)
        if job.card and job.active:
            await self.hub.jobs.bump(job)
            return "הסריקה כבר רצה: הכרטיס שלה למטה"
        return "התחיל: ההתקדמות בכרטיס למטה (מתעדכן כל 3 שניות)"

    async def a_gstats(self, uid, chat, arg):
        cid = int(arg)
        g = tgstore.group(self.hub.db, cid)
        if not g:
            return "הקבוצה לא נמצאה"
        top = tgstore.top_senders(self.hub.db, cid)
        lines = [f"📊 {g['title'] or cid}", f"סה״כ הודעות: {g['total']:,}",
                 "הכותבים הפעילים ביותר:"] + [f"  {i}. {t['name'] or t['sender_id']}: {t['n']:,}" for i, t in enumerate(top, 1)]
        music = cid in self.hub.music.music_groups()
        if music:
            lines.append("🎵 קבוצת שירים: שירים חדשים בה נכנסים לספרייה אחרי כל סריקה.")
        await self.say(chat, "\n".join(lines),
                       [[_b("🔄 סריקה עכשיו", f"ad:gsync:{cid}"),
                         _b("🎵 ייבוא שירים" if not music else "🎵 ייבוא שירים חדשים", f"ad:gmusic:{cid}")],
                        [_b("📤 ייצוא JSON", f"ad:gexp:json:{cid}"), _b("📤 ייצוא CSV (אקסל)", f"ad:gexp:csv:{cid}")],
                        [_b("🗑 מחיקת הנתונים של הקבוצה", f"ad:gdel:{cid}")], [_b("⬅️ לקבוצות", "ad:groups")]])

    async def a_gmusic(self, uid, chat, arg):
        job = self.hub.jobs.start_music_import(uid, int(arg))
        if job.card and job.active:
            await self.hub.jobs.bump(job)
        return "מייבא: ההתקדמות בכרטיס למטה"

    async def a_gexp(self, uid, chat, arg):
        fmt, cid = arg.split(":", 1)
        name, data = tgstore.export(self.hub.db, int(cid), fmt)
        await self.hub.tg.send_document_bytes(chat, name, data, "ייצוא היסטוריית הקבוצה")
        return "נשלח"

    async def a_gdel(self, uid, chat, arg):
        n = tgstore.forget(self.hub.db, int(arg))
        await self.say(chat, f"🗑 נמחקו {n:,} הודעות של הקבוצה מהמאגר.", [[_b("⬅️ לקבוצות", "ad:groups")]])
