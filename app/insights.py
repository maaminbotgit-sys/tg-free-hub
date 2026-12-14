"""Smart admin dashboard: numbers + plain-Hebrew findings ("insights") about the health of the whole system."""
import shutil
import time

from . import conversations
from .ai.presets import hint_problem
from .ai.smart import MODE_HE
from .tguser import store as tgstore
from .version import APP_VERSION

SEV = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
ICON = {"bad": "🔴", "warn": "🟡", "info": "ℹ️", "ok": "✅"}


def _ago(ts: float) -> str:
    if not ts:
        return "אף פעם"
    d = time.time() - ts
    if d < 90:
        return "לפני רגע"
    if d < 5400:
        return f"לפני {int(d // 60)} דקות"
    if d < 172800:
        return f"לפני {int(d // 3600)} שעות"
    return f"לפני {int(d // 86400)} ימים"


def dashboard(hub) -> dict:
    db, router = hub.db, hub.router
    provs = router.list_providers()
    now = time.time()
    keys = [k for p in provs for k in p["keys"]]
    usable = [k for k in keys if k["enabled"] and not k["cooldown"]]
    today_calls = sum(p["today"]["calls"] for p in provs)
    today_tokens = sum(p["today"]["tokens"] for p in provs)
    today_cost = round(sum(p["today"]["cost"] for p in provs), 4)
    files = db.one("SELECT COUNT(*) c, COALESCE(SUM(size),0) s FROM files")
    groups = tgstore.groups(db)
    mv = hub.movies.stats()
    stats = {
        "version": APP_VERSION, "plugins_version": hub.selfdev.active_label(),
        "movies": mv["movies"], "series": mv["series"], "posters": mv["with_poster"], "tmdb": mv["tmdb"],
        "mode": router.mode(), "mode_he": MODE_HE[router.mode()],
        "providers": len(provs), "keys": len(keys), "usable_keys": len(usable),
        "today": {"calls": today_calls, "tokens": today_tokens, "cost": today_cost},
        "files": files["c"], "files_bytes": files["s"],
        "conversations": conversations.count(db), "chat_users": len(conversations.users(db, 500)),
        "groups": len(groups), "group_messages": sum(g["total"] for g in groups),
        "jobs_active": sum(1 for j in hub.jobs.items.values() if j.status in ("queued", "running")),
        "plugins": hub.plugins.registry.plugins,
        "last_backup": _ago(float(db.meta_get("last_backup", "0") or 0)),
    }
    ins: list[dict] = []

    def add(level, text):
        ins.append({"level": level, "icon": ICON[level], "text": text})

    if not provs or not keys:
        add("bad", "אין מפתחות AI. הוסף אחד בלשונית 'מודלים' או עם /addkey, ובלעדיו העוזר לא יענה.")
    elif not usable:
        add("bad", "כל מפתחות ה-AI מושבתים או בהמתנה. בדוק את 'מודלים' (ייתכן שהמכסה נגמרה או שמפתח לא תקף).")
    elif len(usable) == 1:
        add("warn", "יש רק מפתח AI פעיל אחד. הוסף עוד מפתח או ספק כדי שיהיה גיבוי כשהמכסה תיגמר.")
    for p in provs:
        if p["breaker"] > 0:
            add("warn", f"הספק {p['name']} הושבת זמנית (נכשל כמה פעמים ברצף). ינסה שוב בעוד {p['breaker']} שניות.")
        if p["daily_limit"] and p["today"]["tokens"] >= 0.8 * p["daily_limit"]:
            pct = int(100 * p["today"]["tokens"] / p["daily_limit"])
            add("warn", f"הספק {p['name']} ניצל {pct}% מהמגבלה היומית שהגדרת.")
        for k in p["keys"]:
            if k["cooldown"] > 20 * 3600:
                why = hint_problem(p["name"], k["hint"].split("…")[0]) if "…" in k["hint"] else ""
                add("bad", f"מפתח {k['hint']} של {p['name']} נדחה על ידי הספק (לא תקף). החלף אותו: /addkey {p['name']} מפתח_חדש, "
                           f"ומחק את הישן ב-🧠 מודלים." + (f" {why}" if why else ""))
    for e in hub.router.model_events(now - 2 * 86400):
        if e.get("reason") != "שינוי ידני":
            add("info", f"המודל של {e['provider']} הוחלף לבד: {e['old']} → {e['new']} ({e['reason']}).")
    if mv["titles"] and not mv["tmdb"]:
        add("info", "לקטלוג הסרטים אין פוסטרים ותקצירים. מפתח TMDB חינמי: /settmdb המפתח")
    if mv["sources"] and not hub.tguser.configured() and hub.db.one("SELECT 1 FROM movie_sources WHERE src='grp' LIMIT 1"):
        add("warn", "יש סרטים מקבוצות, אבל אין חיבור לחשבון הטלגרם שלך, ולכן אי אפשר לשלוח אותם. שלח /login.")
    if not hub.s.admin_ids:
        add("bad", "לא הוגדר ADMIN_IDS, אין אף מנהל.")
    last = float(db.meta_get("last_backup", "0") or 0)
    if db.dirty and (not last or now - last > 24 * 3600):
        add("warn", "לא בוצע גיבוי ביממה האחרונה למרות שיש שינויים. שלח /backup.")
    recent_plugin_errors = [t for t in hub.plugins.errors if now - t < 3600]
    if recent_plugin_errors:
        add("warn", f"היו {len(recent_plugin_errors)} שגיאות בתוספים בשעה האחרונה. /check או /versions.")
    try:
        free = shutil.disk_usage(hub.s.work_dir or ".").free
        if free < 500 * 2**20:
            add("warn", f"נשאר מעט מקום פנוי בדיסק ({free // 2**20}MB). הורדות גדולות עלולות להיכשל.")
    except OSError:
        pass
    tgu = hub.tguser
    if hub.s.tg_sync_groups and not tgu.configured():
        add("warn", "הוגדרו קבוצות לסנכרון אבל אין חיבור לחשבון הטלגרם שלך (סשן / API).")
    for g in groups:
        if not g["complete"]:
            add("info", f"הסריקה של הקבוצה '{g['title']}' לא הסתיימה. הרץ סנכרון כדי להשלים.")
    if hub.s.allow_public:
        add("info", "הבוט פתוח לכולם (ALLOW_PUBLIC=true). מכסות ה-AI שלך נצרכות גם על ידי אחרים.")
    if not any(i["level"] in ("bad", "warn") for i in ins):
        add("ok", "הכול תקין: אין בעיות שזוהו.")
    ins.sort(key=lambda i: SEV[i["level"]])
    return {"stats": stats, "insights": ins}


def render_text(d: dict) -> str:
    s = d["stats"]
    lines = [
        f"📊 סקירה כללית (גרסה {s['version']} · תוספים {s['plugins_version']})", "",
        f"🧠 ניתוב: {s['mode_he']} · ספקים: {s['providers']} · מפתחות פעילים: {s['usable_keys']}/{s['keys']}",
        f"📈 היום: {s['today']['calls']} קריאות · {s['today']['tokens']:,} טוקנים · ${s['today']['cost']}",
        f"📂 קבצים בספרייה: {s['files']:,} · 💬 הודעות שמורות: {s['conversations']:,} ({s['chat_users']} משתמשים)",
        f"👥 קבוצות שנסרקו: {s['groups']} ({s['group_messages']:,} הודעות) · 🛠 משימות פעילות: {s['jobs_active']}",
        f"🎬 סרטים: {s['movies']:,} · סדרות: {s['series']:,} · עם פוסטר: {s['posters']:,}",
        f"🧩 תוספים: {', '.join(s['plugins']) or 'אין'} · 💾 גיבוי אחרון: {s['last_backup']}", "",
        "🔍 מה שזיהיתי:",
    ]
    lines += [f"{i['icon']} {i['text']}" for i in d["insights"]]
    return "\n".join(lines)
