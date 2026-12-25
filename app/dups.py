"""vault_duplicates (2.32.0, 20.2; 2.36.0): "♊ הראה לי כפילויות" on the pinned control message of the storage group.

The bot sends ALL the duplicates (10 groups a message batch, "➕ עוד" for the next ones). A group: the same title, season,
episode and quality, or the very same file by Telegram's file id. Each group lists its copies, numbered, with the name,
size, quality, length and a link to the message, and ⭐ on the copy that would stay. Buttons:
  🗑 1 / 🗑 2 ...   this copy is a duplicate: deleted from the storage group (every group the bot keeps posts in) and from
                   the catalog, and never brought back by a rebuild. The last copy is never deleted.
  ♊ כפול          every copy except ⭐ goes the same way.
  ✋ לא כפילות     remembered: the group is not shown again.
Nothing is ever deleted from the groups the files came from. Restricted titles are never listed here (20.6).
"""
from __future__ import annotations

import hashlib
import json
import logging
import time

from .movies.catalog import Q_RANK
from .telegram import TGError

log = logging.getLogger("dups")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dup_ok(              -- "not a duplicate": these two copies are both wanted
  a INTEGER NOT NULL,
  b INTEGER NOT NULL,
  PRIMARY KEY(a, b)
);
CREATE TABLE IF NOT EXISTS dup_gone(            -- 2.36.0: copies deleted as duplicates; a rebuild never brings them back
  ref TEXT PRIMARY KEY,
  at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS dup_lists(           -- 2.36.0: the groups on screen (the buttons keep working after a restart)
  g TEXT PRIMARY KEY,
  ids TEXT NOT NULL,
  at REAL NOT NULL
);
"""
PAGE = 10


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
        self.queue: dict[int, list[list[dict]]] = {}      # chat -> the groups still to show ("➕ עוד")

    def _ok_pairs(self) -> set[tuple[int, int]]:
        return {(r["a"], r["b"]) for r in self.db.q("SELECT a, b FROM dup_ok")}

    def groups(self, limit: int = 2000) -> list[list[dict]]:
        """Groups of source rows that are the same file twice (or more). Restricted titles never appear (rvis)."""
        rows = self.db.q(
            "SELECT s.id, s.movie_id, s.season, s.episode, s.part, s.quality, s.name, s.size, s.duration, s.chat_id, s.msg_id, "
            "s.src, COALESCE(t.doc_id, k.doc, 0) AS doc, m.title FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
            "LEFT JOIN tg_messages t ON t.chat_id=s.chat_id AND t.msg_id=s.msg_id "
            "LEFT JOIN src_keep k ON k.chat_id=s.chat_id AND k.msg_id=s.msg_id "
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
        ids = [x["id"] for x in items]
        g = hashlib.sha1(",".join(str(i) for i in ids).encode()).hexdigest()[:10]
        self.listed[g] = ids
        self.db.x("INSERT OR REPLACE INTO dup_lists(g,ids,at) VALUES(?,?,?)", (g, json.dumps(ids), time.time()), mark_dirty=False)
        return g

    def ids_of(self, g: str) -> list[int] | None:
        if g in self.listed:
            return self.listed[g]
        r = self.db.one("SELECT ids FROM dup_lists WHERE g=?", (g,))
        if not r:
            return None
        try:
            ids = [int(x) for x in json.loads(r["ids"])]
        except (TypeError, ValueError):
            return None
        self.listed[g] = ids
        return ids

    def rows_of(self, ids: list[int]) -> list[dict]:
        """The copies of a group that still exist, with the title (for the text and the buttons)."""
        if not ids:
            return []
        return [dict(r) for r in self.db.q(
            "SELECT s.*, COALESCE(t.doc_id, k.doc, 0) AS doc, m.title FROM movie_sources s JOIN movies m ON m.id=s.movie_id "
            "LEFT JOIN tg_messages t ON t.chat_id=s.chat_id AND t.msg_id=s.msg_id "
            "LEFT JOIN src_keep k ON k.chat_id=s.chat_id AND k.msg_id=s.msg_id "
            f"WHERE s.id IN ({','.join('?' * len(ids))}) ORDER BY s.id", tuple(ids))]

    def text(self, items: list[dict]) -> str:
        head = f"♊ {items[0]['title']}" + (f" · עונה {items[0]['season']} פרק {items[0]['episode']}" if items[0]["episode"] else "")
        lines = [head]
        keep = self.best(items)
        for i, x in enumerate(items, 1):
            mins = f" · {x['duration'] // 60} דק'" if x["duration"] else ""
            link = msg_link(x["chat_id"], x["msg_id"])
            lines.append(f"{i}. {'⭐ ' if x is keep else ''}{x['name'][:60] or '—'} · {_mb(x['size'] or 0)} · {x['quality'] or 'איכות לא ידועה'}{mins}"
                         + (f"\n   {link}" if link else ""))
        lines.append("\n⭐ = העותק שיישאר. 🗑 ומספר = למחוק את העותק הזה מהמחסן.")
        return "\n".join(lines)

    def buttons(self, g: str, items: list[dict]) -> list:
        row = [{"text": f"🗑 {i}", "callback_data": f"vt:di:{g}:{x['id']}"} for i, x in enumerate(items, 1)]
        rows = [row[i:i + 5] for i in range(0, len(row), 5)] if len(items) > 1 else []
        if len(items) > 1:
            rows.append([{"text": "♊ כפול (נשאר ⭐)", "callback_data": f"vt:dd:{g}"},
                         {"text": "✋ לא כפילות", "callback_data": f"vt:dn:{g}"}])
        return rows

    # ------------------------------------------------------------------ deleting (never the last copy)
    def delete(self, ids: list[int], by: int, only: list[int] | None = None) -> list[int]:
        """Deletes duplicates from the catalog. `only`: exactly these copies (never all of the group);
        otherwise every copy except the best. -> the ids that were deleted."""
        rows = [dict(r) for r in self.db.q(f"SELECT * FROM movie_sources WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))] if ids else []
        if len(rows) < 2:
            return []
        if only:
            gone = [r["id"] for r in rows if r["id"] in set(only)]
            if len(gone) >= len(rows):                     # at least one copy always stays
                keep = self.best([{**r, "doc": 0} for r in rows])
                gone = [i for i in gone if i != keep["id"]]
        else:
            keep = self.best([{**r, "doc": 0} for r in rows])
            gone = [r["id"] for r in rows if r["id"] != keep["id"]]
        if not gone:
            return []
        mids = {r["movie_id"] for r in rows}
        now = time.time()
        for r in rows:
            if r["id"] in gone:
                self.db.x("INSERT OR REPLACE INTO dup_gone(ref, at) VALUES(?,?)", (r["ref"], now))
                self.db.x("DELETE FROM movie_sources WHERE id=?", (r["id"],))
        self.hub.movies._refresh(mids)
        if hasattr(self.hub.admin, "audit"):
            self.hub.admin.audit(by, f"duplicates: removed {len(gone)} copies ({','.join(map(str, gone))})")
        return gone

    async def delete_vault_copies(self, ids: list[int]) -> int:
        """The copies' messages in the storage group (and every group the bot keeps posts in), then the posts' text and
        table of contents are brought up to date."""
        n = 0
        posts: set[tuple[str, int]] = set()
        for sid in ids:
            for r in self.db.q("SELECT chat_id, msg_id FROM vault_files WHERE ref=?", (f"src:{sid}",)):
                n += await self._del_msg(r["chat_id"], r["msg_id"])
            self.db.x("DELETE FROM vault_files WHERE ref=?", (f"src:{sid}",))
            try:
                vp_rows = self.db.q("SELECT tkey, post, chat_id, msg_id FROM vp_files WHERE source_id=?", (sid,))
            except Exception:  # noqa: BLE001 - before 2.34.0 there were no title posts
                vp_rows = []
            for r in vp_rows:
                if r["tkey"] != "v":                      # "v" is the same message as vault_files (already deleted)
                    n += await self._del_msg(r["chat_id"], r["msg_id"])
                posts.add((r["tkey"], r["post"]))
            if vp_rows:
                self.db.x("DELETE FROM vp_files WHERE source_id=?", (sid,), mark_dirty=False)
        vp = getattr(self.hub, "vault_posts", None)
        for tkey, pid in posts:
            if vp is None:
                break
            try:
                t = vp.target(tkey)
                mem = vp.members(t, pid) if t else []
                if mem:
                    coll = vp.collection_of(mem[0]["id"]) if pid < 0 else None
                    await vp._update_post(t, pid, mem, coll, vp.thread_for(t, "series" if mem[0]["type"] == "series" else "movie"))
            except Exception as e:  # noqa: BLE001 - the post text is a bonus; the files are already gone
                log.info("post after dups %s: %s", pid, e)
        return n

    async def _del_msg(self, chat_id: int, msg_id: int) -> int:
        try:
            await self.hub.tg.call("deleteMessage", chat_id=chat_id, message_id=msg_id)
            return 1
        except TGError as e:
            log.info("dups delete %s/%s: %s", chat_id, msg_id, e)
            return 0

    def not_dup(self, ids: list[int]) -> None:
        ids = sorted(ids)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                self.db.x("INSERT OR IGNORE INTO dup_ok(a,b) VALUES(?,?)", (a, b))

    # ------------------------------------------------------------------ buttons (vt:dups / vt:dmore / vt:dd / vt:di / vt:dn)
    async def _show_page(self, chat: int) -> int:
        """Sends the next PAGE groups waiting for this chat, and "➕ עוד" when more are left. -> how many sent."""
        v = self.hub.vault
        thread = v.topic("news") if v.is_vault(chat) else None
        kw = {"message_thread_id": thread} if thread else {}
        q = self.queue.get(chat) or []
        page, rest = q[:PAGE], q[PAGE:]
        self.queue[chat] = rest
        for items in page:
            g = self.gid(items)
            await v.call("sendMessage", chat_id=chat, text=self.text(items), disable_web_page_preview=True,
                         reply_markup={"inline_keyboard": self.buttons(g, items)}, **kw)
        if rest:
            await v.call("sendMessage", chat_id=chat, text=f"♊ נשארו עוד {len(rest):,} קבוצות של כפילויות.",
                         reply_markup={"inline_keyboard": [[{"text": f"➕ עוד {min(PAGE, len(rest))}", "callback_data": "vt:dmore"}]]}, **kw)
        return len(page)

    async def on_callback(self, uid: int, chat: int, data: str, cb_id: str) -> None:
        tg = self.hub.tg
        p = data.split(":")
        act = p[1]
        if act == "dups":
            import asyncio
            gs = await asyncio.to_thread(self.groups)              # every title is read: never on the bot's own loop
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"נמצאו {len(gs):,} קבוצות" if gs else "אין כפילויות 🎉")
            self.queue[chat] = gs
            if gs:
                await self._show_page(chat)
            return
        if act == "dmore":
            await tg.call("answerCallbackQuery", callback_query_id=cb_id)
            mid = self._msg.get(cb_id) if hasattr(self, "_msg") else None
            if mid:                                                 # the "➕ עוד" message goes; the next page comes
                await self._del_msg(chat, mid)
            if not await self._show_page(chat):
                await tg.send_message(chat, "הרשימה הסתיימה. לחצו שוב על ♊ הראה לי כפילויות לרשימה מעודכנת.")
            return
        g = p[2] if len(p) > 2 else ""
        ids = self.ids_of(g)
        if not ids:
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="הרשימה ישנה. לחצו שוב על ♊ הראה לי כפילויות.")
            return
        if act in ("dd", "di", "dx"):                                # dx: the confirm button of older lists
            only = [int(p[3])] if act == "di" and len(p) > 3 and p[3].isdigit() else None
            gone = self.delete(ids, uid, only=only)
            if not gone:
                await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="לא נמחק כלום: עותק אחד תמיד נשאר.")
                return
            await self.delete_vault_copies(gone)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text=f"🗑 נמחקו {len(gone)} עותקים מהמחסן")
            left = self.rows_of(ids)
            if len(left) > 1:                                        # more copies left in the group: the list again
                await self._edit(chat, cb_id, data, self.text(left), self.buttons(g, left))
            else:
                self.listed.pop(g, None)
                self.db.x("DELETE FROM dup_lists WHERE g=?", (g,), mark_dirty=False)
                keep = left[0] if left else None
                await self._edit(chat, cb_id, data, f"✅ נמחקו {len(gone)} עותקים מהמחסן." +
                                 (f"\nנשאר: {keep['name'][:70]} ({keep['quality'] or '?'})" if keep else ""), [])
            return
        if act == "dn":
            self.not_dup(ids)
            self.listed.pop(g, None)
            self.db.x("DELETE FROM dup_lists WHERE g=?", (g,), mark_dirty=False)
            await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="נשמר: לא כפילות. לא יוצג שוב.")
            await self._edit(chat, cb_id, data, "✋ נשמר: לא כפילות.", [])
            return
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
