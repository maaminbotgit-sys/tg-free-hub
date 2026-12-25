"""2.40.0 vault_speed: one speed for scans and for sending to the storage targets: 🐢 / ⚡ / 🚀.

  🐢 safe     what 2.39.0 did: one runner for every target, one file a message, 2 groups scanned at once.
  ⚡ fast     (the default) a runner for every target at the same time, batches of up to 100 copies in one call (also
              into topics), 4 groups scanned at once. Nothing more is asked of the account than in 🐢.
  🚀 max      everything of ⚡, and the SEPARATE scanning account (/setscansession, never the personal one) forwards
              files from the source groups straight into the storage group in batches of up to 100, starting at a
              medium pace and going up by itself while Telegram stays quiet; 6 groups scanned at once, big groups split
              into ranges, the export mode (takeout) when it is allowed. No 300-a-day ceiling (its own, much higher one).

The brake (always on): a FloodWait slows down (the governor). PEER_FLOOD or a restriction on an account stops every
bulk transfer at once, the speed drops to 🐢, and 📣 and the admins are told. 🚀 stays off for 24 hours after that.
Callbacks sp:... (admins only). /speed in the bot.
"""
from __future__ import annotations

import json
import logging
import time

from . import features

log = logging.getLogger("speed")

KEY = "vault_speed"
META = "speed:preset"
HALT_META = "speed:halt_until"
RAMP_META = "speed:ramp"
PRESETS = {"slow": ("🐢", "בטוח"), "fast": ("⚡", "מהיר"), "max": ("🚀", "מקסימום")}
ORDER = ["slow", "fast", "max"]
RESTRICT_HOURS = 24
SCAN_PAR = {"slow": 2, "fast": 4, "max": 6}
FAST_BATCH = 30                 # 2.44.0: the scanning account's batch at ⚡ (🚀 goes up to 100)
FAST_PAUSE = 30.0


def is_restricted(exc: BaseException) -> bool:
    """Telegram's sign that an account is limited for spam (not a FloodWait)."""
    name = type(exc).__name__
    text = str(exc).upper()
    return ("PeerFlood" in name or "UserRestricted" in name or "PEER_FLOOD" in text or "USER_RESTRICTED" in text
            or "USER_BANNED_IN_CHANNEL" in text)


class Speed:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        gov = getattr(hub, "governor", None)
        if gov is not None:
            gov.on_restricted = self.restricted          # the governor sees every request of both accounts

    # ------------------------------------------------------------------ the setting
    def preset(self) -> str:
        if not features.on(KEY):
            return "slow"
        p = self.db.meta_get(META, "") or str(features.cfg(KEY, "preset", "fast") or "fast")
        if p == "max" and self.halted():
            return "fast"
        return p if p in PRESETS else "fast"

    def set_preset(self, p: str) -> str:
        if p not in PRESETS:
            raise ValueError(p)
        self.db.meta_set(META, p)
        if p != "max":
            self.db.meta_set(RAMP_META, "")
        return p

    def label(self, p: str | None = None) -> str:
        p = p or self.preset()
        e, n = PRESETS.get(p, PRESETS["fast"])
        return f"{e} {n}"

    def halted(self) -> bool:
        try:
            return time.time() < float(self.db.meta_get(HALT_META, "0") or 0)
        except ValueError:
            return False

    def halt_left_h(self) -> int:
        try:
            return max(0, int((float(self.db.meta_get(HALT_META, "0") or 0) - time.time()) // 3600) + 1)
        except ValueError:
            return 0

    # ------------------------------------------------------------------ what each speed allows
    def parallel_targets(self) -> bool:
        return self.preset() != "slow"

    def batch_copy(self) -> bool:
        return self.preset() != "slow"

    def scan_parallel(self, default: int = 4) -> int:
        return SCAN_PAR.get(self.preset(), default)

    def split_ranges(self) -> int:
        """Big groups (full scans) are read in this many ranges at once (1 = no split)."""
        return {"slow": 1, "fast": 2, "max": 4}[self.preset()]

    TAKEOUT_META = "scan:takeout"

    def takeout_on(self) -> bool:
        """The choice in 🔍 סריקה מלאה (off by default: Telegram may ask to approve a data export first)."""
        return self.db.meta_get(self.TAKEOUT_META, "0") == "1"

    def takeout_ok(self) -> bool:
        if not (features.on("scan_takeout") and self.takeout_on()):
            return False
        try:
            return float(self.db.meta_get("takeout:delay_until", "0") or 0) < time.time()
        except ValueError:
            return True

    def bulk_forward_ok(self) -> bool:
        """2.44.0: the scanning account forwards straight into the storage at ⚡ too (at 🐢 never)."""
        if self.preset() not in ("fast", "max") or self.halted():
            return False
        if self.preset() == "fast" and not features.on("scan_direct_fast"):
            return False
        g2 = getattr(self.hub, "g2", None)
        return bool(g2 is not None and features.on("scan_account") and g2.scan_user.configured())

    # ------------------------------------------------------------------ the 🚀 ramp (batch size and the pause between batches)
    def ramp(self) -> dict:
        try:
            r = json.loads(self.db.meta_get(RAMP_META, "") or "{}")
        except ValueError:
            r = {}
        out = {"batch": int(r.get("batch", 20)), "pause": float(r.get("pause", 20.0)), "ok": int(r.get("ok", 0))}
        if self.preset() == "fast":                               # 2.44.0: ⚡ - smaller batches, longer pauses
            out["batch"] = min(out["batch"], FAST_BATCH)
            out["pause"] = max(out["pause"], FAST_PAUSE)
        return out

    def ramp_ok(self) -> dict:
        r = self.ramp()
        r["ok"] += 1
        if r["ok"] % 3 == 0:                                     # three quiet batches: a bigger batch, a shorter pause
            r["batch"] = min(100, r["batch"] + 20)
            r["pause"] = max(6.0, r["pause"] * 0.8)
        self.db.meta_set(RAMP_META, json.dumps(r))
        return r

    def ramp_flood(self, seconds: int = 0) -> dict:
        r = self.ramp()
        r["batch"] = max(10, r["batch"] // 2)
        r["pause"] = min(300.0, max(r["pause"] * 2, float(seconds or 0)))
        r["ok"] = 0
        self.db.meta_set(RAMP_META, json.dumps(r))
        return r

    def max_per_day(self) -> int:
        return int(features.cfg(KEY, "max_per_day", 20000) or 20000)

    # ------------------------------------------------------------------ the brake
    async def restricted(self, where: str = "") -> None:
        """PEER_FLOOD / a restriction: every bulk transfer stops, the speed drops to 🐢, 📣 and the admins are told."""
        first = not self.halted()
        self.db.meta_set(HALT_META, str(time.time() + RESTRICT_HOURS * 3600))
        self.db.meta_set(META, "slow")
        self.db.meta_set(RAMP_META, "")
        if not first:
            return
        text = (f"⛔️ טלגרם הגבילה את החשבון ({where or 'שליחה'}): סימן של הגבלת ספאם (PEER_FLOOD).\n"
                f"כל ההעברות בכמויות נעצרו, והמהירות ירדה ל-🐢 בטוח. 🚀 לא יחזור לפני {RESTRICT_HOURS} שעות.")
        log.warning("account restricted (%s): speed -> slow", where)
        v = getattr(self.hub, "vault", None)
        try:
            if v is not None and v.ready():
                await v.news(text)
            await self.hub.notify_admins(text)
        except Exception as e:  # noqa: BLE001
            log.info("restricted note: %s", e)

    # ------------------------------------------------------------------ the screen (/speed and the storage banner)
    def screen(self) -> tuple[str, dict]:
        p = self.preset()
        lines = ["⚡ מהירות הסריקות וההעברות למחסנים", "",
                 f"עכשיו: {self.label(p)}", "",
                 "🐢 בטוח: כמו ב-2.39.0, יעד אחד בכל פעם וקובץ אחד בכל הודעה.",
                 "⚡ מהיר: כל המחסנים במקביל, חבילות של עד 100 קבצים בקריאה אחת. לא מבקש מהחשבון יותר מ-🐢.",
                 "🚀 מקסימום: גם העברה בחבילות מחשבון הסריקה הנפרד (לא מהחשבון האישי), בקצב שעולה לבד כל עוד "
                 "טלגרם שקטה. עלול להוביל להגבלה של חשבון הסריקה."]
        if self.halted():
            lines += ["", f"⛔️ טלגרם הגבילה חשבון לאחרונה: 🚀 חסום עוד כ-{self.halt_left_h()} שעות."]
        g2 = getattr(self.hub, "g2", None)
        if not (g2 is not None and features.on("scan_account") and g2.scan_user.configured()):
            lines += ["", "ל-🚀 צריך חשבון סריקה נפרד: /setscansession"]
        rows = [[{"text": ("• " if p == k else "") + f"{PRESETS[k][0]} {PRESETS[k][1]}", "callback_data": f"sp:set:{k}"}
                 for k in ORDER]]
        return "\n".join(lines), {"inline_keyboard": rows}

    async def show(self, chat: int, edit: int | None = None) -> None:
        text, kb = self.screen()
        tg = self.hub.tg
        if edit:
            try:
                await tg.call("editMessageText", chat_id=chat, message_id=edit, text=text, reply_markup=kb)
                return
            except Exception:  # noqa: BLE001
                pass
        await tg.send_message(chat, text, reply_markup=kb)

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None = None) -> None:
        tg = self.hub.tg
        if not self.hub.is_admin(uid):
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט יכולים לשנות מהירות.")
            return
        p = data.split(":")
        if len(p) >= 2 and p[1] == "show":                         # from the storage banner: the screen in private
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="שלחתי לך את מסך המהירות בפרטי")
            await self.show(uid)
            return
        if len(p) >= 3 and p[1] == "set" and p[2] in PRESETS:
            if p[2] == "max" and self.halted():
                await tg.call("answerCallbackQuery", callback_query_id=cb_id, show_alert=True,
                              text=f"🚀 חסום עוד כ-{self.halt_left_h()} שעות, כי טלגרם הגבילה חשבון לאחרונה.")
                return
            self.set_preset(p[2])
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"המהירות: {self.label(p[2])}")
            await self.show(chat, edit=msg_id)
            v = getattr(self.hub, "vault", None)
            if v is not None and v.ready():                        # the banner shows the speed: brought up to date
                try:
                    await v.control_message()
                except Exception:  # noqa: BLE001
                    pass
            return
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)
