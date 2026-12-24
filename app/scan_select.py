"""2.39.0 (section ו): ⚙️ ניהול ← 👥 קבוצות ← 🔍 בחירת קבוצות לסריקה.

Every group with ✅ for each, how many files are known and when it was last scanned. The storage group and the adult
vault are tagged and shown first (the adult vault is never picked as a source by default). ☑️ all / ❎ none,
🔍 the chosen ones from the beginning to the end, ⏩ only new, and "after the scan: update the catalog".
A full scan resets the marks media_scan:<chat>:* of the chosen groups and reads their history to the start, at the
speed of section ב (N groups at once, resuming from the checkpoint). The job runs through app/jobs.py (it shows in
"כל המשימות") and goes on after a restart. Callbacks ss:... (admins only).
"""
from __future__ import annotations

import html
import json
import logging
import time

from .telegram import TGError

log = logging.getLogger("scan.select")
PER = 12
META = "scansel:chosen"
AUTO = "scansel:auto_catalog"
RUN = "scansel:running"


def _b(t, d):
    return {"text": t, "callback_data": d[:64]}


def esc(s) -> str:
    return html.escape(str(s or ""), quote=False)


def ago(ts: float) -> str:
    if not ts:
        return "לא נסרקה"
    d = time.time() - ts
    if d < 3600:
        return f"לפני {int(d // 60)} דק׳"
    if d < 86400:
        return f"לפני {int(d // 3600)} שע׳"
    return f"לפני {int(d // 86400)} ימים"


class ScanSelect:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db

    def groups(self) -> list[dict]:
        from .tguser import store as tgstore
        gs = tgstore.groups(self.db)
        v = getattr(self.hub, "vault", None)
        vid = v.chat_id() if v is not None else None
        ad = getattr(self.hub, "adult", None)
        aid = (ad.vault() or {}).get("chat_id") if ad is not None else None
        out = []
        for g in gs:
            cid = int(g["chat_id"])
            try:
                at = float(self.db.meta_get(f"media_scan_at:{cid}", "0") or 0) or float(g.get("synced_at") or 0)
            except ValueError:
                at = 0
            role = "adult_vault" if aid == cid else ("vault" if vid == cid else "")
            out.append({"chat_id": cid, "title": g.get("title") or str(cid), "files": int(g.get("total") or 0), "at": at, "role": role})
        out.sort(key=lambda g: (0 if g["role"] == "adult_vault" else 1 if g["role"] == "vault" else 2, -g["files"]))
        return out

    def chosen(self) -> set[int]:
        raw = self.db.meta_get(META, "")
        if not raw:                                       # by default: every group but the adult vault
            return {g["chat_id"] for g in self.groups() if g["role"] != "adult_vault"}
        try:
            return {int(x) for x in json.loads(raw)}
        except (TypeError, ValueError):
            return set()

    def set_chosen(self, ids) -> None:
        self.db.meta_set(META, json.dumps(sorted({int(x) for x in ids})))

    def auto(self) -> bool:
        return self.db.meta_get(AUTO, "1") == "1"

    async def screen(self, chat: int, page: int = 0, edit: int | None = None) -> None:
        gs = self.groups()
        ch = self.chosen()
        pages = max(1, (len(gs) + PER - 1) // PER)
        page = max(0, min(page, pages - 1))
        rows = []
        for g in gs[page * PER:(page + 1) * PER]:
            tag = {"adult_vault": "📼 ", "vault": "📦 "}.get(g["role"], "")
            mark = "✅" if g["chat_id"] in ch else "⬜"
            rows.append([_b(f"{mark} {tag}{g['title'][:26]} · {g['files']:,} · {ago(g['at'])}", f"ss:t:{g['chat_id']}:{page}")])
        if pages > 1:
            rows.append([_b("⬅️", f"ss:p:{max(0, page - 1)}"), _b(f"{page + 1}/{pages}", f"ss:p:{page}"),
                         _b("➡️", f"ss:p:{min(pages - 1, page + 1)}")])
        rows.append([_b("☑️ הכל", f"ss:all:{page}"), _b("❎ כלום", f"ss:none:{page}")])
        rows.append([_b("🔍 סרוק את הנבחרות מההתחלה עד הסוף", "ss:full")])
        rows.append([_b("⏩ רק חדשים", "ss:new")])
        rows.append([_b(("✅" if self.auto() else "⬜") + " אחרי הסריקה: עדכן קטלוג אוטומטית", f"ss:auto:{page}")])
        rows.append([_b("⬅️ חזרה", "ad:back")])
        text = f"👥 בחירת קבוצות לסריקה · נבחרו {len(ch & {g['chat_id'] for g in gs})} מתוך {len(gs)}\n(שם · קבצים ידועים · סריקה אחרונה)"
        if edit:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=edit, text=text, reply_markup={"inline_keyboard": rows})
                return
            except TGError as e:
                if "not modified" in (e.description or ""):
                    return
        await self.hub.tg.send_message(chat, text, reply_markup={"inline_keyboard": rows})

    def reset_marks(self, ids) -> int:
        n = 0
        for cid in ids:
            for tag in ("pv", "doc", "all"):
                self.db.meta_set(f"media_scan:{int(cid)}:{tag}", "0")
                n += 1
        return n

    def start(self, uid: int, ids: list[int], full: bool, resumed: bool = False):
        """The job (jobs.py): a full scan resets the marks once (a resumed one goes on from its checkpoints)."""
        ids = sorted({int(x) for x in ids})
        if full and not resumed:
            self.reset_marks(ids)
        auto = self.auto()
        self.db.meta_set(RUN, json.dumps({"uid": uid, "groups": ids, "full": full, "auto": auto, "at": time.time()}))
        mv = self.hub.movies

        async def run(job, _d):
            def say(t):
                job.detail = t
            try:
                if auto:
                    rep = await mv.run_all(scan=True, progress=say, groups=ids)
                    job.result = "\n".join(rep["text"].splitlines()[1:])
                else:
                    rep = await mv.run_all(scan=True, progress=say, groups=ids)
                    job.result = "\n".join(x for x in rep["text"].splitlines()[1:] if x.startswith(("📥", "⚠️")))
            finally:
                if job.status != "cancelled":
                    self.db.meta_set(RUN, "")
        label = ("סריקה מלאה" if full else "סריקת חדשים") + f" · {len(ids)} קבוצות"
        return self.hub.jobs._start("catalog", uid, label, run, heavy=False, lane="catalog")

    def resume(self) -> bool:
        raw = self.db.meta_get(RUN, "")
        if not raw:
            return False
        try:
            p = json.loads(raw)
        except ValueError:
            return False
        if not p.get("groups") or self.hub.jobs.active("catalog"):
            return False
        self.start(int(p.get("uid") or 0), p["groups"], bool(p.get("full")), resumed=True)
        return True

    async def callback(self, uid: int, chat: int, data: str, cb_id: str, msg_id: int | None) -> None:
        tg = self.hub.tg
        p = data.split(":")
        act = p[1] if len(p) > 1 else ""
        page = int(p[-1]) if p[-1].isdigit() else 0
        if act == "t" and len(p) > 2:
            cid = int(p[2])
            ch = self.chosen()
            ch = ch - {cid} if cid in ch else ch | {cid}
            self.set_chosen(ch)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await self.screen(chat, page, edit=msg_id)
        if act in ("all", "none"):
            self.set_chosen([g["chat_id"] for g in self.groups()] if act == "all" else [])
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await self.screen(chat, page, edit=msg_id)
        if act == "auto":
            self.db.meta_set(AUTO, "0" if self.auto() else "1")
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await self.screen(chat, page, edit=msg_id)
        if act == "p":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            return await self.screen(chat, page, edit=msg_id)
        if act in ("full", "new"):
            ids = sorted(self.chosen() & {g["chat_id"] for g in self.groups()})
            if not ids:
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="לא נבחרה אף קבוצה")
            if not self.hub.tguser.configured():
                return await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="חסר חיבור לחשבון (/login)", show_alert=True)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="מתחיל: ההתקדמות בכרטיס למטה")
            self.start(uid, ids, full=act == "full")
            return
        await tg.call("answerCallbackQuery", callback_query_id=cb_id)
