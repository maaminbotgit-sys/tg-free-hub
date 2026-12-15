"""Wave 6 B, in the bot: one look for every message and button (applied in TG.call, so every screen gets it).

bot_message_style  a message of several lines gets its first line (the title) in bold. Plain text only: a message
                   that already has a parse mode or entities is left as it is.
bot_button_icons   an inline button without a symbol gets one by its first word (ביטול -> ✖️, חזרה -> ↩️ …).
"""
from __future__ import annotations

import html
import re
import unicodedata

from . import features

ICONS = [("ביטול", "✖️"), ("בטל", "✖️"), ("סגירה", "✖️"), ("סגור", "✖️"), ("חזרה", "↩️"), ("הבא", "⏭"), ("הקודם", "⏮"),
         ("מחיקה", "🗑"), ("מחק", "🗑"), ("שמירה", "💾"), ("שמור", "💾"), ("אישור", "✅"), ("כן", "✅"), ("לא", "❌"),
         ("רענון", "🔄"), ("רענן", "🔄"), ("עזרה", "❓"), ("הגדרות", "⚙️"), ("חיפוש", "🔎"), ("הורדה", "⬇️"), ("הורד", "⬇️"),
         ("שליחה", "📤"), ("שלח", "📤"), ("פתיחה", "📂"), ("פתח", "📂"), ("עוד", "➕"), ("בית", "🏠"), ("ניהול", "🛠"),
         ("סרטים", "🎬"), ("מוזיקה", "🎵"), ("שירים", "🎵"), ("רשימה", "📋"), ("מידע", "ℹ️"), ("התחלה", "▶️"), ("התחל", "▶️"),
         ("עצור", "⏹"), ("המשך", "▶️"), ("דלג", "⏭"), ("נסה שוב", "🔄")]
WORD_END = re.compile(r"[\s.,:!?()\-]|$")
URL = re.compile(r"https?://|t\.me/", re.I)


def has_symbol(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    c = t[0]
    return not (c.isalnum() or unicodedata.category(c).startswith("L"))


def icon_for(text: str) -> str:
    t = text.strip()
    for word, ic in ICONS:
        if t.startswith(word) and WORD_END.match(t[len(word):]):
            return ic
    return ""


def style_buttons(markup):
    if not isinstance(markup, dict) or not isinstance(markup.get("inline_keyboard"), list):
        return markup
    rows = []
    for row in markup["inline_keyboard"]:
        out = []
        for b in row if isinstance(row, list) else []:
            if isinstance(b, dict) and isinstance(b.get("text"), str) and not has_symbol(b["text"]):
                ic = icon_for(b["text"])
                if ic:
                    b = {**b, "text": f"{ic} {b['text']}"}
            out.append(b)
        rows.append(out)
    return {**markup, "inline_keyboard": rows}


def style_text(text: str) -> str | None:
    """-> HTML with the first line in bold, or None when the message should stay as it is."""
    lines = text.split("\n")
    first = lines[0].strip()
    if len(lines) < 2 or not first or len(first) > 90 or URL.search(first):
        return None
    body = "<b>" + html.escape(lines[0], quote=False) + "</b>\n" + html.escape("\n".join(lines[1:]), quote=False)
    return body if len(body) <= 4096 else None


def apply(method: str, params: dict) -> dict:
    try:
        if method in ("sendMessage", "editMessageText") and features.on("bot_message_style") \
                and isinstance(params.get("text"), str) and not params.get("parse_mode") and not params.get("entities"):
            t = style_text(params["text"])
            if t:
                params = {**params, "text": t, "parse_mode": "HTML"}
        if "reply_markup" in params and features.on("bot_button_icons"):
            params = {**params, "reply_markup": style_buttons(params["reply_markup"])}
    except Exception:  # noqa: BLE001 - the look never blocks a message
        return params
    return params
