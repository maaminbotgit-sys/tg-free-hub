"""User control: the second layer (core_user_control_policy).

Layer 1 is the admin's state of an idea (✅ ⬜ 🚫). Layer 2 is what a user may change for themselves:
  master switch (default off) and one switch per surface (default off) - while off, nobody can personalize anything
  and every saved preference is suspended (kept, not deleted);
  a level per idea: 🔒 locked (not shown in "ההתאמה שלי"), 👁 hide (may hide it for themselves),
  🎛 arrange (may also move it and rename it, within limits).

effective = admin state AND user preference. Everything is decided here, on the server; the apps only reflect it.
"""
from __future__ import annotations

import json
import time

from .store import LEVELS, SURFACES, RegistryError

LEVEL_HE = {"locked": "🔒 נעול", "hide": "👁 הסתרה אישית", "arrange": "🎛 הסתרה וסידור"}
LABEL_MAX = 24
PRESETS = {
    "locked": "🔒 נעול לגמרי",
    "moderate": "👁 מתון: הסתרה בלבד",
    "free": "🎛 חופשי: הסתרה וסידור",
    "suggested": "↩️ ההצעה שבקובץ הרעיונות",
}


class Locked(RegistryError):
    status = 403


DEFAULT = {"master": "off", "per_surface": {s: "off" for s in SURFACES}}


class Policy:
    META = "uc:policy"

    def __init__(self, reg):
        self.reg = reg
        self.db = reg.db
        self.level_hook = None          # (uid, key, base_level) -> level   (groups, grants, pinned: uc_ext)
        self.limits_hook = None         # (uid, key, hiding) -> raises Locked  (adv_uc_limits)
        self.override_hook = None       # (uid, key) -> True / False / None  (per_feature_permission, wave 7)

    def override(self, uid: int | None, key: str):
        if self.override_hook is None or not uid:
            return None
        try:
            return self.override_hook(uid, key)
        except Exception:  # noqa: BLE001
            return None

    def level_of(self, uid: int | None, key: str) -> str:
        base = self.reg.get(key)["user_control"]
        if self.level_hook is not None:
            try:
                return self.level_hook(uid, key, base)
            except Exception:  # noqa: BLE001 - an extension never breaks the base policy
                return base
        return base

    # ------------------------------------------------------------ the admin's switches
    def get(self) -> dict:
        try:
            raw = json.loads(self.db.meta_get(self.META, "") or "{}")
        except ValueError:
            raw = {}
        out = {"master": raw.get("master") if raw.get("master") in ("on", "off") else "off",
               "per_surface": {s: (raw.get("per_surface") or {}).get(s, "off") for s in SURFACES}}
        for s in SURFACES:
            if out["per_surface"][s] not in ("on", "off"):
                out["per_surface"][s] = "off"
        return out

    def set(self, by: int = 0, master: str | None = None, per_surface: dict | None = None) -> dict:
        cur = self.get()
        new = json.loads(json.dumps(cur))
        if master is not None:
            if master not in ("on", "off"):
                raise RegistryError("ערך לא תקין")
            new["master"] = master
        for s, v in (per_surface or {}).items():
            if s not in SURFACES or v not in ("on", "off"):
                raise RegistryError("ערך לא תקין")
            new["per_surface"][s] = v
        if new != cur:
            batch = self.reg._batch()
            self.db.x("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                      (self.META, json.dumps(new)))
            self.reg._audit(batch, by, "policy", "user_control", json.dumps(cur), json.dumps(new))
            self.reg._changed("policy", [])
        return new

    def open_for(self, surface: str | None) -> bool:
        """May users personalize anything on this surface right now?"""
        p = self.get()
        if p["master"] != "on":
            return False
        return surface is None or p["per_surface"].get(surface) == "on"

    def apply_preset(self, preset: str, by: int = 0, category: str | None = None) -> dict:
        """Levels for many ideas at once (one batch: undo for 30 seconds)."""
        if preset not in PRESETS:
            raise RegistryError("פריסט לא מוכר")
        batch = self.reg._batch()
        groups: dict[str, list[str]] = {lv: [] for lv in LEVELS}
        for f in self.reg.all():
            if category and f["category"] != category:
                continue
            sug = f["uc_default"] if f["uc_default"] in LEVELS else "locked"
            if preset == "locked":
                lv = "locked"
            elif preset == "moderate":
                lv = "locked" if sug == "locked" else "hide"
            elif preset == "free":
                lv = "locked" if sug == "locked" else "arrange"
            else:
                lv = sug
            groups[lv].append(f["key"])
        changed = []
        for lv, keys in groups.items():
            if keys:
                changed += self.reg.set_level(keys, lv, by, batch=batch)["changed"]
        return {"batch": batch, "changed": len(changed)}

    # ------------------------------------------------------------ the user's side
    def level(self, key: str) -> str:
        return self.reg.get(key)["user_control"]

    def can_change(self, key: str, surface: str | None = None, uid: int | None = None) -> bool:
        if not self.reg.has(key) or not self.open_for(surface):
            return False
        return self.level_of(uid, key) in ("hide", "arrange") and self.reg.is_on(key, surface)

    def _row(self, uid: int, key: str):
        return self.db.one("SELECT * FROM user_prefs WHERE user_id=? AND feature_key=?", (uid, key))

    def hidden_for(self, uid: int | None, surface: str | None) -> set[str]:
        """Ideas this user hid for themselves that count right now (suspended while the switches are off, ignored
        for ideas that went back to 🔒)."""
        if not uid or not self.open_for(surface):
            return set()
        rows = self.db.q("SELECT feature_key FROM user_prefs WHERE user_id=? AND hidden=1", (uid,))
        return {r["feature_key"] for r in rows
                if self.reg.has(r["feature_key"]) and self.level_of(uid, r["feature_key"]) in ("hide", "arrange")}

    def effective(self, uid: int | None, key: str, surface: str | None = None) -> bool:
        """effective = admin state AND user preference (and a personal permission, when the admin gave one)."""
        ov = self.override(uid, key)
        if ov is not None:
            return ov and self.reg.state(key) != "cancelled"
        if not self.reg.is_on(key, surface):
            return False
        return key not in self.hidden_for(uid, surface)

    def arrangement(self, uid: int | None, surface: str | None) -> dict[str, dict]:
        """{key: {"order": int, "label": str}} for ideas at level 🎛 (only while personalization is open)."""
        if not uid or not self.open_for(surface):
            return {}
        out = {}
        for r in self.db.q("SELECT feature_key, layout_json FROM user_prefs WHERE user_id=?", (uid,)):
            k = r["feature_key"]
            if not self.reg.has(k) or self.level_of(uid, k) != "arrange":
                continue
            try:
                lj = json.loads(r["layout_json"] or "{}")
            except ValueError:
                continue
            if lj:
                out[k] = lj
        return out

    def items_for(self, uid: int, surface: str | None) -> list[dict]:
        """What "ההתאמה שלי" shows: only ideas the admin has on and opened (👁 / 🎛). Locked ones never."""
        if not self.open_for(surface):
            return []
        hidden = {r["feature_key"]: r for r in self.db.q("SELECT * FROM user_prefs WHERE user_id=?", (uid,))}
        out = []
        for f in self.reg.all():
            if not self.reg.is_on(f["key"], surface):
                continue
            if surface and f["surfaces"] and surface not in f["surfaces"]:
                continue
            lv = self.level_of(uid, f["key"])
            if lv not in ("hide", "arrange"):
                continue
            r = hidden.get(f["key"])
            try:
                lj = json.loads(r["layout_json"]) if r else {}
            except ValueError:
                lj = {}
            out.append({"key": f["key"], "name": f["name"], "category": f["category"], "level": lv,
                        "hidden": bool(r and r["hidden"]), "order": lj.get("order"), "label": lj.get("label", "")})
        out.sort(key=lambda i: (i["category"], i["order"] if i["order"] is not None else 10**6, i["name"]))
        return out

    def set_pref(self, uid: int, key: str, hidden: bool | None = None, order: int | None = None,
                 label: str | None = None, surface: str | None = None, ts: float | None = None) -> dict:
        """Server-side enforcement: a locked idea, a switched-off one, or closed personalization -> Locked (403).
        ts (adv_uc_sync_devices): when the change was made on the device; an older change than the saved one loses."""
        if not self.reg.has(key):
            raise Locked("התכונה הזו לא זמינה להתאמה")
        if not self.open_for(surface):
            raise Locked("ההתאמה האישית כבויה כרגע")
        lv = self.level_of(uid, key)
        if lv == "locked":
            raise Locked("המנהל נעל את התכונה הזו")
        if not self.reg.is_on(key, surface):
            raise Locked("התכונה כבויה כרגע")
        if (order is not None or label is not None) and lv != "arrange":
            raise Locked("בתכונה הזו אפשר רק להסתיר, לא לסדר או לשנות שם")
        if self.limits_hook is not None and hidden is not None:
            self.limits_hook(uid, key, bool(hidden))
        row = self._row(uid, key)
        when = time.time()
        if ts is not None and self.reg.is_on("adv_uc_sync_devices"):
            when = min(float(ts) / (1000 if ts > 1e11 else 1), time.time())
            if row and row["updated_at"] > when:          # a newer change from another device already won
                try:
                    lj0 = json.loads(row["layout_json"] or "{}")
                except ValueError:
                    lj0 = {}
                return {"key": key, "hidden": bool(row["hidden"]), **lj0, "stale": True}
        cur_hidden = bool(row["hidden"]) if row else False
        try:
            lj = json.loads(row["layout_json"]) if row else {}
        except ValueError:
            lj = {}
        if hidden is not None:
            cur_hidden = bool(hidden)
        if order is not None:
            lj["order"] = max(0, min(int(order), 999))
        if label is not None:
            label = " ".join(str(label).split())[:LABEL_MAX]
            if label:
                lj["label"] = label
            else:
                lj.pop("label", None)
        self.db.x("INSERT INTO user_prefs(user_id,feature_key,hidden,layout_json,updated_at) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(user_id,feature_key) DO UPDATE SET hidden=excluded.hidden, "
                  "layout_json=excluded.layout_json, updated_at=excluded.updated_at",
                  (uid, key, 1 if cur_hidden else 0, json.dumps(lj, ensure_ascii=False), when), mark_dirty=False)
        self._user_changed(uid)
        return {"key": key, "hidden": cur_hidden, **lj}

    def reset(self, uid: int) -> int:
        """"אפס להגדרות המנהל": the user's own preferences are deleted (their choice)."""
        n = len(self.db.q("SELECT 1 FROM user_prefs WHERE user_id=?", (uid,)))
        self.db.x("DELETE FROM user_prefs WHERE user_id=?", (uid,), mark_dirty=False)
        self._user_changed(uid)
        return n

    def prefs_rev(self, uid: int) -> str:
        return self.db.meta_get(f"uc:rev:{uid}", "0")

    def _user_changed(self, uid: int) -> None:
        self.db.meta_set(f"uc:rev:{uid}", str(time.time_ns()))

    # ------------------------------------------------------------ the banner's suggestions
    def suggestions(self, limit: int = 5) -> list[str]:
        out = []
        p = self.get()
        if p["master"] == "off":
            out.append("ההתאמה האישית כבויה: המשתמשים לא יכולים לשנות כלום (זו ברירת המחדל).")
        by_cat: dict[str, int] = {}
        for f in self.reg.all():
            if f["user_control"] == "locked" and f["uc_default"] != "locked" and f["state"] == "on":
                by_cat[f["category"]] = by_cat.get(f["category"], 0) + 1
        for cat, n in sorted(by_cat.items(), key=lambda x: -x[1])[:2]:
            out.append(f"{n} רעיונות פעילים בקטגוריה {cat} עדיין נעולים, אף שההצעה היא לפתוח אותם להסתרה.")
        rows = self.db.q("SELECT feature_key, COUNT(*) c FROM user_prefs WHERE hidden=1 GROUP BY feature_key "
                         "ORDER BY c DESC LIMIT 3")
        users = self.db.one("SELECT COUNT(DISTINCT user_id) c FROM user_prefs")
        total = users["c"] if users else 0
        for r in rows:
            if total >= 5 and r["c"] >= max(3, total * 0.5) and self.reg.has(r["feature_key"]):
                out.append(f"{r['c']} מתוך {total} משתמשים מסתירים את \"{self.reg.get(r['feature_key'])['name']}\". "
                           "אולי לשנות את ברירת המחדל?")
        return out[:limit]
