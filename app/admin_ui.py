"""Admin screens inside the bot. Every button label is Hebrew. Callback data is `ad:<action>[:<arg>]`."""
import time

from . import conversations, features, insights
from .ai.smart import MODE_HE, MODES, TIER_HE
from .tguser import store as tgstore
from .telegram import TGError
from .tguser.manager import TgUserError
from .jobs import JobError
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
        [("👥 קבוצות טלגרם", "ad:groups"), ("📦 ערוצי המחסן", "ad:stores")],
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
        [("🧩 תכונות ורעיונות", "ad:feat")]]),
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
            st, songs = hub.movies.stats(), hub.music.stats()["songs"]
            lines.append(f"🎬 {st['movies']:,} סרטים · {st['series']:,} סדרות · 🎵 {songs:,} שירים")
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
        except (JobError, MovieError) as e:
            await self.say(chat, f"❌ {e}", [BACK])
            return "לא בוצע"

    # ------------------------------------------------------------------ feature switches
    PAGE = 8

    async def a_feat(self, uid, chat, arg):
        """Every idea is a switch. Topics -> list -> one idea with on / off / cancel."""
        flags = self.hub.features
        c = flags.counts()
        rows, cur = [], []
        for cid, (title, _e) in features.CATS.items():
            ids = [f.id for f in features.CATALOG.values() if f.cat == cid]
            on = sum(1 for i in ids if flags.state(i) == "on")
            cur.append(_b(f"{title} ({on}/{len(ids)})", f"ad:fc:{cid}:0"))
            if len(cur) == 2:
                rows.append(cur)
                cur = []
        if cur:
            rows.append(cur)
        await self.say(chat, f"🧩 תכונות ורעיונות\n{len(features.CATALOG)} רעיונות, כל אחד עם מתג.\n"
                             f"✅ {c['on']} פעילים · ⬜ {c['off']} כבויים · 🚫 {c['cancelled']} מבוטלים\n"
                             "⚡ = כבר נבנה. השאר רשומים, והמתג שלהם ישפיע ברגע שייבנו (ראה IDEAS_HE.md).",
                       rows + [BACK])

    async def a_fc(self, uid, chat, arg):
        cid, _, page = arg.partition(":")
        if cid not in features.CATS:
            return await self.a_feat(uid, chat, "")
        flags = self.hub.features
        items = [f for f in features.CATALOG.values() if f.cat == cid]
        n = max(0, min(int(page) if page.isdigit() else 0, (len(items) - 1) // self.PAGE))
        part = items[n * self.PAGE:(n + 1) * self.PAGE]
        rows = [[_b(f"{features.STATE_ICON[flags.state(f.id)]} {'⚡' if f.live else ''}{'🛠' if f.fixed else ''}{f.name}"[:60],
                    f"ad:fd:{f.id}")] for f in part]
        nav = []
        if n > 0:
            nav.append(_b("◀️", f"ad:fc:{cid}:{n - 1}"))
        if (n + 1) * self.PAGE < len(items):
            nav.append(_b("▶️", f"ad:fc:{cid}:{n + 1}"))
        await self.say(chat, f"{features.CATS[cid][0]}\nעמוד {n + 1} מתוך {(len(items) - 1) // self.PAGE + 1}. לחצו על רעיון.",
                       rows + ([nav] if nav else []) + [[_b("⬅️ לנושאים", "ad:feat")]])

    async def a_fd(self, uid, chat, arg):
        fid = arg
        if fid not in features.CATALOG:
            return await self.a_feat(uid, chat, "")
        f, flags = features.CATALOG[fid], self.hub.features
        st = flags.state(fid)
        lines = [f"{features.STATE_ICON[st]} {f.name}", f"מצב: {features.STATE_HE[st]}"
                 + (" · נבנה ⚡" if f.live else " · מתוכנן" if not f.fixed else " · תוקן בקוד 🛠"), "", f.desc, "", "איך בונים: " + f.how]
        cfg = features.CFG_DEFAULTS.get(fid)
        if cfg:
            lines += ["", "הגדרות: " + ", ".join(f"{k}={flags.cfg(fid, k)}" for k in cfg),
                      f"לשינוי: /feat {fid} <שם> <ערך>"]
        rows = [[_b("✅ הפעל", f"ad:fs:{fid}:on"), _b("⬜ כבה", f"ad:fs:{fid}:off")],
                [_b("🚫 בטל", f"ad:fs:{fid}:cancelled"), _b("↩️ ברירת מחדל", f"ad:fs:{fid}:reset")],
                [_b("⬅️ לרשימה", f"ad:fc:{f.cat}:0")]]
        await self.say(chat, "\n".join(lines), rows)

    async def a_fs(self, uid, chat, arg):
        fid, _, state = arg.partition(":")
        if fid not in features.CATALOG:
            return "לא נמצא"
        flags = self.hub.features
        flags.reset(fid) if state == "reset" else flags.set_state(fid, state)
        await self.a_fd(uid, chat, fid)
        return features.STATE_HE[flags.state(fid)]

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
                self.hub.features.set_state(fid, alias[arg])
            elif arg == "reset":
                self.hub.features.reset(fid)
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
        st = mv.stats()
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
        await self.bot.send_backup(chat)
        return "נשלח"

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
        await self.say(chat, "\n".join(lines), rows + [BACK])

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
