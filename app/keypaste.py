"""2.36.0 key_paste: an admin pastes an AI key alone in a message, with no command.

  gsk_…, AIza…, csk-…, sk-or-…, sk-ant-…, hf_…, xai-…   added at once to the ready provider of that prefix
  cfut_… / cfat_… (Cloudflare)                            needs the Account ID too. It comes in a separate message,
                                                          before or after the token (32 hex characters), or in the same
                                                          message ("ACCOUNT_ID TOKEN" / "ACCOUNT_ID:TOKEN").
The message with the key is deleted right away. Half of a Cloudflare pair waits 15 minutes.
"""
from __future__ import annotations

import re
import time

from .ai.presets import PRESETS, detect_preset, key_problem
from .telegram import TGError

CF_TOKEN = re.compile(r"^cf(?:ut|at)_[A-Za-z0-9]{30,}$")
ACCOUNT = re.compile(r"^[0-9a-fA-F]{32}$")
KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-.]{19,}$")
WAIT = 15 * 60


class KeyPaste:
    def __init__(self, bot):
        self.bot = bot
        self.half: dict[int, dict] = {}            # uid -> {"token": ..., "account": ..., "at": ...}

    # ------------------------------------------------------------------ what a message is
    @staticmethod
    def _parts(text: str) -> list[str]:
        return [p for p in re.split(r"[\s:]+", (text or "").strip()) if p]

    def wants(self, uid: int, text: str) -> bool:
        """True when the message is a key (or a Cloudflare Account ID that completes / starts a pair)."""
        parts = self._parts(text)
        if not parts or len(parts) > 2 or (text or "").startswith("/"):
            return False
        if len(parts) == 2:
            return any(CF_TOKEN.match(p) for p in parts) and any(ACCOUNT.match(p) for p in parts)
        t = parts[0]
        if CF_TOKEN.match(t):
            return True
        if ACCOUNT.match(t):
            h = self.half.get(uid)
            # completes a token sent before, or starts a pair (only when the bot waits for nothing else)
            return bool(h and time.time() - h["at"] < WAIT and h.get("token")) or uid not in self.bot.pending
        return bool(KEY.match(t) and detect_preset(t) and not PRESETS[detect_preset(t)].get("needs_account"))

    # ------------------------------------------------------------------ handling
    async def handle(self, uid: int, chat: int, text: str, msg_id: int) -> None:
        parts = self._parts(text)
        secret = any(CF_TOKEN.match(p) for p in parts) or any(KEY.match(p) and detect_preset(p) for p in parts)
        if secret:                                          # the key never stays in the chat
            try:
                await self.bot.tg.call("deleteMessage", chat_id=chat, message_id=msg_id)
            except TGError:
                pass
        if len(parts) == 1 and not CF_TOKEN.match(parts[0]) and not ACCOUNT.match(parts[0]):
            return await self._add(chat, detect_preset(parts[0]), parts[0])
        h = self.half.get(uid)
        if not h or time.time() - h["at"] > WAIT:
            h = self.half[uid] = {"token": "", "account": "", "at": time.time()}
        for p in parts:
            if CF_TOKEN.match(p):
                h["token"] = p
            elif ACCOUNT.match(p):
                h["account"] = p.lower()
        h["at"] = time.time()
        if h["token"] and h["account"]:
            self.half.pop(uid, None)
            return await self._add(chat, "cloudflare", f"{h['account']}:{h['token']}")
        if h["token"]:
            return await self.bot._send(chat, "☁️ קיבלתי את המפתח של Cloudflare (ההודעה נמחקה).\n"
                                              "עכשיו שלחו בהודעה נפרדת את ה-Account ID (32 תווים, בלוח של Cloudflare "
                                              "בצד ימין למטה, או בכתובת: dash.cloudflare.com/<Account ID>).")
        return await self.bot._send(chat, "☁️ קיבלתי את ה-Account ID של Cloudflare.\nעכשיו שלחו את המפתח (מתחיל ב-cfut_).")

    async def _add(self, chat: int, preset: str | None, key: str) -> None:
        if not preset:
            return await self.bot._send(chat, "לא זיהיתי לאיזה ספק המפתח שייך. הוספה: /addkey ספק מפתח")
        router = self.bot.hub.router
        try:
            row = self.bot.hub.db.one("SELECT id FROM providers WHERE name=?", (preset,))
            if row:
                router.add_key(row["id"], key)
            else:
                router.add_from_preset(preset, key)
        except ValueError as e:
            msg = str(e)
            if "already exists" in msg:
                return await self.bot._send(chat, f"ℹ️ המפתח הזה כבר שמור אצל {PRESETS[preset]['title']}.")
            return await self.bot._send(chat, f"❌ {msg}")
        warn = key_problem(preset, key)
        await self.bot._send(chat, f"✅ המפתח נוסף ל-{PRESETS[preset]['title']} (ההודעה עם המפתח נמחקה מהצ'אט)."
                             + (f"\n⚠️ {warn}" if warn else "") + f"\nבדיקה: /testai {preset}")
