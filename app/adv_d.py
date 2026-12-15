"""Wave 9, part D (🚀 advanced and complex). Each one is a switch, off by default.

  adv_banner_ai_assistant      "make the app simple for kids" -> a proposal of switches (+ a layout template) with a diff;
                               nothing changes without an explicit approval (rules when there is no AI)
  adv_banner_voice             "כבה את X", "הפעל מצב שבת": speech in the browser, a fixed set of commands, a spoken confirmation
  adv_layout_ab                half the users see layout A, half B (stable hash); taps and completions; "adopt the winner"
  adv_layout_conditional       a rule per button (hour, weekday, new user, quota left …) in a safe expression language
  adv_layout_ai_arrange        a layout ordered by 30 days of real use, as a draft with a diff, for approval
  adv_layout_live_collab       two admins in the editor: each one's cursor and color, a lock per slot (HTTP heartbeat)
  adv_state_rollout            5% -> 25% -> 100% by a stable hash, and an automatic stop when failures rise
  adv_adapt_context            suggestions by hour, device and activity, computed on the device only, with consent
  adv_exp_ab_tests             an experiment on an idea (B = on) with a success measure and a simple significance test
  adv_exp_heatmap_taps         where people tap (normalized cells, no content), with an opt-out
  adv_exp_session_replay_lite  the sequence of screens and actions (no typed text), deleted after 14 days
  adv_ops_staging              a copy of the switches and layouts to change, preview and then promote
  adv_ops_canary_bot           a second Telegram bot that runs the staging switches, read only, for admins and testers
  adv_ops_chaos_test           random switch-offs in staging only, with a report of what would break
  adv_dev_plugin_sdk           data/plugins/<name>.py with a MANIFEST and register(api): discovered, signed, schema-checked
  adv_dev_generator            a description -> an idea (manifest record + command block) added after approval
"""
from __future__ import annotations

import asyncio
import copy
import difflib
import hashlib
import hmac
import json
import logging
import math
import os
import random
import re
import secrets
import time

from . import features
from .adv import SCENES, TEMPLATES, _now_il, layout_diff
from .adv_expr import ExprError, check as expr_check, evaluate
from .adv_schema import SCHEMAS, check as schema_check
from .registry.layout import LAYOUT_SURFACES
from .registry.store import STATES, RegistryError

log = logging.getLogger("adv")
on = features.on

SCHEMA = """
CREATE TABLE IF NOT EXISTS adv_layout_ab(id INTEGER PRIMARY KEY AUTOINCREMENT, surface TEXT NOT NULL, a_version INTEGER NOT NULL,
  b_version INTEGER NOT NULL, started REAL NOT NULL, ended REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'running', winner TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS adv_experiments(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, key TEXT NOT NULL, metric TEXT NOT NULL DEFAULT 'retention',
  min_n INTEGER NOT NULL DEFAULT 100, auto INTEGER NOT NULL DEFAULT 1, started REAL NOT NULL, ended REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'running', winner TEXT NOT NULL DEFAULT '', p REAL NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS adv_exp_events(kind TEXT NOT NULL, eid INTEGER NOT NULL, variant TEXT NOT NULL, who TEXT NOT NULL, ev TEXT NOT NULL,
  day TEXT NOT NULL, PRIMARY KEY(kind, eid, who, ev, day));
CREATE TABLE IF NOT EXISTS adv_heat(day TEXT NOT NULL, page TEXT NOT NULL, gx INTEGER NOT NULL, gy INTEGER NOT NULL, n INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(day, page, gx, gy));
CREATE TABLE IF NOT EXISTS adv_trail(id INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT NOT NULL, who TEXT NOT NULL, ts REAL NOT NULL, events TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_adv_trail_sid ON adv_trail(sid, ts);
CREATE TABLE IF NOT EXISTS adv_generated(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, record TEXT NOT NULL, block TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft', created_at REAL NOT NULL, by_ai INTEGER NOT NULL DEFAULT 0);
"""

KEYS_D = ("adv_banner_ai_assistant", "adv_banner_voice", "adv_layout_ab", "adv_layout_conditional", "adv_layout_ai_arrange",
          "adv_layout_live_collab", "adv_state_rollout", "adv_adapt_context", "adv_exp_ab_tests", "adv_exp_heatmap_taps",
          "adv_exp_session_replay_lite", "adv_ops_staging", "adv_ops_canary_bot", "adv_ops_chaos_test", "adv_dev_plugin_sdk",
          "adv_dev_generator")
STAGES = (5, 25, 100)
COLORS = ("#E4572E", "#17BEBB", "#FFC914", "#76B041", "#9B5DE5", "#F15BB5")
LOCK_TTL, PEER_TTL = 15, 8
HEAT_GRID = 50
TRAIL_DAYS = 14
TRAIL_KINDS = ("nav", "tab", "click", "error", "back")
PLUGIN_CAT = ("plugins", "🔌 תוספים")
VOICE_ON = ("הפעל", "תפעיל", "הדלק", "תדליק", "פתח", "תפתח")
VOICE_OFF = ("כבה", "תכבה", "סגור", "תסגור", "השבת", "תשבית")


def _h(*parts) -> str:
    return hashlib.sha256(":".join(map(str, parts)).encode()).hexdigest()


def bucket(uid: int, salt: str) -> int:
    """A stable 0..99 for this user and this salt (the same user always gets the same answer)."""
    return int(_h(salt, uid)[:8], 16) % 100


def z_test(s1: int, n1: int, s2: int, n2: int) -> float:
    """Two proportions: the two-sided p-value (1.0 when there is not enough data)."""
    if min(n1, n2) == 0:
        return 1.0
    p = (s1 + s2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    if se == 0:
        return 1.0
    z = abs(s1 / n1 - s2 / n2) / se
    return math.erfc(z / math.sqrt(2))


def _norm(s: str) -> str:
    s = re.sub(r"[֑-ׇ\"'׳״`.,!?:;()\-]", " ", s or "")
    return re.sub(r"\s+", " ", s).strip().lower()


class ReadOnlyRegistry:
    """The staging overlay as a registry: everything reads, nothing writes (canary bot, chaos test)."""

    def __init__(self, reg, states: dict):
        self.__dict__["_base"] = copy.copy(reg)
        b = self.__dict__["_base"]
        b._rows = {k: dict(f) for k, f in reg._rows.items()}
        for k, st in (states or {}).items():
            if k in b._rows and st in STATES:
                b._rows[k]["state"] = st
        b.listeners = []

    def __getattr__(self, name):
        if name in ("set_many", "set_state", "set_level", "import_", "undo", "set_enabled", "report_failure"):
            def refuse(*a, **k):
                raise RegistryError("סביבת הבדיקה לקריאה בלבד: משנים מתגים בפאנל (🛰 ← סביבת בדיקה)")
            return refuse
        return getattr(self.__dict__["_base"], name)


def overlay_core(core, states: dict):
    reg2 = ReadOnlyRegistry(core.reg, states)
    pol2, lay2, core2 = copy.copy(core.policy), copy.copy(core.layouts), copy.copy(core)
    pol2.reg = reg2
    lay2.reg = reg2
    core2.reg, core2.policy, core2.layouts = reg2, pol2, lay2
    return core2


class HubProxy:
    """The hub as the canary bot sees it: its own Telegram client and the staging switches."""

    def __init__(self, hub, tg, core):
        self.__dict__.update(_hub=hub, tg=tg, core=core, canary=True)

    def __getattr__(self, name):
        return getattr(self.__dict__["_hub"], name)


class AdvD:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.core = hub.core
        self.reg = hub.core.reg
        self.layouts = hub.core.layouts
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self.peers: dict[str, dict[int, dict]] = {}
        self.locks: dict[str, dict[str, tuple[int, float]]] = {}
        self.canary = None
        self.core.layout_pick.insert(0, self._pick_ab)
        self.core.post.append(self._post_manifest)
        self.core.extras.append(self._extras)
        self.layouts.save_guards = getattr(self.layouts, "save_guards", [])
        self.layouts.save_guards.append(self._lock_guard)
        self.reg.checks.append(self._check)
        self.plugins_loaded: list[dict] = []
        try:
            self.load_plugins()
        except Exception as e:  # noqa: BLE001
            log.warning("plugin sdk: %s", e)

    # ================================================================ adv_banner_ai_assistant
    def _catalog_text(self, text: str, limit: int = 160) -> str:
        words = {w for w in _norm(text).split() if len(w) > 1}
        rows = []
        for f in self.reg.all():
            if f["state"] == "cancelled" or f["key"].startswith(("adv_", "bug_", "core_")):
                continue
            if not (f["build_status"] == "built" or f["key"] in features.LIVE):
                continue
            cat = features.CATALOG[f["key"]].cat if f["key"] in features.CATALOG else ""
            score = sum(1 for w in words if w in _norm(f["name"] + " " + cat))
            rows.append((score, f["key"], f"{f['key']}|{f['name']}|{cat}|{f['state']}"))
        rows.sort(key=lambda r: (-r[0], r[1]))
        return "\n".join(r[2] for r in rows[:limit])

    def _rules(self, text: str) -> dict:
        t = _norm(text)
        pick = None
        for name, words in (("kids", ("ילד", "ילדים", "פשוט")), ("shabbat", ("שבת", "חג")), ("load", ("עומס", "איטי", "מהיר")),
                            ("maintenance", ("תחזוקה", "תיקון"))):
            if any(w in t for w in words):
                pick = name
                break
        if not pick:
            return {"states": {}, "template": None, "explain": "לא הבנתי מה לשנות. נסו למשל: \"תעשה את האפליקציה פשוטה לילדים\"."}
        states, _, title = self.hub.adv.scene_spec(pick)
        tpl = "kids" if pick == "kids" else ("minimal" if pick == "load" else None)
        return {"states": states, "template": tpl, "explain": f"לפי הבקשה: מה שעושה {title}" + (f", ותבנית {TEMPLATES[tpl]['title']}" if tpl else "") + "."}

    async def assistant(self, text: str) -> dict:
        text = text.strip()[:400]
        if not text:
            raise RegistryError("כתבו מה לשנות")
        prop, source = None, "rules"
        try:
            sys_p = ("אתה עוזר לניהול מתגי תכונות של אפליקציה. מקבל רשימה key|name|category|state ובקשה. "
                     "החזר JSON בלבד: {\"states\": {\"key\": \"on|off\"}, \"template\": \"netflix|music|minimal|kids|null\", \"explain\": \"משפט קצר בעברית\"}. "
                     "רק מפתחות מהרשימה. בלי לבטל (cancelled). מקסימום 40 שינויים.")
            ans = await self.hub.aix.ask(f"בקשה: {text}\n\nרשימה:\n{self._catalog_text(text)}", system=sys_p, max_tokens=900, task="simple", timeout=40)
            m = re.search(r"\{.*\}", ans or "", re.S)
            if m:
                prop = json.loads(m.group(0))
                source = "ai"
        except Exception as e:  # noqa: BLE001 - no AI: the rules answer
            log.info("assistant: no AI (%s)", e)
        if not isinstance(prop, dict):
            prop = self._rules(text)
        states = {k: v for k, v in (prop.get("states") or {}).items() if self.reg.has(k) and v in ("on", "off")
                  and self.reg.get(k)["state"] != "cancelled"}
        if source == "ai":                                    # the AI may propose at most 40; the rules come from a scene
            states = dict(sorted(states.items(), key=lambda kv: kv[1] != "on")[:40])
        tpl = prop.get("template") if prop.get("template") in TEMPLATES else None
        names = {f["key"]: f["name"] for f in self.reg.all()}
        changes = [{"key": k, "name": names.get(k, k), "old": self.reg.get(k)["state"], "new": v} for k, v in states.items()
                   if self.reg.get(k)["state"] != v]
        out = {"source": source, "explain": str(prop.get("explain") or "")[:300], "states": {c["key"]: c["new"] for c in changes},
               "changes": changes, "template": tpl}
        if tpl:
            out["template_title"] = TEMPLATES[tpl]["title"]
            out["layout_diff"] = layout_diff(self.layouts.get("mini_home")["layout"], self.hub.adv.build_template("mini_home", tpl))
        return out

    def assistant_apply(self, states: dict, template: str | None, by: int) -> dict:
        res = self.hub.adv.apply(states or {}, {}, by, with_deps=True, force=True) if states else {"changes": [], "batch": None}
        drafts = {}
        if template in TEMPLATES:
            for s in ("mini_home", "app_home"):
                drafts[s] = self.hub.adv.apply_template(s, template, by)["version"]
        return {**res, "drafts": drafts}

    # ================================================================ adv_banner_voice
    def voice(self, text: str) -> dict:
        t = _norm(text)
        if not t:
            return {"action": {"type": "unknown"}, "say": "לא שמעתי."}
        if "חירום" in t:
            return {"action": {"type": "kill"}, "say": "להפעיל את מתג החירום? אמרו כן או לא."}
        if any(w in t for w in ("מצב", "סצנה")):
            for name, sc in SCENES.items():
                if _norm(sc["title"]).replace("מצב ", "") in t:
                    return {"action": {"type": "scene", "name": name, "title": sc["title"]}, "say": f"להפעיל {sc['title']}? אמרו כן או לא."}
            for s in self.hub.adv.scenes():
                if not s["builtin"] and _norm(s["title"]) in t:
                    return {"action": {"type": "scene", "name": s["name"], "title": s["title"]}, "say": f"להפעיל {s['title']}? אמרו כן או לא."}
        state = "on" if any(t.startswith(w) or f" {w} " in f" {t} " for w in VOICE_ON) else "off" if any(t.startswith(w) or f" {w} " in f" {t} " for w in VOICE_OFF) else None
        if state:
            rest = t
            for w in VOICE_ON + VOICE_OFF + ("את", "ה"):
                rest = re.sub(rf"(^|\s){w}(\s|$)", " ", rest).strip()
            best, score = None, 0.0
            for f in self.reg.all():
                if f["state"] == "cancelled" or f["key"].startswith(("bug_", "core_")):
                    continue
                n = _norm(f["name"])
                r = difflib.SequenceMatcher(None, rest, n).ratio()
                if rest and (rest in n or n in rest):
                    r = max(r, 0.85)
                if r > score:
                    best, score = f, r
            if best and score >= 0.55:
                return {"action": {"type": "state", "key": best["key"], "state": state, "name": best["name"]},
                        "say": f"{'להפעיל' if state == 'on' else 'לכבות'} את {best['name']}? אמרו כן או לא.", "score": round(score, 2)}
        return {"action": {"type": "unknown"}, "say": "לא מצאתי פקודה כזו. אפשר: הפעל או כבה ושם של תכונה, הפעל מצב שבת, מתג חירום."}

    # ================================================================ adv_layout_ab
    def ab_layouts(self) -> list[dict]:
        out = []
        for r in self.db.q("SELECT * FROM adv_layout_ab ORDER BY id DESC LIMIT 20"):
            d = dict(r)
            d["stats"] = self._ab_stats("layout", r["id"])
            out.append(d)
        return out

    def ab_layout_start(self, surface: str, a: int, b: int) -> int:
        if surface not in LAYOUT_SURFACES:
            raise RegistryError("משטח לא מוכר")
        for v in (a, b):
            if v and not self.db.one("SELECT 1 FROM layouts WHERE surface=? AND version=?", (surface, int(v))):
                raise RegistryError(f"אין גרסה {v}")
        if a == b:
            raise RegistryError("צריך שתי גרסאות שונות")
        if self.db.one("SELECT 1 FROM adv_layout_ab WHERE surface=? AND status='running'", (surface,)):
            raise RegistryError("כבר רץ ניסוי על המשטח הזה")
        return self.db.x("INSERT INTO adv_layout_ab(surface,a_version,b_version,started) VALUES(?,?,?,?)", (surface, int(a), int(b), time.time()))

    def ab_layout_end(self, tid: int, winner: str | None, by: int = 0) -> dict:
        r = self.db.one("SELECT * FROM adv_layout_ab WHERE id=?", (int(tid),))
        if not r or r["status"] != "running":
            raise RegistryError("הניסוי לא רץ")
        self.db.x("UPDATE adv_layout_ab SET status='done', ended=?, winner=? WHERE id=?", (time.time(), winner or "", int(tid)))
        if winner in ("A", "B"):
            v = r["a_version"] if winner == "A" else r["b_version"]
            if v:
                self.layouts.publish(r["surface"], v, by)
            else:
                self.layouts.reset(r["surface"], by)
        self.reg._changed("layout", [r["surface"]])
        return {"winner": winner}

    def _ab_test(self, surface: str):
        if not on("adv_layout_ab"):
            return None
        return self.db.one("SELECT * FROM adv_layout_ab WHERE surface=? AND status='running'", (surface,))

    def _pick_ab(self, v, name: str):
        t = self._ab_test(name)
        if t is None or not v.uid:
            return None
        var = "B" if bucket(v.uid, f"lab{t['id']}") % 2 else "A"
        ver = t["b_version"] if var == "B" else t["a_version"]
        return self.layouts.get(name, ver)["layout"] if ver else None

    def _event(self, kind: str, eid: int, variant: str, uid: int, ev: str) -> None:
        self.db.x("INSERT OR IGNORE INTO adv_exp_events(kind,eid,variant,who,ev,day) VALUES(?,?,?,?,?,?)",
                  (kind, int(eid), variant, _h(kind, eid, uid)[:14], ev, features.today()), mark_dirty=False)

    def _ab_stats(self, kind: str, eid: int) -> dict:
        out = {}
        for var in ("A", "B"):
            exp = self.db.one("SELECT COUNT(DISTINCT who) c FROM adv_exp_events WHERE kind=? AND eid=? AND variant=? AND ev='exposed'", (kind, eid, var))["c"]
            ok = self.db.one("SELECT COUNT(DISTINCT who) c FROM adv_exp_events WHERE kind=? AND eid=? AND variant=? AND ev='success'", (kind, eid, var))["c"]
            taps = self.db.one("SELECT COUNT(*) c FROM adv_exp_events WHERE kind=? AND eid=? AND variant=? AND ev='tap'", (kind, eid, var))["c"]
            out[var] = {"users": exp, "success": ok, "rate": round(ok / exp, 3) if exp else 0, "taps": taps}
        out["p"] = round(z_test(out["A"]["success"], out["A"]["users"], out["B"]["success"], out["B"]["users"]), 4)
        return out

    def on_tap(self, uid: int, surface: str) -> None:
        """A tap of this user: counts for the running layout test of their surface and the running experiments."""
        if on("adv_layout_ab"):
            for name in (f"{surface}_home", f"{surface}_tabbar"):
                t = self._ab_test(name)
                if t is not None:
                    var = "B" if bucket(uid, f"lab{t['id']}") % 2 else "A"
                    self._event("layout", t["id"], var, uid, "success")
                    self.db.x("INSERT INTO adv_exp_events(kind,eid,variant,who,ev,day) VALUES(?,?,?,?,?,?)",
                              ("layout", t["id"], var, secrets.token_hex(6), "tap", features.today()), mark_dirty=False)
        if on("adv_exp_ab_tests"):
            for e in self.db.q("SELECT * FROM adv_experiments WHERE status='running' AND metric='taps'"):
                self._event("exp", e["id"], self.variant(e["id"], uid), uid, "success")

    # ================================================================ adv_exp_ab_tests
    def variant(self, eid: int, uid: int) -> str:
        return "B" if bucket(uid, f"exp{eid}") % 2 else "A"

    def experiments(self) -> list[dict]:
        names = {f["key"]: f["name"] for f in self.reg.all()}
        return [dict(r, name_key=names.get(r["key"], r["key"]), stats=self._ab_stats("exp", r["id"]))
                for r in self.db.q("SELECT * FROM adv_experiments ORDER BY id DESC LIMIT 30")]

    def exp_start(self, name: str, key: str, metric: str = "retention", min_n: int = 100, auto: bool = True) -> int:
        self.reg.get(key)
        if metric not in ("retention", "taps"):
            raise RegistryError("מדד לא מוכר")
        if self.db.one("SELECT 1 FROM adv_experiments WHERE key=? AND status='running'", (key,)):
            raise RegistryError("כבר רץ ניסוי על התכונה הזו")
        eid = self.db.x("INSERT INTO adv_experiments(name,key,metric,min_n,auto,started) VALUES(?,?,?,?,?,?)",
                        (name.strip()[:60] or key, key, metric, max(10, int(min_n)), 1 if auto else 0, time.time()))
        self.reg._changed("prefs", [key])
        return eid

    def exp_override(self, uid: int, key: str):
        if not on("adv_exp_ab_tests") or not uid:
            return None
        e = self.db.one("SELECT id FROM adv_experiments WHERE key=? AND status='running'", (key,))
        if not e:
            return None
        return self.variant(e["id"], uid) == "B"

    def exp_decide(self, eid: int, by: int = 0, force_winner: str | None = None) -> dict:
        e = self.db.one("SELECT * FROM adv_experiments WHERE id=?", (int(eid),))
        if not e or e["status"] != "running":
            raise RegistryError("הניסוי לא רץ")
        st = self._ab_stats("exp", e["id"])
        winner = force_winner
        if winner is None:
            if min(st["A"]["users"], st["B"]["users"]) < e["min_n"] or st["p"] >= 0.05:
                return {"decided": False, "stats": st}
            winner = "B" if st["B"]["rate"] > st["A"]["rate"] else "A"
        self.db.x("UPDATE adv_experiments SET status='done', ended=?, winner=?, p=? WHERE id=?", (time.time(), winner, st["p"], e["id"]))
        if winner in ("A", "B"):
            try:
                self.reg.set_state(e["key"], "on" if winner == "B" else "off", by, with_deps=True, force=True)
            except RegistryError as ex:
                log.warning("experiment %s: %s", eid, ex)
        self.reg._changed("prefs", [e["key"]])
        return {"decided": True, "winner": winner, "stats": st}

    def tick_experiments(self) -> list[dict]:
        out = []
        if not on("adv_exp_ab_tests"):
            return out
        for e in self.db.q("SELECT id FROM adv_experiments WHERE status='running' AND auto=1"):
            r = self.exp_decide(e["id"])
            if r.get("decided"):
                out.append({"id": e["id"], **r})
        return out

    # ================================================================ adv_layout_conditional
    def ctx(self, v) -> dict:
        t = _now_il()
        d = {"hour": t.hour, "minute": t.minute, "weekday": (t.weekday() + 1) % 7, "day": t.day, "month": t.month,
             "surface": v.surface, "is_admin": bool(v.is_admin), "lang": getattr(v, "lang", "he"), "device": getattr(v, "device", "") or "phone",
             "new_user": False, "days_since_join": 999, "uses": 0, "quota_left": 0}
        if v.uid:
            try:
                r = self.db.one("SELECT first_seen, uses FROM users WHERE id=?", (int(v.uid),))
                if r:
                    d["days_since_join"] = int((time.time() - r["first_seen"]) / 86400)
                    d["new_user"] = d["days_since_join"] <= 7
                    d["uses"] = r["uses"]
            except Exception:  # noqa: BLE001
                pass
            try:
                q = self.hub.account.quota(v.uid).get("downloads")
                d["quota_left"] = max(0, q["limit"] - q["used"]) if q else 99          # no limit = plenty left
            except Exception:  # noqa: BLE001
                d["quota_left"] = 99
        return d

    def _check(self, kind: str, data) -> list[str]:
        if kind != "layout" or not on("adv_layout_conditional"):
            return []
        surface, lay = data
        out = []
        for s in lay.get("slots", []) if isinstance(lay, dict) else []:
            for it in s.get("items", []) if isinstance(s, dict) else []:
                if isinstance(it, dict) and it.get("rule"):
                    e = expr_check(str(it["rule"]))
                    if e:
                        out.append(f"תנאי לא תקין ב-{it.get('feature_key')}: {e}")
        return out

    def _post_manifest(self, v, man: dict) -> None:
        if on("adv_layout_conditional"):
            ctx = None
            gone = set()
            raw = {}
            for name in man.get("layouts", {}):
                try:
                    lay = None
                    for fn in self.core.layout_pick:
                        lay = fn(v, name)
                        if lay is not None:
                            break
                    lay = lay if lay is not None else self.layouts.get(name)["layout"]
                except Exception:  # noqa: BLE001
                    continue
                for s in lay.get("slots", []):
                    for it in s.get("items", []):
                        if it.get("rule"):
                            raw[(it.get("feature_key"), it.get("entry"))] = it["rule"]
            for ref, rule in raw.items():
                if ctx is None:
                    ctx = self.ctx(v)
                try:
                    if not evaluate(rule, ctx):
                        gone.add(ref)
                except ExprError:
                    gone.add(ref)                     # a broken rule hides (it never shows something by mistake)
            if gone:
                man["entries"] = [e for e in man.get("entries", []) if (e["key"], e["id"]) not in gone]
                for lay in man.get("layouts", {}).values():
                    for s in lay.get("slots", []):
                        s["items"] = [it for it in s["items"] if (it.get("key"), it.get("id")) not in gone]
                    lay["slots"] = [s for s in lay.get("slots", []) if s["items"]]
                if v.is_admin:
                    man.setdefault("hidden", []).extend({"key": k, "id": i, "hidden_reason": "rule"} for k, i in gone)
        if v.uid and (on("adv_layout_ab") or on("adv_exp_ab_tests")):
            for name in man.get("layouts", {}):
                t = self._ab_test(name)
                if t is not None:
                    self._event("layout", t["id"], "B" if bucket(v.uid, f"lab{t['id']}") % 2 else "A", v.uid, "exposed")
            if on("adv_exp_ab_tests"):
                for e in self.db.q("SELECT * FROM adv_experiments WHERE status='running'"):
                    var = self.variant(e["id"], v.uid)
                    seen_before = self.db.one("SELECT day FROM adv_exp_events WHERE kind='exp' AND eid=? AND who=? AND ev='exposed' ORDER BY day LIMIT 1",
                                              (e["id"], _h("exp", e["id"], v.uid)[:14]))
                    self._event("exp", e["id"], var, v.uid, "exposed")
                    if e["metric"] == "retention" and seen_before and seen_before["day"] < features.today():
                        self._event("exp", e["id"], var, v.uid, "success")
        if on("adv_adapt_context"):
            man["context"] = True

    def _extras(self, v) -> dict:
        out = {}
        if on("adv_layout_conditional"):
            t = _now_il()
            out["_lc"] = f"{t.hour}|{(t.weekday() + 1) % 7}"                # rules can change at the next hour
        if on("adv_state_rollout") and v.uid:
            out["_ro"] = {k: d.get("pct", 0) for k, d in self.rollouts().items()}
        if on("adv_exp_ab_tests") and v.uid:
            out["_ex"] = [r["id"] for r in self.db.q("SELECT id FROM adv_experiments WHERE status='running'")]
        if on("adv_layout_ab") and v.uid:
            out["_ab"] = [r["id"] for r in self.db.q("SELECT id FROM adv_layout_ab WHERE status='running'")]
        return out

    # ================================================================ adv_layout_ai_arrange
    def arrange(self, surface: str, by: int = 0) -> dict:
        if surface not in LAYOUT_SURFACES:
            raise RegistryError("משטח לא מוכר")
        use = self.hub.advm.uses(30)
        taps = {(r["key"], r["entry"]): r["n"] for r in self.db.q("SELECT key, entry, SUM(n) n FROM adv_taps GROUP BY key, entry")}
        cur = self.layouts.get(surface)["layout"]
        lay = copy.deepcopy(cur)
        moved = 0
        for s in lay.get("slots", []):
            if s.get("id") == "new":
                continue
            items = s.get("items", [])
            before = [(i.get("feature_key"), i.get("entry")) for i in items]
            items.sort(key=lambda it: (-(taps.get((it.get("feature_key"), it.get("entry")), 0) * 3 + use.get(it.get("feature_key"), 0)), it.get("row", 0)))
            for i, it in enumerate(items):
                it["row"] = i
            moved += sum(1 for a, b in zip(before, [(i.get("feature_key"), i.get("entry")) for i in items]) if a != b)
        if not moved:
            return {"changed": False, "note": "הסדר הנוכחי כבר מתאים לשימוש (או שעוד אין מספיק נתונים)."}
        v = self.layouts.save(surface, lay, by, "🤖 סידור לפי שימוש")
        return {"changed": True, "version": v["version"], "diff": layout_diff(cur, lay), "moved": moved}

    # ================================================================ adv_layout_live_collab (HTTP heartbeat)
    def collab(self, surface: str, admin: int, name: str, slot: str | None, cursor: dict | None, editing: bool) -> dict:
        now = time.time()
        peers = self.peers.setdefault(surface, {})
        locks = self.locks.setdefault(surface, {})
        for a in [a for a, p in peers.items() if now - p["ts"] > PEER_TTL]:
            peers.pop(a, None)
        for s in [s for s, (a, t) in locks.items() if now - t > LOCK_TTL]:
            locks.pop(s, None)
        idx = sorted(set(peers) | {admin}).index(admin)
        peers[admin] = {"admin": admin, "name": name[:20], "color": COLORS[idx % len(COLORS)], "slot": slot, "ts": now,
                        "cursor": {"x": float((cursor or {}).get("x", 0)), "y": float((cursor or {}).get("y", 0))} if cursor else None}
        refused = None
        if editing and slot:
            holder = locks.get(slot)
            if holder and holder[0] != admin:
                refused = slot
            else:
                locks[slot] = (admin, now)
        for s, (a, _) in list(locks.items()):
            if a == admin and (not editing or s != slot):
                locks.pop(s, None)
        return {"peers": [p for a, p in peers.items() if a != admin], "me": peers[admin],
                "locks": {s: {"admin": a, "name": peers.get(a, {}).get("name", str(a)), "color": peers.get(a, {}).get("color", "#999")}
                          for s, (a, _) in locks.items()}, "refused": refused}

    def _lock_guard(self, surface: str, layout: dict, by: int) -> None:
        if not on("adv_layout_live_collab") or not by:
            return
        locks = {s: a for s, (a, t) in self.locks.get(surface, {}).items() if time.time() - t <= LOCK_TTL and a != by}
        if not locks:
            return
        cur = {s.get("id"): s for s in self.layouts.get(surface, draft=True)["layout"].get("slots", [])}
        new = {s.get("id"): s for s in layout.get("slots", [])}
        for sid in locks:
            if json.dumps(cur.get(sid), sort_keys=True) != json.dumps(new.get(sid), sort_keys=True):
                name = self.peers.get(surface, {}).get(locks[sid], {}).get("name", str(locks[sid]))
                raise RegistryError(f"האזור \"{sid}\" נעול כרגע אצל {name}. חכו כמה שניות ונסו שוב.")

    # ================================================================ adv_state_rollout
    def rollouts(self) -> dict:
        try:
            return json.loads(self.db.meta_get("adv:rollout", "") or "{}")
        except ValueError:
            return {}

    def _save_ro(self, d: dict) -> None:
        self.db.meta_set("adv:rollout", json.dumps(d))
        self.reg._changed("prefs", list(d))

    def _errors(self, key: str) -> int:
        n = self.reg.get(key)["fail_streak"] if self.reg.has(key) else 0
        try:
            r = self.db.one("SELECT COALESCE(SUM(n),0) n FROM adv_entry_fail WHERE key=?", (key,))
            n += r["n"] if r else 0
        except Exception:  # noqa: BLE001
            pass
        return int(n)

    def rollout_start(self, key: str, by: int = 0, auto: bool = True) -> dict:
        f = self.reg.get(key)
        if f["state"] == "cancelled":
            raise RegistryError("התכונה בטלה")
        d = self.rollouts()
        d[key] = {"pct": STAGES[0], "stage": 0, "since": time.time(), "base": self._errors(key), "auto": bool(auto), "by": by}
        self._save_ro(d)
        if f["state"] != "on":
            self.reg.set_state(key, "on", by, with_deps=True, force=True)
        return d[key]

    def rollout_set(self, key: str, pct: int) -> dict:
        d = self.rollouts()
        if key not in d:
            raise RegistryError("אין חשיפה הדרגתית לתכונה הזו")
        d[key].update(pct=max(0, min(100, int(pct))), since=time.time(), base=self._errors(key))
        if d[key]["pct"] >= 100:
            d.pop(key)
        self._save_ro(d)
        return d.get(key, {"pct": 100})

    def rollout_override(self, uid: int, key: str):
        if not on("adv_state_rollout") or not uid:
            return None
        r = self.rollouts().get(key)
        if not r or not self.reg.has(key) or self.reg.get(key)["state"] != "on":
            return None
        if uid in self.hub.s.admin_ids:
            return True
        return bucket(uid, f"ro:{key}") < r["pct"]

    def tick_rollouts(self) -> list[str]:
        if not on("adv_state_rollout"):
            return []
        d = self.rollouts()
        msgs = []
        hours = float(features.cfg("adv_state_rollout", "hours", 24) or 24)
        limit = int(features.cfg("adv_state_rollout", "max_errors", 3) or 3)
        for k, r in list(d.items()):
            if not self.reg.has(k):
                d.pop(k)
                continue
            name = self.reg.get(k)["name"]
            if self._errors(k) - r.get("base", 0) >= limit:
                d.pop(k)
                try:
                    self.reg.set_state(k, "off", 0, force=True)
                except RegistryError:
                    pass
                msgs.append(f"🛑 החשיפה של \"{name}\" נעצרה: {limit} שגיאות ומעלה ב-{r['pct']}% מהמשתמשים. התכונה כובתה.")
                continue
            if r.get("auto") and time.time() - r["since"] >= hours * 3600:
                nxt = next((s for s in STAGES if s > r["pct"]), 100)
                if nxt >= 100:
                    d.pop(k)
                    msgs.append(f"✅ \"{name}\" פתוחה עכשיו לכל המשתמשים.")
                else:
                    r.update(pct=nxt, since=time.time(), base=self._errors(k))
                    msgs.append(f"📈 \"{name}\" עלתה ל-{nxt}% מהמשתמשים.")
        self.db.meta_set("adv:rollout", json.dumps(d))
        if msgs:
            self.reg._changed("prefs", list(d))
        return msgs

    # ================================================================ adv_exp_heatmap_taps
    def heat(self, page: str, points: list) -> int:
        if not on("adv_exp_heatmap_taps"):
            return 0
        page = re.sub(r"[^\w./#-]", "", page)[:40] or "index"
        n = 0
        for p in points[:200]:
            try:
                gx, gy = int(p[0]), int(p[1])
            except (TypeError, ValueError, IndexError):
                continue
            if 0 <= gx < HEAT_GRID and 0 <= gy < HEAT_GRID:
                self.db.x("INSERT INTO adv_heat(day,page,gx,gy,n) VALUES(?,?,?,?,1) ON CONFLICT(day,page,gx,gy) DO UPDATE SET n=n+1",
                          (features.today(), page, gx, gy), mark_dirty=False)
                n += 1
        return n

    def heatmap(self, page: str, days: int = 30) -> dict:
        since = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
        cells = [[r["gx"], r["gy"], r["n"]] for r in self.db.q(
            "SELECT gx, gy, SUM(n) n FROM adv_heat WHERE page=? AND day>=? GROUP BY gx, gy", (page, since))]
        pages = [r["page"] for r in self.db.q("SELECT page, SUM(n) n FROM adv_heat GROUP BY page ORDER BY n DESC LIMIT 30")]
        return {"page": page, "grid": HEAT_GRID, "cells": cells, "pages": pages, "total": sum(c[2] for c in cells)}

    # ================================================================ adv_exp_session_replay_lite
    def trail(self, uid: int, sid: str, events: list) -> int:
        if not on("adv_exp_session_replay_lite") or not re.fullmatch(r"[\w-]{6,40}", sid or ""):
            return 0
        clean = []
        for e in events[:100]:
            if not isinstance(e, dict) or e.get("k") not in TRAIL_KINDS:
                continue
            v = re.sub(r"[^\w֐-׿ ./#:-]", "", str(e.get("v", "")))[:60]       # labels and paths only, never typed text
            clean.append({"t": int(e.get("t", 0)) % 10**13, "k": e["k"], "v": v})
        if clean:
            self.db.x("INSERT INTO adv_trail(sid,who,ts,events) VALUES(?,?,?,?)", (sid, _h("trail", uid)[:12], time.time(), json.dumps(clean, ensure_ascii=False)),
                      mark_dirty=False)
        return len(clean)

    def sessions(self, limit: int = 40) -> list[dict]:
        rows = self.db.q("SELECT sid, who, MIN(ts) start, MAX(ts) last, COUNT(*) batches, SUM(events LIKE '%\"k\": \"error\"%') errs FROM adv_trail "
                         "GROUP BY sid ORDER BY last DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def session(self, sid: str) -> list[dict]:
        out = []
        for r in self.db.q("SELECT events FROM adv_trail WHERE sid=? ORDER BY ts", (sid,)):
            out += json.loads(r["events"])
        return out

    def prune(self) -> None:
        self.db.x("DELETE FROM adv_trail WHERE ts<?", (time.time() - TRAIL_DAYS * 86400,), mark_dirty=False)
        self.db.x("DELETE FROM adv_heat WHERE day<?", (time.strftime("%Y-%m-%d", time.localtime(time.time() - 90 * 86400)),), mark_dirty=False)

    # ================================================================ adv_ops_staging + adv_ops_chaos_test
    def staging(self) -> dict | None:
        try:
            return json.loads(self.db.meta_get("adv:staging", "") or "null")
        except ValueError:
            return None

    def staging_create(self, by: int = 0) -> dict:
        d = {"states": {f["key"]: f["state"] for f in self.reg.all()},
             "layouts": {s: self.layouts.get(s)["layout"] for s in LAYOUT_SURFACES}, "created": time.time(), "by": by}
        self.db.meta_set("adv:staging", json.dumps(d, ensure_ascii=False))
        return self.staging_diff()

    def staging_set(self, key: str, state: str) -> dict:
        d = self.staging()
        if not d:
            raise RegistryError("אין סביבת בדיקה. צרו אותה קודם")
        if not self.reg.has(key) or state not in STATES:
            raise RegistryError("רעיון או מצב לא מוכרים")
        d["states"][key] = state
        self.db.meta_set("adv:staging", json.dumps(d, ensure_ascii=False))
        return self.staging_diff()

    def staging_layout(self, surface: str, layout: dict) -> dict:
        d = self.staging()
        if not d:
            raise RegistryError("אין סביבת בדיקה")
        from .registry.layout import validate
        errs = validate(surface, layout) or self.reg.problems("layout", (surface, layout))
        if errs:
            raise RegistryError("הפריסה לא תקינה: " + "; ".join(errs[:3]))
        d["layouts"][surface] = layout
        self.db.meta_set("adv:staging", json.dumps(d, ensure_ascii=False))
        return self.staging_diff()

    def staging_diff(self) -> dict:
        d = self.staging()
        if not d:
            return {"exists": False}
        names = {f["key"]: f["name"] for f in self.reg.all()}
        st = [{"key": k, "name": names.get(k, k), "prod": self.reg.get(k)["state"], "staging": v}
              for k, v in d["states"].items() if self.reg.has(k) and self.reg.get(k)["state"] != v]
        lays = {}
        for s, lay in d.get("layouts", {}).items():
            if s in LAYOUT_SURFACES:
                df = layout_diff(self.layouts.get(s)["layout"], lay)
                if df["count"]:
                    lays[s] = df["count"]
        return {"exists": True, "created": d["created"], "states": st, "layouts": lays}

    def staging_core(self):
        d = self.staging()
        return overlay_core(self.core, (d or {}).get("states", {}))

    def promote(self, by: int = 0) -> dict:
        d = self.staging()
        if not d:
            raise RegistryError("אין סביבת בדיקה")
        snap = self.hub.adv.snapshot("לפני העברה מסביבת הבדיקה", "restore", by)
        res = self.hub.adv.write(by, states=d["states"], note="🚀 מסביבת הבדיקה")
        pub = {}
        for s, lay in d.get("layouts", {}).items():
            if s in LAYOUT_SURFACES and layout_diff(self.layouts.get(s)["layout"], lay)["count"]:
                v = self.layouts.save(s, lay, by, "מסביבת הבדיקה")
                self.layouts.publish(s, v["version"], by)
                pub[s] = v["version"]
        return {**res, "layouts": pub, "snapshot": snap}

    def staging_drop(self) -> None:
        self.db.meta_set("adv:staging", "")

    def chaos(self, n: int = 5, seed: int | None = None) -> dict:
        d = self.staging()
        if not d:
            raise RegistryError("בדיקת כאוס רצה רק בסביבת הבדיקה. צרו אותה קודם")
        rnd = random.Random(seed)
        crit = self.hub.adv.critical()
        cands = [k for k, v in d["states"].items() if v == "on" and self.reg.has(k) and not k.startswith(("adv_", "core_"))]
        killed = rnd.sample(cands, min(max(1, int(n)), len(cands))) if cands else []
        states = dict(d["states"])
        for k in killed:
            states[k] = "off"
        base, hit = overlay_core(self.core, d["states"]), overlay_core(self.core, states)
        from .registry import Viewer
        lost = {}
        for s in ("bot", "app", "mini"):
            v = Viewer(s, 0, False, "", frozenset())
            a = {(e["key"], e["id"]) for e in base.ui_manifest(v)["entries"]}
            b = {(e["key"], e["id"]) for e in hit.ui_manifest(v)["entries"]}
            lost[s] = sorted(f"{k}/{i}" for k, i in a - b)
        broke = sorted({dep for k in killed for dep in base.reg.dependents(k)} - set(killed))
        names = {f["key"]: f["name"] for f in self.reg.all()}
        rep = {"ts": time.time(), "killed": [{"key": k, "name": names.get(k, k), "critical": k in crit} for k in killed],
               "dependents_broken": [{"key": k, "name": names.get(k, k)} for k in broke], "entries_lost": lost,
               "critical_hit": [k for k in killed if k in crit],
               "verdict": "ok" if not broke and not any(k in crit for k in killed) else "warn"}
        self.db.meta_set("adv:chaos", json.dumps(rep, ensure_ascii=False))
        return rep

    # ================================================================ adv_ops_canary_bot
    def canary_token(self) -> str:
        enc = self.db.meta_get("adv:canary_token", "")
        if not enc:
            return ""
        try:
            from .security import decrypt
            return decrypt(self.hub.s.secret_key, enc)
        except Exception:  # noqa: BLE001
            return ""

    def set_canary_token(self, token: str) -> None:
        token = token.strip()
        if token and not re.fullmatch(r"\d{5,}:[\w-]{30,}", token):
            raise RegistryError("טוקן לא תקין (מ-@BotFather)")
        if token and token == self.hub.s.bot_token:
            raise RegistryError("זה הטוקן של הבוט הראשי. צריך בוט נוסף")
        from .security import encrypt
        self.db.meta_set("adv:canary_token", encrypt(self.hub.s.secret_key, token) if token else "")
        self.canary = None

    def canary_allowed(self, uid: int) -> bool:
        if uid in self.hub.s.admin_ids:
            return True
        try:
            return bool(self.db.one("SELECT 1 FROM user_tags WHERE user_id=? AND tag='beta'", (int(uid),)))
        except Exception:  # noqa: BLE001
            return False

    def canary_bot(self, tg=None):
        """The canary Bot: the same code, its own Telegram client, and the staging switches (read only)."""
        from .bot import Bot
        from .telegram import TG
        tg = tg or TG(self.canary_token(), self.hub.tg.client)
        proxy = HubProxy(self.hub, tg, self.staging_core())
        return Bot(proxy)

    async def canary_handle(self, update: dict, bot=None) -> bool:
        bot = bot or self.canary
        u = (update.get("message") or {}).get("from") or (update.get("callback_query") or {}).get("from") or {}
        if not u.get("id"):
            return False
        if not self.canary_allowed(u["id"]):
            chat = ((update.get("message") or {}).get("chat") or {}).get("id")
            if chat:
                try:
                    await bot.tg.send_message(chat, "🐤 זה בוט בדיקה, רק למנהלים ולבודקים.")
                except Exception:  # noqa: BLE001
                    pass
            return False
        await bot.handle(update)
        return True

    async def canary_loop(self) -> None:
        offset = 0
        while True:
            try:
                if not on("adv_ops_canary_bot") or not self.canary_token():
                    await asyncio.sleep(30)
                    continue
                if self.canary is None:
                    self.canary = self.canary_bot()
                ups = await self.canary.tg.call("getUpdates", offset=offset, timeout=25, http_timeout=35)
                for u in ups or []:
                    offset = max(offset, u["update_id"] + 1)
                    await self.canary_handle(u)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("canary: %s", e)
                self.canary = None
                await asyncio.sleep(15)

    # ================================================================ adv_dev_plugin_sdk
    def plugin_dir(self) -> str:
        return os.path.join(os.environ.get("HUB_DATA", "data"), "plugins")

    def sign(self, code: str) -> str:
        return hmac.new(self.hub.s.secret_key.encode(), code.encode(), hashlib.sha256).hexdigest()

    def _manifest_of(self, code: str) -> dict:
        m = re.search(r"^MANIFEST\s*=\s*(\{.*?\})\s*$", code, re.S | re.M)
        if not m:
            raise ValueError("חסר MANIFEST = {...} בראש הקובץ")
        import ast
        try:
            data = ast.literal_eval(m.group(1))                 # a literal only: nothing runs before the checks
        except (ValueError, SyntaxError) as e:
            raise ValueError(f"MANIFEST לא תקין: {e}") from None
        if not isinstance(data, dict):
            raise ValueError("MANIFEST צריך להיות מילון")
        data = {"category": PLUGIN_CAT[1], "surfaces": ["bot"], "requires": [], "user_control": "locked", **data}
        bad = schema_check(SCHEMAS["feature"], data)
        if bad:
            raise ValueError("MANIFEST: " + "; ".join(bad[:3]))
        return data

    def add_plugin(self, name: str, code: str) -> dict:
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,30}", name):
            raise RegistryError("שם קובץ לא חוקי")
        try:
            self._manifest_of(code)
            compile(code, name, "exec")
        except (ValueError, SyntaxError) as e:
            raise RegistryError(str(e)) from None
        os.makedirs(self.plugin_dir(), exist_ok=True)
        p = os.path.join(self.plugin_dir(), name + ".py")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(code)
        with open(p + ".sig", "w") as fh:
            fh.write(self.sign(code))
        return self.load_plugins()

    def sign_plugin(self, name: str) -> dict:
        p = os.path.join(self.plugin_dir(), name + ".py")
        if not os.path.exists(p):
            raise RegistryError("אין קובץ כזה")
        with open(p, encoding="utf-8") as fh:
            code = fh.read()
        with open(p + ".sig", "w") as fh:
            fh.write(self.sign(code))
        return self.load_plugins()

    def load_plugins(self) -> dict:
        """Every data/plugins/*.py: signature, MANIFEST schema, register(api). The good ones become ideas with a switch."""
        d = self.plugin_dir()
        found = []
        good: dict[str, str] = {}
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if not fn.endswith(".py"):
                    continue
                name = fn[:-3]
                item = {"file": fn, "name": name, "ok": False, "error": ""}
                try:
                    with open(os.path.join(d, fn), encoding="utf-8") as fh:
                        code = fh.read()
                    sig = open(os.path.join(d, fn + ".sig")).read().strip() if os.path.exists(os.path.join(d, fn + ".sig")) else ""
                    if not sig or not hmac.compare_digest(sig, self.sign(code)):
                        raise ValueError("החתימה חסרה או לא תואמת (הקובץ שונה אחרי האישור). בדקו אותו ולחצו 'חתום'")
                    m = self._manifest_of(code)
                    item.update(key=m["key"], title=m["name"])
                    from .plugins.manager import PluginManager
                    PluginManager.build({name: code})              # it loads and registers on its own
                    self._register_plugin_feature(m, code, name)
                    good[name] = code
                    item["ok"] = True
                except Exception as e:  # noqa: BLE001
                    item["error"] = str(e)[:200]
                found.append(item)
        pm = getattr(self.hub, "plugins", None)
        if pm is not None and on("adv_dev_plugin_sdk"):
            pm.extra_files = good
        elif pm is not None:
            pm.extra_files = {}
        self.plugins_loaded = found
        return {"plugins": found}

    def _register_plugin_feature(self, m: dict, code: str, name: str) -> None:
        from .features import CATALOG, CATS, LIVE, Feature
        key = m["key"]
        if PLUGIN_CAT[0] not in CATS:
            CATS[PLUGIN_CAT[0]] = (PLUGIN_CAT[1], PLUGIN_CAT[1].split(" ", 1)[0])
        CATALOG[key] = Feature(key, PLUGIN_CAT[0], m["name"], m.get("desc", "תוסף"), f"data/plugins/{name}.py")
        LIVE.add(key)
        if not self.reg.has(key):
            self.db.x("INSERT OR IGNORE INTO features(key,name,category,state,surfaces,requires,build_status,user_control,uc_default,origin,updated_at) "
                      "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (key, m["name"], m["category"], "off", json.dumps(m["surfaces"]), json.dumps(m["requires"]),
                                                       "built", m["user_control"], m["user_control"], "plugin", time.time()))
            self.reg.reload()
        cmds = re.findall(r"api\.command\(\s*[\"']([a-z][a-z0-9_]{0,31})[\"']", code)
        if cmds:
            from .registry.surfaces import cmd, register_feature
            register_feature(key, bot=[cmd(c, f"🔌 {m['name']}"[:40], order=200) for c in dict.fromkeys(cmds)])

    # ================================================================ adv_dev_generator
    async def generate(self, description: str) -> dict:
        description = description.strip()[:500]
        if len(description) < 6:
            raise RegistryError("תארו את הרעיון במשפט או שניים")
        rec, by_ai = None, 0
        try:
            sys_p = ("אתה מוסיף רעיון חדש לרשימת תכונות. החזר JSON בלבד: {\"key\": \"snake_case_english\", \"name\": \"שם קצר בעברית\", "
                     "\"category\": \"קטגוריה\", \"surfaces\": [\"bot\",\"app\",\"mini\"], \"requires\": [], \"desc\": \"מה זה עושה\", \"how\": \"איך בונים\"}.")
            ans = await self.hub.aix.ask(description, system=sys_p, max_tokens=500, task="simple", timeout=40)
            m = re.search(r"\{.*\}", ans or "", re.S)
            if m:
                rec = json.loads(m.group(0))
                by_ai = 1
        except Exception as e:  # noqa: BLE001
            log.info("generator: no AI (%s)", e)
        if not isinstance(rec, dict):
            words = re.findall(r"[a-zA-Z]+", description.lower())
            key = "gen_" + ("_".join(words[:3]) if words else secrets.token_hex(3))
            rec = {"key": key, "name": description[:40], "category": "🧩 רעיונות חדשים", "surfaces": ["bot", "app", "mini"], "requires": [],
                   "desc": description, "how": "לפי התיאור"}
        key = re.sub(r"[^a-z0-9_]", "_", str(rec.get("key", "")).lower())[:50].strip("_") or "gen_idea"
        if not re.match(r"^[a-z]", key):
            key = "gen_" + key
        base = key
        i = 2
        while self.reg.has(key) or key in features.CATALOG:
            key = f"{base}_{i}"
            i += 1
        record = {"key": key, "name": str(rec.get("name") or description[:40])[:80], "category": str(rec.get("category") or "🧩 רעיונות חדשים")[:60],
                  "origin": "generated", "build_status": "planned", "default_state": "off",
                  "surfaces": [s for s in rec.get("surfaces", []) if s in ("bot", "app", "mini", "server")] or ["bot", "app", "mini"],
                  "requires": [r for r in rec.get("requires", []) if isinstance(r, str) and (self.reg.has(r) or r.startswith("core_"))][:5],
                  "native_app_only": False, "min_app_version": None, "tier": 2, "user_control": "locked"}
        bad = schema_check(SCHEMAS["feature"], record)
        if bad:
            raise RegistryError("הרשומה לא עברה בדיקה: " + "; ".join(bad[:3]))
        desc, how = str(rec.get("desc") or description)[:300], str(rec.get("how") or "")[:300]
        surf = " · ".join({"bot": "🤖 בוט", "app": "📱 אפליקציה", "mini": "🧩 מיני-אפליקציה", "server": "🖧 שרת"}[s] for s in record["surfaces"])
        block = (f"### {record['name']} · `{key}`\n\n**מתג:** ( ) ✅ פעיל  (x) ⬜ כבוי  ( ) 🚫 בטל\n**משטחים:** {surf} · **סטטוס:** 🔧 ממתין לבנייה\n\n"
                 f"**שליטת משתמש:** (x) 🔒 נעול  ( ) 👁 הסתרה אישית  ( ) 🎛 הסתרה וסידור\n\n{desc}\n\n"
                 f"> **פקודה:** ממש את `{key}` ({record['name']}). מה: {desc} איך: {how or 'לפי התיאור'}. משטחים: {surf}. "
                 "רשום את הרעיון ב-registry ודרך ה-surface adapter. הוסף בדיקה קצרה ועדכן סטטוס ל-⚡ נבנה.\n")
        gid = self.db.x("INSERT INTO adv_generated(key,record,block,created_at,by_ai) VALUES(?,?,?,?,?)",
                        (key, json.dumps(record, ensure_ascii=False), block, time.time(), by_ai))
        return {"id": gid, "record": record, "block": block, "by_ai": bool(by_ai), "desc": desc, "how": how}

    def generated(self) -> list[dict]:
        return [dict(r, record=json.loads(r["record"])) for r in self.db.q("SELECT * FROM adv_generated ORDER BY id DESC LIMIT 30")]

    def approve_generated(self, gid: int, by: int = 0) -> dict:
        """Adds the idea: to the registry (🔧 planned, ⬜ off) and to data/ideas_generated/ (the manifest records + the command blocks)."""
        r = self.db.one("SELECT * FROM adv_generated WHERE id=? AND status='draft'", (int(gid),))
        if not r:
            raise RegistryError("הטיוטה כבר אושרה או נמחקה")
        rec = json.loads(r["record"])
        if self.reg.has(rec["key"]):
            raise RegistryError("כבר יש רעיון עם המזהה הזה")
        d = os.path.join(os.environ.get("HUB_DATA", "data"), "ideas_generated")
        os.makedirs(d, exist_ok=True)
        mp = os.path.join(d, "features_manifest.generated.json")
        try:
            cur = json.load(open(mp, encoding="utf-8")) if os.path.exists(mp) else {"features": []}
        except ValueError:
            cur = {"features": []}
        cur["features"].append(rec)
        with open(mp, "w", encoding="utf-8") as fh:
            json.dump(cur, fh, ensure_ascii=False, indent=1)
        with open(os.path.join(d, "IDEAS_GENERATED_HE.md"), "a", encoding="utf-8") as fh:
            fh.write(("\n" if os.path.getsize(fh.name) else "<div dir=\"rtl\">\n\n# רעיונות שנוספו מהפאנל\n\n") + r["block"] + "\n")
        self.db.x("INSERT OR IGNORE INTO features(key,name,category,state,surfaces,requires,build_status,user_control,uc_default,tier,origin,updated_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (rec["key"], rec["name"], rec["category"], "off", json.dumps(rec["surfaces"]), json.dumps(rec["requires"]),
                                                      "planned", "locked", "locked", 2, "generated", time.time()))
        self.reg.reload()
        from .features import CATALOG, CATS, Feature
        if "generated" not in CATS:
            CATS["generated"] = ("🧩 רעיונות חדשים", "🧩")
        CATALOG[rec["key"]] = Feature(rec["key"], "generated", rec["name"], "", "")
        self.db.x("UPDATE adv_generated SET status='added' WHERE id=?", (int(gid),))
        self.reg._audit(self.reg._batch(), by, "system", rec["key"], "", "generated idea")
        self.reg._changed("state", [rec["key"]])
        return {"key": rec["key"], "files": [mp, os.path.join(d, "IDEAS_GENERATED_HE.md")]}

    def drop_generated(self, gid: int) -> None:
        self.db.x("UPDATE adv_generated SET status='dropped' WHERE id=?", (int(gid),))

    # ================================================================ the background loop
    async def loop(self) -> None:
        await asyncio.sleep(35)
        while True:
            try:
                for m in self.tick_rollouts():
                    await self.hub.notify_admins(m)
                for r in self.tick_experiments():
                    e = self.db.one("SELECT name FROM adv_experiments WHERE id=?", (r["id"],))
                    await self.hub.notify_admins(f"🧪 הניסוי \"{e['name'] if e else r['id']}\" הוכרע: {r['winner']} (p={r['stats']['p']}).")
                self.prune()
            except Exception as e:  # noqa: BLE001
                log.warning("adv d loop: %s", e)
            await asyncio.sleep(300)

