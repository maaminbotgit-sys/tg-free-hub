"""errors_he (2.31.0): a technical error never reaches the user in English.

`friendly(text)` turns what a tool printed (yt-dlp, ffmpeg, Telegram, Python) into one clear Hebrew sentence. The raw
text is kept for the admin: in the server log and in the short list `recent()` (shown in "⚙️ רץ עכשיו").
`is_hebrew(text)` tells whether a message is already fine to show as it is.
"""
from __future__ import annotations

import logging
import re
import time
from collections import deque

log = logging.getLogger("errors")

# (pattern, Hebrew). The first match wins, so the specific ones come first.
RULES: list[tuple[re.Pattern, str]] = [(re.compile(p, re.I), he) for p, he in [
    (r"\[DRM\]|drm protected|is DRM", "הקישור מוגן בהגנת העתקה (DRM), ואי אפשר להוריד ממנו ישירות."),
    (r"sign in to confirm (you|your age)|confirm you.?re not a bot|not a bot", "יוטיוב ביקשה לוודא שאנחנו לא בוט. נסו שוב מאוחר יותר."),
    (r"age.?restrict|inappropriate for some users", "הסרטון מוגבל לגיל, ואי אפשר להוריד אותו בלי חשבון."),
    (r"private video|this video is private|is private", "הסרטון פרטי, ואין אליו גישה."),
    (r"video unavailable|has been removed|no longer available|been terminated|removed by the uploader",
     "הסרטון לא זמין יותר (נמחק או הוסר)."),
    (r"not available in your country|geo.?restrict|blocked it in your country", "התוכן לא זמין במדינה של השרת."),
    (r"members.?only|join this channel", "הסרטון זמין רק למנויים של הערוץ."),
    (r"premieres in|live event will begin|is upcoming", "השידור עוד לא התחיל."),
    (r"is live|live stream", "זה שידור חי. אפשר להוריד אותו רק אחרי שהוא מסתיים."),
    (r"unsupported url|no suitable (extractor|InfoExtractor)", "האתר הזה לא נתמך להורדה."),
    (r"requested format is not available|no video formats", "האיכות שנבחרה לא קיימת בקישור הזה. נסו איכות אחרת."),
    (r"file is larger than max-filesize|max-filesize|exceeds", "הקובץ גדול מהמגבלה שהוגדרה בשרת."),
    (r"http error 429|too many requests", "האתר מגביל כרגע את מספר הבקשות. נסו שוב בעוד כמה דקות."),
    (r"http error 403|forbidden", "האתר חסם את ההורדה (שגיאה 403)."),
    (r"http error 404|not found", "הקישור לא נמצא (שגיאה 404)."),
    (r"http error 5\d\d", "האתר לא עונה כרגע (שגיאת שרת). נסו שוב מאוחר יותר."),
    (r"timed? ?out|timeout", "הזמן נגמר לפני שהאתר ענה. נסו שוב."),
    (r"name or service not known|getaddrinfo|temporary failure in name resolution|could not resolve",
     "לא הצלחתי להגיע לאתר (בעיית רשת)."),
    (r"connection (reset|refused|aborted)|network is unreachable|remote end closed", "החיבור לאתר נותק. נסו שוב."),
    (r"no space left|disk full", "אין מספיק מקום פנוי בשרת."),
    (r"cannot allocate memory|out of memory|memoryerror", "אין מספיק זיכרון פנוי בשרת כרגע."),
    (r"yt.?dlp.*not installed|no module named .?yt_dlp", "רכיב ההורדה (yt-dlp) לא מותקן בשרת."),
    (r"ffmpeg.*not (found|installed)|ffprobe.*not found", "רכיב עיבוד הווידאו (ffmpeg) לא מותקן בשרת."),
    (r"invalid data found|moov atom not found|corrupt", "הקובץ פגום ואי אפשר לעבד אותו."),
    (r"flood|retry after|floodwait", "טלגרם ביקשה להאט. ננסה שוב אוטומטית."),
    (r"bot was blocked by the user", "הבוט חסום אצל המשתמש."),
    (r"chat not found", "הצ'אט לא נמצא. צריך לשלוח /start לבוט."),
    (r"file is too big|request entity too large|too large", "הקובץ גדול מדי לשליחה."),
    (r"message is not modified", ""),
]]
GENERIC = "משהו השתבש בפעולה. הפרטים נשמרו אצל המנהל."
HEB = re.compile(r"[\u0590-\u05FF]")
LATIN = re.compile(r"[A-Za-z]{3,}")
_recent: deque = deque(maxlen=200)


def is_hebrew(text: str) -> bool:
    """A message a user can read: mostly Hebrew, and no technical words like 'failed', 'Error', 'Traceback'."""
    t = text or ""
    if not HEB.search(t):
        return False
    tech = re.search(r"traceback|exception|error:|failed:|\bERROR\b|python|errno|\.py\b", t, re.I)
    return not tech


def friendly(text: str, where: str = "") -> str:
    """Hebrew for the user. The raw text goes to the log and to the admin's list."""
    raw = str(text or "").strip()
    if not raw:
        return GENERIC
    if is_hebrew(raw):
        return raw
    note(raw, where)
    for pat, he in RULES:
        if pat.search(raw):
            return he or GENERIC
    # Hebrew text with an English tail ("❌ X נכשל: python failed: ...") keeps its Hebrew start
    head = re.split(r"(?:[:|]\s*)?(?:python|yt[-_]dlp|ffmpeg|ffprobe)\S* failed|traceback|error:", raw, maxsplit=1, flags=re.I)[0]
    if HEB.search(head):
        return head.rstrip(" :|-") + "."
    return GENERIC


def note(raw: str, where: str = "") -> None:
    log.warning("user-facing error (%s): %s", where or "-", raw[:500])
    _recent.append({"t": time.time(), "where": where, "text": raw[:500]})


def recent(n: int = 20) -> list[dict]:
    return list(_recent)[-n:][::-1]
