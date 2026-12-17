"""vault_duplicates (2.32.0, 20.2): "♊ הראה לי כפילויות" on the pinned control message of the storage group.

The bot sends the duplicates in groups (a group: the same title, season, episode and quality, or the very same file
by Telegram's file id), each with the name, size, quality, length and a link to the message. On each group:
"♊ כפול" (a confirmation screen first; at least one copy always stays; deleted only from the storage group and the
catalog, never from the groups the files came from) or "✋ לא כפילות" (remembered: the pair is not shown again).
Restricted titles are never listed here (20.6).
"""
from __future__ import annotations

import hashlib
import logging

from .movies.catalog import Q_RANK
from .telegram import TGError

log = logging.getLogger("dups")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dup_ok(              -- "not a duplicate": these two copies are both wanted
  a INTEGER NOT NULL,
  b INTEGER NOT NULL,
  PRIMARY KEY(a, b)
);
"""


def _mb(n: int) -> str:
    return f"{n / 2**30:.2f}GB" if n >= 2**30 else f"{n // 2**20}MB"


def msg_link(chat_id: int, msg_id: int) -> str:
    s = str(chat_id)
    return f"https://t.me/c/{s[4:]}/{msg_id}" if s.startswith("-100") else ""


class Dups:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.listed: dict[str, list[int]] = {}

    def _ok_pairs(self) -> set[tuple[int, int]]:
        return {(r["a"], r["b"]) for r in self.db.q("SELECT a, b FROM dup_ok")}

    def groups(self, limit: int = 30) -> list[list[dict]]:
        """Groups of source rows that are the same file twice (or more). Restricted titles never appear (rvis)."""
        rows = self.db.q(
            "SELECT s.id, s.movie_id, s.season, s.episode, s.part, s.quality, s.name, s.size, s.duration, s.chat_id, s.msg_id, "
            "s.src, COALESCE(t.doc_id, 0) AS doc, m.title FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
            "LEFT JOIN tg_messages t ON t.chat_id=s.chat_id AND t.msg_id=s.msg_id "
            "WHERE m.hidden=0 AND rvis(m.id) AND m.rflags=0 ORDER BY s.movie_id, s.season, s.episode, s.part")
        ok = self._ok_pairs()
        buckets: dict[str, list] = {}
        for r in rows:
            d = dict(r)
            buckets.setdefault(f"q:{r['movie_id']}:{r['season']}:{r['episode']}:{r['part']}:{r['quality']}", []).append(d)
            if r["doc"]:
                buckets.setdefault(f"d:{r['doc']}", []).append(d)
        out, seen = [], set()
        for items in buckets.values():
            ids = sorted({x["id"] for x in items})
            if len(ids) < 2:
                continue
            uniq = {x["id"]: x for x in items}
            pairs = [(a, b) for i, a in enumerate(ids) for b in ids[i + 1:]]
            if all(p in ok for p in pairs):
                continue
            key = tuple(ids)
            if key in seen:
                continue
            seen.add(key)
            out.append([uniq[i] for i in ids])
            if len(out) >= limit:
                break
        return out

    @staticmethod
    def best(items: list[dict]) -> dict:
        """The copy that stays: the best quality, then the biggest file, then a file the bot keeps itself."""
        return max(items, key=lambda x: (Q_RANK.get(x["quality"], 0), x["src"] == "lib", x["size"] or 0, -x["id"]))

    def gid(self, items: list[dict]) -> str:
        g = hashlib.sha1(",".join(str(x["id"]) for x in items).encode()).hexdigest()[:10]
        self.listed[g] = [x["id"] for x in items]
        return g

    def text(self, items: list[dict]) -> str:
        head = f"♊ {items[0]['title']}" + (f" · עונה {items[0]['season']} פרק {items[0]['episode']}" if items[0]["episode"] else "")
        lines = [head]
        keep = self.best(items)
        for x in items:
            mins = f" · {x['duration'] // 60} דק'" if x["duration"] else ""
            link = msg_link(x["chat_id"], x["msg_id"])
            lines.append(f"{'⭐' if x is keep else '•'} {x['name'][:60] or '—'} · {_mb(x['size'] or 0)} · {x['quality'] or 'איכות לא ידועה'}{mins}"
                         + (f"\n   {link}" if link else ""))
        return "\n".join(lines)

    # ------------------------------------------------------------------ deleting (never the last copy)
    def delete(self, ids: list[int], by: int) -> int:
        rows = [dict(r) for r in self.db.q(f"SELECT * FROM movie_sources WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))] if ids else []
        if len(rows) < 2:
            return 0
        keep = self.best([{**r, "doc": 0} for r in rows])
        gone = [r["id"] for r in rows if r["id"] != keep["id"]]
        mids = {r["movie_id"] for r in rows}
        for sid in gone:
            self.db.x("DELETE FROM movie_sources WHERE id=?", (sid,))
        self.hub.movies._refresh(mids)
        if hasattr(self.hub.admin, "audit"):
            self.hub.admin.audit(by, f"duplicates: removed {len(gone)} copies, kept source {keep['id']}")
        return len(gone)

    async def delete_vault_copies(self, ids: list[int]) -> int:
        n = 0
        for sid in ids:
            for r in self.db.q("SELECT chat_id, msg_id FROM vault_files WHERE ref=?", (f"src:{sid}",)):
                try:
                    await self.hub.tg.call("deleteMessage", chat_id=r["chat_id"], message_id=r["msg_id"])
                    n += 1
                except TGError:
                    pass
            self.db.x("DELETE FROM vault_files WHERE ref=?", (f"src:{sid}",))
        return n

    def not_dup(self, ids: list[int]) -> None:
        ids = sorted(ids)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                self.db.x("INSERT OR IGNORE INTO dup_ok(a,b) VALUES(?,?)", (a, b))

    # ------------------------------------------------------------------ buttons (vt:dups / vt:dd / vt:dx / vt:dn / vt:dc)
    async def on_callback(self, uid: int, chat: int, data: str, cb_id: str) -> None:
        tg = self.hub.tg
        p = data.split(":")
        act = p[1]
        v = self.hub.vault
        thread = v.topic("news") if v.is_vault(chat) else None
        if act == "dups":
            gs = self.groups()
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"נמצאו {len(gs)} קבוצות" if gs else "אין כפילויות 🎉")
            for items in gs[:15]:
                g = self.gid(items)
                kw = {"message_thread_id": thread} if thread else {}
                await v.call("sendMessage", chat_id=chat, text=self.text(items), disable_web_page_preview=True,
                             reply_markup={"inline_keyboard": [[{"text": "♊ כפול", "callback_data": f"vt:dd:{g}"},
                                                                {"text": "✋ לא כפילות", "callback_data": f"vt:dn:{g}"}]]}, **kw)
            return
        g = p[2] if len(p) > 2 else ""
        ids = self.listed.get(g)
        if not ids:
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="הרשימה ישנה. לחצו שוב על ♊ הראה לי כפילויות.")
            return
        if act == "dd":                                   # the confirmation screen
            rows = [dict(r) for r in self.db.q(f"SELECT * FROM movie_sources WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))]
            keep = self.best([{**r, "doc": 0} for r in rows]) if rows else None
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            text = (f"למחוק {len(rows) - 1} עותקים מהמחסן ומהקטלוג?\nיישאר: {keep['name'][:70] if keep else ''} "
                    f"({keep['quality'] or '?'})\nמהקבוצות המקוריות לא נמחק כלום.") if keep else "העותקים כבר לא קיימים."
            await self._edit(chat, cb_id, data, text, [[{"text": "✅ כן, למחוק", "callback_data": f"vt:dx:{g}"},
                                                         {"text": "❌ ביטול", "callback_data": f"vt:dc:{g}"}]])
            return
        if act == "dx":
            gone_ids = [i for i in ids]
            n = self.delete(gone_ids, uid)
            left = {r["id"] for r in self.db.q(f"SELECT id FROM movie_sources WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))}
            await self.delete_vault_copies([i for i in ids if i not in left])
            self.listed.pop(g, None)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"נמחקו {n} עותקים. אחד נשאר.")
            await self._edit(chat, cb_id, data, f"✅ נמחקו {n} עותקים. עותק אחד נשאר.", [])
            return
        if act == "dn":
            self.not_dup(ids)
            self.listed.pop(g, None)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="נשמר: לא כפילות. לא יוצג שוב.")
            await self._edit(chat, cb_id, data, "✋ נשמר: לא כפילות.", [])
            return
        if act == "dc":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="בוטל")
            await self._edit(chat, cb_id, data, "בוטל. לא נמחק כלום.", [])

    async def _edit(self, chat: int, cb_id: str, data: str, text: str, rows: list) -> None:
        mid = self._msg.get(cb_id) if hasattr(self, "_msg") else None
        if mid:
            try:
                await self.hub.tg.call("editMessageText", chat_id=chat, message_id=mid, text=text,
                                       reply_markup={"inline_keyboard": rows})
                return
            except TGError:
                pass
        await self.hub.tg.send_message(chat, text, **({"reply_markup": {"inline_keyboard": rows}} if rows else {}))

    def remember_message(self, cb_id: str, mid: int | None) -> None:
        self.__dict__.setdefault("_msg", {})[cb_id] = mid
        if len(self._msg) > 300:
            self._msg.pop(next(iter(self._msg)))
