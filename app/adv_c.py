"""Wave 9, part C: personal control, experiments, operations and the developer ecosystem. Each is a switch, off by default.

  adv_user_own_toggles        ideas the admin marks "🙋 the user may switch it off" are in "ההתאמה שלי" even when 🔒
  adv_user_own_layout         the user arranges the home slots the admin left free (order and hiding only)
  adv_exp_funnels             seen → tapped → done for every idea, and where people drop
  adv_exp_feedback_inline     👍 / 👎 on an idea for 7 days after it was switched on
  adv_exp_beta_group          an idea for the "beta" tag first (audience), everyone else later
  adv_exp_early_access_codes  a code that opens a trial idea for whoever has it (single use, expiry)
  adv_exp_auto_sunset         an idea nobody used for 60 days is suggested for 🚫 (weekly)
  adv_ops_change_windows      no changes to critical ideas in busy hours (the main admin may still)
  adv_ops_status_page_features a public page of what is available now (no internals)
  adv_ops_rate_by_feature     a request ceiling per idea (bot + HTTP paths), per user
  adv_ops_perf_budget         time per idea against its budget: a warning, and optionally off
  adv_dev_cli                 scripts/feat.py: `feat on x`, `feat layout export app_home`, `feat snapshot save name`
  adv_dev_api_public          API keys with scopes and a rate limit (/api/ext/*)
  adv_dev_git_sync            states and layouts as stable JSON files, committed to a git repo (optionally pushed)
  adv_dev_playground          bot, app and Mini App side by side with a temporary manifest (nothing is saved)
  adv_dev_telemetry_export    anonymous totals for an outside tool (no user ids)
"""
from __future__ import annotations

import asyncio
import collections
import copy
import hashlib
import json
import logging
import os
import secrets
import shutil
import subprocess
import time

from . import features
from .adv import _now_il, schedule_want
from .registry.layout import LAYOUT_SURFACES
from .registry.store import STATES, RegistryError
from .registry import surfaces as sf

log = logging.getLogger("adv")
on = features.on

SCHEMA = """
CREATE TABLE IF NOT EXISTS adv_user_layouts(user_id INTEGER NOT NULL, surface TEXT NOT NULL, json TEXT NOT NULL, updated_at REAL NOT NULL,
  PRIMARY KEY(user_id, surface));
CREATE TABLE IF NOT EXISTS adv_funnel(day TEXT NOT NULL, key TEXT NOT NULL, step TEXT NOT NULL, who TEXT NOT NULL, PRIMARY KEY(day, key, step, who));
CREATE TABLE IF NOT EXISTS adv_feedback(key TEXT NOT NULL, user_id INTEGER NOT NULL, vote INTEGER NOT NULL, ts REAL NOT NULL, PRIMARY KEY(key, user_id));
CREATE TABLE IF NOT EXISTS adv_codes(code TEXT PRIMARY KEY, key TEXT NOT NULL, uses_left INTEGER NOT NULL DEFAULT 1, expires_at REAL NOT NULL DEFAULT 0,
  days INTEGER NOT NULL DEFAULT 30, note TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, created_by INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS adv_code_grants(user_id INTEGER NOT NULL, key TEXT NOT NULL, until REAL NOT NULL, code TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(user_id, key));
CREATE TABLE IF NOT EXISTS adv_rate_rules(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, prefix TEXT NOT NULL DEFAULT '', per_min INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS adv_api_keys(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, key_hash TEXT NOT NULL UNIQUE, scopes TEXT NOT NULL,
  per_min INTEGER NOT NULL DEFAULT 60, created_at REAL NOT NULL, created_by INTEGER NOT NULL DEFAULT 0, last_used REAL NOT NULL DEFAULT 0,
  uses INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
"""

KEYS_C = ("adv_user_own_toggles", "adv_user_own_layout", "adv_exp_funnels", "adv_exp_feedback_inline", "adv_exp_beta_group",
          "adv_exp_early_access_codes", "adv_exp_auto_sunset", "adv_ops_change_windows", "adv_ops_status_page_features",
          "adv_ops_rate_by_feature", "adv_ops_perf_budget", "adv_dev_cli", "adv_dev_api_public", "adv_dev_git_sync",
          "adv_dev_playground", "adv_dev_telemetry_export")
SCOPES = {"read": "קריאה", "toggle": "שינוי מתגים", "layout": "פריסות", "snapshot": "צילומי מצב", "telemetry": "סטטיסטיקה"}
STEPS = ("seen", "tap", "done")
FRESH_DAYS = 7
SUNSET_DAYS = 60
PREVIEW_TTL = 900


def _hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


class AdvC:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.core = hub.core
        self.reg = hub.core.reg
        self.layouts = hub.core.layouts
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._hits: dict = collections.defaultdict(collections.deque)        # rate windows
        self._times: dict = collections.defaultdict(lambda: collections.deque(maxlen=200))
        self._warned: dict[str, float] = {}
        self._previews: dict[str, tuple[float, dict]] = {}
        self._git_due = 0.0
        prev = self.core.policy.level_hook
        self._prev_level = prev
        self.core.policy.level_hook = self._level
        self.core.layout_pick.insert(0, self._pick_personal)
        self.core.post.append(self._post_manifest)
        self.core.extras.append(self._extras)
        self.reg.gates.append(self._gate)
        self.reg.listeners.append(self._changed)
        register_entries()

    # ================================================================ adv_user_own_toggles (a level hook)
    def _level(self, uid, key, base):
        lv = self._prev_level(uid, key, base) if self._prev_level else base
        if lv == "locked" and on("adv_user_own_toggles") and key in self.user_toggles():
            pinned = set()
            try:
                pinned = set(json.loads(self.db.meta_get("uc:limits", "") or "{}").get("pinned", []))
            except ValueError:
                pass
            if key not in pinned:
                return "hide"
        return lv

    def user_toggles(self) -> set[str]:
        try:
            return set(json.loads(self.db.meta_get("adv:user_toggles", "") or "[]"))
        except ValueError:
            return set()

    def set_user_toggle(self, key: str, val: bool) -> bool:
        self.reg.get(key)
        s = self.user_toggles()
        (s.add if val else s.discard)(key)
        self.db.meta_set("adv:user_toggles", json.dumps(sorted(s)))
        self.reg._changed("level", [key])
        return key in s

    # ================================================================ adv_user_own_layout
    def free_slots(self) -> dict[str, list[str]]:
        try:
            return json.loads(self.db.meta_get("adv:free_slots", "") or "{}")
        except ValueError:
            return {}

    def set_free_slots(self, surface: str, slots: list[str]) -> dict:
        if surface not in LAYOUT_SURFACES:
            raise RegistryError("משטח לא מוכר")
        d = self.free_slots()
        d[surface] = [s for s in dict.fromkeys(slots) if isinstance(s, str)][:20]
        self.db.meta_set("adv:free_slots", json.dumps(d))
        self.reg._changed("layout", [surface])
        return d

    def my_layout(self, uid: int, surface: str) -> dict:
        """The slots this user may arrange: the items the admin put there, in the user's order, with hidden ones marked."""
        name = f"{surface}_home"
        if name not in LAYOUT_SURFACES:
            raise RegistryError("משטח לא מוכר")
        base = self.layouts.get(name)["layout"]
        mine = self._mine(uid, name)
        names = {f["key"]: f["name"] for f in self.reg.all()}
        out = []
        for s in base.get("slots", []):
            if s.get("id") not in self.free_slots().get(name, []):
                continue
            refs = [(it["feature_key"], it["entry"]) for it in s.get("items", []) if self.reg.is_on(it["feature_key"], surface)
                    or sf.specs().get(it["feature_key"], sf.Spec("")).core]
            pref = (mine.get("slots") or {}).get(s["id"], {})
            order = [tuple(x) for x in pref.get("order", []) if tuple(x) in refs]
            order += [r for r in refs if r not in order]
            hidden = {tuple(x) for x in pref.get("hidden", [])}
            out.append({"id": s["id"], "title": s.get("title", s["id"]), "items": [
                {"key": k, "entry": e, "name": names.get(k, k), "hidden": (k, e) in hidden} for k, e in order]})
        return {"surface": surface, "slots": out}

    def _mine(self, uid: int, name: str) -> dict:
        r = self.db.one("SELECT json FROM adv_user_layouts WHERE user_id=? AND surface=?", (int(uid), name))
        return json.loads(r["json"]) if r else {}

    def save_my_layout(self, uid: int, surface: str, slots: dict) -> dict:
        name = f"{surface}_home"
        cur = {s["id"]: s for s in self.my_layout(uid, surface)["slots"]}
        clean = {}
        for sid, d in (slots or {}).items():
            if sid not in cur:
                raise RegistryError("האזור הזה נעול על ידי המנהל")
            allowed = {(i["key"], i["entry"]) for i in cur[sid]["items"]}
            order = [list(x) for x in d.get("order", []) if isinstance(x, list) and tuple(x) in allowed]
            hidden = [list(x) for x in d.get("hidden", []) if isinstance(x, list) and tuple(x) in allowed]
            clean[sid] = {"order": order, "hidden": hidden}
        self.db.x("INSERT OR REPLACE INTO adv_user_layouts(user_id,surface,json,updated_at) VALUES(?,?,?,?)",
                  (int(uid), name, json.dumps({"slots": clean}), time.time()))
        self.reg._changed("prefs", [])
        return self.my_layout(uid, surface)

    def reset_my_layout(self, uid: int, surface: str) -> None:
        self.db.x("DELETE FROM adv_user_layouts WHERE user_id=? AND surface=?", (int(uid), f"{surface}_home"))

    def _pick_personal(self, v, name: str):
        if not on("adv_user_own_layout") or not v.uid or name not in ("app_home", "mini_home"):
            return None
        mine = self._mine(v.uid, name)
        free = set(self.free_slots().get(name, []))
        if not mine or not free:
            return None
        base = None
        for fn in self.core.layout_pick:                 # the user's layer goes on top of everything else
            if fn is self._pick_personal:
                continue
            try:
                base = fn(v, name)
            except Exception:  # noqa: BLE001
                base = None
            if base is not None:
                break
        lay = copy.deepcopy(base if base is not None else self.layouts.get(name)["layout"])
        for s in lay.get("slots", []):
            p = (mine.get("slots") or {}).get(s.get("id"))
            if s.get("id") not in free or not p:
                continue
            hidden = {tuple(x) for x in p.get("hidden", [])}
            pos = {tuple(x): i for i, x in enumerate(p.get("order", []))}
            items = [it for it in s.get("items", []) if (it.get("feature_key"), it.get("entry")) not in hidden]
            items.sort(key=lambda it: pos.get((it.get("feature_key"), it.get("entry")), 10**6))
            for i, it in enumerate(items):
                it["row"] = i
            s["items"] = items
            lay.setdefault("_skip", []).extend(list(x) for x in hidden)
        return lay

    # ================================================================ adv_exp_funnels
    def step(self, uid: int, key: str, step: str) -> None:
        if not on("adv_exp_funnels") or step not in STEPS or not key:
            return
        who = _hash(f"{uid}:{features.today()}")[:12]          # one count per user per day, no ids kept
        self.db.x("INSERT OR IGNORE INTO adv_funnel(day,key,step,who) VALUES(?,?,?,?)", (features.today(), key[:64], step, who), mark_dirty=False)

    def funnels(self, days: int = 14) -> list[dict]:
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
        rows = self.db.q("SELECT key, step, COUNT(*) n FROM adv_funnel WHERE day>=? GROUP BY key, step", (since,))
        by: dict[str, dict] = {}
        for r in rows:
            by.setdefault(r["key"], {s: 0 for s in STEPS})[r["step"]] = r["n"]
        names = {f["key"]: f["name"] for f in self.reg.all()}
        out = []
        for k, d in by.items():
            seen = max(d["seen"], d["tap"], d["done"])
            out.append({"key": k, "name": names.get(k, k), **d,
                        "tap_rate": round(d["tap"] / seen, 2) if seen else 0, "done_rate": round(d["done"] / d["tap"], 2) if d["tap"] else 0})
        out.sort(key=lambda x: -x["seen"])
        return out

    # ================================================================ adv_exp_feedback_inline
    def fresh(self) -> dict[str, float]:
        """Ideas switched on in the last 7 days -> when."""
        now = time.time()
        out = {}
        for f in self.reg.all():
            if f["state"] == "on" and now - (f["updated_at"] or 0) < FRESH_DAYS * 86400 and not f["key"].startswith(("adv_", "bug_", "core_")):
                out[f["key"]] = f["updated_at"]
        return out

    def vote(self, uid: int, key: str, vote: int) -> dict:
        if key not in self.fresh():
            raise RegistryError("אפשר לדרג רק תכונה חדשה")
        v = 1 if vote > 0 else -1
        self.db.x("INSERT OR REPLACE INTO adv_feedback(key,user_id,vote,ts) VALUES(?,?,?,?)", (key, int(uid), v, time.time()))
        return self.votes(key)

    def votes(self, key: str | None = None) -> dict:
        rows = self.db.q("SELECT key, SUM(vote>0) up, SUM(vote<0) down FROM adv_feedback" + (" WHERE key=?" if key else "") + " GROUP BY key",
                         (key,) if key else ())
        d = {r["key"]: {"up": r["up"] or 0, "down": r["down"] or 0} for r in rows}
        return d.get(key, {"up": 0, "down": 0}) if key else d

    def my_votes(self, uid: int) -> dict[str, int]:
        return {r["key"]: r["vote"] for r in self.db.q("SELECT key, vote FROM adv_feedback WHERE user_id=?", (int(uid),))}

    # ================================================================ adv_exp_beta_group + adv_exp_early_access_codes (an override)
    def audience(self) -> dict[str, str]:
        try:
            return json.loads(self.db.meta_get("adv:audience", "") or "{}")
        except ValueError:
            return {}

    def set_audience(self, key: str, aud: str) -> dict:
        self.reg.get(key)
        if aud not in ("all", "beta"):
            raise RegistryError("קהל לא מוכר")
        d = self.audience()
        if aud == "all":
            d.pop(key, None)
        else:
            d[key] = aud
        self.db.meta_set("adv:audience", json.dumps(d))
        self.reg._changed("prefs", [key])
        return d

    def is_beta(self, uid: int) -> bool:
        return bool(self.db.one("SELECT 1 FROM user_tags WHERE user_id=? AND tag='beta'", (int(uid),)))

    def override(self, uid: int, key: str):
        if not uid:
            return None
        if on("adv_exp_early_access_codes"):
            g = self.db.one("SELECT until FROM adv_code_grants WHERE user_id=? AND key=?", (int(uid), key))
            if g and g["until"] > time.time():
                return True
        if on("adv_exp_beta_group") and self.audience().get(key) == "beta":
            if uid in self.hub.s.admin_ids:
                return True
            try:
                return self.is_beta(uid)
            except Exception:  # noqa: BLE001
                return False
        return None

    def new_code(self, key: str, uses: int = 1, days_valid: int = 14, grant_days: int = 30, note: str = "", by: int = 0) -> str:
        self.reg.get(key)
        code = "-".join(secrets.token_hex(2).upper() for _ in range(3))
        self.db.x("INSERT INTO adv_codes(code,key,uses_left,expires_at,days,note,created_at,created_by) VALUES(?,?,?,?,?,?,?,?)",
                  (code, key, max(1, int(uses)), time.time() + max(1, int(days_valid)) * 86400, max(1, int(grant_days)), note[:80], time.time(), int(by or 0)))
        return code

    def codes(self) -> list[dict]:
        names = {f["key"]: f["name"] for f in self.reg.all()}
        return [dict(r, name=names.get(r["key"], r["key"]), grants=self.db.one("SELECT COUNT(*) c FROM adv_code_grants WHERE code=?", (r["code"],))["c"])
                for r in self.db.q("SELECT * FROM adv_codes ORDER BY created_at DESC LIMIT 60")]

    def redeem(self, uid: int, code: str) -> dict:
        code = code.strip().upper()
        q = self._hits[("code", int(uid))]
        now = time.time()
        while q and now - q[0] > 600:
            q.popleft()
        if len(q) >= 5:                                   # guessing codes: 5 wrong tries per 10 minutes
            raise RegistryError("יותר מדי ניסיונות. נסו שוב בעוד כמה דקות.")
        r = self.db.one("SELECT * FROM adv_codes WHERE code=?", (code,))
        if not r or r["uses_left"] <= 0 or r["expires_at"] < time.time():
            q.append(now)
            raise RegistryError("הקוד לא תקין או שכבר נוצל")
        if self.db.one("SELECT 1 FROM adv_code_grants WHERE user_id=? AND key=? AND until>?", (int(uid), r["key"], time.time())):
            raise RegistryError("כבר יש לך גישה לתכונה הזו")
        if self.reg.get(r["key"])["state"] == "cancelled":
            raise RegistryError("התכונה הזו כבר לא קיימת")
        until = time.time() + r["days"] * 86400
        self.db.x("UPDATE adv_codes SET uses_left=uses_left-1 WHERE code=?", (code,))
        self.db.x("INSERT OR REPLACE INTO adv_code_grants(user_id,key,until,code) VALUES(?,?,?,?)", (int(uid), r["key"], until, code))
        self.reg._changed("prefs", [r["key"]])
        return {"key": r["key"], "name": self.reg.get(r["key"])["name"], "until": until}

    def del_code(self, code: str) -> None:
        self.db.x("DELETE FROM adv_codes WHERE code=?", (code,))

    # ================================================================ adv_exp_auto_sunset
    def sunset(self) -> list[dict]:
        if not on("adv_exp_auto_sunset"):
            return []
        use = self.hub.advm.uses(SUNSET_DAYS)
        now = time.time()
        out = []
        for f in self.reg.all():
            k = f["key"]
            sp = sf.specs().get(k)
            if f["state"] == "cancelled" or k.startswith(("adv_", "core_", "bug_")) or not sp or sp.core:
                continue
            if not any(e.kind != "callback" for es in sp.entries.values() for e in es):
                continue
            if use.get(k, 0) == 0 and now - (f["updated_at"] or 0) > SUNSET_DAYS * 86400:
                out.append({"key": k, "name": f["name"], "state": f["state"], "since_days": int((now - (f["updated_at"] or now)) / 86400)})
        return out[:30]

    def sunset_report(self) -> str | None:
        if not on("adv_exp_auto_sunset"):
            return None
        last = float(self.db.meta_get("adv:sunset_ts", "0") or 0)
        if time.time() - last < 7 * 86400:
            return None
        self.db.meta_set("adv:sunset_ts", str(time.time()))
        s = self.sunset()
        if not s:
            return None
        return (f"🌅 {len(s)} תכונות לא היו בשימוש {SUNSET_DAYS} יום, ואפשר להעביר אותן ל-🚫 בטל:\n"
                + "\n".join(f"• {x['name']}" for x in s[:12]) + "\nבבאנר של הפאנל יש כפתור לכל אחת.")

    # ================================================================ adv_ops_change_windows (a gate)
    def windows(self) -> list[dict]:
        try:
            return json.loads(self.db.meta_get("adv:windows", "") or "[]")
        except ValueError:
            return []

    def set_windows(self, rules: list[dict]) -> list[dict]:
        clean = []
        for r in rules[:10]:
            d = {"days": "".join(c for c in str(r.get("days", "")) if c in "0123456"), "start": str(r.get("start", "")), "end": str(r.get("end", ""))}
            try:
                schedule_want(d, _now_il())
            except ValueError:
                raise RegistryError("שעה לא תקינה") from None
            if not d["start"] or not d["end"]:
                raise RegistryError("צריך שעת התחלה וסיום")
            clean.append(d)
        self.db.meta_set("adv:windows", json.dumps(clean))
        return clean

    def main_admin(self) -> int:
        v = self.db.meta_get("adv:main_admin", "")
        if v and v.lstrip("-").isdigit() and int(v) in self.hub.s.admin_ids:
            return int(v)
        return min(self.hub.s.admin_ids) if self.hub.s.admin_ids else 0

    def in_window(self, t=None) -> dict | None:
        t = t or _now_il()
        for w in self.windows():
            try:
                if schedule_want(w, t):
                    return w
            except ValueError:
                continue
        return None

    def _gate(self, changes: list, by: int, surface) -> None:
        if not on("adv_ops_change_windows") or not by or by == self.main_admin():
            return
        w = self.in_window()
        if not w:
            return
        crit = self.hub.adv.critical()
        hit = [k for k, _, _ in changes if k in crit]
        if hit:
            raise RegistryError(f"עכשיו שעות עומס ({w['start']}–{w['end']}): אסור לשנות תכונות קריטיות ({', '.join(hit[:5])}). "
                                "רק המנהל הראשי יכול.")

    # ================================================================ adv_ops_status_page_features
    def public_features(self) -> dict:
        killed = bool(self.hub.adv.killed())
        broken = {r["key"] for r in self.hub.advm._broken()} if on("adv_adapt_self_heal") else set()
        groups: dict[str, list] = {}
        for f in self.reg.all():
            k = f["key"]
            sp = sf.specs().get(k)
            if f["state"] != "on" or k.startswith(("adv_", "core_", "bug_")) or not sp or sp.core or self.audience().get(k) == "beta":
                continue
            if not set(f["surfaces"]) & {"bot", "app", "mini"} or not any(e.kind != "callback" and e.roles != "admin" for es in sp.entries.values() for e in es):
                continue
            cat = features.CATS[features.CATALOG[k].cat][0] if k in features.CATALOG and features.CATALOG[k].cat in features.CATS else "אחר"
            groups.setdefault(cat, []).append({"name": f["name"], "status": "issue" if k in broken else "ok",
                                               "where": [s for s in ("bot", "app", "mini") if s in f["surfaces"] and self.reg.is_on(k, s)]})
        return {"ts": int(time.time()), "maintenance": features.on("maintenance_mode"), "limited": killed,
                "groups": [{"title": t, "items": sorted(v, key=lambda x: x["name"])} for t, v in sorted(groups.items())]}

    # ================================================================ adv_ops_rate_by_feature
    def rate_rules(self) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM adv_rate_rules ORDER BY key")]

    def add_rate(self, key: str, per_min: int, prefix: str = "") -> int:
        self.reg.get(key)
        if not (1 <= int(per_min) <= 10000):
            raise RegistryError("תקרה לא תקינה")
        if prefix and not prefix.startswith("/api/"):
            raise RegistryError("הנתיב צריך להתחיל ב-/api/")
        return self.db.x("INSERT INTO adv_rate_rules(key,prefix,per_min) VALUES(?,?,?)", (key, prefix.strip()[:120], int(per_min)))

    def del_rate(self, rid: int) -> None:
        self.db.x("DELETE FROM adv_rate_rules WHERE id=?", (int(rid),))

    def allow(self, key: str, who: str, now: float | None = None) -> bool:
        """False = over the ceiling of this idea for this caller in the last minute."""
        if not on("adv_ops_rate_by_feature"):
            return True
        r = self.db.one("SELECT MIN(per_min) m FROM adv_rate_rules WHERE key=?", (key,))
        if not r or not r["m"]:
            return True
        now = now or time.time()
        q = self._hits[(key, who)]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= r["m"]:
            return False
        q.append(now)
        return True

    def path_feature(self, path: str) -> str | None:
        if not (on("adv_ops_rate_by_feature") or on("adv_ops_perf_budget")):
            return None
        best, bl = None, 0
        for r in self.db.q("SELECT key, prefix FROM adv_rate_rules WHERE prefix!=''"):
            if path.startswith(r["prefix"]) and len(r["prefix"]) > bl:
                best, bl = r["key"], len(r["prefix"])
        return best

    # ================================================================ adv_ops_perf_budget
    def budgets(self) -> dict[str, int]:
        try:
            return {k: int(v) for k, v in json.loads(self.db.meta_get("adv:budgets", "") or "{}").items()}
        except (ValueError, TypeError):
            return {}

    def set_budget(self, key: str, ms: int | None) -> dict:
        self.reg.get(key)
        d = self.budgets()
        if not ms:
            d.pop(key, None)
        else:
            d[key] = max(10, min(int(ms), 600000))
        self.db.meta_set("adv:budgets", json.dumps(d))
        return d

    def measure(self, key: str | None, ms: float) -> str | None:
        """-> "warn" / "off" when this run broke the budget badly enough to act."""
        if not key or not on("adv_ops_perf_budget"):
            return None
        self._times[key].append(ms)
        b = self.budgets().get(key)
        if not b:
            return None
        xs = sorted(self._times[key])
        if len(xs) < 5:
            return None
        p95 = xs[int(len(xs) * 0.95) - 1 if len(xs) >= 20 else -1]
        now = time.time()
        if p95 <= b or now - self._warned.get(key, 0) < 3600:
            return None
        self._warned[key] = now
        name = self.reg.get(key)["name"] if self.reg.has(key) else key
        auto = int(features.cfg("adv_ops_perf_budget", "auto_off", 0) or 0)
        if auto and p95 > 3 * b and key not in self.hub.adv.critical():
            try:
                self.reg.set_state(key, "off", 0, force=True)
            except RegistryError:
                pass
            self.hub._spawn(self.hub.notify_admins(f"⏱ \"{name}\" לוקחת {int(p95)}ms (התקציב {b}ms, פי 3). כיביתי אותה."))
            return "off"
        self.hub._spawn(self.hub.notify_admins(f"⏱ \"{name}\" חורגת מהתקציב: {int(p95)}ms במקום {b}ms (95% מהריצות האחרונות)."))
        return "warn"

    def perf(self) -> list[dict]:
        b = self.budgets()
        names = {f["key"]: f["name"] for f in self.reg.all()}
        out = []
        for k in set(self._times) | set(b):
            xs = sorted(self._times.get(k, []))
            out.append({"key": k, "name": names.get(k, k), "runs": len(xs), "avg": round(sum(xs) / len(xs)) if xs else 0,
                        "p95": round(xs[max(0, int(len(xs) * 0.95) - 1)]) if xs else 0, "budget": b.get(k, 0)})
        out.sort(key=lambda x: -(x["p95"] / x["budget"] if x["budget"] else 0))
        return out

    # ================================================================ adv_dev_api_public
    def new_key(self, name: str, scopes: list[str], per_min: int = 60, by: int = 0) -> str:
        sc = [s for s in scopes if s in SCOPES]
        if not sc:
            raise RegistryError("צריך לבחור לפחות הרשאה אחת")
        raw = "hub_" + secrets.token_urlsafe(24)
        self.db.x("INSERT INTO adv_api_keys(name,key_hash,scopes,per_min,created_at,created_by) VALUES(?,?,?,?,?,?)",
                  (name.strip()[:40] or "מפתח", _hash(raw), ",".join(sc), max(1, min(int(per_min), 600)), time.time(), int(by or 0)))
        return raw

    def api_keys(self) -> list[dict]:
        return [{k: r[k] for k in ("id", "name", "scopes", "per_min", "created_at", "last_used", "uses", "active")}
                for r in self.db.q("SELECT * FROM adv_api_keys ORDER BY id")]

    def revoke_key(self, kid: int) -> None:
        self.db.x("UPDATE adv_api_keys SET active=0 WHERE id=?", (int(kid),))

    def check_key(self, raw: str, scope: str) -> dict:
        if not on("adv_dev_api_public") or not raw:
            raise PermissionError("אין גישה")
        r = self.db.one("SELECT * FROM adv_api_keys WHERE key_hash=? AND active=1", (_hash(raw.strip()),))
        if not r or scope not in r["scopes"].split(","):
            raise PermissionError("המפתח לא מורשה לפעולה הזו")
        q = self._hits[("api", r["id"])]
        now = time.time()
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= r["per_min"]:
            raise OverflowError("יותר מדי בקשות. נסו בעוד דקה.")
        q.append(now)
        self.db.x("UPDATE adv_api_keys SET last_used=?, uses=uses+1 WHERE id=?", (now, r["id"]), mark_dirty=False)
        return dict(r)

    # ================================================================ adv_dev_git_sync
    def repo_dir(self) -> str:
        return os.path.join(os.environ.get("HUB_DATA", "data"), "feature_config")

    def export_files(self) -> dict[str, str]:
        """Stable JSON (sorted keys, one file per kind) so a diff in git shows exactly what changed."""
        reg = self.reg
        out = {"states.json": {f["key"]: f["state"] for f in reg.all()},
               "levels.json": {f["key"]: f["user_control"] for f in reg.all()},
               "surface_states.json": {f["key"]: f["surface_states"] for f in reg.all() if f["surface_states"]}}
        for s in LAYOUT_SURFACES:
            lay = self.layouts.get(s)
            out[f"layouts/{s}.json"] = {"version": lay["version"], "layout": lay["layout"]}
        return {k: json.dumps(v, ensure_ascii=False, indent=1, sort_keys=True) + "\n" for k, v in out.items()}

    def git(self, *args, cwd=None, timeout=30) -> tuple[int, str]:
        try:
            p = subprocess.run(["git", *args], cwd=cwd or self.repo_dir(), capture_output=True, text=True, timeout=timeout,
                               env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
            return p.returncode, (p.stdout + p.stderr).strip()
        except (OSError, subprocess.TimeoutExpired) as e:
            return 127, str(e)

    def git_sync(self, message: str = "") -> dict:
        d = self.repo_dir()
        os.makedirs(os.path.join(d, "layouts"), exist_ok=True)
        for name, text in self.export_files().items():
            p = os.path.join(d, name)
            if not os.path.exists(p) or open(p, encoding="utf-8").read() != text:
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write(text)
        if not shutil.which("git"):
            return {"ok": True, "git": False, "note": "git לא מותקן: הקבצים נשמרו בלי היסטוריה"}
        if not os.path.isdir(os.path.join(d, ".git")):
            self.git("init", "-q")
            self.git("config", "user.email", "hub@localhost")
            self.git("config", "user.name", "tg-free-hub")
        self.git("add", "-A")
        rc, out = self.git("commit", "-q", "-m", message or f"features {time.strftime('%Y-%m-%d %H:%M')}")
        committed = rc == 0
        remote = str(features.cfg("adv_dev_git_sync", "remote", "") or "").strip()
        pushed = None
        if committed and remote:
            self.git("remote", "remove", "origin")
            self.git("remote", "add", "origin", remote)
            prc, pout = self.git("push", "-q", "origin", "HEAD:main", timeout=60)
            pushed = prc == 0
            if not pushed:
                log.warning("git push failed: %s", pout[-200:])
        return {"ok": True, "git": True, "committed": committed, "pushed": pushed}

    def git_log(self, n: int = 20) -> list[dict]:
        if not os.path.isdir(os.path.join(self.repo_dir(), ".git")):
            return []
        rc, out = self.git("log", f"-{n}", "--pretty=format:%h|%ct|%s", "--shortstat")
        items = []
        for line in out.splitlines():
            if "|" in line and line.count("|") >= 2:
                h, ts, msg = line.split("|", 2)
                items.append({"hash": h, "ts": int(ts), "msg": msg, "stat": ""})
            elif items and line.strip():
                items[-1]["stat"] = line.strip()
        return items

    # ================================================================ adv_dev_playground (a temporary manifest)
    def preview(self, states: dict, by: int = 0) -> str:
        clean = {k: v for k, v in (states or {}).items() if self.reg.has(k) and v in STATES}
        tok = secrets.token_urlsafe(10)
        now = time.time()
        self._previews = {t: x for t, x in self._previews.items() if now - x[0] < PREVIEW_TTL}
        self._previews[tok] = (now, clean)
        return tok

    def preview_manifest(self, token: str, v) -> dict:
        x = self._previews.get(token)
        if not x or time.time() - x[0] > PREVIEW_TTL:
            raise RegistryError("התצוגה פגה. פתחו אותה שוב")
        reg2 = copy.copy(self.reg)
        reg2._rows = {k: dict(f) for k, f in self.reg._rows.items()}
        for k, st in x[1].items():
            reg2._rows[k]["state"] = st
        pol2, lay2, core2 = copy.copy(self.core.policy), copy.copy(self.core.layouts), copy.copy(self.core)
        pol2.reg = reg2
        lay2.reg = reg2
        core2.reg, core2.policy, core2.layouts = reg2, pol2, lay2
        man = core2.ui_manifest(v)
        man["preview"] = True
        return man

    # ================================================================ adv_dev_telemetry_export
    def telemetry(self, days: int = 30) -> dict:
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
        reg = self.reg
        out = {"generated": int(time.time()), "days": days, "version": __import__("app.version", fromlist=["APP_VERSION"]).APP_VERSION,
               "states": reg.counts(), "levels": reg.level_counts(),
               "features_on": sorted(f["key"] for f in reg.all() if f["state"] == "on"),
               "usage": [{"key": r["key"], "day": r["day"], "n": r["n"]} for r in self.db.q(
                   "SELECT key, day, n FROM adv_feature_use WHERE day>=? ORDER BY day, key", (since,))],
               "funnels": [{k: f[k] for k in ("key", "seen", "tap", "done")} for f in self.funnels(days)],
               "feedback": self.votes(), "live_now": {k: v for k, v in self.hub.advm.live_now().items()}}
        try:
            n = lambda sql, a=(): self.db.one(sql, a)["c"]  # noqa: E731
            now = time.time()
            out["users"] = {"total": n("SELECT COUNT(*) c FROM users"), "active_7d": n("SELECT COUNT(*) c FROM users WHERE last_seen>?", (now - 7 * 86400,)),
                            "active_30d": n("SELECT COUNT(*) c FROM users WHERE last_seen>?", (now - 30 * 86400,))}
        except Exception:  # noqa: BLE001
            out["users"] = {}
        return out

    @staticmethod
    def telemetry_csv(t: dict) -> str:
        lines = ["key,day,uses"] + [f"{u['key']},{u['day']},{u['n']}" for u in t["usage"]]
        return "\n".join(lines) + "\n"

    # ================================================================ manifest: fresh ideas (👍👎), personal-layout marks
    def _post_manifest(self, v, man: dict) -> None:
        if on("adv_user_own_layout") and v.uid and v.surface in ("app", "mini"):
            free = set(self.free_slots().get(f"{v.surface}_home", []))
            mine = self._mine(v.uid, f"{v.surface}_home")
            hid = {tuple(x) for sid, p in (mine.get("slots") or {}).items() if sid in free for x in p.get("hidden", [])}
            if hid:
                man["entries"] = [e for e in man.get("entries", []) if (e["key"], e["id"]) not in hid]
        if on("adv_exp_feedback_inline") and v.uid:
            fr = self.fresh()
            mine = self.my_votes(v.uid)
            man["fresh"] = [{"key": k, "voted": mine.get(k, 0)} for k in fr if any(e["key"] == k for e in man.get("entries", []))]

    def _extras(self, v) -> dict:
        out = {}
        if on("adv_exp_feedback_inline") and v.uid:
            out["_fr"] = sorted(self.fresh())
        if (on("adv_exp_beta_group") or on("adv_exp_early_access_codes")) and v.uid:
            g = self.db.q("SELECT key FROM adv_code_grants WHERE user_id=? AND until>?", (int(v.uid), time.time()))
            out["_ea"] = sorted(r["key"] for r in g) + ([("beta" if self.is_beta(v.uid) else "")] if on("adv_exp_beta_group") else [])
        if on("adv_user_own_layout") and v.uid:
            r = self.db.one("SELECT updated_at FROM adv_user_layouts WHERE user_id=? AND surface=?", (int(v.uid), f"{v.surface}_home"))
            out["_ul"] = r["updated_at"] if r else 0
        return out

    def _changed(self, kind: str, keys: list[str]) -> None:
        if on("adv_dev_git_sync") and kind in ("state", "layout", "restore", "undo", "import", "level"):
            self._git_due = time.time() + 20            # a batch of changes = one commit

    # ================================================================ the background loop
    async def loop(self) -> None:
        await asyncio.sleep(30)
        while True:
            try:
                if self._git_due and time.time() >= self._git_due and on("adv_dev_git_sync"):
                    self._git_due = 0
                    await asyncio.to_thread(self.git_sync)
                rep = self.sunset_report()
                if rep:
                    await self.hub.notify_admins(rep)
                self.db.x("DELETE FROM adv_funnel WHERE day<?", (time.strftime("%Y-%m-%d", time.localtime(time.time() - 90 * 86400)),), mark_dirty=False)
            except Exception as e:  # noqa: BLE001
                log.warning("adv c loop: %s", e)
            await asyncio.sleep(15)


def register_entries() -> None:
    from .registry.surfaces import cmd, register_feature, row
    register_feature("adv_ops_status_page_features", app=[row("whatson", "מה זמין עכשיו", "pulse", "settings", "features.html", order=94, kind="settings_row")],
                     mini=[row("whatson", "מה זמין עכשיו", "pulse", "settings", "features.html", order=94, kind="settings_row")])
    register_feature("adv_exp_early_access_codes", bot=[cmd("code", "🎟 קוד גישה מוקדמת", order=113)])
