"""Wave 9: advanced extensions of the core (the smart banner, the layout editor, the state engine, the surface adapter,
operations and development). Every one of them is a switch, off by default; off = it does nothing and shows nothing.

Part A (⭐ quick and worth it):
  adv_banner_command_palette    one search for an idea, a screen, a user or an action (Ctrl+K or the 🔎 in the banner)
  adv_banner_health_lights      green / yellow / red for the bot, the database, TMDB, the scans and the server
  adv_banner_pending_changes    switch and layout changes are collected and published in one atomic batch
  adv_banner_scenes             "שבת", "ילדים", "עומס", "תחזוקה" (and saved ones) change many switches at once, with a way back
  adv_layout_time_travel        every layout version, a visual diff between two, restore of any of them
  adv_layout_templates          ready layouts (Netflix, music, minimal, kids) built from the active ideas only
  adv_layout_folders            a "folder:" slot is a drawer of buttons with a name and an icon
  adv_state_schedule            an idea is on only between hours, on some days, until a date, or by a cron rule
  adv_state_per_surface         on in the app, off in the bot, cancelled in the Mini App (+ "apply to all")
  adv_state_kill_switch         one double press switches off everything that is not critical (a snapshot to go back)
  adv_state_dry_run             "what happens if I switch X off": dependencies, buttons that go, users affected
  adv_state_snapshots           named sets of switches (and layouts), restored atomically
  adv_adapt_empty_hide          an entry with nothing to show is left out (and the admins see why)
  adv_adapt_migrate_layout      after every change of states the live layouts are normalized (no holes, no strays)
  adv_ops_audit_diff            every change in the log with its before and after
  adv_ops_one_click_rollback    a full snapshot every hour; the whole system back to any of them
  adv_ops_auto_backup_on_change a batch of more than 10 switches makes a snapshot first
  adv_dev_schema_validate       the manifest, layouts, imports and snapshots are checked against a JSON Schema
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from datetime import datetime

from . import features
from .adv_schema import SCHEMAS, check
from .registry.layout import LAYOUT_KINDS, LAYOUT_SURFACES, SLOT_TITLES, TABBAR_MAX, default_layout, validate
from .registry.store import STATES, SURFACES, RegistryError
from .registry import surfaces as sf

log = logging.getLogger("adv")
on = features.on

SCHEMA = """
CREATE TABLE IF NOT EXISTS adv_snapshots(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'manual',
  data TEXT NOT NULL, created_at REAL NOT NULL, created_by INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_adv_snap_kind ON adv_snapshots(kind, created_at);
CREATE TABLE IF NOT EXISTS adv_scenes(
  name TEXT PRIMARY KEY, title TEXT NOT NULL, icon TEXT NOT NULL DEFAULT '🎬', states TEXT NOT NULL DEFAULT '{}',
  layouts TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, created_by INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS adv_schedules(
  key TEXT PRIMARY KEY, days TEXT NOT NULL DEFAULT '', start TEXT NOT NULL DEFAULT '', end TEXT NOT NULL DEFAULT '',
  until TEXT NOT NULL DEFAULT '', cron TEXT NOT NULL DEFAULT '', last_want INTEGER NOT NULL DEFAULT -1,
  created_at REAL NOT NULL, created_by INTEGER NOT NULL DEFAULT 0);
"""

KEYS_A = ("adv_banner_command_palette", "adv_banner_health_lights", "adv_banner_pending_changes", "adv_banner_scenes",
          "adv_layout_time_travel", "adv_layout_templates", "adv_layout_folders", "adv_state_schedule",
          "adv_state_per_surface", "adv_state_kill_switch", "adv_state_dry_run", "adv_state_snapshots",
          "adv_adapt_empty_hide", "adv_adapt_migrate_layout", "adv_ops_audit_diff", "adv_ops_one_click_rollback",
          "adv_ops_auto_backup_on_change", "adv_dev_schema_validate")
ALWAYS_CRITICAL = {"adv_state_kill_switch", "adv_state_snapshots", "adv_ops_one_click_rollback", "adv_banner_health_lights",
                   "feature_flags_core"}
CRITICAL_CATS = ("security", "bugfix")
SNAP_KINDS = {"manual": "💾 ידני", "hourly": "🕐 שעתי", "auto": "🛟 לפני שינוי גדול", "kill": "🛑 לפני מתג חירום",
              "scene": "🎬 לפני סצנה", "rollback": "⏪ לפני חזרה", "restore": "♻️ לפני שחזור"}
HOURLY_KEEP = 7 * 24
OTHER_KEEP = 60

# built-in scenes: categories (CATS ids) and keys to switch off / on
SCENES = {
    "shabbat": {"title": "מצב שבת", "icon": "🕯", "on": ["shabbat_mode"], "off_cats": ["notify", "notify2", "growth"], "off": []},
    "kids": {"title": "מצב ילדים", "icon": "🧸", "on": ["kids_mode"], "off_cats": ["ai", "ai2", "social", "growth"], "off": []},
    "load": {"title": "מצב עומס", "icon": "🐢", "on": ["lite_mode_server"], "off_cats": ["stats", "growth", "social"],
             "off": ["smart_prefetch", "dead_file_check", "sampled_file_check", "link_health_scan", "ai_auto_tag_moods"]},
    "maintenance": {"title": "מצב תחזוקה", "icon": "🛠", "on": ["maintenance_mode"], "off_cats": [], "off": []},
}

# layout templates: an order of categories / key parts (first match wins), and per-template rules
TEMPLATES = {
    "netflix": {"title": "🎬 זרימה בסגנון נטפליקס", "rules": ["catalog", "movies2", "watch", "search", "music"], "big_first": 2},
    "music": {"title": "🎵 נגן מוזיקה", "rules": ["music", "search", "catalog"], "big_first": 1},
    "minimal": {"title": "◻️ מינימליסטי", "rules": ["catalog", "music", "search"], "cap": 4},
    "kids": {"title": "🧸 ילדים", "rules": ["catalog", "music", "look", "a11y"], "size": "l", "last": ["ai", "ai2", "social", "growth", "admin", "admin2"]},
}

DOW = {0: "א", 1: "ב", 2: "ג", 3: "ד", 4: "ה", 5: "ו", 6: "ש"}

# adv_adapt_empty_hide: (feature key, entry id) -> fn(hub, viewer) -> how many things it has to show
COUNTERS: dict[tuple[str, str], object] = {}


def counter(key: str, entry: str):
    """@counter("my_idea", "row") def n(hub, viewer): return … - an entry with 0 is left out of the screens."""
    def deco(fn):
        COUNTERS[(key, entry)] = fn
        return fn
    return deco


def _now_il() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Jerusalem"))
    except Exception:  # noqa: BLE001
        return datetime.now()


def _hm(s: str) -> int:
    h, m = s.split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError
    return h * 60 + m


def _cron_field(f: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in f.split(","):
        step = 1
        if "/" in part:
            part, st = part.split("/", 1)
            step = int(st)
            if step < 1:
                raise ValueError
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
        else:
            a = b = int(part)
        if a < lo or b > hi or a > b:
            raise ValueError
        out.update(range(a, b + 1, step))
    return out


def cron_parse(expr: str) -> list[set[int]]:
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError("צריך 5 שדות: דקה שעה יום חודש יום-בשבוע")
    f = [_cron_field(parts[0], 0, 59), _cron_field(parts[1], 0, 23), _cron_field(parts[2], 1, 31),
         _cron_field(parts[3], 1, 12), _cron_field(parts[4].replace("7", "0"), 0, 6)]
    return f


def cron_match(expr: str, t: datetime) -> bool:
    mi, ho, dom, mon, dow = cron_parse(expr)
    return (t.minute in mi and t.hour in ho and t.day in dom and t.month in mon and (t.weekday() + 1) % 7 in dow)


def schedule_want(s: dict, t: datetime) -> bool | None:
    """True / False = the idea should be on / off now. None = the schedule is over (past its date)."""
    if s.get("until") and t.date().isoformat() > s["until"]:
        return None
    if s.get("cron"):
        return cron_match(s["cron"], t)
    dow = (t.weekday() + 1) % 7          # Sunday = 0
    if s.get("days") and str(dow) not in s["days"]:
        # an overnight window that started yesterday still counts
        if s.get("start") and s.get("end") and _hm(s["start"]) > _hm(s["end"]) and str((dow - 1) % 7) in s["days"] \
                and t.hour * 60 + t.minute < _hm(s["end"]):
            return True
        return False
    if s.get("start") and s.get("end"):
        a, b, m = _hm(s["start"]), _hm(s["end"]), t.hour * 60 + t.minute
        if a <= b:
            return a <= m < b
        if m >= a:
            return True
        if m < b:      # after midnight: only if yesterday was an allowed day
            return not s.get("days") or str((dow - 1) % 7) in s["days"]
        return False
    return True


# ---------------------------------------------------------------- layouts: diff and normalize (pure)
def _refs(layout: dict) -> dict[tuple[str, str], dict]:
    out = {}
    for slot in layout.get("slots", []):
        for i, it in enumerate(slot.get("items", [])):
            out[(it.get("feature_key"), it.get("entry"))] = {"slot": slot.get("id"), "pos": i, "row": it.get("row", 0),
                                                              "label": it.get("label", ""), "size": it.get("size", "m"),
                                                              "icon": it.get("icon", "")}
    return out


def layout_diff(a: dict, b: dict) -> dict:
    ra, rb = _refs(a or {"slots": []}), _refs(b or {"slots": []})
    added = [{"key": k, "entry": e, **rb[(k, e)]} for (k, e) in rb if (k, e) not in ra]
    removed = [{"key": k, "entry": e, **ra[(k, e)]} for (k, e) in ra if (k, e) not in rb]
    moved, changed = [], []
    for ref in ra.keys() & rb.keys():
        x, y = ra[ref], rb[ref]
        if x["slot"] != y["slot"] or x["pos"] != y["pos"]:
            moved.append({"key": ref[0], "entry": ref[1], "from": x["slot"], "to": y["slot"], "from_pos": x["pos"], "to_pos": y["pos"]})
        for f in ("label", "size", "icon", "row"):
            if x[f] != y[f]:
                changed.append({"key": ref[0], "entry": ref[1], "field": f, "old": x[f], "new": y[f]})
    sa = {s.get("id"): s.get("title", "") for s in (a or {}).get("slots", [])}
    sb = {s.get("id"): s.get("title", "") for s in (b or {}).get("slots", [])}
    slots = {"added": [k for k in sb if k not in sa], "removed": [k for k in sa if k not in sb],
             "renamed": [{"id": k, "old": sa[k], "new": sb[k]} for k in sa.keys() & sb.keys() if sa[k] != sb[k]]}
    n = len(added) + len(removed) + len(moved) + len(changed) + sum(len(v) for v in slots.values())
    return {"added": added, "removed": removed, "moved": sorted(moved, key=lambda m: (m["to"], m["to_pos"])),
            "changed": changed, "slots": slots, "count": n}


def normalize_layout(surface: str, layout: dict, reg, active: set[str] | None = None) -> tuple[dict, list[str]]:
    """No holes and no strays: unknown or cancelled buttons out, duplicates out, rows renumbered, and buttons of ideas
    that became active go to their own default slot (not to "new") when it exists and has room."""
    lay = copy.deepcopy(layout)
    notes: list[str] = []
    base = LAYOUT_SURFACES[surface]
    kinds = LAYOUT_KINDS[surface]
    specs = sf.specs()
    known = {(k, e.id): e for k, sp in specs.items() for e in sp.entries.get(base, []) if e.kind in kinds}
    seen: set = set()
    for slot in lay.get("slots", []):
        keep = []
        for it in slot.get("items", []):
            ref = (it.get("feature_key"), it.get("entry"))
            if ref not in known:
                notes.append(f"הוסר כפתור שלא קיים יותר: {ref[0]}/{ref[1]}")
                continue
            if reg.has(ref[0]) and reg.get(ref[0])["state"] == "cancelled":
                notes.append(f"הוסר כפתור של רעיון בטל: {ref[0]}")
                continue
            if ref in seen:
                notes.append(f"הוסר כפתור כפול: {ref[0]}/{ref[1]}")
                continue
            seen.add(ref)
            keep.append(it)
        slot["items"] = keep
    if active is not None:                        # newly active ideas: into their own slot
        by_id = {s.get("id"): s for s in lay.get("slots", [])}
        for ref, e in sorted(known.items(), key=lambda x: (x[1].order, x[0])):
            if ref in seen or ref[0] not in active or specs[ref[0]].core:
                continue
            dest = by_id.get(e.slot or "main")
            if dest is None:
                continue
            mx = dest.get("max") or 0
            if mx and len(dest["items"]) >= mx:
                continue
            dest["items"].append({"feature_key": ref[0], "entry": ref[1], "label": "", "icon": "", "size": "m",
                                  "row": len(dest["items"]), "col": 0, "roles": e.roles})
            seen.add(ref)
            notes.append(f"נוסף למקומו: {ref[0]}/{ref[1]} ← {dest.get('id')}")
    for slot in lay.get("slots", []):            # rows without holes (the keyboard keeps its grouping)
        items = slot.get("items", [])
        if surface == "bot_keyboards":
            rows = sorted({int(it.get("row") or 0) for it in items})
            remap = {r: i for i, r in enumerate(rows)}
            for it in items:
                old = int(it.get("row") or 0)
                if remap[old] != old:
                    it["row"] = remap[old]
        else:
            for i, it in enumerate(items):
                if int(it.get("row") or 0) != i:
                    it["row"] = i
    if lay != layout and not notes:
        notes.append("השורות סודרו מחדש (בלי חורים)")
    return lay, notes


class Adv:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        self.core = hub.core
        self.reg = hub.core.reg
        self.layouts = hub.core.layouts
        with self.db._lock:
            self.db.conn.executescript(SCHEMA)
            self.db.conn.commit()
        self._health: dict = {}
        self._health_ts = 0.0
        self._normalizing = False
        self.reg.before_change.append(self._before_change)
        self.reg.checks.append(self._schema_check)
        self.reg.listeners.append(self._changed)
        self.core.post.append(self._post_manifest)
        self.core.extras.append(self._extras)
        self._register_counters()

    # ================================================================ snapshots (adv_state_snapshots + rollback + kill)
    def capture(self, keys=None, surfaces=None) -> dict:
        rows = [f for f in self.reg.all() if keys is None or f["key"] in keys]
        lays = {}
        for s in (surfaces if surfaces is not None else LAYOUT_SURFACES):
            try:
                lays[s] = int(self.layouts.get(s)["version"])
            except RegistryError:
                pass
        return {"states": {f["key"]: f["state"] for f in rows},
                "surface_states": {f["key"]: f["surface_states"] for f in rows if f["surface_states"]},
                "levels": {f["key"]: f["user_control"] for f in rows}, "layouts": lays}

    def snapshot(self, name: str = "", kind: str = "manual", by: int = 0, keys=None, surfaces=None) -> int:
        data = self.capture(keys, surfaces)
        if keys is not None:
            data["partial"] = True
        sid = self.db.x("INSERT INTO adv_snapshots(name,kind,data,created_at,created_by) VALUES(?,?,?,?,?)",
                        (name[:60] or SNAP_KINDS.get(kind, kind), kind, json.dumps(data, ensure_ascii=False), time.time(), int(by or 0)))
        keep = HOURLY_KEEP if kind == "hourly" else OTHER_KEEP
        if kind != "manual":
            self.db.x("DELETE FROM adv_snapshots WHERE kind=? AND id NOT IN (SELECT id FROM adv_snapshots WHERE kind=? "
                      "ORDER BY id DESC LIMIT ?)", (kind, kind, keep))
        return sid

    def snapshots(self, kind: str | None = None, limit: int = 80) -> list[dict]:
        if kind:
            rows = self.db.q("SELECT id,name,kind,created_at,created_by,length(data) size FROM adv_snapshots WHERE kind=? "
                             "ORDER BY id DESC LIMIT ?", (kind, limit))
        else:
            rows = self.db.q("SELECT id,name,kind,created_at,created_by,length(data) size FROM adv_snapshots "
                             "ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r, kind_he=SNAP_KINDS.get(r["kind"], r["kind"])) for r in rows]

    def snap_data(self, sid: int) -> dict:
        r = self.db.one("SELECT * FROM adv_snapshots WHERE id=?", (int(sid),))
        if not r:
            raise RegistryError("אין צילום מצב כזה")
        return json.loads(r["data"])

    def delete_snapshot(self, sid: int) -> None:
        self.db.x("DELETE FROM adv_snapshots WHERE id=?", (int(sid),))

    def snap_diff(self, sid: int) -> dict:
        """What restoring would change, compared with now."""
        data, cur = self.snap_data(sid), self.capture()
        st = [(k, cur["states"][k], v) for k, v in data.get("states", {}).items() if k in cur["states"] and cur["states"][k] != v]
        lv = [(k, cur["levels"][k], v) for k, v in data.get("levels", {}).items() if k in cur["levels"] and cur["levels"][k] != v]
        la = [(s, cur["layouts"].get(s, 0), v) for s, v in data.get("layouts", {}).items() if cur["layouts"].get(s, 0) != v]
        return {"states": st, "levels": lv, "layouts": la, "count": len(st) + len(lv) + len(la)}

    def restore(self, sid: int, by: int = 0, kind_before: str = "restore") -> dict:
        data = self.snap_data(sid)
        bad = check(SCHEMAS["snapshot"], data) if on("adv_dev_schema_validate") else []
        if bad:
            raise RegistryError("צילום המצב לא תקין: " + "; ".join(bad[:3]))
        keys = list(data.get("states", {}))
        before = self.snapshot(f"לפני שחזור #{sid}", kind_before, by, keys=keys if data.get("partial") else None,
                               surfaces=list(data.get("layouts", {})))
        res = self.write(by, states=data.get("states"), surface_states=data.get("surface_states") if not data.get("partial") else
                         {k: v for k, v in (data.get("surface_states") or {}).items()},
                         levels=data.get("levels"), layouts=data.get("layouts"), note=f"שחזור #{sid}",
                         full_surfaces=not data.get("partial"))
        return {**res, "before": before}

    # ---------------------------------------------------------------- one atomic write of states, levels and layouts
    def write(self, by: int = 0, states: dict | None = None, surface_states: dict | None = None, levels: dict | None = None,
              layouts: dict | None = None, note: str = "", full_surfaces: bool = False) -> dict:
        """All or nothing. states {key: state}, surface_states {key: {surface: state}}, levels {key: level},
        layouts {surface: version} (0 = the default layout)."""
        reg, db = self.reg, self.db
        states = {k: v for k, v in (states or {}).items() if reg.has(k) and v in STATES and reg.get(k)["state"] != v}
        levels = {k: v for k, v in (levels or {}).items() if reg.has(k) and reg.get(k)["user_control"] != v}
        ss_new: dict[str, dict] = {}
        if surface_states is not None:
            for k in (reg.keys() if full_surfaces else surface_states.keys()):
                if not reg.has(k):
                    continue
                want = {s: v for s, v in (surface_states.get(k) or {}).items() if s in SURFACES and v in STATES and v != "on"}
                if want != reg.get(k)["surface_states"]:
                    ss_new[k] = want
        lays = {}
        for s, v in (layouts or {}).items():
            if s not in LAYOUT_SURFACES:
                continue
            cur = int(self.layouts.get(s)["version"])
            if int(v) != cur:
                if int(v) and not db.one("SELECT 1 FROM layouts WHERE surface=? AND version=?", (s, int(v))):
                    continue                  # that version is gone: the layout stays as it is
                lays[s] = (cur, int(v))
        changes = [(k, reg.get(k)["state"], v) for k, v in states.items()]
        if not (changes or levels or ss_new or lays):
            return {"batch": None, "changes": [], "levels": 0, "surfaces": 0, "layouts": 0}
        if changes:
            reg._before("restore", changes)
        batch = reg._batch()
        backup = {k: (reg.get(k)["state"], dict(reg.get(k)["surface_states"]), reg.get(k)["user_control"])
                  for k in set(states) | set(levels) | set(ss_new)}
        pub_backup = {s: cur for s, (cur, _) in lays.items()}
        with reg._lock:
            try:
                with db._lock:
                    for k, v in states.items():
                        old = reg.get(k)["state"]
                        reg._write_state(k, v, by)
                        reg._audit(batch, by, "state", k, old, v, note)
                    for k, ss in ss_new.items():
                        old = reg.get(k)["surface_states"]
                        db.x("UPDATE features SET surface_states=?, updated_at=?, updated_by=? WHERE key=?",
                             (json.dumps(ss), time.time(), int(by or 0), k))
                        reg._rows[k]["surface_states"] = ss
                        reg._audit(batch, by, "surfaces", k, json.dumps(old), json.dumps(ss), note)
                    for k, v in levels.items():
                        old = reg.get(k)["user_control"]
                        db.x("UPDATE features SET user_control=? WHERE key=?", (v, k))
                        reg._rows[k]["user_control"] = v
                        reg._audit(batch, by, "level", k, old, v, note)
                    for s, (cur, v) in lays.items():
                        self._publish_version(s, v)
                        reg._audit(batch, by, "layout", s, str(cur), str(v), "publish")
            except Exception:
                for k, (st, ss, lv) in backup.items():          # put everything back
                    db.x("UPDATE features SET state=?, surface_states=?, user_control=? WHERE key=?", (st, json.dumps(ss), lv, k))
                    if reg._mirror:
                        try:
                            reg._mirror(k, st)
                        except Exception:  # noqa: BLE001
                            pass
                for s, cur in pub_backup.items():
                    try:
                        Adv._publish_version(self, s, cur)
                    except Exception:  # noqa: BLE001
                        log.warning("could not put layout %s back", s)
                reg.reload()
                raise
        reg._changed("restore", list(set(states) | set(levels) | set(ss_new)))
        if lays:
            reg._changed("layout", list(lays))
        return {"batch": batch, "changes": changes, "levels": len(levels), "surfaces": len(ss_new), "layouts": len(lays)}

    def _publish_version(self, surface: str, version: int) -> None:
        with self.db._lock:
            self.db.conn.execute("UPDATE layouts SET published=0 WHERE surface=?", (surface,))
            if version:
                self.db.conn.execute("UPDATE layouts SET published=1 WHERE surface=? AND version=?", (surface, version))
            self.db.conn.commit()

    # ================================================================ adv_banner_pending_changes
    def apply(self, states: dict, layouts: dict, by: int = 0, with_deps: bool = False, force: bool = False,
              dry_run: bool = False) -> dict:
        """The drafts of the banner in one go: {key: state} and {surface: layout}. Nothing is written if anything fails."""
        reg = self.reg
        for k, v in states.items():
            reg.get(k)
            if v not in STATES:
                raise RegistryError("מצב לא מוכר")
        on_keys = [k for k, v in states.items() if v == "on"]
        off_keys = [k for k, v in states.items() if v != "on"]
        needs, deps = [], []
        if on_keys:
            p = reg.plan(on_keys, "on", with_deps=False)
            if p["conflicts"]:
                raise RegistryError("התנגשות עם: " + ", ".join(p["conflicts"]))
            needs = [n for n in p["needs"] if states.get(n) != "on"]
        if off_keys:
            for st in ("off", "cancelled"):
                ks = [k for k in off_keys if states[k] == st]
                if ks:
                    deps += [d for d in reg.plan(ks, st)["dependents"] if d not in states and d not in deps]
        errs = {}
        for s, lay in (layouts or {}).items():
            if s not in LAYOUT_SURFACES:
                errs[s] = ["משטח לא מוכר"]
                continue
            e = validate(s, lay) or reg.problems("layout", (s, lay))
            if e:
                errs[s] = e
        report = {"needs": needs, "dependents": deps, "layout_errors": errs,
                  "changes": [(k, reg.get(k)["state"], v) for k, v in states.items() if reg.get(k)["state"] != v],
                  "layouts": list(layouts or {})}
        if dry_run:
            return {"dry_run": True, **report}
        if errs:
            raise RegistryError("פריסה לא תקינה: " + "; ".join(f"{s}: {e[0]}" for s, e in errs.items()))
        if needs and not with_deps:
            raise RegistryError("צריך להפעיל גם: " + ", ".join(needs))
        if deps and not force:
            raise RegistryError("רעיונות תלויים יפסיקו לרוץ: " + ", ".join(deps[:8]))
        all_states = dict(states)
        for n in needs:
            all_states[n] = "on"
        new_versions = {}
        saved = []
        try:
            for s, lay in (layouts or {}).items():          # drafts first (they can still fail on their own)
                v = self.layouts.save(s, lay, by, "שינויים ממתינים")
                saved.append((s, v["version"]))
                new_versions[s] = v["version"]
            res = self.write(by, states=all_states, layouts=new_versions, note="שינויים ממתינים")
        except Exception:
            for s, v in saved:
                self.db.x("DELETE FROM layouts WHERE surface=? AND version=?", (s, v))
            raise
        return {**res, "layouts_published": new_versions, "dependents_stopped": deps}

    # ================================================================ adv_banner_scenes
    def scenes(self) -> list[dict]:
        out = []
        for name, sc in SCENES.items():
            st = self._scene_states(sc)
            out.append({"name": name, "title": sc["title"], "icon": sc["icon"], "builtin": True, "count": len(st), "layouts": 0})
        for r in self.db.q("SELECT * FROM adv_scenes ORDER BY created_at"):
            st = json.loads(r["states"])
            out.append({"name": r["name"], "title": r["title"], "icon": r["icon"], "builtin": False, "count": len(st),
                        "layouts": len(json.loads(r["layouts"]))})
        act = self.active_scene()
        for s in out:
            s["active"] = bool(act and act.get("name") == s["name"])
        return out

    def _scene_states(self, sc: dict) -> dict:
        out = {}
        for f in self.reg.all():
            k = f["key"]
            if f["state"] == "cancelled":
                continue
            cat = features.CATALOG[k].cat if k in features.CATALOG else ""
            if k in sc.get("off", []) or cat in sc.get("off_cats", []):
                if k not in ALWAYS_CRITICAL and not k.startswith("adv_"):
                    out[k] = "off"
        for k in sc.get("on", []):
            if self.reg.has(k) and self.reg.get(k)["state"] != "cancelled":
                out[k] = "on"
        return out

    def scene_spec(self, name: str) -> tuple[dict, dict, str]:
        if name in SCENES:
            sc = SCENES[name]
            return self._scene_states(sc), {}, sc["title"]
        r = self.db.one("SELECT * FROM adv_scenes WHERE name=?", (name,))
        if not r:
            raise RegistryError("אין סצנה כזו")
        return json.loads(r["states"]), json.loads(r["layouts"]), r["title"]

    def save_scene(self, title: str, by: int = 0, cats: list[str] | None = None, keys: list[str] | None = None,
                   with_layouts: bool = False, icon: str = "🎬") -> str:
        title = title.strip()[:30]
        if not title:
            raise RegistryError("חסר שם לסצנה")
        sel = set(keys or [])
        for f in self.reg.all():
            if cats and f["key"] in features.CATALOG and features.CATALOG[f["key"]].cat in cats:
                sel.add(f["key"])
        if not cats and not keys:
            sel = {f["key"] for f in self.reg.all() if f["build_status"] == "built" or f["key"] in features.LIVE}
        states = {k: self.reg.get(k)["state"] for k in sel if self.reg.has(k) and self.reg.get(k)["state"] != "cancelled"}
        if not states:
            raise RegistryError("לא נבחרו רעיונות")
        lays = {s: int(self.layouts.get(s)["version"]) for s in LAYOUT_SURFACES} if with_layouts else {}
        import hashlib
        name = "s_" + hashlib.sha1(title.encode()).hexdigest()[:8]
        self.db.x("INSERT OR REPLACE INTO adv_scenes(name,title,icon,states,layouts,created_at,created_by) VALUES(?,?,?,?,?,?,?)",
                  (name, title, (icon or "🎬")[:4], json.dumps(states), json.dumps(lays), time.time(), int(by or 0)))
        return name

    def delete_scene(self, name: str) -> None:
        self.db.x("DELETE FROM adv_scenes WHERE name=?", (name,))

    def active_scene(self) -> dict | None:
        try:
            return json.loads(self.db.meta_get("adv:scene", "") or "null")
        except ValueError:
            return None

    def activate_scene(self, name: str, by: int = 0, dry_run: bool = False) -> dict:
        states, lays, title = self.scene_spec(name)
        on_keys = [k for k, v in states.items() if v == "on" and self.reg.has(k)]
        if on_keys:
            for n in self.reg.plan(on_keys, "on")["needs"]:
                states.setdefault(n, "on")
        changes = [(k, self.reg.get(k)["state"], v) for k, v in states.items() if self.reg.has(k) and self.reg.get(k)["state"] != v]
        if dry_run:
            return {"dry_run": True, "changes": changes, "layouts": lays}
        cur = self.active_scene()
        if cur and cur.get("snap"):                       # one scene at a time: back to the real state first
            self.restore(cur["snap"], by, "scene")
        snap = self.snapshot(f"לפני {title}", "scene", by, keys=list(states), surfaces=list(lays))
        res = self.write(by, states=states, layouts=lays, note=f"סצנה: {title}")
        self.db.meta_set("adv:scene", json.dumps({"name": name, "title": title, "snap": snap, "ts": time.time()}))
        return {**res, "snap": snap}

    def leave_scene(self, by: int = 0) -> dict:
        cur = self.active_scene()
        if not cur:
            raise RegistryError("אין סצנה פעילה")
        res = self.restore(cur["snap"], by, "scene")
        self.db.meta_set("adv:scene", "")
        return res

    # ================================================================ adv_state_kill_switch
    def _crit_cfg(self) -> dict:
        try:
            return json.loads(self.db.meta_get("adv:critical", "") or "{}")
        except ValueError:
            return {}

    def critical(self) -> set[str]:
        c = self._crit_cfg()
        out = set(ALWAYS_CRITICAL)
        for f in self.reg.all():
            k = f["key"]
            if k in features.CATALOG and features.CATALOG[k].cat in CRITICAL_CATS:
                out.add(k)
        out |= set(c.get("add", []))
        out -= set(c.get("remove", [])) - ALWAYS_CRITICAL
        return out

    def set_critical(self, key: str, val: bool) -> bool:
        self.reg.get(key)
        c = self._crit_cfg()
        add, rem = set(c.get("add", [])), set(c.get("remove", []))
        if val:
            add.add(key)
            rem.discard(key)
        else:
            if key in ALWAYS_CRITICAL:
                raise RegistryError("הרעיון הזה תמיד קריטי (בלעדיו אי אפשר לחזור)")
            rem.add(key)
            add.discard(key)
        self.db.meta_set("adv:critical", json.dumps({"add": sorted(add), "remove": sorted(rem)}))
        return key in self.critical()

    def killed(self) -> dict | None:
        try:
            return json.loads(self.db.meta_get("adv:killed", "") or "null")
        except ValueError:
            return None

    def kill(self, by: int = 0, dry_run: bool = False) -> dict:
        crit = self.critical()
        keys = [f["key"] for f in self.reg.all() if f["state"] == "on" and f["key"] not in crit]
        if dry_run:
            return {"dry_run": True, "count": len(keys), "keys": keys, "critical": sorted(crit)}
        if self.killed():
            raise RegistryError("מתג החירום כבר פעיל")
        snap = self.snapshot("לפני מתג חירום", "kill", by)
        res = self.write(by, states={k: "off" for k in keys}, note="🛑 מתג חירום")
        self.db.meta_set("adv:killed", json.dumps({"snap": snap, "ts": time.time(), "count": len(keys), "by": by}))
        self.hub._spawn(self.hub.notify_admins(f"🛑 מתג החירום הופעל: {len(keys)} תכונות כובו (הקריטיות נשארו). "
                                              "החזרה: בבאנר של הפאנל או /kill בבוט."))
        return {**res, "count": len(keys), "snap": snap}

    def unkill(self, by: int = 0) -> dict:
        k = self.killed()
        if not k:
            raise RegistryError("מתג החירום לא פעיל")
        res = self.restore(k["snap"], by, "rollback")
        self.db.meta_set("adv:killed", "")
        self.hub._spawn(self.hub.notify_admins("♻️ מתג החירום בוטל: המצב הקודם הוחזר."))
        return res

    # ================================================================ adv_state_dry_run
    def dry_run(self, keys: list[str], state: str) -> dict:
        reg = self.reg
        for k in keys:
            reg.get(k)
        p = reg.plan(keys, state, with_deps=True, force=True)
        p0 = reg.plan(keys, state)
        going = [c[0] for c in p["changes"]]
        stops = [d for d in p0["dependents"]]
        turn_on = [n for n in p0["needs"]]
        affected = set(going) | set(stops)
        buttons = []
        for k in sorted(affected):
            sp = sf.specs().get(k)
            if not sp:
                continue
            for s, es in sp.entries.items():
                for e in es:
                    if e.kind != "callback":
                        buttons.append({"key": k, "surface": s, "kind": e.kind, "label": e.label or e.id})
        placed = 0
        for s in LAYOUT_SURFACES:
            lay = self.layouts.get(s)
            if lay["version"]:
                placed += sum(1 for sl in lay["layout"].get("slots", []) for it in sl.get("items", []) if it.get("feature_key") in affected)
        user_facing = any(set(reg.get(k)["surfaces"]) & {"bot", "app", "mini"} for k in affected if reg.has(k))
        try:
            active30 = self.db.one("SELECT COUNT(*) c FROM users WHERE last_seen>?", (time.time() - 30 * 86400,))["c"] if user_facing else 0
        except Exception:  # noqa: BLE001 - no users table yet
            active30 = 0
        ks = sorted(affected) or [""]
        q = ",".join("?" * len(ks))
        prefs = self.db.one(f"SELECT COUNT(DISTINCT user_id) c FROM user_prefs WHERE feature_key IN ({q})", tuple(ks))["c"]
        crit = self.critical() & affected if state != "on" else set()
        sched = [r["key"] for r in self.db.q(f"SELECT key FROM adv_schedules WHERE key IN ({q})", tuple(ks))]
        warnings = []
        if crit:
            warnings.append("כולל תכונות קריטיות: " + ", ".join(sorted(crit)))
        if sched:
            warnings.append("לחלק מהן יש תזמון שישנה אותן שוב: " + ", ".join(sched))
        if p0["conflicts"]:
            warnings.append("מתנגש עם: " + ", ".join(p0["conflicts"]))
        name = lambda k: reg.get(k)["name"] if reg.has(k) else k  # noqa: E731
        return {"state": state, "changes": [{"key": k, "name": name(k), "old": o, "new": n} for k, o, n in p["changes"]],
                "dependents_stop": [{"key": k, "name": name(k)} for k in stops],
                "also_on": [{"key": k, "name": name(k)} for k in turn_on],
                "buttons": buttons[:80], "buttons_count": len(buttons), "placed_in_layouts": placed,
                "users_active_30d": active30, "users_with_prefs": prefs, "warnings": warnings,
                "appear": state == "on"}

    # ================================================================ adv_state_schedule
    def schedules(self) -> list[dict]:
        out = []
        t = _now_il()
        for r in self.db.q("SELECT * FROM adv_schedules ORDER BY key"):
            d = dict(r)
            try:
                d["now"] = schedule_want(d, t)
            except ValueError:
                d["now"] = None
            d["name"] = self.reg.get(d["key"])["name"] if self.reg.has(d["key"]) else d["key"]
            d["text"] = self.schedule_text(d)
            out.append(d)
        return out

    @staticmethod
    def schedule_text(s: dict) -> str:
        if s.get("cron"):
            t = f"לפי cron: {s['cron']}"
        else:
            parts = []
            if s.get("days"):
                parts.append("ימים " + ",".join(DOW[int(c)] for c in s["days"]))
            if s.get("start") and s.get("end"):
                parts.append(f"{s['start']}–{s['end']}")
            t = " · ".join(parts) or "תמיד"
        if s.get("until"):
            t += f" · עד {s['until']}"
        return t

    def set_schedule(self, key: str, days: str = "", start: str = "", end: str = "", until: str = "", cron: str = "",
                     by: int = 0) -> dict:
        self.reg.get(key)
        days = "".join(sorted(set(c for c in days if c in "0123456")))
        if bool(start) != bool(end):
            raise RegistryError("צריך גם שעת התחלה וגם שעת סיום")
        try:
            if start:
                _hm(start), _hm(end)
            if cron:
                cron_parse(cron)
            if until:
                datetime.strptime(until, "%Y-%m-%d")
        except ValueError as e:
            raise RegistryError("תזמון לא תקין" + (f": {e}" if str(e) else "")) from None
        if not (days or start or until or cron):
            raise RegistryError("תזמון ריק")
        self.db.x("INSERT OR REPLACE INTO adv_schedules(key,days,start,end,until,cron,last_want,created_at,created_by) "
                  "VALUES(?,?,?,?,?,?,-1,?,?)", (key, days, start, end, until, cron.strip(), time.time(), int(by or 0)))
        self.tick_schedules()
        return next((s for s in self.schedules() if s["key"] == key), {"key": key, "finished": True})

    def del_schedule(self, key: str) -> None:
        self.db.x("DELETE FROM adv_schedules WHERE key=?", (key,))

    def tick_schedules(self, t: datetime | None = None) -> list[tuple[str, str]]:
        """Switches what the schedule says, only when what it says changes (a manual change in between stays)."""
        if not on("adv_state_schedule"):
            return []
        t = t or _now_il()
        done = []
        for r in self.db.q("SELECT * FROM adv_schedules"):
            k = r["key"]
            if not self.reg.has(k) or self.reg.get(k)["state"] == "cancelled":
                continue
            try:
                w = schedule_want(dict(r), t)
            except ValueError:
                continue
            if w is None:                                  # past its date: off, and the schedule is finished
                if self.reg.get(k)["state"] == "on":
                    self._sched_set(k, "off")
                    done.append((k, "off"))
                self.db.x("DELETE FROM adv_schedules WHERE key=?", (k,))
                continue
            want = 1 if w else 0
            if want == r["last_want"]:
                continue
            self.db.x("UPDATE adv_schedules SET last_want=? WHERE key=?", (want, k))
            st = "on" if want else "off"
            if self.reg.get(k)["state"] != st:
                self._sched_set(k, st)
                done.append((k, st))
        return done

    def _sched_set(self, key: str, st: str) -> None:
        try:
            self.reg.set_state(key, st, 0, with_deps=True, force=True)
        except RegistryError as e:
            log.warning("schedule %s: %s", key, e)

    # ================================================================ adv_state_per_surface
    def surfaces_all(self, key: str, state: str | None = None, by: int = 0) -> dict:
        """The master switch of one idea: the same state on every surface (clears the per-surface states)."""
        f = self.reg.get(key)
        states = {key: state} if state and state != f["state"] else {}
        return self.write(by, states=states, surface_states={key: {}}, note="כל המשטחים")

    # ================================================================ adv_state_snapshots: rollback list
    def timeline(self, days: int = 7) -> list[dict]:
        since = time.time() - days * 86400
        rows = self.db.q("SELECT id,name,kind,created_at FROM adv_snapshots WHERE created_at>? ORDER BY id DESC LIMIT 400", (since,))
        return [dict(r, kind_he=SNAP_KINDS.get(r["kind"], r["kind"])) for r in rows]

    def hourly(self) -> int | None:
        if not on("adv_ops_one_click_rollback"):
            return None
        last = self.db.one("SELECT created_at FROM adv_snapshots WHERE kind='hourly' ORDER BY id DESC LIMIT 1")
        if last and time.time() - last["created_at"] < 3600 - 30:
            return None
        return self.snapshot(_now_il().strftime("%d/%m %H:00"), "hourly")

    # ================================================================ adv_ops_auto_backup_on_change (hook)
    def _before_change(self, kind: str, changes: list) -> None:
        if not on("adv_ops_auto_backup_on_change"):
            return
        n = int(features.cfg("adv_ops_auto_backup_on_change", "threshold", 10) or 10)
        if len(changes) > n:
            self.snapshot(f"לפני שינוי של {len(changes)} מתגים", "auto")

    # ================================================================ adv_dev_schema_validate (hook)
    def _schema_check(self, kind: str, data) -> list[str]:
        if not on("adv_dev_schema_validate"):
            return []
        if kind == "layout":
            surface, lay = data
            return check(SCHEMAS["layout"], lay)
        if kind in SCHEMAS:
            return check(SCHEMAS[kind], data)
        return []

    def manifest_problems(self, path=None) -> list[str]:
        from .registry.store import MANIFEST, load_manifest
        try:
            m = load_manifest(path or MANIFEST)
        except Exception as e:  # noqa: BLE001
            return [f"הקובץ לא נקרא: {e}"]
        return check(SCHEMAS["manifest"], m)

    # ================================================================ adv_adapt_migrate_layout (listener)
    def _changed(self, kind: str, keys: list[str]) -> None:
        if kind in ("layout", "level", "policy", "prefs") or self._normalizing or not on("adv_adapt_migrate_layout"):
            return
        self.normalize_all()

    def normalize_all(self, by: int = 0) -> dict:
        self._normalizing = True
        out = {}
        try:
            active = {k for k in self.reg.keys() if self.reg.is_on(k)}
            for s in LAYOUT_SURFACES:
                cur = self.layouts.get(s)
                if not cur["version"]:
                    continue                      # the default layout is always whole
                lay, notes = normalize_layout(s, cur["layout"], self.reg, active)
                if notes and lay != cur["layout"]:
                    try:
                        v = self.layouts.save(s, lay, by, "🔧 תיקון אוטומטי")
                        self.layouts.publish(s, v["version"], by)
                        out[s] = notes
                    except RegistryError as e:
                        log.warning("normalize %s: %s", s, e)
        finally:
            self._normalizing = False
        return out

    # ================================================================ adv_layout_time_travel
    def layout_history(self, surface: str) -> list[dict]:
        vs = self.layouts.versions(surface)
        out, prev = [], None
        for v in reversed(vs):
            lay = self.layouts.get(surface, v["version"])["layout"]
            d = layout_diff(prev, lay) if prev is not None else None
            out.append({**v, "diff_count": d["count"] if d else None})
            prev = lay
        return list(reversed(out))

    def layout_compare(self, surface: str, a: int, b: int) -> dict:
        la = self.layouts.get(surface, a)["layout"] if a else default_layout(surface)
        lb = self.layouts.get(surface, b)["layout"] if b else default_layout(surface)
        names = {f["key"]: f["name"] for f in self.reg.all()}
        d = layout_diff(la, lb)
        for part in ("added", "removed", "moved", "changed"):
            for x in d[part]:
                x["name"] = names.get(x["key"], x["key"])
        names.update({k: names.get(k, k) for sl in la.get("slots", []) + lb.get("slots", []) for k in [it.get("feature_key") for it in sl.get("items", [])]})
        return {"a": a, "b": b, "diff": d, "layout_a": la, "layout_b": lb,
                "names": {k: names[k] for k in {it.get("feature_key") for sl in la.get("slots", []) + lb.get("slots", []) for it in sl.get("items", [])} if k in names}}

    def layout_restore(self, surface: str, version: int, by: int = 0) -> dict:
        lay = self.layouts.get(surface, version)["layout"] if version else default_layout(surface)
        v = self.layouts.save(surface, lay, by, f"שחזור מגרסה {version}")
        return self.layouts.publish(surface, v["version"], by)

    # ================================================================ adv_layout_templates
    def templates(self) -> dict:
        return {k: v["title"] for k, v in TEMPLATES.items()}

    def build_template(self, surface: str, name: str) -> dict:
        if name not in TEMPLATES:
            raise RegistryError("תבנית לא מוכרת")
        if surface not in LAYOUT_SURFACES:
            raise RegistryError("משטח לא מוכר")
        t = TEMPLATES[name]
        base = LAYOUT_SURFACES[surface]
        active = {k for k in self.reg.keys() if self.reg.is_on(k, base)}
        rules, last = t["rules"], t.get("last", [])

        def score(key: str) -> tuple:
            cat = features.CATALOG[key].cat if key in features.CATALOG else ""
            for i, r in enumerate(rules):
                if cat == r or r in key:
                    return (0, i)
            if cat in last:
                return (2, last.index(cat))
            return (1, 0)
        lay = default_layout(surface)
        for slot in lay["slots"]:
            items = [it for it in slot["items"] if it["feature_key"] in active or sf.specs()[it["feature_key"]].core]
            items.sort(key=lambda it: (score(it["feature_key"]), it["row"]))
            if t.get("size"):
                for it in items:
                    it["size"] = t["size"]
            for i, it in enumerate(items[: t.get("big_first", 0)]):
                it["size"] = "l"
            slot["items"] = items
        cap = t.get("cap")
        if cap and not surface.endswith("tabbar") and surface != "bot_menu":
            more = []
            for slot in lay["slots"]:
                if slot["id"] != "new" and len(slot["items"]) > cap:
                    more += slot["items"][cap:]
                    slot["items"] = slot["items"][:cap]
            if more:
                lay["slots"].insert(len(lay["slots"]) - 1, {"id": "folder:more", "title": "עוד", "icon": "📁", "max": 0, "items": more})
        if surface.endswith("tabbar"):
            for slot in lay["slots"]:
                slot["items"] = slot["items"][:TABBAR_MAX]
        for slot in lay["slots"]:
            for i, it in enumerate(slot["items"]):
                it["row"] = i
        return lay

    def apply_template(self, surface: str, name: str, by: int = 0) -> dict:
        lay = self.build_template(surface, name)
        return self.layouts.save(surface, lay, by, "תבנית: " + TEMPLATES[name]["title"])

    # ================================================================ adv_layout_folders + adv_adapt_empty_hide (manifest)
    def _post_manifest(self, v, man: dict) -> None:
        if on("adv_adapt_empty_hide"):
            hidden = []
            keep = []
            for e in man.get("entries", []):
                fn = COUNTERS.get((e["key"], e["id"]))
                n = None
                if fn is not None:
                    try:
                        n = int(fn(self.hub, v))
                    except Exception:  # noqa: BLE001 - a counter that fails never hides anything
                        n = None
                if n == 0:
                    hidden.append({"key": e["key"], "id": e["id"], "hidden_reason": "empty"})
                else:
                    keep.append(e)
            if hidden:
                man["entries"] = keep
                gone = {(h["key"], h["id"]) for h in hidden}
                for lay in man.get("layouts", {}).values():
                    for slot in lay.get("slots", []):
                        slot["items"] = [it for it in slot["items"] if (it.get("key"), it.get("id")) not in gone]
                    lay["slots"] = [s for s in lay.get("slots", []) if s["items"]]
                if v.is_admin:
                    man["hidden"] = hidden
        if on("adv_layout_folders"):
            where = {}
            for lay in man.get("layouts", {}).values():
                for slot in lay.get("slots", []):
                    if slot.get("kind") == "folder":
                        for it in slot["items"]:
                            where[(it.get("key"), it.get("id"))] = {"id": slot["id"], "title": slot.get("title") or "תיקייה",
                                                                    "icon": slot.get("icon", "📁")}
            for e in man.get("entries", []):
                f = where.get((e["key"], e["id"]))
                if f:
                    e["folder"] = f
        else:
            for lay in man.get("layouts", {}).values():       # off: a folder is just a regular group
                for slot in lay.get("slots", []):
                    slot.pop("kind", None)

    def _extras(self, v) -> dict:
        """Keeps the ETag honest: an entry that became empty (or full) changes what the viewer sees."""
        if not on("adv_adapt_empty_hide") or not COUNTERS:
            return {}
        sig = []
        for (k, e), fn in sorted(COUNTERS.items()):
            try:
                sig.append(1 if int(fn(self.hub, v)) else 0)
            except Exception:  # noqa: BLE001
                sig.append(1)
        return {"_eh": "".join(map(str, sig))}

    def _register_counters(self) -> None:
        @counter("download_page", "download")
        def _apps(hub, v):
            try:
                n = hub.db.one("SELECT COUNT(*) c FROM apk_apps a WHERE a.private=0 AND a.status='ok' AND EXISTS (SELECT 1 FROM apk_builds b "
                               "WHERE b.app_id=a.id AND b.status='ok' AND b.apk_url!='')")["c"]
            except Exception:  # noqa: BLE001 - no apk tables
                n = 0
            return n + (1 if (hub.s.public_url or "").strip() else 0) + (1 if getattr(hub, "_bot_username", "") else 0)

        @counter("core_user_personalization_ui", "my")
        def _mine(hub, v):
            return len(hub.core.policy.items_for(v.uid, v.surface)) if v.uid else 0

    # ================================================================ adv_banner_health_lights
    async def health(self, force: bool = False) -> dict:
        if not force and self._health and time.time() - self._health_ts < 25:
            return self._health
        lights = [await self._l_bot(), self._l_db(), self._l_tmdb(), self._l_scans(), self._l_server()]
        worst = "bad" if any(x["level"] == "bad" for x in lights) else "warn" if any(x["level"] == "warn" for x in lights) else "ok"
        self._health = {"lights": lights, "worst": worst, "ts": time.time()}
        self._health_ts = time.time()
        return self._health

    async def _l_bot(self) -> dict:
        t0 = time.time()
        try:
            await asyncio.wait_for(self.hub.tg.call("getMe", http_timeout=6), 7)
            ms = int((time.time() - t0) * 1000)
            return {"id": "bot", "label": "🤖 הבוט", "level": "ok" if ms < 2000 else "warn", "text": f"טלגרם עונה ({ms}ms)"}
        except Exception as e:  # noqa: BLE001
            return {"id": "bot", "label": "🤖 הבוט", "level": "bad", "text": "טלגרם לא עונה: " + str(e)[:120]}

    def _l_db(self) -> dict:
        t0 = time.time()
        try:
            self.db.one("SELECT COUNT(*) c FROM features")
            ms = int((time.time() - t0) * 1000)
            size = 0
            try:
                import os
                size = os.path.getsize(self.db.path) // (1024 * 1024)
            except (OSError, AttributeError, TypeError):
                pass
            return {"id": "db", "label": "🗄 מסד הנתונים", "level": "ok" if ms < 200 else "warn",
                    "text": f"עונה ({ms}ms)" + (f" · {size}MB" if size else "")}
        except Exception as e:  # noqa: BLE001
            return {"id": "db", "label": "🗄 מסד הנתונים", "level": "bad", "text": str(e)[:120]}

    def _l_tmdb(self) -> dict:
        from .movies.tmdb import TMDB
        try:
            key = self.hub.movies.tmdb_key()
        except Exception:  # noqa: BLE001
            key = getattr(self.hub.s, "tmdb_api_key", "") or ""
        if not key:
            return {"id": "tmdb", "label": "🎬 TMDB", "level": "off", "text": "לא הוגדר מפתח"}
        now = time.time()
        if now < TMDB.slow_until:
            return {"id": "tmdb", "label": "🎬 TMDB", "level": "warn", "text": "TMDB ביקש להאט (מגבלת קצב)"}
        lf, lo = getattr(TMDB, "last_fail", (0, "")), getattr(TMDB, "last_ok", 0)
        if lf[0] and lf[0] > lo and now - lf[0] < 600:
            return {"id": "tmdb", "label": "🎬 TMDB", "level": "bad", "text": f"הבקשה האחרונה נכשלה ({lf[1]})"}
        return {"id": "tmdb", "label": "🎬 TMDB", "level": "ok", "text": "תקין" + (f" · {int((now - lo) / 60)} דק׳ מאז בקשה" if lo else "")}

    def _l_scans(self) -> dict:
        try:
            rows = self.db.q("SELECT ok, error, started, ended FROM scan_runs ORDER BY id DESC LIMIT 5")
        except Exception:  # noqa: BLE001
            rows = []
        jobs = getattr(self.hub, "jobs", None)
        running = sum(1 for j in (jobs.items.values() if jobs else []) if getattr(j, "active", False))
        if not rows:
            return {"id": "scans", "label": "🔎 סריקות", "level": "ok", "text": f"אין סריקות אחרונות · {running} משימות רצות"}
        bad = [r for r in rows if not r["ok"] or r["error"]]
        if rows[0]["error"] or not rows[0]["ok"]:
            return {"id": "scans", "label": "🔎 סריקות", "level": "bad", "text": "הסריקה האחרונה נכשלה: " + (rows[0]["error"] or "")[:100]}
        return {"id": "scans", "label": "🔎 סריקות", "level": "warn" if bad else "ok",
                "text": (f"{len(bad)} מ-5 האחרונות נכשלו" if bad else "5 הסריקות האחרונות תקינות") + f" · {running} משימות רצות"}

    def _l_server(self) -> dict:
        try:
            st = self.hub.perf.status()
        except Exception as e:  # noqa: BLE001
            return {"id": "server", "label": "🖥 השרת", "level": "warn", "text": str(e)[:100]}
        level, parts = "ok", []
        mb = st.get("mem_free_mb")
        if mb is not None:
            parts.append(f"זיכרון פנוי {mb}MB")
            level = "bad" if mb < 150 else "warn" if mb < 400 else level
        pct = st.get("disk_free_pct")
        if pct is not None:
            parts.append(f"דיסק פנוי {pct}%")
            level = "bad" if pct < 8 else ("warn" if pct < 15 and level == "ok" else level)
        if st.get("lite"):
            parts.append("מצב קל")
            level = "warn" if level == "ok" else level
        return {"id": "server", "label": "🖥 השרת", "level": level, "text": " · ".join(parts) or "פועל"}

    # ================================================================ adv_banner_command_palette
    SCREENS = [("core:ideas", "🧩 רעיונות ומתגים"), ("core:uc", "👤 שליטת משתמש"), ("core:layout", "🧱 עורך הפריסה"),
               ("core:log", "📜 יומן שינויים"), ("core:health", "🩺 בריאות המתגים"), ("core:adv", "🛰 מתקדם"),
               ("tools:dash", "📈 לוח"), ("tools:todo", "📝 לטיפול"), ("tools:users", "👤 משתמשים"), ("tools:content", "🎞 תוכן"),
               ("tools:msgs", "💬 הודעות"), ("tools:ops", "⚙️ תפעול"), ("tools:reports", "📊 דוחות"), ("tools:aitab", "🧠 AI"),
               ("tools:perf", "⚡ ביצועים"), ("tools:security", "🔐 אבטחה"), ("tools:system", "🖥 מערכת"), ("tools:devtab", "🧪 פיתוח")]

    def palette(self, q: str = "") -> dict:
        actions = []
        if on("adv_state_kill_switch"):
            actions.append({"id": "kill" if not self.killed() else "unkill",
                            "label": "🛑 מתג חירום" if not self.killed() else "♻️ ביטול מתג החירום"})
        if on("adv_state_snapshots"):
            actions.append({"id": "snapshot", "label": "💾 צילום מצב עכשיו"})
        if on("adv_banner_scenes"):
            actions += [{"id": "scene:" + s["name"], "label": f"{s['icon']} הפעל {s['title']}"} for s in self.scenes()]
            if self.active_scene():
                actions.append({"id": "scene_leave", "label": "↩️ יציאה מהסצנה"})
        if on("adv_adapt_migrate_layout"):
            actions.append({"id": "normalize", "label": "🔧 תיקון הפריסות עכשיו"})
        out = {"screens": [{"id": i, "label": l} for i, l in self.SCREENS], "actions": actions,
               "features": [{"id": f["key"], "label": f["name"], "state": f["state"]} for f in self.reg.all()], "users": []}
        q = q.strip()
        if len(q) >= 2:
            try:
                out["users"] = [{"id": u["id"], "label": u.get("name") or str(u["id"])} for u in self.hub.admin.users(q, 8)]
            except Exception:  # noqa: BLE001
                pass
        return out

    # ================================================================ adv_ops_audit_diff
    def audit(self, limit: int = 60) -> list[dict]:
        rows = self.db.q("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (int(limit) * 6,))
        groups: dict[str, dict] = {}
        order = []
        names = {f["key"]: f["name"] for f in self.reg.all()}
        for r in rows:
            b = r["batch"] or f"#{r['id']}"
            g = groups.get(b)
            if g is None:
                if len(order) >= limit:
                    continue
                g = groups[b] = {"batch": b, "ts": r["ts"], "by": r["by_uid"], "note": r["note"] if r["note"] != "publish" else "",
                                 "undone": bool(r["undone"]), "before": {}, "after": {}, "layouts": [], "kinds": set()}
                order.append(b)
            g["kinds"].add(r["kind"].split(":")[0])
            if r["kind"] == "layout":
                if r["note"] == "publish":
                    try:
                        a, bb = int(r["old"] or 0), int(r["new"] or 0)
                        d = self.layout_compare(r["key"], a, bb)["diff"]
                    except (ValueError, RegistryError):
                        d = None
                    g["layouts"].append({"surface": r["key"], "from": r["old"], "to": r["new"], "diff": d})
                continue
            label = names.get(r["key"], r["key"]) + (f" ({r['kind'].split(':')[1]})" if ":" in r["kind"] else "")
            if r["kind"] == "level":
                label += " · שליטה"
            if r["kind"] == "surfaces":
                label += " · משטחים"
            g["before"][label] = _jload(r["old"])
            g["after"][label] = _jload(r["new"])
        out = []
        for b in order:
            g = groups[b]
            g["kinds"] = sorted(g["kinds"])
            out.append(g)
        return out

    # ================================================================ the background loop
    async def loop(self) -> None:
        await asyncio.sleep(20)
        while True:
            try:
                for k, st in self.tick_schedules():
                    name = self.reg.get(k)["name"] if self.reg.has(k) else k
                    log.info("schedule: %s -> %s", k, st)
                    if features.cfg("adv_state_schedule", "notify", 0):
                        await self.hub.notify_admins(f"⏰ לפי התזמון: \"{name}\" {'הופעלה' if st == 'on' else 'כובתה'}.")
                self.hourly()
            except Exception as e:  # noqa: BLE001
                log.warning("adv loop: %s", e)
            await asyncio.sleep(60)


def _jload(s: str):
    try:
        v = json.loads(s)
        return v if isinstance(v, (dict, list)) else s
    except (ValueError, TypeError):
        return s


def summary_keys() -> tuple[str, ...]:
    return KEYS_A


def scene_titles() -> dict:
    return {k: v["title"] for k, v in SCENES.items()}


__all__ = ["Adv", "counter", "layout_diff", "normalize_layout", "cron_match", "schedule_want", "SLOT_TITLES"]
