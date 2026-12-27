"""2.51.4 group_roles: one screen with what every group is (main storage, private group, adult group, genre group,
storage channel), and a way to take a role off a group or give it another one.

The roles are set as before (the same questions and checks: the private group may have only you and the bot, the
adult group gets its topics, a genre group its genres); this screen only reaches them from one place. The groups shown
are the ones that have a role and the ones the bot is an admin of (as /botlinks found them). One group has one role for
the storage: the adult group is never also a genre group (2.51.4).
"""
from __future__ import annotations

import json
import logging

from . import features
from .telegram import TGError

log = logging.getLogger("hub.roles")

NAMES = {"v": "📦 המחסן הראשי", "o": "🔒 הקבוצה הפרטית", "a": "🔞 קבוצת המבוגרים", "m": "🎭 קבוצת ז'אנרים",
         "c": "📢 ערוץ המחסן"}


class GroupRoles:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db

    # ------------------------------------------------------------------ who is what
    def roles(self) -> dict[int, dict]:
        """chat_id -> {"title", "roles": [v, o, a, m, c]}."""
        out: dict[int, dict] = {}

        def put(cid, title, role):
            if not cid:
                return
            g = out.setdefault(int(cid), {"title": title or "", "roles": []})
            g["title"] = g["title"] or title or ""
            if role and role not in g["roles"]:
                g["roles"].append(role)
        v = getattr(self.hub, "vault", None)
        if v is not None and v.ready():
            put(v.chat_id(), (v.info() or {}).get("title", "") if hasattr(v, "info") else "", "v")
        posts = getattr(self.hub, "vault_posts", None)
        if posts is not None:
            og = posts.owner_group()
            if og.get("chat_id"):
                put(og["chat_id"], og.get("title", ""), "o")
            for m in posts.mirrors():
                put(m["chat_id"], m.get("title", ""), "m")
            st = posts.store_channel()
            if st:
                put(st.get("id"), st.get("title", ""), "c")
        ad = getattr(self.hub, "adult", None)
        av = ad.vault() if ad is not None else None
        if av:
            put(av["chat_id"], av.get("title", ""), "a")
        if self.db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='bot_links'"):
            for r in self.db.q("SELECT chat_id, title FROM bot_links WHERE role='admin'"):
                put(int(r["chat_id"]), r["title"], "")
        return out

    def adult_ok(self, uid: int) -> bool:
        crew = getattr(self.hub, "crew", None)
        return bool(crew is not None and crew.adult_ok(uid))

    # ------------------------------------------------------------------ screens
    def screen(self, uid: int) -> tuple[str, dict]:
        gs = self.roles()
        show_adult = self.adult_ok(uid)
        lines = ["🗂 התפקיד של כל קבוצה", ""]
        for role in ("v", "o", "a", "m", "c"):
            if role == "a" and not show_adult:
                continue
            names = [g["title"] or str(cid) for cid, g in gs.items() if role in g["roles"]]
            lines.append(f"{NAMES[role]}: " + (", ".join(names) if names else "—"))
        both = [g["title"] or str(cid) for cid, g in gs.items() if "a" in g["roles"] and "m" in g["roles"]]
        if both and show_adult:
            lines += ["", f"⚠️ «{both[0]}» מוגדרת גם כקבוצת המבוגרים וגם כקבוצת ז'אנרים. בפועל היא רק קבוצת המבוגרים: "
                          "אפשר לבטל בה את הז'אנרים כאן."]
        tr = getattr(self.hub, "trusted", None)
        if tr is not None and tr.line():
            lines += ["", tr.line()]
        lines += ["", "בוחרים קבוצה כדי לבטל לה תפקיד או לתת לה תפקיד אחר:"]
        kb = []
        for cid, g in sorted(gs.items(), key=lambda kv: (not kv[1]["roles"], kv[1]["title"])):
            roles = [r for r in g["roles"] if r != "a" or show_adult]
            icon = "".join(NAMES[r].split()[0] for r in roles) or "▫️"
            if tr is not None and tr.trusted(cid):
                icon = "🛡" + icon
            kb.append([{"text": f"{icon} {(g['title'] or str(cid))[:40]}", "callback_data": f"gr:g:{cid}"}])
        if not kb:
            lines.append("לא מצאתי קבוצות. ‎/botlinks מוצא את הקבוצות שהבוט מנהל בהן.")
        return "\n".join(lines), {"inline_keyboard": kb[:40]}

    def group_screen(self, uid: int, cid: int) -> tuple[str, dict]:
        g = self.roles().get(int(cid)) or {"title": str(cid), "roles": []}
        show_adult = self.adult_ok(uid)
        roles = [r for r in g["roles"] if r != "a" or show_adult]
        lines = [f"⚙️ {g['title'] or cid}", "", "עכשיו: " + (", ".join(NAMES[r] for r in roles) if roles else "בלי תפקיד"), ""]
        tr = getattr(self.hub, "trusted", None)
        if tr is not None and tr.trusted(cid):
            lines.insert(3, "🛡 קבוצה בטוחה: מה שהיא אומרת על קובץ הוא מה שהוא, גם לתאומים שלו בקבוצות אחרות.")
        kb = []
        if "m" in g["roles"]:
            kb.append([{"text": "🎭 לבחור ז'אנרים", "callback_data": f"gr:mg:{cid}"},
                       {"text": "✖️ לבטל ז'אנרים", "callback_data": f"gr:un:m:{cid}"}])
        elif "a" not in g["roles"] and "v" not in g["roles"]:
            kb.append([{"text": "🎭 לעשות קבוצת ז'אנרים", "callback_data": f"gr:set:m:{cid}"}])
        if "o" in g["roles"]:
            kb.append([{"text": "✖️ לבטל קבוצה פרטית", "callback_data": f"gr:un:o:{cid}"}])
        elif not {"v", "a"} & set(g["roles"]):
            kb.append([{"text": "🔒 לעשות קבוצה פרטית", "callback_data": f"gr:set:o:{cid}"}])
        if show_adult:
            if "a" in g["roles"]:
                kb.append([{"text": "✖️ לבטל קבוצת מבוגרים", "callback_data": f"gr:un:a:{cid}"}])
            elif not {"v", "o"} & set(g["roles"]):
                kb.append([{"text": "🔞 לעשות קבוצת מבוגרים", "callback_data": f"gr:set:a:{cid}"}])
        if "v" not in g["roles"] and not {"a", "o"} & set(g["roles"]):
            kb.append([{"text": "📦 לעשות מחסן ראשי (מחליף את הנוכחי)", "callback_data": f"gr:set:v:{cid}"}])
        if "v" in g["roles"]:
            lines.append("📦 זה המחסן הראשי. כדי להחליף אותו, בוחרים קבוצה אחרת ולוחצים שם \"📦 לעשות מחסן ראשי\".")
        kb.append([{"text": "⬅️ לכל הקבוצות", "callback_data": "gr:all"}])
        return "\n".join(lines), {"inline_keyboard": kb}

    async def show(self, uid: int, chat: int, edit: int | None = None, cid: int = 0) -> None:
        tg = self.hub.tg
        text, kb = self.group_screen(uid, cid) if cid else self.screen(uid)
        if edit:
            try:
                await tg.call("editMessageText", chat_id=chat, message_id=edit, text=text, reply_markup=kb)
                return
            except TGError:
                pass
        await tg.send_message(chat, text, reply_markup=kb)

    # ------------------------------------------------------------------ taps
    async def callback(self, uid: int, chat: int, data: str, cb_id: str, mid: int | None) -> None:
        tg = self.hub.tg
        if not self.hub.is_admin(uid):
            return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט.")
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        posts = self.hub.vault_posts
        if act == "all":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await self.show(uid, chat, mid)
        cid = int(p[-1]) if p[-1].lstrip("-").isdigit() else 0
        title = (self.roles().get(cid) or {}).get("title") or "קבוצה"
        if act == "g":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await self.show(uid, chat, mid, cid)
        if act == "mg":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await posts.mirror_screen(chat, cid)
        role = p[2] if len(p) > 3 else ""
        if act == "un":
            if role == "m":
                await posts._role_callback(uid, chat, ["vr", "x", str(cid)], cb_id, mid)
            elif role == "o":
                if not self.hub.restrict.is_owner(uid):
                    return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
                from .vault_posts import OWNER_META
                self.db.meta_set(OWNER_META, "{}")
                await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔒 הקבוצה הפרטית בוטלה")
            elif role == "a":
                if not self.adult_ok(uid):
                    return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
                self.hub.adult.clear_vault()
                await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="🔞 קבוצת המבוגרים בוטלה")
            else:
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await self.show(uid, chat, mid, cid)
        if act == "set":
            if role == "m":
                posts.offers[cid] = title
                return await posts._role_callback(uid, chat, ["vr", "m", str(cid)], cb_id, mid)
            if role == "o":
                posts.offers[cid] = title
                await posts._role_callback(uid, chat, ["vr", "o", str(cid)], cb_id, mid)
                return await self.show(uid, chat, None, cid)
            if role == "a":
                if not self.adult_ok(uid):
                    return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק הבעלים.")
                ui = getattr(getattr(self.hub, "bot_ref", None), "adult_ui", None)
                if ui is None:
                    return await tg.call("answerCallbackQuery", callback_query_id=cb_id)
                ui.pending_vault[cid] = {"title": title, "type": "supergroup"}
                await tg.call("answerCallbackQuery", callback_query_id=cb_id)
                return await tg.send_message(chat, f"📼 האם «{title}» הוא המחסן שלי? תוכן מבוגרים יישלח לכאן",
                                             reply_markup={"inline_keyboard": [[{"text": "✅ כן, זה המחסן שלי", "callback_data": f"adl:vy:{cid}"},
                                                                                {"text": "❌ לא", "callback_data": f"adl:vn:{cid}"}]]})
            if role == "v":
                v = self.hub.vault
                v.offers[cid] = title
                await tg.call("answerCallbackQuery", callback_query_id=cb_id)
                return await tg.send_message(chat, f"📦 להפוך את «{title}» לקבוצת המחסן הראשית? היא תחליף את המחסן של עכשיו.",
                                             reply_markup={"inline_keyboard": [[{"text": "✅ כן, זו קבוצת המחסן", "callback_data": f"vt:yes:{cid}"},
                                                                                {"text": "❌ לא", "callback_data": f"vt:no:{cid}"}]]})
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)


def dumps(x) -> str:
    return json.dumps(x, ensure_ascii=False)


__all__ = ["GroupRoles", "NAMES", "features"]
