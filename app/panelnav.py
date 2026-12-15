"""panel_prev_next (2.29.0): "⬅️ הקודם" and "הבא ➡️" under every panel of the bot.

A panel is a message with a menu: at least two buttons that the bot answers (callback buttons). Every message keeps
its own history of screens, like the back and forward of a browser:

  * a new panel (sendMessage / sendPhoto) starts a history with one screen
  * an edit that shows a different menu (other buttons) is a new screen; the screens after the current one are dropped
  * an edit with the same buttons (a switch that changed its mark, a progress line) updates the current screen
  * "⬅️ הקודם" / "הבא ➡️" show the screen that was there before / after, exactly as it was (text, buttons, picture).
    Nothing is run again, so going back never repeats an action (a delete, a download, a payment). The buttons of an
    old screen work as usual and are checked by the server as always.

Everything happens in TG.call (app/telegram.py), so every panel of every part of the bot gets it with no change in
the menus themselves. The history is kept in memory (the last 3000 panels, 20 screens each): after a restart the
buttons say there is no earlier screen.
"""
from __future__ import annotations

import collections
import copy
import time

from . import features

KEY = "panel_prev_next"
PREV, NEXT = "nv:p", "nv:n"
ROW = [{"text": "⬅️ הקודם", "callback_data": PREV}, {"text": "הבא ➡️", "callback_data": NEXT}]
MAX_MSGS = 3000
MAX_DEPTH = 20
TEXT_EDITS = {"editMessageText"}
CAPTION_EDITS = {"editMessageCaption"}


def _rows(markup) -> list:
    if not isinstance(markup, dict) or not isinstance(markup.get("inline_keyboard"), list):
        return []
    return [r for r in markup["inline_keyboard"] if isinstance(r, list)]


def is_nav(b) -> bool:
    return isinstance(b, dict) and str(b.get("callback_data", "")).startswith("nv:")


def strip(markup):
    """The markup without our row (what the screen itself is)."""
    if not _rows(markup):
        return markup
    rows = [[b for b in r if not is_nav(b)] for r in _rows(markup)]
    return {**markup, "inline_keyboard": [r for r in rows if r]}


def callbacks(markup) -> tuple:
    return tuple(str(b.get("callback_data")) for r in _rows(strip(markup)) for b in r
                 if isinstance(b, dict) and b.get("callback_data") is not None)


def is_panel(markup) -> bool:
    return len(callbacks(markup)) >= 2


def decorate(markup):
    """Our row at the bottom of a panel (once)."""
    if not is_panel(markup):
        return markup
    base = strip(markup)
    return {**base, "inline_keyboard": [*base["inline_keyboard"], [dict(b) for b in ROW]]}


class PanelNav:
    def __init__(self):
        self.hist: collections.OrderedDict = collections.OrderedDict()   # (chat, message_id) -> {"s": [screens], "i": pos}
        self.moving: set = set()

    @staticmethod
    def enabled() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------ before a call: our row
    def before(self, method: str, params: dict) -> dict:
        if not self.enabled() or "reply_markup" not in params:
            return params
        if method not in ("sendMessage", "sendPhoto", "editMessageText", "editMessageCaption", "editMessageReplyMarkup", "editMessageMedia"):
            return params
        mk = params["reply_markup"]
        if not is_panel(mk):
            return params
        return {**params, "reply_markup": decorate(mk)}

    # ------------------------------------------------------------ after a call: the history
    def _key(self, params: dict, result) -> tuple | None:
        chat = params.get("chat_id")
        mid = params.get("message_id")
        if isinstance(result, dict):
            mid = mid or result.get("message_id")
            chat = chat if chat is not None else (result.get("chat") or {}).get("id")
        if chat is None or not mid or params.get("inline_message_id"):
            return None
        try:
            return (int(chat), int(mid))
        except (TypeError, ValueError):
            return (str(chat), int(mid))

    @staticmethod
    def _photo(result) -> str:
        ph = (result or {}).get("photo") if isinstance(result, dict) else None
        return ph[-1].get("file_id", "") if isinstance(ph, list) and ph else ""

    def _put(self, key, entry) -> None:
        self.hist[key] = entry
        self.hist.move_to_end(key)
        while len(self.hist) > MAX_MSGS:
            self.hist.popitem(last=False)

    def after(self, method: str, params: dict, result) -> None:
        if not self.enabled():
            return
        key = self._key(params, result)
        if key is None:
            return
        mk = params.get("reply_markup")
        entry = self.hist.get(key)
        if key in self.moving:                               # our own move: the position is already set
            return
        if method in ("sendMessage", "sendPhoto"):
            if not is_panel(mk):
                return
            scr = {"kind": "photo" if method == "sendPhoto" else "text", "mk": strip(copy.deepcopy(mk)), "at": time.time(),
                   "text": params.get("caption" if method == "sendPhoto" else "text", ""), "pm": params.get("parse_mode"),
                   "ent": params.get("caption_entities" if method == "sendPhoto" else "entities"),
                   "lp": params.get("link_preview_options"), "dwp": params.get("disable_web_page_preview"),
                   "photo": self._photo(result) or (params.get("photo") if isinstance(params.get("photo"), str) else "")}
            self._put(key, {"s": [scr], "i": 0})
            return
        if entry is None:
            if method in TEXT_EDITS | CAPTION_EDITS and is_panel(mk):     # a panel from before the restart: start here
                kind = "text" if method in TEXT_EDITS else "caption"
                self._put(key, {"s": [self._screen(kind, method, params, result, None)], "i": 0})
            return
        cur = entry["s"][entry["i"]]
        if "reply_markup" in params and not _rows(mk):       # the buttons were taken away: no longer a panel
            self.hist.pop(key, None)
            return
        if method == "editMessageReplyMarkup":
            cur["mk"] = strip(copy.deepcopy(mk))
            return
        if method not in TEXT_EDITS | CAPTION_EDITS | {"editMessageMedia"}:
            return
        if method == "editMessageMedia" and cur["kind"] == "text":
            self.hist.pop(key, None)
            return
        if "reply_markup" not in params:                     # an edit without buttons removes them
            self.hist.pop(key, None)
            return
        scr = self._screen(cur["kind"], method, params, result, cur)
        if callbacks(scr["mk"]) == callbacks(cur["mk"]):
            entry["s"][entry["i"]] = scr                     # the same menu, updated
        else:
            del entry["s"][entry["i"] + 1:]
            entry["s"].append(scr)
            if len(entry["s"]) > MAX_DEPTH:
                entry["s"] = entry["s"][-MAX_DEPTH:]
            entry["i"] = len(entry["s"]) - 1
        self._put(key, entry)

    def _screen(self, kind, method, params, result, cur) -> dict:
        photo = (cur or {}).get("photo", "")
        if method == "editMessageMedia":
            media = params.get("media") or {}
            photo = self._photo(result) or (media.get("media") if media.get("type") == "photo" and isinstance(media.get("media"), str) else "")
            if media.get("type") != "photo" or not photo:
                kind = "unknown"
            text, pm, ent = media.get("caption", ""), media.get("parse_mode"), media.get("caption_entities")
        elif method in CAPTION_EDITS:
            text, pm, ent = params.get("caption", ""), params.get("parse_mode"), params.get("caption_entities")
            kind = "photo" if kind == "photo" or (cur and cur.get("photo")) else "caption"
        else:
            text, pm, ent = params.get("text", ""), params.get("parse_mode"), params.get("entities")
        return {"kind": kind, "text": text, "pm": pm, "ent": ent, "mk": strip(copy.deepcopy(params.get("reply_markup"))),
                "lp": params.get("link_preview_options"), "dwp": params.get("disable_web_page_preview"), "photo": photo, "at": time.time()}

    # ------------------------------------------------------------ the two buttons
    def where(self, chat, mid) -> tuple[int, int]:
        e = self.hist.get(self._key({"chat_id": chat, "message_id": mid}, None) or ())
        return (e["i"], len(e["s"])) if e else (0, 0)

    async def press(self, tg, chat, mid, step: int) -> str:
        """-> the text for the small notice of the press ("" = nothing to say)."""
        key = self._key({"chat_id": chat, "message_id": mid}, None)
        e = self.hist.get(key) if key else None
        if not e or len(e["s"]) < 2:
            return "אין מסך קודם בתפריט הזה" if step < 0 else "אין מסך הבא בתפריט הזה"
        j = e["i"] + step
        if j < 0:
            return "זה המסך הראשון"
        if j >= len(e["s"]):
            return "זה המסך האחרון"
        scr = e["s"][j]
        if scr["kind"] == "unknown":
            return "את המסך הזה אי אפשר להציג שוב"
        p: dict = {"chat_id": key[0], "message_id": key[1], "reply_markup": scr["mk"]}
        if scr["kind"] == "text":
            method = "editMessageText"
            p["text"] = scr["text"] or " "
            for k, name in (("pm", "parse_mode"), ("ent", "entities"), ("lp", "link_preview_options"), ("dwp", "disable_web_page_preview")):
                if scr.get(k) is not None:
                    p[name] = scr[k]
        elif scr["kind"] == "photo" and scr.get("photo") and scr["photo"] != e["s"][e["i"]].get("photo"):
            method = "editMessageMedia"
            media = {"type": "photo", "media": scr["photo"], "caption": scr["text"] or ""}
            if scr.get("pm"):
                media["parse_mode"] = scr["pm"]
            if scr.get("ent"):
                media["caption_entities"] = scr["ent"]
            p["media"] = media
        else:
            method = "editMessageCaption"
            p["caption"] = scr["text"] or ""
            if scr.get("pm"):
                p["parse_mode"] = scr["pm"]
            if scr.get("ent"):
                p["caption_entities"] = scr["ent"]
        self.moving.add(key)
        try:
            await tg.call(method, **p)
        except Exception as ex:  # noqa: BLE001 - TGError and network errors
            if "not modified" not in str(getattr(ex, "description", ex)):
                return "לא הצלחתי להציג את המסך"
        finally:
            self.moving.discard(key)
        e["i"] = j
        return ""
