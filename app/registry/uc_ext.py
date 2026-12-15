"""Wave 2: extensions of the user-control policy (each one is a switch; off = it does nothing and shows nothing).

  adv_uc_presets          saved policy presets (levels of every idea) + "back to before the last preset"
  adv_uc_per_group        tags on users (kids / testers / …) with their own mode, by priority
  adv_uc_request_access   "אני רוצה לשלוט בזה": a queue the admin approves or refuses, the user is answered
  adv_uc_user_reset       the user's reset asks first and can be undone for 10 seconds
  adv_uc_sync_devices     changes made offline carry a time stamp; the newest wins (last-writer-wins merge)
  adv_uc_limits           at most N hidden per user, and pinned ideas that are always locked
  adv_uc_preview_as_user  preview as a dummy user (optionally with a tag), read only, clearly marked
  adv_uc_usage_report     anonymous totals of what users hide (no single user is ever shown; < 3 is "<3")
  adv_uc_forced_notices   notices nobody can hide, with "קראתי" (acknowledged once per user)
"""
from __future__ import annotations

import json
import time

from .policy import PRESETS, Locked
from .store import LEVELS, RegistryError

SCHEMA = """
CREATE TABLE IF NOT EXISTS policy_presets(
  name TEXT PRIMARY KEY, levels TEXT NOT NULL, created_by INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS user_tags(user_id INTEGER NOT NULL, tag TEXT NOT NULL, PRIMARY KEY(user_id, tag));
CREATE TABLE IF NOT EXISTS uc_groups(
  tag TEXT PRIMARY KEY, mode TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0, title TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS access_requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, feature_key TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending', ts REAL NOT NULL, decided_by INTEGER NOT NULL DEFAULT 0, decided_at REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_accreq_status ON access_requests(status);
CREATE TABLE IF NOT EXISTS user_grants(
  user_id INTEGER NOT NULL, feature_key TEXT NOT NULL, level TEXT NOT NULL, ts REAL NOT NULL,
  PRIMARY KEY(user_id, feature_key));
CREATE TABLE IF NOT EXISTS notices(
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, priority TEXT NOT NULL DEFAULT 'forced',
  active INTEGER NOT NULL DEFAULT 1, created_by INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS notice_acks(notice_id INTEGER NOT NULL, user_id INTEGER NOT NULL, ts REAL NOT NULL,
  PRIMARY KEY(notice_id, user_id));
"""
MODES = {"locked": "🔒 נעול", "moderate": "👁 מתון", "free": "🎛 חופשי"}
TAG_MAX, NOTICE_MAX = 24, 600
RESET_UNDO = 10          # seconds
K_MIN = 3                # anonymity: totals under 3 are not shown


def _mode_level(mode: str, base: str) -> str:
    if mode == "locked":
        return "locked"
    if base == "locked":
        return "locked"
    return "hide" if mode == "moderate" else "arrange"


class UcExt:
    def __init__(self, core):
        self.core = core
        self.reg = core.reg
        self.db = core.reg.db
        self.pol = core.policy
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.pol.level_hook = self.level_for          # policy asks us for the level of an idea for a user
        self.pol.limits_hook = self.check_limits
        self.notify = None                             # async fn(text, buttons) -> to the admins (set by the hub)
        self.tell_user = None                          # async fn(uid, text)

    def on(self, key: str) -> bool:
        return self.reg.is_on(key)

    # ------------------------------------------------------------ per-user level (groups + grants + pinned)
    def _ctx(self, uid: int | None) -> dict:
        """What decides the levels of one user, read once (not once per idea) and kept until something changes."""
        sig = (uid, self.reg.rev(), self.pol.prefs_rev(uid) if uid else "0",
               self.on("adv_uc_per_group"), self.on("adv_uc_limits"), self.on("adv_uc_request_access"))
        c = getattr(self, "_cache", None)
        if c and c[0] == sig:
            return c[1]
        ctx = {"group": None, "pinned": set(), "grants": {}}
        if uid and sig[3]:
            ctx["group"] = self.group_of(uid)
        if sig[4]:
            ctx["pinned"] = set(self.limits()["pinned"])
        if uid and sig[5]:
            ctx["grants"] = {r["feature_key"]: r["level"] for r in
                             self.db.q("SELECT feature_key, level FROM user_grants WHERE user_id=?", (uid,))}
        self._cache = (sig, ctx)
        return ctx

    def level_for(self, uid: int | None, key: str, base: str) -> str:
        ctx = self._ctx(uid)
        lv = base
        if ctx["group"]:
            lv = _mode_level(ctx["group"]["mode"], base)
        if key in ctx["pinned"]:
            return "locked"
        g = ctx["grants"].get(key)
        if g in LEVELS:
            lv = g
        return lv

    # ------------------------------------------------------------ adv_uc_presets
    def presets(self) -> list[dict]:
        out = [{"name": k, "title": v, "builtin": True} for k, v in PRESETS.items()]
        if self.on("adv_uc_presets"):
            for r in self.db.q("SELECT name, created_at, note FROM policy_presets ORDER BY created_at DESC"):
                if not r["name"].startswith("_"):
                    out.append({"name": r["name"], "title": r["name"], "builtin": False, "created_at": r["created_at"],
                                "note": r["note"]})
            last = self.db.one("SELECT created_at FROM policy_presets WHERE name='_before'")
            if last:
                out.append({"name": "_before", "title": "↩️ המצב שלפני הפריסט האחרון", "builtin": False,
                            "created_at": last["created_at"]})
        return out

    def _levels_now(self) -> dict:
        return {f["key"]: f["user_control"] for f in self.reg.all()}

    def save_preset(self, name: str, by: int = 0, note: str = "") -> dict:
        self._need("adv_uc_presets")
        name = " ".join(str(name).split())[:30]
        if not name or name.startswith("_") or name in PRESETS:
            raise RegistryError("שם לא תקין לפריסט")
        self.db.x("INSERT INTO policy_presets(name,levels,created_by,created_at,note) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(name) DO UPDATE SET levels=excluded.levels, created_at=excluded.created_at, note=excluded.note",
                  (name, json.dumps(self._levels_now()), int(by or 0), time.time(), note[:200]))
        return {"name": name, "count": len(self._levels_now())}

    def delete_preset(self, name: str) -> None:
        self._need("adv_uc_presets")
        self.db.x("DELETE FROM policy_presets WHERE name=? AND name NOT LIKE '\\_%' ESCAPE '\\'", (name,))

    def apply(self, name: str, by: int = 0, category: str | None = None) -> dict:
        """A built-in or saved preset, atomically, after keeping the current levels as "_before"."""
        before = self.db.one("SELECT levels FROM policy_presets WHERE name='_before'") if name == "_before" else None
        if self.on("adv_uc_presets"):
            self.db.x("INSERT INTO policy_presets(name,levels,created_by,created_at) VALUES('_before',?,?,?) "
                      "ON CONFLICT(name) DO UPDATE SET levels=excluded.levels, created_at=excluded.created_at",
                      (json.dumps(self._levels_now()), int(by or 0), time.time()))
        if name in PRESETS:
            return self.pol.apply_preset(name, by, category)
        self._need("adv_uc_presets")
        r = before if name == "_before" else self.db.one("SELECT levels FROM policy_presets WHERE name=?", (name,))
        if not r:
            raise RegistryError("אין פריסט כזה")
        levels = json.loads(r["levels"])
        groups: dict[str, list[str]] = {}
        for k, lv in levels.items():
            if self.reg.has(k) and lv in LEVELS and (not category or self.reg.get(k)["category"] == category):
                groups.setdefault(lv, []).append(k)
        batch, changed = self.reg._batch(), 0
        for lv, keys in groups.items():
            changed += len(self.reg.set_level(keys, lv, by, batch=batch)["changed"])
        return {"batch": batch, "changed": changed}

    # ------------------------------------------------------------ adv_uc_per_group
    def groups(self) -> list[dict]:
        rows = self.db.q("SELECT g.*, (SELECT COUNT(*) FROM user_tags t WHERE t.tag=g.tag) users FROM uc_groups g "
                         "ORDER BY priority DESC, tag")
        return [dict(r) for r in rows]

    def set_group(self, tag: str, mode: str, priority: int = 0, title: str = "", by: int = 0) -> dict:
        self._need("adv_uc_per_group")
        tag = self._tag(tag)
        if mode not in MODES:
            raise RegistryError("מצב קבוצה לא מוכר")
        self.db.x("INSERT INTO uc_groups(tag,mode,priority,title) VALUES(?,?,?,?) ON CONFLICT(tag) DO UPDATE SET "
                  "mode=excluded.mode, priority=excluded.priority, title=excluded.title",
                  (tag, mode, int(priority), title[:40]))
        self.reg._audit(self.reg._batch(), by, "policy", f"group:{tag}", "", mode)
        self.reg._changed("policy", [])
        return {"tag": tag, "mode": mode, "priority": int(priority)}

    def delete_group(self, tag: str, by: int = 0) -> None:
        self._need("adv_uc_per_group")
        self.db.x("DELETE FROM uc_groups WHERE tag=?", (tag,))
        self.reg._changed("policy", [])

    def tag_user(self, uid: int, tag: str, on: bool = True) -> list[str]:
        self._need("adv_uc_per_group")
        tag = self._tag(tag)
        if on:
            self.db.x("INSERT OR IGNORE INTO user_tags(user_id,tag) VALUES(?,?)", (int(uid), tag))
        else:
            self.db.x("DELETE FROM user_tags WHERE user_id=? AND tag=?", (int(uid), tag))
        self.pol._user_changed(int(uid))
        return self.tags_of(uid)

    def tags_of(self, uid: int) -> list[str]:
        return [r["tag"] for r in self.db.q("SELECT tag FROM user_tags WHERE user_id=? ORDER BY tag", (int(uid),))]

    def group_of(self, uid: int) -> dict | None:
        """The group that decides for this user: the highest priority among their tags."""
        r = self.db.one("SELECT g.* FROM uc_groups g JOIN user_tags t ON t.tag=g.tag WHERE t.user_id=? "
                        "ORDER BY g.priority DESC, g.tag LIMIT 1", (int(uid),))
        return dict(r) if r else None

    @staticmethod
    def _tag(tag: str) -> str:
        t = "".join(ch for ch in str(tag).strip().lower().replace(" ", "_") if ch.isalnum() or ch in "_-")[:TAG_MAX]
        if not t:
            raise RegistryError("תגית לא תקינה")
        return t

    # ------------------------------------------------------------ adv_uc_request_access
    def request(self, uid: int, key: str, note: str = "") -> dict:
        self._need("adv_uc_request_access")
        if not self.reg.has(key) or not self.reg.is_on(key):
            raise RegistryError("התכונה לא זמינה")
        if self.pol.level_of(uid, key) != "locked":
            raise RegistryError("כבר אפשר לשלוט בתכונה הזו")
        dup = self.db.one("SELECT id FROM access_requests WHERE user_id=? AND feature_key=? AND status='pending'", (uid, key))
        if dup:
            return {"id": dup["id"], "status": "pending", "duplicate": True}
        n = self.db.one("SELECT COUNT(*) c FROM access_requests WHERE user_id=? AND ts>?", (uid, time.time() - 86400))
        if n and n["c"] >= 10:
            raise RegistryError("שלחת הרבה בקשות היום. נסה שוב מחר.")
        rid = self.db.x("INSERT INTO access_requests(user_id,feature_key,note,ts) VALUES(?,?,?,?)",
                        (uid, key, " ".join(note.split())[:200], time.time()))
        return {"id": rid, "status": "pending"}

    def requests(self, status: str = "pending") -> list[dict]:
        rows = self.db.q("SELECT * FROM access_requests WHERE status=? ORDER BY ts DESC LIMIT 100", (status,))
        out = []
        for r in rows:
            d = dict(r)
            d["name"] = self.reg.get(r["feature_key"])["name"] if self.reg.has(r["feature_key"]) else r["feature_key"]
            out.append(d)
        return out

    def decide(self, rid: int, approve: bool, by: int = 0, level: str = "hide") -> dict:
        self._need("adv_uc_request_access")
        r = self.db.one("SELECT * FROM access_requests WHERE id=?", (int(rid),))
        if not r:
            raise RegistryError("אין בקשה כזו")
        if r["status"] != "pending":
            return {"id": rid, "status": r["status"], "already": True}
        if level not in ("hide", "arrange"):
            level = "hide"
        st = "approved" if approve else "refused"
        self.db.x("UPDATE access_requests SET status=?, decided_by=?, decided_at=? WHERE id=?", (st, int(by or 0), time.time(), rid))
        if approve:
            self.db.x("INSERT INTO user_grants(user_id,feature_key,level,ts) VALUES(?,?,?,?) ON CONFLICT(user_id,feature_key) "
                      "DO UPDATE SET level=excluded.level, ts=excluded.ts", (r["user_id"], r["feature_key"], level, time.time()))
            self.pol._user_changed(r["user_id"])
        self.reg._audit(self.reg._batch(), by, "policy", f"access:{r['feature_key']}", "pending", st)
        return {"id": rid, "status": st, "user_id": r["user_id"], "feature_key": r["feature_key"]}

    def my_requests(self, uid: int) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT id, feature_key, status, ts FROM access_requests WHERE user_id=? "
                                           "ORDER BY ts DESC LIMIT 30", (uid,))]

    def requestable(self, uid: int, surface: str | None) -> list[dict]:
        """Locked ideas that are on, which the user can ask to control."""
        if not self.on("adv_uc_request_access") or not self.pol.open_for(surface):
            return []
        pend = {r["feature_key"] for r in self.db.q("SELECT feature_key FROM access_requests WHERE user_id=? AND status='pending'", (uid,))}
        out = []
        for f in self.reg.all():
            if not self.reg.is_on(f["key"], surface) or self.pol.level_of(uid, f["key"]) != "locked":
                continue
            if f["uc_default"] == "locked":       # admin / server / security ideas are never offered to users
                continue
            if surface and f["surfaces"] and surface not in f["surfaces"]:
                continue
            if self.on("adv_uc_limits") and f["key"] in self.limits()["pinned"]:
                continue
            out.append({"key": f["key"], "name": f["name"], "category": f["category"], "pending": f["key"] in pend})
        return out

    # ------------------------------------------------------------ adv_uc_user_reset
    def reset_with_undo(self, uid: int) -> dict:
        rows = [dict(r) for r in self.db.q("SELECT * FROM user_prefs WHERE user_id=?", (uid,))]
        n = self.pol.reset(uid)
        if self.on("adv_uc_user_reset"):
            self.db.meta_set(f"uc:resetbk:{uid}", json.dumps({"ts": time.time(), "rows": rows}))
            return {"removed": n, "undo_until": time.time() + RESET_UNDO}
        return {"removed": n}

    def undo_reset(self, uid: int) -> dict:
        self._need("adv_uc_user_reset")
        raw = self.db.meta_get(f"uc:resetbk:{uid}", "")
        if not raw:
            raise RegistryError("אין מה לבטל")
        bk = json.loads(raw)
        if time.time() - bk["ts"] > RESET_UNDO:
            raise RegistryError("עברו 10 השניות לביטול")
        for r in bk["rows"]:
            self.db.x("INSERT OR REPLACE INTO user_prefs(user_id,feature_key,hidden,layout_json,updated_at) VALUES(?,?,?,?,?)",
                      (uid, r["feature_key"], r["hidden"], r["layout_json"], r["updated_at"]), mark_dirty=False)
        self.db.x("DELETE FROM meta WHERE k=?", (f"uc:resetbk:{uid}",), mark_dirty=False)
        self.pol._user_changed(uid)
        return {"restored": len(bk["rows"])}

    # ------------------------------------------------------------ adv_uc_limits
    def limits(self) -> dict:
        try:
            raw = json.loads(self.db.meta_get("uc:limits", "") or "{}")
        except ValueError:
            raw = {}
        return {"max_hidden": max(0, int(raw.get("max_hidden") or 0)),
                "pinned": [k for k in raw.get("pinned") or [] if isinstance(k, str)]}

    def set_limits(self, max_hidden: int | None = None, pinned: list[str] | None = None, by: int = 0) -> dict:
        self._need("adv_uc_limits")
        cur = self.limits()
        if max_hidden is not None:
            cur["max_hidden"] = max(0, min(int(max_hidden), 999))
        if pinned is not None:
            cur["pinned"] = [k for k in dict.fromkeys(pinned) if self.reg.has(k)][:200]
        self.db.x("INSERT INTO meta(k,v) VALUES('uc:limits',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (json.dumps(cur),))
        self.reg._audit(self.reg._batch(), by, "policy", "limits", "", json.dumps(cur)[:300])
        self.reg._changed("policy", [])
        return cur

    def check_limits(self, uid: int, key: str, hiding: bool) -> None:
        """Called by policy.set_pref before saving."""
        if not self.on("adv_uc_limits"):
            return
        lim = self.limits()
        if key in lim["pinned"]:
            raise Locked("התכונה הזו נעוצה על ידי המנהל ואי אפשר לשנות אותה")
        if hiding and lim["max_hidden"]:
            n = self.db.one("SELECT COUNT(*) c FROM user_prefs WHERE user_id=? AND hidden=1 AND feature_key<>?", (uid, key))
            if n and n["c"] >= lim["max_hidden"]:
                raise Locked(f"אפשר להסתיר עד {lim['max_hidden']} תכונות. החזירו אחת כדי להסתיר אחרת.")

    # ------------------------------------------------------------ adv_uc_preview_as_user
    def preview(self, uid: int, surface: str, tag: str = "") -> dict:
        """Read only. A dummy user (id -1) with the tag, or a real user id."""
        from .surfaces import Viewer
        dummy = not uid
        vid = uid or -1
        if dummy:
            self.db.x("DELETE FROM user_tags WHERE user_id=-1", mark_dirty=False)
            if tag and self.on("adv_uc_per_group"):
                self.db.x("INSERT OR IGNORE INTO user_tags(user_id,tag) VALUES(-1,?)", (self._tag(tag),), mark_dirty=False)
            self.pol._user_changed(-1)
        try:
            m = self.core.ui_manifest(Viewer(surface, vid, False))
            items = self.pol.items_for(vid, surface)
            group = self.group_of(vid) if self.on("adv_uc_per_group") else None
        finally:
            if dummy:
                self.db.x("DELETE FROM user_tags WHERE user_id=-1", mark_dirty=False)
                self.pol._user_changed(-1)
        return {"read_only": True, "dummy": dummy, "tag": tag, "group": group, "manifest": m, "personal": items,
                "open": self.pol.open_for(surface)}

    # ------------------------------------------------------------ adv_uc_usage_report
    def report(self) -> dict:
        self._need("adv_uc_usage_report")
        users = self.db.one("SELECT COUNT(DISTINCT user_id) c FROM user_prefs WHERE user_id>0")["c"]
        hid = self.db.q("SELECT feature_key, COUNT(*) c FROM user_prefs WHERE hidden=1 AND user_id>0 GROUP BY feature_key "
                        "ORDER BY c DESC LIMIT 30")
        ren = self.db.q("SELECT feature_key, COUNT(*) c FROM user_prefs WHERE user_id>0 AND layout_json LIKE '%\"label\"%' "
                        "GROUP BY feature_key ORDER BY c DESC LIMIT 15")
        anon = lambda c: c if c >= K_MIN else "<3"  # noqa: E731
        name = lambda k: self.reg.get(k)["name"] if self.reg.has(k) else k  # noqa: E731
        return {"users_with_prefs": anon(users) if users else 0,
                "top_hidden": [{"key": r["feature_key"], "name": name(r["feature_key"]), "count": anon(r["c"]),
                                "share": round(r["c"] / users, 2) if users >= K_MIN and r["c"] >= K_MIN else None} for r in hid],
                "top_renamed": [{"key": r["feature_key"], "name": name(r["feature_key"]), "count": anon(r["c"])} for r in ren],
                "note": "סיכום אנונימי בלבד: לא מוצג אף משתמש, ומספרים קטנים מ-3 מוסתרים."}

    # ------------------------------------------------------------ adv_uc_forced_notices
    def add_notice(self, text: str, by: int = 0) -> dict:
        self._need("adv_uc_forced_notices")
        text = str(text).strip()[:NOTICE_MAX]
        if not text:
            raise RegistryError("ההודעה ריקה")
        nid = self.db.x("INSERT INTO notices(text,priority,created_by,created_at) VALUES(?,?,?,?)",
                        (text, "forced", int(by or 0), time.time()))
        self.reg._changed("notice", [])
        return {"id": nid, "text": text}

    def end_notice(self, nid: int) -> None:
        self.db.x("UPDATE notices SET active=0 WHERE id=?", (int(nid),))
        self.reg._changed("notice", [])

    def notices(self, all_: bool = False) -> list[dict]:
        rows = self.db.q("SELECT n.*, (SELECT COUNT(*) FROM notice_acks a WHERE a.notice_id=n.id) acks FROM notices n "
                         + ("" if all_ else "WHERE active=1 ") + "ORDER BY id DESC LIMIT 50")
        return [dict(r) for r in rows]

    def pending_notices(self, uid: int | None) -> list[dict]:
        if not uid or not self.on("adv_uc_forced_notices"):
            return []
        rows = self.db.q("SELECT id, text, created_at FROM notices WHERE active=1 AND id NOT IN "
                         "(SELECT notice_id FROM notice_acks WHERE user_id=?) ORDER BY id", (uid,))
        return [dict(r) for r in rows]

    def ack(self, uid: int, nid: int) -> None:
        self.db.x("INSERT OR IGNORE INTO notice_acks(notice_id,user_id,ts) VALUES(?,?,?)", (int(nid), uid, time.time()),
                  mark_dirty=False)
        self.pol._user_changed(uid)

    # ------------------------------------------------------------
    def _need(self, key: str) -> None:
        if not self.on(key):
            raise RegistryError("התכונה כבויה כרגע")
