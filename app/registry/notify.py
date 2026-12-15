"""Telegram messages of the user-control extensions (no FastAPI here: the bot uses them too)."""


async def announce_request(hub, rid: int) -> None:
    """A new access request: every admin gets it with approve / refuse buttons (bot: uca:<id>:<y|a|n>)."""
    r = hub.db.one("SELECT * FROM access_requests WHERE id=?", (rid,))
    if not r:
        return
    name = hub.core.reg.get(r["feature_key"])["name"] if hub.core.reg.has(r["feature_key"]) else r["feature_key"]
    text = (f"🙋 בקשת שליטה מהמשתמש {r['user_id']}\nתכונה: {name}" + (f"\nהערה: {r['note']}" if r["note"] else "")
            + "\nלאשר לו להסתיר אותה (או גם לסדר)?")
    try:
        await hub.notify_admins(text, [[{"text": "👁 אשר הסתרה", "callback_data": f"uca:{rid}:y"},
                                        {"text": "🎛 אשר סידור", "callback_data": f"uca:{rid}:a"}],
                                       [{"text": "✋ דחה", "callback_data": f"uca:{rid}:n"}]])
    except Exception:  # noqa: BLE001
        pass


async def tell_decision(hub, r: dict) -> None:
    from .. import wave3
    if wave3.muted(hub.db, r["user_id"]):           # bot_dnd: the user asked for quiet
        return
    name = hub.core.reg.get(r["feature_key"])["name"] if hub.core.reg.has(r["feature_key"]) else r["feature_key"]
    text = (f"✅ המנהל אישר: עכשיו אפשר להתאים את \"{name}\" ב/my או ב\"ההתאמה שלי\"." if r["status"] == "approved"
            else f"המנהל לא אישר את הבקשה לשלוט ב\"{name}\".")
    try:
        await hub.tg.send_message(r["user_id"], text)
    except Exception:  # noqa: BLE001 - the user never opened the bot: nothing to tell
        pass
