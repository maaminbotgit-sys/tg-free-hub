"""Environment doctor: `python -m app.doctor`  (or /doctor in the bot). Tells you in Hebrew what works,
what is missing, and exactly how to fix it."""
import asyncio
import importlib
import os
import shutil
import sys

from .config import Settings, load_settings
from .db import DB

OK, WARN, BAD = "✅", "🟡", "🔴"


def _lib(name: str) -> bool:
    try:
        importlib.import_module(name)
        return True
    except ImportError:
        return False


def static_checks(s: Settings) -> list[tuple[str, str, str]]:
    """(icon, what, how-to-fix) - everything that needs no network."""
    out: list[tuple[str, str, str]] = []
    add = lambda icon, what, fix="": out.append((icon, what, fix))  # noqa: E731

    add(OK if sys.version_info >= (3, 10) else BAD, f"פייתון {sys.version.split()[0]}", "נדרש 3.10 ומעלה")
    add(OK if s.bot_token else BAD, "BOT_TOKEN" + (" מוגדר" if s.bot_token else " חסר"), "קבל מ-@BotFather והגדר כמשתנה סביבה")
    add(OK if s.admin_ids else BAD, "ADMIN_IDS" + (f" מוגדר ({len(s.admin_ids)})" if s.admin_ids else " חסר"),
        "המזהה המספרי שלך מ-@userinfobot")
    add(OK if s.secret_key != "dev-secret-change-me" and len(s.secret_key) >= 16 else BAD,
        "SECRET_KEY" + (" תקין" if s.secret_key != "dev-secret-change-me" else " עדיין ברירת המחדל"),
        "מחרוזת אקראית ארוכה (30+ תווים). שמור אותה, בלעדיה גיבויים לא ייפענחו")
    if s.public_url:
        add(OK, f"מצב Webhook: {s.public_url}", "")
        add(OK if s.public_url.startswith("https://") else BAD, "הכתובת הציבורית ב-HTTPS", "טלגרם דורשת https")
    else:
        add(WARN, "אין PUBLIC_URL: הבוט ירוץ ב-Polling (בלי Mini App)", "ב-Railway: Settings > Networking > Generate Domain")

    for lib, why, need in (("httpx", "תקשורת עם טלגרם וה-AI", True), ("cryptography", "הצפנת מפתחות", True),
                           ("PIL", "יצירת סרטונים (Pillow)", False), ("yt_dlp", "הורדה מאתרים", False),
                           ("edge_tts", "קריינות בסרטונים", False), ("telethon", "שליפת היסטוריית קבוצות", False),
                           ("pyrogram", "העלאת קבצים עד 2GB", False), ("fastapi", "Mini App ו-API", False)):
        ok = _lib(lib)
        add(OK if ok else (BAD if need else WARN), f"{lib}: {why}" + ("" if ok else " (לא מותקן)"),
            "" if ok else f"pip install {'pillow' if lib == 'PIL' else lib.replace('_', '-')}")
    for b in ("ffmpeg", "ffprobe"):
        add(OK if shutil.which(b) else WARN, b + ("" if shutil.which(b) else " חסר (נדרש לסרטונים והורדות)"),
            "" if shutil.which(b) else "Termux: pkg install ffmpeg | Docker: כבר כלול")
    try:
        from .media.video import _font
        _font(20)
        add(OK, "פונט עברי לסרטונים נמצא")
    except Exception:  # noqa: BLE001
        add(WARN, "לא נמצא פונט עברי לסרטונים", "הגדר FONT_PATH לקובץ TTF שתומך בעברית")

    try:
        db = DB(s.db_path)
        db.x("INSERT INTO meta(k,v) VALUES('doctor','1') ON CONFLICT(k) DO UPDATE SET v='1'", mark_dirty=False)
        add(OK, f"מסד נתונים נפתח וניתן לכתיבה ({s.db_path})", "")
        persistent = not s.db_path.startswith(("data/", "/tmp"))
        add(OK if persistent else WARN,
            "הנתונים נשמרים בנתיב קבוע" if persistent else "הנתונים בדיסק זמני: ייעלמו בפריסה מחדש בשרת בענן",
            "" if persistent else "Railway: הוסף Volume (נתיב /data) או סמוך על /backup. Termux: אין בעיה")
        keys = db.one("SELECT COUNT(*) c FROM api_keys WHERE enabled=1")["c"]
        add(OK if keys else WARN, f"מפתחות AI פעילים: {keys}", "" if keys else "/addkey gemini המפתח")
    except Exception as e:  # noqa: BLE001
        add(BAD, f"בעיה במסד הנתונים: {e}", "בדוק DATABASE_PATH והרשאות כתיבה")
    if s.phone_enabled or s.phone_fake:
        if s.phone_fake:
            add(WARN, "שליטה בטלפון במצב מדומה (PHONE_FAKE): מסך מדומה לניסוי, לא מכשיר אמיתי", "הסר PHONE_FAKE כדי לשלוט במכשיר אמיתי")
        else:
            adb = shutil.which(s.adb_path)
            add(OK if adb else BAD, "adb " + ("נמצא" if adb else "לא מותקן"),
                "" if adb else "Termux: pkg install android-tools | מחשב: Android platform-tools")
            add(OK if s.phone_serial else WARN, "PHONE_SERIAL " + (f"= {s.phone_serial}" if s.phone_serial else "לא מוגדר (ייבחר המכשיר היחיד המחובר)"),
                "" if s.phone_serial else "adb devices ואז PHONE_SERIAL=כתובת:פורט")
        add(OK if s.admin_ids else BAD, "שליטה בטלפון זמינה רק למנהלים", "הגדר ADMIN_IDS")
    else:
        add(OK, "שליטה בטלפון כבויה (ברירת מחדל, בטוח)")
    if s.tg_api_id and s.tg_api_hash:
        add(OK, "TG_API_ID ו-TG_API_HASH מוגדרים")
    else:
        add(WARN, "אין TG_API_ID/TG_API_HASH (נדרש להעלאת קבצים גדולים ולשליפת היסטוריית קבוצות)", "my.telegram.org")
    has_session = bool(s.tg_user_session)
    if not has_session:
        try:
            has_session = bool(DB(s.db_path).meta_get("tg_user_session_enc"))
        except Exception:  # noqa: BLE001
            pass
    add(OK if has_session else WARN, "סשן חשבון טלגרם" + (" קיים" if has_session else " לא הוגדר (רק לשליפת היסטוריית קבוצות)"),
        "" if has_session else "שלח לבוט /login")
    return out


async def online_checks(s: Settings, tg=None) -> list[tuple[str, str, str]]:
    out = []
    if not s.bot_token:
        return out
    import httpx
    from .telegram import TG, TGError
    own = tg is None
    client = httpx.AsyncClient() if own else None
    tg = tg or TG(s.bot_token, client)
    try:
        me = await tg.call("getMe")
        out.append((OK, f"הטוקן תקין: @{me.get('username')}", ""))
        wh = await tg.call("getWebhookInfo")
        if s.public_url:
            want = s.public_url + s.webhook_path
            out.append((OK if wh.get("url") == want else WARN,
                        "Webhook רשום נכון" if wh.get("url") == want else "ה-Webhook לא מצביע על השרת הזה",
                        "" if wh.get("url") == want else "הפעל את השרת מחדש. ודא שאין עוד מופע (Termux?) עם אותו טוקן"))
            if wh.get("last_error_message"):
                out.append((WARN, f"שגיאה אחרונה מטלגרם: {wh['last_error_message'][:80]}", ""))
        elif wh.get("url"):
            out.append((WARN, "יש Webhook רשום אבל הבוט הזה ב-Polling", "ירוץ הסרת Webhook אוטומטית בעת ההפעלה"))
    except TGError as e:
        out.append((BAD, f"טלגרם דחתה: {e.description}", "בדוק את BOT_TOKEN"))
    except Exception as e:  # noqa: BLE001
        out.append((BAD, f"אין חיבור לטלגרם: {type(e).__name__}", "בדוק אינטרנט"))
    finally:
        if own and client:
            await client.aclose()
    return out


def render(checks: list[tuple[str, str, str]]) -> str:
    lines = ["🩺 בדיקת תקינות\n"]
    for icon, what, fix in checks:
        lines.append(f"{icon} {what}" + (f"\n     ↳ {fix}" if fix and icon != OK else ""))
    bad = sum(1 for c in checks if c[0] == BAD)
    warn = sum(1 for c in checks if c[0] == WARN)
    lines.append(f"\nסיכום: {bad} בעיות חמורות, {warn} אזהרות." + (" הכול מוכן ✅" if not bad else " תקן את האדומים קודם."))
    return "\n".join(lines)


async def run_doctor(s: Settings, tg=None, online: bool = True) -> str:
    checks = static_checks(s)
    if online:
        checks += await online_checks(s, tg)
    return render(checks)


if __name__ == "__main__":
    print(asyncio.run(run_doctor(load_settings())))
