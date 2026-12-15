"""Wave 9, part B: the regular extensions of the banner, the layouts, the state engine and the surface adapter.
Each one is a switch, off by default; off = nothing happens and nothing shows.

Banner:   adv_banner_live_viewers (who is here now, per surface), adv_banner_tips (≤3 suggestions from a week of use),
          adv_banner_widgets (small live numbers, placed with the layout editor), adv_banner_per_admin (each admin's own)
Layouts:  adv_layout_schedule (another layout in the evening / on Shabbat), adv_layout_per_role (base ← role ← tag),
          adv_layout_per_device (phone / tablet / wide), adv_layout_snap_grid (editor), adv_layout_widgets_home (1×1 … 4×1),
          adv_layout_gesture_map (swipe / double / long press per button), adv_layout_copy_between (app → mini → bot)
States:   adv_state_per_user (user / tag / role overrides), adv_state_expire (on for two days, then back),
          adv_state_graph (who depends on whom), adv_state_cost_aware (AI, disk, Telegram next to every switch),
          adv_state_approval (a critical change waits for a second admin), adv_state_webhooks (every change to a URL / chat)
Adapter:  adv_adapt_usage_rank, adv_adapt_smart_defaults, adv_adapt_low_bandwidth, adv_adapt_conflict_resolve,
          adv_adapt_self_heal, adv_adapt_text_i18n, adv_adapt_dark_aware, adv_adapt_onboarding_gen, adv_adapt_whatsnew_gen
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time

from . import features
from .adv import _now_il, cron_parse, schedule_want
from .registry.layout import LAYOUT_KINDS, LAYOUT_SURFACES, TABBAR_MAX, validate
from .registry.store import STATES, RegistryError
from .registry import surfaces as sf

log = logging.getLogger("adv")
on = features.on

SCHEMA = """
CREATE TABLE IF NOT EXISTS adv_feature_use(key TEXT NOT NULL, day TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(key, day));
CREATE TABLE IF NOT EXISTS adv_taps(user_id INTEGER NOT NULL, key TEXT NOT NULL, entry TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,
  last REAL NOT NULL DEFAULT 0, PRIMARY KEY(user_id, key, entry));
CREATE TABLE IF NOT EXISTS adv_admin_banner(admin_id INTEGER PRIMARY KEY, json TEXT NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS adv_layout_rules(id INTEGER PRIMARY KEY AUTOINCREMENT, surface TEXT NOT NULL, version INTEGER NOT NULL,
  title TEXT NOT NULL DEFAULT '', days TEXT NOT NULL DEFAULT '', start TEXT NOT NULL DEFAULT '', end TEXT NOT NULL DEFAULT '',
  cron TEXT NOT NULL DEFAULT '', priority INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS adv_layout_variants(surface TEXT NOT NULL, layer TEXT NOT NULL, json TEXT NOT NULL,
  updated_at REAL NOT NULL, updated_by INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(surface, layer));
CREATE TABLE IF NOT EXISTS adv_overrides(key TEXT NOT NULL, subject TEXT NOT NULL, state TEXT NOT NULL, created_at REAL NOT NULL,
  created_by INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(key, subject));
CREATE TABLE IF NOT EXISTS adv_expire(key TEXT PRIMARY KEY, revert_to TEXT NOT NULL, revert_at REAL NOT NULL, set_to TEXT NOT NULL,
  created_by INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS adv_approvals(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, state TEXT NOT NULL,
  surface TEXT NOT NULL DEFAULT '', by_uid INTEGER NOT NULL, ts REAL NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  decided_by INTEGER NOT NULL DEFAULT 0, decided_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS adv_webhooks(id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL DEFAULT '', chat_id INTEGER NOT NULL DEFAULT 0,
  secret TEXT NOT NULL, kinds TEXT NOT NULL DEFAULT 'state', active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL,
  last_status TEXT NOT NULL DEFAULT '', fails INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS adv_entry_fail(key TEXT NOT NULL, entry TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, last REAL NOT NULL DEFAULT 0,
  hidden_until REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '', PRIMARY KEY(key, entry));
CREATE TABLE IF NOT EXISTS adv_strings(key TEXT NOT NULL, lang TEXT NOT NULL, text TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(key, lang));
CREATE TABLE IF NOT EXISTS adv_whatsnew(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, text TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft', created_at REAL NOT NULL, sent_at REAL NOT NULL DEFAULT 0, by_ai INTEGER NOT NULL DEFAULT 0);
"""

KEYS_B = ("adv_banner_live_viewers", "adv_banner_tips", "adv_banner_widgets", "adv_banner_per_admin", "adv_layout_schedule",
          "adv_layout_per_role", "adv_layout_per_device", "adv_layout_snap_grid", "adv_layout_widgets_home", "adv_layout_gesture_map",
          "adv_layout_copy_between", "adv_state_per_user", "adv_state_expire", "adv_state_graph", "adv_state_cost_aware",
          "adv_state_approval", "adv_state_webhooks", "adv_adapt_usage_rank", "adv_adapt_smart_defaults", "adv_adapt_low_bandwidth",
          "adv_adapt_conflict_resolve", "adv_adapt_self_heal", "adv_adapt_text_i18n", "adv_adapt_dark_aware",
          "adv_adapt_onboarding_gen", "adv_adapt_whatsnew_gen")
LIVE_TTL = 60
WIDGETS = {"users_now": "👥 עכשיו", "users_today": "📅 פעילים היום", "errors": "⚠️ שגיאות בשעה", "ai_cost": "🧠 AI החודש",
           "jobs": "⚙️ משימות", "disk": "💾 דיסק פנוי"}
DEVICES = {"phone": "📱 טלפון", "tablet": "📲 טאבלט", "wide": "🖥 מסך רחב"}
ROLES = {"admin": "מנהל", "editor": "עורך", "user": "משתמש"}
GESTURES = ("swipe_left", "swipe_right", "swipe_down", "double", "long")
G_ACTIONS = ("open", "share", "copy", "hide", "none")
G_HE = {"swipe_left": "החלקה שמאלה", "swipe_right": "החלקה ימינה", "swipe_down": "החלקה למטה", "double": "לחיצה כפולה", "long": "לחיצה ארוכה"}
FAIL_LIMIT, HIDE_FOR = 3, 6 * 3600
APPROVAL_TTL = 3600
LANGS = ("en", "ar", "ru")


def gesture_problems(surface: str, item: dict) -> tuple[list[str], list[str]]:
    """-> (errors that block, warnings) for the gesture map of one button."""
    errs, warns = [], []
    g = item.get("gestures") or {}
    if not isinstance(g, dict):
        return ["מפת מחוות לא תקינה"], []
    for k, act in g.items():
        if k not in GESTURES:
            errs.append(f"מחווה לא מוכרת: {k}")
        elif act not in G_ACTIONS:
            errs.append(f"פעולה לא מוכרת: {act}")
        elif k == "swipe_down" and surface.startswith("mini"):
            errs.append("החלקה למטה סוגרת את המיני-אפליקציה בטלגרם")
        elif k == "swipe_right":
            warns.append("החלקה ימינה מהקצה היא 'חזרה' באנדרואיד וב-iOS: עדיף באמצע הכפתור")
        elif k == "long" and act != "none":
            warns.append("לחיצה ארוכה ב-iOS פותחת לפעמים תפריט מערכת")
    return errs, warns


def _merge(base: dict, layer: dict) -> dict:
    """Slot-level inheritance: a slot in the layer replaces the slot with the same id; new slots are added."""
    out = {"slots": [dict(s) for s in base.get("slots", [])]}
    idx = {s.get("id"): i for i, s in enumerate(out["slots"])}
    for s in layer.get("slots", []):
        if s.get("id") in idx:
            out["slots"][idx[s["id"]]] = dict(s)
        else:
            out["slots"].insert(max(0, len(out["slots"]) - 1), dict(s))
    return out


def _luminance(hexc: str) -> float:
    def ch(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hexc[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def fit_color(color: str, bg: str, target: float = 4.5) -> str:
    """adv_adapt_dark_aware: the brand color lightened (on dark) or darkened (on light) until it reads."""
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    toward = 255 if _luminance(bg) < 0.5 else 0
    for step in range(0, 21):
        f = step / 20
        c = "#%02x%02x%02x" % tuple(round(x + (toward - x) * f) for x in (r, g, b))
        if contrast(c, bg) >= target:
            return c
    return "#ffffff" if toward else "#000000"


class AdvMore:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.core = hub.core
        self.reg = hub.core.reg
        self.layouts = hub.core.layouts
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.live: dict[str, dict[int, float]] = {"bot": {}, "app": {}, "mini": {}}
        self._ov: dict | None = None
        self._bypass = threading.local()
        self._tap_buf: dict = {}
        self.post_fn = None                    # tests replace the webhook sender
        self.core.post.append(self._post_manifest)
        self.core.extras.append(self._extras)
        self.core.layout_pick.append(self._pick)
        self.reg.gates.append(self._gate)
        self.reg.listeners.append(self._changed)
        self.reg.checks.append(self._check)
        register_entries()

    def _check(self, kind: str, data) -> list[str]:
        if kind != "layout" or not on("adv_layout_gesture_map"):
            return []
        surface, lay = data
        out = []
        for s in lay.get("slots", []) if isinstance(lay, dict) else []:
            for it in s.get("items", []) if isinstance(s, dict) else []:
                if isinstance(it, dict) and it.get("gestures"):
                    out += gesture_problems(surface, it)[0]
        return out

    # ================================================================ adv_banner_live_viewers
    def seen(self, surface: str, uid: int | None) -> None:
        if uid and surface in self.live:
            self.live[surface][int(uid)] = time.time()

    def live_now(self) -> dict:
        now = time.time()
        out = {}
        for s, d in self.live.items():
            for u in [u for u, t in d.items() if now - t > LIVE_TTL]:
                d.pop(u, None)
            out[s] = len(d)
        out["total"] = len(set().union(*[set(d) for d in self.live.values()]))
        return out

    # ================================================================ usage (tips, ranking, costs)
    def used(self, key: str | None, n: int = 1) -> None:
        if not key or not (on("adv_banner_tips") or on("adv_adapt_usage_rank") or on("adv_state_cost_aware")):
            return
        self.db.x("INSERT INTO adv_feature_use(key,day,n) VALUES(?,?,?) ON CONFLICT(key,day) DO UPDATE SET n=n+?",
                  (key, features.today(), n, n), mark_dirty=False)

    def uses(self, days: int = 30) -> dict[str, int]:
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
        return {r["key"]: r["n"] for r in self.db.q("SELECT key, SUM(n) n FROM adv_feature_use WHERE day>=? GROUP BY key", (since,))}

    def tap(self, uid: int, key: str, entry: str, surface: str = "mini") -> None:
        if not self.reg.has(key) and key not in sf.specs():
            return
        self.used(key)
        ad = getattr(self.hub, "advd", None)
        if ad is not None:
            ad.on_tap(uid, surface)                  # adv_layout_ab / adv_exp_ab_tests: a tap is a success
        if on("adv_adapt_usage_rank"):
            self.db.x("INSERT INTO adv_taps(user_id,key,entry,n,last) VALUES(?,?,?,1,?) ON CONFLICT(user_id,key,entry) "
                      "DO UPDATE SET n=n+1, last=?", (int(uid), key, entry[:40], time.time(), time.time()), mark_dirty=False)

    # ================================================================ adv_banner_tips
    def tips(self, force: bool = False) -> list[dict]:
        if not on("adv_banner_tips"):
            return []
        try:
            cache = json.loads(self.db.meta_get("adv:tips", "") or "{}")
        except ValueError:
            cache = {}
        if force or time.time() - cache.get("ts", 0) > 7 * 86400:
            cache = {"ts": time.time(), "items": self._compute_tips()}
            self.db.meta_set("adv:tips", json.dumps(cache, ensure_ascii=False))
        gone = set(json.loads(self.db.meta_get("adv:tips_dismissed", "") or "[]"))
        out = []
        for t in cache.get("items", []):
            if t["id"] in gone or not self.reg.has(t["key"]):
                continue
            st = self.reg.get(t["key"])["state"]
            if (t["action"] == "off" and st != "on") or (t["action"] == "on" and st == "on"):
                continue
            out.append(t)
        return out[:3]

    def _compute_tips(self) -> list[dict]:
        use30, use7 = self.uses(30), self.uses(7)
        now = time.time()
        out = []
        placed = set()
        for s in LAYOUT_SURFACES:
            lay = self.layouts.get(s)
            if lay["version"]:
                placed |= {it.get("feature_key") for sl in lay["layout"].get("slots", []) if sl.get("id") != "new" for it in sl.get("items", [])}
        specs = sf.specs()
        for f in self.reg.all():
            k = f["key"]
            if k.startswith(("adv_", "core_", "bug_")) or k not in specs or specs[k].core:
                continue
            ent = [e for es in specs[k].entries.values() for e in es if e.kind != "callback"]
            if f["state"] == "on" and ent and use30.get(k, 0) == 0 and now - (f["updated_at"] or 0) > 30 * 86400:
                out.append({"id": f"off:{k}", "key": k, "action": "off", "score": 1,
                            "text": f"אף אחד לא השתמש ב\"{f['name']}\" חודש. לכבות?"})
            if f["state"] == "on" and use7.get(k, 0) >= 20 and k not in placed:
                out.append({"id": f"pin:{k}", "key": k, "action": "layout", "score": use7[k],
                            "text": f"\"{f['name']}\" בשימוש גבוה ({use7[k]} בשבוע). להבליט בפריסה?"})
        try:
            for r in self.db.q("SELECT feature_key, COUNT(*) c FROM access_requests WHERE status='pending' GROUP BY feature_key HAVING c>=3"):
                if self.reg.has(r["feature_key"]) and self.reg.get(r["feature_key"])["state"] != "on":
                    out.append({"id": f"on:{r['feature_key']}", "key": r["feature_key"], "action": "on", "score": r["c"] * 10,
                                "text": f"\"{self.reg.get(r['feature_key'])['name']}\" מקבל הרבה בקשות ({r['c']}). להפעיל?"})
        except Exception:  # noqa: BLE001 - no requests table yet
            pass
        out.sort(key=lambda t: -t["score"])
        return out[:12]

    def tip_done(self, tid: str, by: int = 0, act: bool = True) -> dict:
        t = next((x for x in self.tips() if x["id"] == tid), None)
        if not t:
            raise RegistryError("ההצעה כבר לא רלוונטית")
        res = {}
        if act and t["action"] in ("on", "off"):
            res = self.reg.set_state(t["key"], t["action"], by, with_deps=True, force=True)
        gone = json.loads(self.db.meta_get("adv:tips_dismissed", "") or "[]")
        self.db.meta_set("adv:tips_dismissed", json.dumps((gone + [tid])[-200:]))
        return {"action": t["action"], "key": t["key"], "batch": res.get("batch")}

    # ================================================================ adv_banner_widgets + adv_banner_per_admin
    def widget_values(self) -> dict:
        now = time.time()
        out = {}
        out["users_now"] = {"value": self.live_now()["total"]}
        try:
            out["users_today"] = {"value": self.db.one("SELECT COUNT(*) c FROM users WHERE last_seen>?", (now - 86400,))["c"],
                                  "spark": [x[1] for x in json.loads(self.db.meta_get("adv:dau", "") or "[]")[-14:]]}
        except Exception:  # noqa: BLE001
            out["users_today"] = {"value": 0}
        try:
            from .admin_x import RING
            out["errors"] = {"value": sum(1 for r in list(RING.buf) if r["ts"] > now - 3600 and r["level"] in ("ERROR", "CRITICAL"))}
        except Exception:  # noqa: BLE001
            out["errors"] = {"value": 0}
        try:
            out["ai_cost"] = {"value": round(self.hub.admin.month_cost(), 2), "unit": "$"}
        except Exception:  # noqa: BLE001
            out["ai_cost"] = {"value": 0, "unit": "$"}
        J = getattr(self.hub, "jobs", None)
        out["jobs"] = {"value": sum(1 for j in (J.items.values() if J else []) if getattr(j, "active", False))}
        try:
            out["disk"] = {"value": self.hub.perf.status().get("disk_free_pct", 0), "unit": "%"}
        except Exception:  # noqa: BLE001
            out["disk"] = {"value": 0, "unit": "%"}
        return out

    def banner_layout(self, admin_id: int) -> dict:
        """The admin_banner layout this admin sees: their own (adv_banner_per_admin) or the shared one."""
        if on("adv_banner_per_admin"):
            r = self.db.one("SELECT json FROM adv_admin_banner WHERE admin_id=?", (int(admin_id),))
            if r:
                return json.loads(r["json"])
        return self.layouts.get("admin_banner")["layout"]

    def widgets(self, admin_id: int) -> dict:
        lay = self.banner_layout(admin_id)
        vals = self.widget_values()
        order = [it.get("entry") for s in lay.get("slots", []) for it in s.get("items", []) if it.get("feature_key") == "adv_banner_widgets"]
        if not order:
            order = list(WIDGETS)
        return {"items": [{"id": w, "label": WIDGETS[w], **vals.get(w, {"value": 0})} for w in order if w in WIDGETS],
                "own": bool(on("adv_banner_per_admin") and self.db.one("SELECT 1 FROM adv_admin_banner WHERE admin_id=?", (int(admin_id),)))}

    def save_my_banner(self, admin_id: int, layout: dict | None) -> dict:
        if layout is None:
            self.db.x("DELETE FROM adv_admin_banner WHERE admin_id=?", (int(admin_id),))
            return {"own": False}
        errs = validate("admin_banner", layout) or self.reg.problems("layout", ("admin_banner", layout))
        if errs:
            raise RegistryError("הפריסה לא תקינה: " + "; ".join(errs[:3]))
        self.db.x("INSERT OR REPLACE INTO adv_admin_banner(admin_id,json,updated_at) VALUES(?,?,?)",
                  (int(admin_id), json.dumps(layout, ensure_ascii=False), time.time()))
        return {"own": True}

    # ================================================================ layout variants: schedule, role, tag, device, admin
    def rules(self) -> list[dict]:
        t = _now_il()
        out = []
        for r in self.db.q("SELECT * FROM adv_layout_rules ORDER BY priority DESC, id"):
            d = dict(r)
            try:
                d["now"] = bool(schedule_want(d, t))
            except ValueError:
                d["now"] = False
            out.append(d)
        return out

    def add_rule(self, surface: str, version: int, title: str = "", days: str = "", start: str = "", end: str = "",
                 cron: str = "", priority: int = 0) -> int:
        if surface not in LAYOUT_SURFACES:
            raise RegistryError("משטח לא מוכר")
        if not self.db.one("SELECT 1 FROM layouts WHERE surface=? AND version=?", (surface, int(version))):
            raise RegistryError("אין גרסה כזו")
        if bool(start) != bool(end):
            raise RegistryError("צריך גם שעת התחלה וגם שעת סיום")
        try:
            if cron:
                cron_parse(cron)
            if start:
                schedule_want({"start": start, "end": end}, _now_il())
        except ValueError as e:
            raise RegistryError("תזמון לא תקין" + (f": {e}" if str(e) else "")) from None
        if not (days or start or cron):
            raise RegistryError("צריך ימים, שעות או cron")
        return self.db.x("INSERT INTO adv_layout_rules(surface,version,title,days,start,end,cron,priority) VALUES(?,?,?,?,?,?,?,?)",
                         (surface, int(version), title[:40], "".join(c for c in days if c in "0123456"), start, end, cron.strip(), int(priority)))

    def del_rule(self, rid: int) -> None:
        self.db.x("DELETE FROM adv_layout_rules WHERE id=?", (int(rid),))

    def _rule_now(self, surface: str):
        if not on("adv_layout_schedule"):
            return None
        t = _now_il()
        for r in self.db.q("SELECT * FROM adv_layout_rules WHERE surface=? AND active=1 ORDER BY priority DESC, id", (surface,)):
            try:
                if schedule_want(dict(r), t):
                    return r
            except ValueError:
                continue
        return None

    def variants(self, surface: str | None = None) -> list[dict]:
        rows = self.db.q("SELECT surface, layer, updated_at, updated_by FROM adv_layout_variants" + (" WHERE surface=?" if surface else "") +
                         " ORDER BY surface, layer", (surface,) if surface else ())
        return [dict(r) for r in rows]

    def variant(self, surface: str, layer: str) -> dict | None:
        r = self.db.one("SELECT json FROM adv_layout_variants WHERE surface=? AND layer=?", (surface, layer))
        return json.loads(r["json"]) if r else None

    def save_variant(self, surface: str, layer: str, layout: dict | None, by: int = 0) -> dict:
        if surface not in LAYOUT_SURFACES:
            raise RegistryError("משטח לא מוכר")
        kind, _, name = layer.partition(":")
        if kind not in ("role", "tag", "device") or not name or len(layer) > 40:
            raise RegistryError("שכבה לא מוכרת")
        if kind == "device" and name not in DEVICES:
            raise RegistryError("מכשיר לא מוכר")
        if layout is None:
            self.db.x("DELETE FROM adv_layout_variants WHERE surface=? AND layer=?", (surface, layer))
            self.reg._changed("layout", [surface])
            return {"deleted": True}
        errs = validate(surface, layout) or self.reg.problems("layout", (surface, layout))
        if errs:
            raise RegistryError("הפריסה לא תקינה: " + "; ".join(errs[:3]))
        self.db.x("INSERT OR REPLACE INTO adv_layout_variants(surface,layer,json,updated_at,updated_by) VALUES(?,?,?,?,?)",
                  (surface, layer, json.dumps(layout, ensure_ascii=False), time.time(), int(by or 0)))
        self.reg._audit(self.reg._batch(), by, "layout", surface, "", f"variant {layer}")
        self.reg._changed("layout", [surface])
        return {"surface": surface, "layer": layer}

    def _layers(self, v) -> list[str]:
        out = []
        if on("adv_layout_per_device") and getattr(v, "device", "") in DEVICES:
            out.append("device:" + v.device)
        if on("adv_layout_per_role") and v.uid:
            role = "admin" if v.is_admin else (self.hub.admin.role(v.uid) or "user")
            out.append("role:" + role)
            try:
                tags = [r["tag"] for r in self.db.q("SELECT t.tag FROM user_tags t LEFT JOIN uc_groups g ON g.tag=t.tag WHERE t.user_id=? "
                                                     "ORDER BY COALESCE(g.priority,0), t.tag", (int(v.uid),))]
            except Exception:  # noqa: BLE001
                tags = []
            out += ["tag:" + t for t in tags]
        return out

    def _pick(self, v, name: str):
        if name == "admin_banner" and on("adv_banner_per_admin") and v.uid:
            r = self.db.one("SELECT json FROM adv_admin_banner WHERE admin_id=?", (int(v.uid),))
            if r:
                return json.loads(r["json"])
        base = None
        rule = self._rule_now(name)
        if rule is not None:
            base = self.layouts.get(name, rule["version"])["layout"]
        layers = [x for x in self._layers(v) if self.db.one("SELECT 1 FROM adv_layout_variants WHERE surface=? AND layer=?", (name, x))]
        if not layers:
            return base
        lay = base if base is not None else self.layouts.get(name)["layout"]
        for x in layers:                      # device first, then role, then tags by priority: the most specific wins
            lay = _merge(lay, self.variant(name, x) or {})
        return lay

    def _extras(self, v) -> dict:
        out = {}
        if on("adv_layout_schedule"):
            ids = []
            for s in LAYOUT_SURFACES:
                r = self._rule_now(s)
                if r is not None:
                    ids.append(r["id"])
            if ids:
                out["_ls"] = ids
        if on("adv_layout_per_device") or on("adv_layout_per_role"):
            out["_lv"] = "|".join(self._layers(v))
        if on("adv_adapt_text_i18n"):
            out["_lang"] = getattr(v, "lang", "he")
        if on("adv_adapt_self_heal"):
            out["_sh"] = sorted(f"{r['key']}/{r['entry']}" for r in self._broken())
        if on("adv_adapt_smart_defaults") and v.uid and not v.is_admin:
            out["_sd"] = self.stage(v.uid)
        if on("adv_adapt_usage_rank") and v.uid:
            r = self.db.one("SELECT COALESCE(SUM(n),0) n FROM adv_taps WHERE user_id=?", (int(v.uid),))
            out["_ur"] = int(r["n"] // 5) if r else 0                     # re-rank only every few taps
        if on("adv_adapt_dark_aware"):
            out["dark_aware"] = self.brand_colors()
        if on("adv_banner_live_viewers") and v.is_admin:
            pass                                                         # (the live count is polled by the panel, not part of the ETag)
        return out

    def copy_layout(self, src: str, dst: str, by: int = 0) -> dict:
        """adv_layout_copy_between: the order of src applied to dst, adapted to dst's kinds and limits (a draft)."""
        if src not in LAYOUT_SURFACES or dst not in LAYOUT_SURFACES or src == dst:
            raise RegistryError("משטחים לא תקינים")
        a = self.layouts.get(src)["layout"]
        base, kinds = LAYOUT_SURFACES[dst], LAYOUT_KINDS[dst]
        avail = {}
        for k, sp in sf.specs().items():
            for e in sp.entries.get(base, []):
                if e.kind in kinds:
                    avail.setdefault(k, []).append(e)
        from .registry.layout import default_layout
        out = default_layout(dst)
        slots = {s["id"]: s for s in out["slots"]}
        for s in out["slots"]:
            s["items"] = []
        moved, skipped, used = [], [], set()
        for s in a.get("slots", []):
            for it in s.get("items", []):
                k = it.get("feature_key")
                cands = [e for e in avail.get(k, []) if (k, e.id) not in used]
                if not cands:
                    skipped.append({"key": k, "entry": it.get("entry"), "why": "אין לתכונה כפתור במשטח הזה"})
                    continue
                e = next((c for c in cands if c.id == it.get("entry")), cands[0])
                sid = s.get("id") if s.get("id") in slots and not str(s.get("id")).startswith("folder:") else (e.slot or "new")
                dest = slots.get(sid) or slots["new"]
                mx = dest.get("max") or (TABBAR_MAX if dst.endswith("tabbar") else 0)
                if mx and len(dest["items"]) >= mx:
                    skipped.append({"key": k, "entry": e.id, "why": f"באזור {dest.get('title', dest['id'])} מותר עד {mx}"})
                    continue
                size = it.get("size", "m")
                if size not in ("s", "m", "l"):
                    size = "l" if size in ("2x2", "4x1") else "m"
                dest["items"].append({"feature_key": k, "entry": e.id, "label": it.get("label", "")[:40] if e.kind not in ("command",) else "",
                                      "icon": it.get("icon", ""), "size": size, "row": len(dest["items"]), "col": 0, "roles": e.roles})
                used.add((k, e.id))
                moved.append({"key": k, "entry": e.id, "slot": dest["id"]})
        errs = validate(dst, out)
        if errs:
            raise RegistryError("ההעתקה לא עברה בדיקה: " + "; ".join(errs[:3]))
        v = self.layouts.save(dst, out, by, f"הועתק מ-{src}")
        return {**v, "moved": moved, "skipped": skipped}

    # ================================================================ adv_state_per_user
    def _overrides(self) -> dict:
        if self._ov is None:
            self._ov = {}
            for r in self.db.q("SELECT key, subject, state FROM adv_overrides"):
                self._ov.setdefault(r["key"], {})[r["subject"]] = r["state"]
        return self._ov

    def override(self, uid: int, key: str):
        """True / False for this user (user > tag > role), None = no override."""
        if not on("adv_state_per_user") or not uid:
            return None
        o = self._overrides().get(key)
        if not o:
            return None
        st = o.get(f"u:{uid}")
        if st is None:
            try:
                tags = [r["tag"] for r in self.db.q("SELECT t.tag FROM user_tags t LEFT JOIN uc_groups g ON g.tag=t.tag WHERE t.user_id=? "
                                                     "ORDER BY COALESCE(g.priority,0) DESC", (int(uid),))]
            except Exception:  # noqa: BLE001
                tags = []
            st = next((o[f"t:{t}"] for t in tags if f"t:{t}" in o), None)
        if st is None:
            role = "admin" if uid in self.hub.s.admin_ids else (self.hub.admin.role(uid) or "user")
            st = o.get(f"r:{role}")
        return None if st is None else st == "on"

    def overrides(self) -> list[dict]:
        names = {f["key"]: f["name"] for f in self.reg.all()}
        return [dict(r, name=names.get(r["key"], r["key"])) for r in self.db.q("SELECT * FROM adv_overrides ORDER BY key, subject")]

    def set_override(self, key: str, subject: str, state: str | None, by: int = 0) -> None:
        self.reg.get(key)
        kind, _, val = subject.partition(":")
        if kind not in ("u", "t", "r") or not val or (kind == "u" and not val.lstrip("-").isdigit()) or (kind == "r" and val not in ROLES):
            raise RegistryError("נושא לא תקין: u:<מספר>, t:<תגית> או r:admin|editor|user")
        if state is None:
            self.db.x("DELETE FROM adv_overrides WHERE key=? AND subject=?", (key, subject))
        else:
            if state not in ("on", "off"):
                raise RegistryError("מצב לא מוכר")
            self.db.x("INSERT OR REPLACE INTO adv_overrides(key,subject,state,created_at,created_by) VALUES(?,?,?,?,?)",
                      (key, subject, state, time.time(), int(by or 0)))
        self._ov = None
        self.reg._audit(self.reg._batch(), by, "override", key, subject, state or "—")
        self.reg._changed("prefs", [key])

    # ================================================================ adv_state_expire
    def set_temp(self, key: str, state: str, hours: float, by: int = 0) -> dict:
        f = self.reg.get(key)
        if state not in STATES or not (0 < hours <= 24 * 60):
            raise RegistryError("זמן או מצב לא תקינים")
        prev = f["state"]
        cur = self.db.one("SELECT revert_to FROM adv_expire WHERE key=?", (key,))
        if cur:
            prev = cur["revert_to"]                      # extending keeps the real "before"
        res = self.reg.set_state(key, state, by, with_deps=True, force=True) if f["state"] != state else {}
        self.db.x("INSERT OR REPLACE INTO adv_expire(key,revert_to,revert_at,set_to,created_by) VALUES(?,?,?,?,?)",
                  (key, prev, time.time() + hours * 3600, state, int(by or 0)))
        return {"key": key, "revert_to": prev, "revert_at": time.time() + hours * 3600, "batch": res.get("batch")}

    def expiring(self) -> list[dict]:
        names = {f["key"]: f["name"] for f in self.reg.all()}
        return [dict(r, name=names.get(r["key"], r["key"])) for r in self.db.q("SELECT * FROM adv_expire ORDER BY revert_at")]

    def cancel_temp(self, key: str) -> None:
        self.db.x("DELETE FROM adv_expire WHERE key=?", (key,))

    def tick_expire(self, now: float | None = None) -> list[tuple[str, str]]:
        if not on("adv_state_expire"):
            return []
        now = now or time.time()
        done = []
        for r in self.db.q("SELECT * FROM adv_expire WHERE revert_at<=?", (now,)):
            self.db.x("DELETE FROM adv_expire WHERE key=?", (r["key"],))
            if self.reg.has(r["key"]) and self.reg.get(r["key"])["state"] != r["revert_to"]:
                try:
                    self.reg.set_state(r["key"], r["revert_to"], 0, with_deps=True, force=True)
                    done.append((r["key"], r["revert_to"]))
                except RegistryError as e:
                    log.warning("expire %s: %s", r["key"], e)
        return done

    # ================================================================ adv_state_graph
    def graph(self) -> dict:
        reg = self.reg
        nodes, edges = {}, []
        for f in reg.all():
            for r in f["requires"]:
                if reg.has(r):
                    edges.append({"from": f["key"], "to": r, "kind": "requires"})
                    nodes[f["key"]] = nodes[r] = 1
            for c in f.get("conflicts") or []:
                if reg.has(c) and f["key"] < c:
                    edges.append({"from": f["key"], "to": c, "kind": "conflicts"})
                    nodes[f["key"]] = nodes[c] = 1
        return {"nodes": [{"id": k, "name": reg.get(k)["name"], "state": reg.get(k)["state"], "on": reg.is_on(k),
                           "cat": features.CATALOG[k].cat if k in features.CATALOG else ""} for k in sorted(nodes)],
                "edges": edges}

    # ================================================================ adv_state_cost_aware
    AI_CATS, TG_CATS = ("ai", "ai2"), ("notify", "notify2", "growth")
    DISK_W = ("download", "backup", "cache", "cover", "image", "poster", "record", "snapshot", "history", "apk", "export", "zip", "webp")
    TG_W = ("broadcast", "digest", "notify", "remind", "weekly", "daily", "alert", "announce", "push")
    CPU_W = ("scan", "ffmpeg", "waveform", "transcode", "fts", "thumbnail", "check", "index", "transcribe", "classify")

    def cost_hints(self, key: str) -> list[str]:
        cat = features.CATALOG[key].cat if key in features.CATALOG else ""
        out = []
        if cat in self.AI_CATS or key.startswith("ai_") or "_ai_" in key:
            out.append("ai")
        if any(w in key for w in self.DISK_W):
            out.append("disk")
        if cat in self.TG_CATS or any(w in key for w in self.TG_W):
            out.append("tg")
        if any(w in key for w in self.CPU_W):
            out.append("cpu")
        return out

    def costs(self) -> dict:
        use = self.uses(30)
        try:
            month = float(self.hub.admin.month_cost())
        except Exception:  # noqa: BLE001
            month = 0.0
        hints = {f["key"]: self.cost_hints(f["key"]) for f in self.reg.all()}
        ai_keys = [k for k, h in hints.items() if "ai" in h and self.reg.is_on(k)]
        ai_use = sum(use.get(k, 0) for k in ai_keys) or 0
        disk = {}
        data = os.environ.get("HUB_DATA", "data")
        for d in ("cover_cache", "img_cache", "backups", "downloads", "cache", "apk"):
            p = os.path.join(data, d)
            if os.path.isdir(p):
                tot = 0
                for root, _, files in os.walk(p):
                    for fn in files:
                        try:
                            tot += os.path.getsize(os.path.join(root, fn))
                        except OSError:
                            pass
                disk[d] = round(tot / 1048576, 1)
        out = {}
        for k, h in hints.items():
            if not h and not use.get(k):
                continue
            d = {"hints": h, "uses_30d": use.get(k, 0)}
            if "ai" in h and month:
                d["ai_usd_month"] = round(month * (use.get(k, 0) / ai_use) if ai_use else month / max(1, len(ai_keys)), 3)
            out[k] = d
        return {"items": out, "ai_month": round(month, 2), "disk_mb": disk}

    # ================================================================ adv_state_approval (a gate on set_many)
    def _gate(self, changes: list, by: int, surface: str | None) -> None:
        if not on("adv_state_approval") or not by or getattr(self._bypass, "on", False):
            return
        admins = set(self.hub.s.admin_ids)
        if len(admins) < 2:
            return
        crit = self.hub.adv.critical()
        hit = [(k, new) for k, old, new in changes if k in crit]
        if not hit:
            return
        ids = []
        for k, new in hit:
            ids.append(self.db.x("INSERT INTO adv_approvals(key,state,surface,by_uid,ts) VALUES(?,?,?,?,?)",
                                 (k, new, surface or "", int(by), time.time())))
        names = ", ".join(self.reg.get(k)["name"] for k, _ in hit)
        for aid, (k, new) in zip(ids, hit):
            txt = f"🔐 מנהל {by} מבקש {'להפעיל' if new == 'on' else 'לכבות'} תכונה קריטית: {self.reg.get(k)['name']} ({k}). תוקף: שעה."
            btn = {"inline_keyboard": [[{"text": "✅ אשר", "callback_data": f"av:ap:{aid}:1"}, {"text": "✋ דחה", "callback_data": f"av:ap:{aid}:0"}]]}
            for a in admins - {by}:
                self.hub._spawn(self._tell(a, txt, btn))
        raise RegistryError(f"שינוי של תכונה קריטית ({names}) מחכה לאישור של מנהל נוסף. נשלחה בקשה (#{', #'.join(map(str, ids))}).")

    async def _tell(self, chat: int, text: str, markup=None) -> None:
        try:
            await self.hub.tg.send_message(chat, text, **({"reply_markup": markup} if markup else {}))
        except Exception as e:  # noqa: BLE001
            log.warning("approval notice: %s", e)

    def approvals(self) -> list[dict]:
        self.db.x("UPDATE adv_approvals SET status='expired' WHERE status='pending' AND ts<?", (time.time() - APPROVAL_TTL,))
        names = {f["key"]: f["name"] for f in self.reg.all()}
        return [dict(r, name=names.get(r["key"], r["key"])) for r in self.db.q("SELECT * FROM adv_approvals ORDER BY id DESC LIMIT 40")]

    def decide(self, aid: int, by: int, ok: bool) -> dict:
        self.approvals()
        r = self.db.one("SELECT * FROM adv_approvals WHERE id=?", (int(aid),))
        if not r or r["status"] != "pending":
            raise RegistryError("הבקשה כבר טופלה או פגה")
        if int(by) == r["by_uid"]:
            raise RegistryError("צריך מנהל אחר לאישור")
        self.db.x("UPDATE adv_approvals SET status=?, decided_by=?, decided_at=? WHERE id=?", ("approved" if ok else "refused", int(by), time.time(), int(aid)))
        res = {}
        if ok:
            self._bypass.on = True
            try:
                res = self.reg.set_state(r["key"], r["state"], r["by_uid"], with_deps=True, force=True, surface=r["surface"] or None)
            finally:
                self._bypass.on = False
        self.hub._spawn(self._tell(r["by_uid"], f"{'✅ אושר' if ok else '✋ נדחה'}: {'הפעלה' if r['state'] == 'on' else 'כיבוי'} של {r['key']} (מנהל {by})."))
        return {"status": "approved" if ok else "refused", "batch": res.get("batch")}

    # ================================================================ adv_state_webhooks
    def webhooks(self) -> list[dict]:
        return [{**dict(r), "secret": r["secret"][:4] + "…"} for r in self.db.q("SELECT * FROM adv_webhooks ORDER BY id")]

    def add_webhook(self, url: str = "", chat_id: int = 0, kinds: str = "state") -> dict:
        url = url.strip()
        if url and not url.startswith("https://"):
            raise RegistryError("כתובת webhook חייבת להתחיל ב-https://")
        if not url and not chat_id:
            raise RegistryError("צריך כתובת או מזהה ערוץ")
        sec = secrets.token_hex(16)
        wid = self.db.x("INSERT INTO adv_webhooks(url,chat_id,secret,kinds,created_at) VALUES(?,?,?,?,?)",
                        (url[:300], int(chat_id or 0), sec, kinds[:60] or "state", time.time()))
        return {"id": wid, "secret": sec}

    def del_webhook(self, wid: int) -> None:
        self.db.x("DELETE FROM adv_webhooks WHERE id=?", (int(wid),))

    @staticmethod
    def sign(secret: str, body: bytes) -> str:
        return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

    async def deliver(self, event: dict) -> int:
        n = 0
        body = json.dumps(event, ensure_ascii=False, sort_keys=True).encode()
        for w in self.db.q("SELECT * FROM adv_webhooks WHERE active=1"):
            if event["event"] not in w["kinds"].split(",") and "all" not in w["kinds"].split(","):
                continue
            status = ""
            try:
                if w["url"]:
                    headers = {"Content-Type": "application/json", "X-Hub-Signature-256": self.sign(w["secret"], body),
                               "X-Hub-Event": event["event"]}
                    if self.post_fn is not None:
                        code = await self.post_fn(w["url"], body, headers)
                    else:
                        r = await self.hub.tg.client.post(w["url"], content=body, headers=headers, timeout=10)
                        code = getattr(r, "status_code", 0)
                    status = str(code)
                if w["chat_id"]:
                    await self.hub.tg.send_message(w["chat_id"], self.event_text(event))
                    status = (status + " tg").strip()
                self.db.x("UPDATE adv_webhooks SET last_status=?, fails=0 WHERE id=?", (status, w["id"]), mark_dirty=False)
                n += 1
            except Exception as e:  # noqa: BLE001
                fails = w["fails"] + 1
                self.db.x("UPDATE adv_webhooks SET last_status=?, fails=?, active=? WHERE id=?",
                          (f"error: {str(e)[:80]}", fails, 0 if fails >= 20 else 1, w["id"]), mark_dirty=False)
        return n

    def event_text(self, ev: dict) -> str:
        names = [self.reg.get(k)["name"] if self.reg.has(k) else k for k in ev.get("keys", [])[:10]]
        head = {"state": "🔀 שינוי מתגים", "layout": "🧱 שינוי פריסה", "restore": "♻️ שחזור", "undo": "↩️ ביטול", "import": "📥 ייבוא",
                "level": "👤 שליטת משתמש"}.get(ev["event"], ev["event"])
        st = ev.get("states") or {}
        return head + ":\n" + "\n".join(f"• {n}" + (f" → {st.get(k)}" if st.get(k) else "") for k, n in zip(ev.get("keys", []), names))

    # ================================================================ listener: conflicts, what's new, webhooks
    def _changed(self, kind: str, keys: list[str]) -> None:
        if on("adv_state_webhooks") and kind in ("state", "layout", "restore", "undo", "import", "level"):
            ev = {"event": kind, "keys": list(keys)[:100], "ts": int(time.time()), "rev": self.reg.rev(),
                  "states": {k: self.reg.get(k)["state"] for k in keys if self.reg.has(k)}}
            self.hub._spawn(self.deliver(ev))
        if kind in ("state", "restore", "import", "undo"):
            if on("adv_adapt_conflict_resolve"):
                self.resolve_conflicts()
            if on("adv_adapt_whatsnew_gen"):
                for k in keys:
                    if self.reg.has(k) and self.reg.get(k)["state"] == "on":
                        self.draft_whatsnew(k)

    # ================================================================ adv_adapt_conflict_resolve
    def resolve_conflicts(self) -> list[dict]:
        reg, done = self.reg, []
        crit = self.hub.adv.critical()
        for f in reg.all():
            if f["state"] != "on":
                continue
            for c in reg.conflicts_on(f["key"]) if hasattr(reg, "conflicts_on") else []:
                if not reg.has(c) or reg.get(c)["state"] != "on" or reg.get(f["key"])["state"] != "on":
                    continue
                a, b = reg.get(f["key"]), reg.get(c)
                # the safe choice: keep the critical one; otherwise keep the one that was on first (the newer change goes)
                if (a["key"] in crit) != (b["key"] in crit):
                    off = b if a["key"] in crit else a
                else:
                    off = a if (a["updated_at"] or 0) >= (b["updated_at"] or 0) else b
                keep = b if off is a else a
                try:
                    reg.set_state(off["key"], "off", 0, force=True)
                except RegistryError:
                    continue
                done.append({"off": off["key"], "keep": keep["key"]})
                btn = {"inline_keyboard": [[{"text": f"🔁 להשאיר את {off['name'][:20]} במקום", "callback_data": f"av:sw:{off['key']}:{keep['key']}"[:64]}]]}
                self.hub._spawn(self.hub.notify_admins(f"⚖️ \"{a['name']}\" ו-\"{b['name']}\" סותרים. השארתי את \"{keep['name']}\" וכיביתי את \"{off['name']}\".", btn))
        return done

    def swap_conflict(self, turn_on: str, turn_off: str, by: int = 0) -> dict:
        self.reg.set_state(turn_off, "off", by, force=True)
        return self.reg.set_state(turn_on, "on", by, with_deps=True)

    # ================================================================ adv_adapt_self_heal
    def entry_failed(self, key: str, entry: str, error: str = "") -> bool:
        """-> True when this failure hid the button (third in a row)."""
        if not on("adv_adapt_self_heal") or not key:
            return False
        now = time.time()
        r = self.db.one("SELECT * FROM adv_entry_fail WHERE key=? AND entry=?", (key, entry))
        n = (r["n"] if r and now - r["last"] < 3600 else 0) + 1
        hide = n >= FAIL_LIMIT
        self.db.x("INSERT OR REPLACE INTO adv_entry_fail(key,entry,n,last,hidden_until,last_error) VALUES(?,?,?,?,?,?)",
                  (key, entry[:40], n, now, now + HIDE_FOR if hide else (r["hidden_until"] if r else 0), error[:200]), mark_dirty=False)
        if hide and not (r and r["hidden_until"] > now):
            name = self.reg.get(key)["name"] if self.reg.has(key) else key
            self.hub._spawn(self.hub.notify_admins(f"🩹 הכפתור \"{name}\" ({entry}) נכשל {n} פעמים ברצף והוסתר ל-6 שעות. "
                                                   f"שגיאה: {error[:120]}\nאחרי תיקון: 🛰 מתקדם ← כפתורים מוסתרים."))
            self.reg._bump()
        return hide

    def entry_ok(self, key: str, entry: str) -> None:
        if on("adv_adapt_self_heal"):
            self.db.x("UPDATE adv_entry_fail SET n=0 WHERE key=? AND entry=? AND n>0", (key, entry), mark_dirty=False)

    def _broken(self) -> list:
        return self.db.q("SELECT * FROM adv_entry_fail WHERE hidden_until>?", (time.time(),))

    def broken(self, key: str, entry: str) -> bool:
        if not on("adv_adapt_self_heal"):
            return False
        return bool(self.db.one("SELECT 1 FROM adv_entry_fail WHERE key=? AND entry=? AND hidden_until>?", (key, entry, time.time())))

    def heal(self, key: str, entry: str) -> None:
        self.db.x("DELETE FROM adv_entry_fail WHERE key=? AND entry=?", (key, entry))
        self.reg._bump()

    def broken_list(self) -> list[dict]:
        names = {f["key"]: f["name"] for f in self.reg.all()}
        return [dict(r, name=names.get(r["key"], r["key"])) for r in self._broken()]

    # ================================================================ adv_adapt_smart_defaults
    def stage(self, uid: int) -> int:
        """1 = new (simple), 2 = getting used to it, 3 = everything."""
        try:
            r = self.db.one("SELECT first_seen, uses FROM users WHERE id=?", (int(uid),))
        except Exception:  # noqa: BLE001
            r = None
        if not r:
            return 1
        days = (time.time() - r["first_seen"]) / 86400
        d1 = float(features.cfg("adv_adapt_smart_defaults", "days_simple", 3))
        d2 = float(features.cfg("adv_adapt_smart_defaults", "days_full", 14))
        u2 = int(features.cfg("adv_adapt_smart_defaults", "uses_full", 30))
        if days >= d2 or r["uses"] >= u2:
            return 3
        if days >= d1 or r["uses"] >= u2 // 3:
            return 2
        return 1

    @staticmethod
    def _tier(f: dict) -> int:
        try:
            return int(f.get("tier") or 1)
        except (TypeError, ValueError):
            return 1

    # ================================================================ adv_adapt_text_i18n
    def strings(self, lang: str | None = None) -> dict:
        rows = self.db.q("SELECT * FROM adv_strings" + (" WHERE lang=?" if lang else ""), (lang,) if lang else ())
        return {(r["key"], r["lang"]): r["text"] for r in rows}

    def set_string(self, key: str, lang: str, text: str) -> None:
        if lang not in LANGS:
            raise RegistryError("שפה לא נתמכת")
        if not text.strip():
            self.db.x("DELETE FROM adv_strings WHERE key=? AND lang=?", (key, lang))
        else:
            self.db.x("INSERT OR REPLACE INTO adv_strings(key,lang,text,updated_at) VALUES(?,?,?,?)", (key[:120], lang, text.strip()[:200], time.time()))
        self.reg._bump()

    def string_table(self, lang: str = "en") -> list[dict]:
        tr = self.strings(lang)
        out = []
        for k, sp in sf.specs().items():
            for s, es in sp.entries.items():
                for e in es:
                    if e.kind == "callback" or not e.label:
                        continue
                    sk = f"{k}.{e.id}.label"
                    if any(x["key"] == sk for x in out):
                        continue
                    out.append({"key": sk, "he": e.label, "text": tr.get((sk, lang), ""), "feature": k})
        return out

    # ================================================================ adv_adapt_dark_aware
    def brand_colors(self) -> dict:
        try:
            b = self.hub.admin.branding()
        except Exception:  # noqa: BLE001
            b = {}
        c = (b or {}).get("color") or ""
        if not (isinstance(c, str) and len(c) == 7 and c.startswith("#")):
            return {}
        dark, light = fit_color(c, "#0f1218"), fit_color(c, "#f6f7f4")
        ink = lambda x: "#06201b" if _luminance(x) > 0.35 else "#ffffff"  # noqa: E731
        return {"dark": dark, "light": light, "ink_dark": ink(dark), "ink_light": ink(light)}

    # ================================================================ adv_adapt_onboarding_gen
    def onboarding(self, v) -> list[dict]:
        man = self.core.ui_manifest(v)
        reg = self.reg
        rows = [e for e in man["entries"] if e["kind"] in ("tab", "home_row", "card", "settings_row") and not sf.specs()[e["key"]].core]
        rows.sort(key=lambda e: (self._tier(reg.get(e["key"])) if reg.has(e["key"]) else 9, e["order"]))
        steps = [{"title": "👋 ברוכים הבאים", "text": "כאן מוצאים סרטים, מוזיקה וקבצים, ומבקשים מה-AI עזרה."}]
        seen = set()
        for e in rows:
            if e["key"] in seen:
                continue
            seen.add(e["key"])
            desc = features.CATALOG[e["key"]].desc if e["key"] in features.CATALOG else ""
            steps.append({"title": ((e.get("icon") + " ") if e.get("icon") and len(e["icon"]) <= 2 else "") + e["label"], "text": desc[:160], "key": e["key"]})
            if len(steps) >= 5:
                break
        steps.append({"title": "⚙️ הכל מתאים לכם", "text": "בכפתור ההגדרות: גודל טקסט, ערכת נושא ומה מופיע במסך."})
        return steps

    # ================================================================ adv_adapt_whatsnew_gen
    def draft_whatsnew(self, key: str) -> int | None:
        f = self.reg.get(key)
        if key.startswith(("adv_", "core_", "bug_")) or key in features.FIXED or not (f["build_status"] == "built" or key in features.LIVE):
            return None
        if not set(f["surfaces"]) & {"bot", "app", "mini"}:
            return None
        if self.db.one("SELECT 1 FROM adv_whatsnew WHERE key=? AND created_at>?", (key, time.time() - 30 * 86400)):
            return None
        desc = features.CATALOG[key].desc if key in features.CATALOG else ""
        text = f"✨ חדש: {f['name']}\n{desc}".strip()
        return self.db.x("INSERT INTO adv_whatsnew(key,text,created_at) VALUES(?,?,?)", (key, text[:900], time.time()))

    def whatsnew(self, status: str = "draft") -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT * FROM adv_whatsnew WHERE status=? ORDER BY id DESC LIMIT 30", (status,))]

    async def ai_rewrite(self, wid: int) -> str:
        r = self.db.one("SELECT * FROM adv_whatsnew WHERE id=?", (int(wid),))
        if not r:
            raise RegistryError("אין טיוטה כזו")
        text = await self.hub.aix.ask(
            "כתוב הודעת 'מה חדש' קצרה (עד 3 שורות, עברית פשוטה, אימוג'י אחד בהתחלה) למשתמשים על התכונה הזו:\n" + r["text"],
            system="אתה כותב הודעות עדכון קצרות וחמות לאפליקציה. בלי הבטחות ובלי פרטים שלא נאמרו.", max_tokens=220)
        if text:
            self.db.x("UPDATE adv_whatsnew SET text=?, by_ai=1 WHERE id=?", (text[:900], int(wid)))
        return text

    def edit_whatsnew(self, wid: int, text: str) -> None:
        self.db.x("UPDATE adv_whatsnew SET text=? WHERE id=? AND status='draft'", (text.strip()[:900], int(wid)))

    def send_whatsnew(self, wid: int, by: int = 0, target: str = "all") -> dict:
        r = self.db.one("SELECT * FROM adv_whatsnew WHERE id=? AND status='draft'", (int(wid),))
        if not r:
            raise RegistryError("הטיוטה כבר נשלחה או נמחקה")
        try:
            bid = self.hub.admin.bc_create(r["text"], target, by)
            self.hub.admin.bc_start(bid)
        except ValueError as e:
            raise RegistryError(f"השליחה לא אפשרית: {e} (צריך את ההודעות לכולם, broadcast)") from None
        self.db.x("UPDATE adv_whatsnew SET status='sent', sent_at=? WHERE id=?", (time.time(), int(wid)))
        return {"broadcast": bid}

    def drop_whatsnew(self, wid: int) -> None:
        self.db.x("UPDATE adv_whatsnew SET status='dropped' WHERE id=?", (int(wid),))

    # ================================================================ the manifest: per user, ranking, stage, gestures, i18n
    def _post_manifest(self, v, man: dict) -> None:
        ents = man.get("entries", [])
        if on("adv_adapt_self_heal"):
            bad = {(r["key"], r["entry"]) for r in self._broken()}
            if bad:
                keep = [e for e in ents if (e["key"], e["id"]) not in bad]
                if v.is_admin:
                    man.setdefault("hidden", []).extend({"key": e["key"], "id": e["id"], "hidden_reason": "failing"} for e in ents if (e["key"], e["id"]) in bad)
                ents = keep
        if on("adv_adapt_smart_defaults") and v.uid and not v.is_admin:
            st = self.stage(v.uid)
            if st < 3:
                lim = 1 if st == 1 else 2
                keep = []
                for e in ents:
                    f = self.reg.get(e["key"]) if self.reg.has(e["key"]) else None
                    if f is None or sf.specs()[e["key"]].core or self._tier(f) <= lim or e["kind"] == "callback":
                        keep.append(e)
                ents = keep
                man["stage"] = st
        if on("adv_adapt_usage_rank") and v.uid:
            taps = {(r["key"], r["entry"]): r["n"] for r in self.db.q("SELECT key, entry, n FROM adv_taps WHERE user_id=?", (int(v.uid),))}
            if taps:
                mx = int(features.cfg("adv_adapt_usage_rank", "max_move", 3))
                by_slot: dict[str, list] = {}
                for e in ents:
                    by_slot.setdefault(e["slot"], []).append(e)
                for slot, lst in by_slot.items():
                    base = {id(e): i for i, e in enumerate(lst)}
                    lst.sort(key=lambda e: (base[id(e)] - min(mx, taps.get((e["key"], e["id"]), 0) // 3), base[id(e)]))
                    for i, e in enumerate(lst):
                        e["order"] = i
                ents = [e for slot in sorted(by_slot) for e in by_slot[slot]]
        if on("adv_adapt_text_i18n") and getattr(v, "lang", "he") in LANGS:
            tr = self.strings(v.lang)
            for e in ents:
                t = tr.get((f"{e['key']}.{e['id']}.label", v.lang))
                if t:
                    e["label"] = t
            man["lang"] = v.lang
        if on("adv_layout_gesture_map"):
            g = {}
            for lay in man.get("layouts", {}).values():
                for s in lay.get("slots", []):
                    for it in s.get("items", []):
                        if it.get("gestures"):
                            g[(it.get("key"), it.get("id"))] = it["gestures"]
            for e in ents:
                if (e["key"], e["id"]) in g:
                    e["gestures"] = g[(e["key"], e["id"])]
        else:
            for lay in man.get("layouts", {}).values():
                for s in lay.get("slots", []):
                    for it in s.get("items", []):
                        it.pop("gestures", None)
        gone = {(e["key"], e["id"]) for e in man.get("entries", [])} - {(e["key"], e["id"]) for e in ents}
        if gone:
            for lay in man.get("layouts", {}).values():
                for s in lay.get("slots", []):
                    s["items"] = [it for it in s["items"] if (it.get("key"), it.get("id")) not in gone]
                lay["slots"] = [s for s in lay.get("slots", []) if s["items"]]
        man["entries"] = ents

    # ================================================================ the background loop
    async def loop(self) -> None:
        await asyncio.sleep(25)
        while True:
            try:
                for k, st in self.tick_expire():
                    name = self.reg.get(k)["name"] if self.reg.has(k) else k
                    await self.hub.notify_admins(f"⏳ הזמן נגמר: \"{name}\" חזרה למצב {'פעיל' if st == 'on' else 'כבוי' if st == 'off' else 'בטל'}.")
                if on("adv_banner_widgets"):
                    self._dau()
            except Exception as e:  # noqa: BLE001
                log.warning("adv more loop: %s", e)
            await asyncio.sleep(60)

    def _dau(self) -> None:
        day = features.today()
        try:
            series = json.loads(self.db.meta_get("adv:dau", "") or "[]")
        except ValueError:
            series = []
        try:
            n = self.db.one("SELECT COUNT(*) c FROM users WHERE last_seen>?", (time.time() - 86400,))["c"]
        except Exception:  # noqa: BLE001
            return
        if series and series[-1][0] == day:
            series[-1][1] = max(series[-1][1], n)
        else:
            series.append([day, n])
        self.db.meta_set("adv:dau", json.dumps(series[-30:]))


def register_entries() -> None:
    from .registry.surfaces import register_feature, row
    register_feature("adv_banner_widgets", app=[row(w, label, "", slot="cards", kind="card", roles="admin", order=i)
                                                for i, (w, label) in enumerate(WIDGETS.items())])
