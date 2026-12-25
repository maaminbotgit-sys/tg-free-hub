"""2.40.4 requests_banner: every movie request in ONE banner, in the admin's private chat with the bot.

A new request: the old banner is deleted and the banner is sent again with everything that is open, so it rings
(an edit doesn't ring) and there is always just one. The same title asked by several people is one line ("×3").
✅ / ❌ on a line close it for everyone who asked (the ones who asked are told when it's ✅); a request that the catalog
fulfils by itself drops out at the next update (an edit, no ring). 10 lines a page.
"""
from __future__ import annotations

import html
import logging
import time

from . import features
from .telegram import TGError

log = logging.getLogger("requests.banner")

KEY = "requests_banner"
PAGE = 10
META = "reqbanner:"                   # + admin id -> the banner's message id


def norm(q: str) -> str:
    return " ".join(str(q or "").lower().split())


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


class RequestsBanner:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db

    @staticmethod
    def on() -> bool:
        return features.on(KEY)

    # ------------------------------------------------------------------ what is open
    def groups(self) -> list[dict]:
        """Open requests, one line per title: {id (the newest), query, n, users, ts}, newest first."""
        try:
            rows = self.db.q("SELECT * FROM movie_requests WHERE status='open' ORDER BY ts DESC")
        except Exception:  # noqa: BLE001 - no table yet
            return []
        out: dict[str, dict] = {}
        for r in rows:
            k = norm(r["query"])
            g = out.get(k)
            if g is None:
                g = out[k] = {"id": r["id"], "query": r["query"], "n": 0, "users": [], "ts": r["ts"], "key": k}
            g["n"] += 1
            if r["user_id"] not in g["users"]:
                g["users"].append(r["user_id"])
        return list(out.values())

    def _name(self, uid: int) -> str:
        cm = getattr(self.hub, "community", None)
        try:
            return cm.display(uid) if cm is not None else str(uid)
        except Exception:  # noqa: BLE001
            return str(uid)

    def render(self, page: int = 0) -> tuple[str, dict]:
        gs = self.groups()
        if not gs:
            return "🙋 בקשות סרטים\n\nאין בקשות פתוחות ✨", {"inline_keyboard": []}
        pages = max(1, (len(gs) + PAGE - 1) // PAGE)
        page = max(0, min(page, pages - 1))
        part = gs[page * PAGE:(page + 1) * PAGE]
        lines = [f"🙋 <b>בקשות סרטים</b> · {len(gs)} פתוחות"]
        for i, g in enumerate(part, page * PAGE + 1):
            who = ", ".join(esc(self._name(u)) for u in g["users"][:3]) + (f" ועוד {len(g['users']) - 3}" if len(g["users"]) > 3 else "")
            when = time.strftime("%d/%m %H:%M", time.localtime(g["ts"]))
            lines.append(f"{i}. <b>{esc(g['query'])}</b>" + (f" ×{g['n']}" if g["n"] > 1 else "") + f" · {who} · {when}")
        rows = []
        for i, g in enumerate(part, page * PAGE + 1):
            rows.append([{"text": f"✅ {i}. {g['query'][:22]}", "callback_data": f"rq:ok:{g['id']}:{page}"},
                         {"text": "❌", "callback_data": f"rq:no:{g['id']}:{page}"}])
        nav = []
        if page > 0:
            nav.append({"text": "➡️ הקודם", "callback_data": f"rq:p:{page - 1}"})
        if page < pages - 1:
            nav.append({"text": "הבא ⬅️", "callback_data": f"rq:p:{page + 1}"})
        if nav:
            rows.append(nav)
        if pages > 1:
            lines.append(f"\nעמוד {page + 1} מתוך {pages}")
        return "\n".join(lines), {"inline_keyboard": rows}

    # ------------------------------------------------------------------ sending
    def admins(self) -> list[int]:
        return sorted(self.hub.s.admin_ids)

    async def post(self) -> None:
        """A new request: the banner again, as a new message (it rings), the old one deleted."""
        text, kb = self.render(0)
        for a in self.admins():
            old = int(self.db.meta_get(META + str(a), "0") or 0)
            try:
                m = await self.hub.tg.send_message(a, text, parse_mode="HTML", reply_markup=kb)
            except Exception as e:  # noqa: BLE001
                log.info("requests banner to %s: %s", a, e)
                continue
            self.db.meta_set(META + str(a), str(int((m or {}).get("message_id") or 0)))
            if old:
                try:
                    await self.hub.tg.call("deleteMessage", chat_id=a, message_id=old)
                except TGError:
                    pass

    async def refresh(self, page: int = 0) -> None:
        """Something closed: the same banner is edited (no ring)."""
        text, kb = self.render(page)
        for a in self.admins():
            mid = int(self.db.meta_get(META + str(a), "0") or 0)
            if not mid:
                continue
            try:
                await self.hub.tg.call("editMessageText", chat_id=a, message_id=mid, text=text, parse_mode="HTML", reply_markup=kb)
            except TGError as e:
                if "not modified" not in (e.description or ""):
                    log.info("requests banner edit: %s", e)

    # ------------------------------------------------------------------ buttons
    def close(self, rid: int, status: str) -> tuple[str, list[int]]:
        r = self.db.one("SELECT * FROM movie_requests WHERE id=?", (int(rid),))
        if not r:
            return "", []
        k = norm(r["query"])
        same = [x for x in self.db.q("SELECT * FROM movie_requests WHERE status='open'") if norm(x["query"]) == k]
        for x in same:
            self.db.x("UPDATE movie_requests SET status=? WHERE id=?", (status, x["id"]))
        return r["query"], sorted({int(x["user_id"]) for x in same})

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None = None) -> None:
        tg = self.hub.tg
        if not self.hub.is_admin(uid):
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רק מנהלי הבוט.")
            return
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        page = int(p[-1]) if p[-1].isdigit() else 0
        if act in ("ok", "no") and len(p) > 2 and p[2].isdigit():
            q, users = self.close(int(p[2]), "done" if act == "ok" else "rejected")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=("✅ טופל: " if act == "ok" else "❌ נסגר: ") + q[:40])
            if act == "ok":
                for u in users:
                    if u in self.hub.s.admin_ids:
                        continue
                    try:
                        await tg.send_message(u, f"✅ הבקשה שלך ל«{q[:80]}» טופלה.")
                    except Exception:  # noqa: BLE001
                        pass
            await self.refresh(page)
            return
        if act == "p":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            text, kb = self.render(page)
            try:
                await tg.call("editMessageText", chat_id=chat, message_id=msg_id, text=text, parse_mode="HTML", reply_markup=kb)
            except TGError:
                pass
            return
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)
