"""The feature registry (core_registry, core_state_engine, core_deps_conflicts, core_migration).

One source of truth for every idea and its state. It sits on top of the switches that already existed
(`meta` rows `feat:<id>`): those keep being written too, so turning `registry_enabled` off goes back to the old way
with nothing lost.

Tables (created by `migrate`, idempotent, a backup of the database is taken before the first run):
  features   key, name, category, state, surface_states, surfaces, requires, conflicts, native_app_only,
             min_app_version, capability, build_status, user_control, uc_default, tier, origin, fail_streak,
             last_error, updated_at, updated_by
  audit_log  every change, with the previous value, grouped in batches that can be undone for 30 seconds
  layouts    (see layout.py)        user_prefs (see policy.py)

Pure Python + sqlite, no network.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterable

log = logging.getLogger("registry")

STATES = ("on", "off", "cancelled")
LEVELS = ("locked", "hide", "arrange")
SURFACES = ("bot", "app", "mini")
SCHEMA_VERSION = 1
UNDO_WINDOW = 30            # seconds
FAIL_LIMIT = 3              # crashes in a row -> switched off
MANIFEST = Path(__file__).with_name("features_manifest.json")

SCHEMA = """
CREATE TABLE IF NOT EXISTS features(
  key TEXT PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'off',
  surface_states TEXT NOT NULL DEFAULT '{}',
  surfaces TEXT NOT NULL DEFAULT '[]',
  requires TEXT NOT NULL DEFAULT '[]',
  conflicts TEXT NOT NULL DEFAULT '[]',
  native_app_only INTEGER NOT NULL DEFAULT 0,
  min_app_version TEXT NOT NULL DEFAULT '',
  capability TEXT NOT NULL DEFAULT '',
  build_status TEXT NOT NULL DEFAULT 'planned',
  user_control TEXT NOT NULL DEFAULT 'locked',
  uc_default TEXT NOT NULL DEFAULT 'locked',
  tier INTEGER NOT NULL DEFAULT 0,
  origin TEXT NOT NULL DEFAULT '',
  fail_streak INTEGER NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL DEFAULT 0,
  updated_by INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_features_cat ON features(category);
CREATE INDEX IF NOT EXISTS idx_features_state ON features(state);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  by_uid INTEGER NOT NULL DEFAULT 0,
  batch TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,             -- state | level | policy | layout | prefs | system
  key TEXT NOT NULL DEFAULT '',
  old TEXT NOT NULL DEFAULT '',
  new TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  undone INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_audit_batch ON audit_log(batch);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);
CREATE TABLE IF NOT EXISTS layouts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  surface TEXT NOT NULL,
  version INTEGER NOT NULL,
  json TEXT NOT NULL,
  published INTEGER NOT NULL DEFAULT 0,
  created_by INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  UNIQUE(surface, version)
);
CREATE TABLE IF NOT EXISTS user_prefs(
  user_id INTEGER NOT NULL,
  feature_key TEXT NOT NULL,
  hidden INTEGER NOT NULL DEFAULT 0,
  layout_json TEXT NOT NULL DEFAULT '{}',
  updated_at REAL NOT NULL,
  PRIMARY KEY(user_id, feature_key)
);
"""


class RegistryError(Exception):
    status = 400


class UnknownFeature(RegistryError):
    status = 404


class NeedsDeps(RegistryError):
    """Turning on needs other ideas first. .needs = [keys]"""
    status = 409

    def __init__(self, key: str, needs: list[str]):
        super().__init__(f"להפעלת {key} צריך להפעיל גם: {', '.join(needs)}")
        self.needs = needs


class HasDependents(RegistryError):
    """Turning off would stop other ideas. .dependents = [keys]"""
    status = 409

    def __init__(self, key: str, dependents: list[str]):
        super().__init__(f"כיבוי {key} יעצור גם את: {', '.join(dependents)}")
        self.dependents = dependents


class Conflict(RegistryError):
    status = 409

    def __init__(self, key: str, other: list[str]):
        super().__init__(f"{key} מתנגש עם: {', '.join(other)} (צריך לכבות אחד מהם)")
        self.other = other


def load_manifest(path: Path = MANIFEST) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def ver_tuple(v: str) -> tuple[int, ...]:
    out = []
    for part in str(v or "0").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits or 0))
    return tuple(out + [0] * (3 - len(out)))


# ---------------------------------------------------------------------------------------------- migration
def migrate(db, backup_dir: str | None = None, manifest: dict | None = None, live: Iterable[str] = (),
            legacy_state: Callable[[str], str | None] | None = None) -> dict:
    """core_migration: idempotent. First run: backup of the database, tables, and every idea of the manifest with the
    state it already has in the old switches. Later runs only add ideas that are new and refresh their descriptions -
    states, levels and layouts that were changed are never overwritten. Returns a short report."""
    rep = {"backup": "", "added": 0, "schema_version": SCHEMA_VERSION, "first": False}
    have = int(db.meta_get("registry:schema_version", "0") or 0)
    if have < SCHEMA_VERSION:
        rep["first"] = True
        if backup_dir and db.path != ":memory:":
            Path(backup_dir).mkdir(parents=True, exist_ok=True)
            dest = str(Path(backup_dir) / f"pre-registry-{time.strftime('%Y%m%d-%H%M%S')}.db")
            try:
                db.snapshot(dest)
                rep["backup"] = dest
            except Exception as e:  # noqa: BLE001 - no space for a backup: do not touch the data
                raise RegistryError(f"לא הצלחתי לגבות את המסד לפני ההטמעה: {e}") from e
    with db._lock:
        db.conn.executescript(SCHEMA)
        db.conn.commit()
    man = manifest or load_manifest()
    live = set(live)
    now = time.time()
    rows = []
    for f in man.get("features", []):
        key = f["key"]
        state = None
        if legacy_state:
            state = legacy_state(key)
        if state not in STATES:
            state = f.get("default_state", "off")
        uc = f.get("user_control", "locked")
        rows.append((key, f.get("name", ""), f.get("category", ""), state, json.dumps(f.get("surfaces", [])),
                     json.dumps(f.get("requires", [])), json.dumps(f.get("conflicts", [])),
                     1 if f.get("native_app_only") else 0, f.get("min_app_version") or "", f.get("capability") or "",
                     "built" if key in live else f.get("build_status", "planned"), uc, uc, int(f.get("tier") or 0),
                     f.get("origin", ""), now))
    with db._lock:
        before = db.conn.execute("SELECT COUNT(*) FROM features").fetchone()[0]
        db.conn.executemany(
            "INSERT INTO features(key,name,category,state,surfaces,requires,conflicts,native_app_only,min_app_version,"
            "capability,build_status,user_control,uc_default,tier,origin,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET name=excluded.name, category=excluded.category, surfaces=excluded.surfaces, "
            "requires=excluded.requires, conflicts=excluded.conflicts, native_app_only=excluded.native_app_only, "
            "min_app_version=excluded.min_app_version, capability=excluded.capability, "
            "build_status=CASE WHEN excluded.build_status='built' THEN 'built' ELSE features.build_status END, "
            "uc_default=excluded.uc_default, tier=excluded.tier, origin=excluded.origin",
            rows)
        rep["added"] = db.conn.execute("SELECT COUNT(*) FROM features").fetchone()[0] - before
        db.conn.execute("INSERT INTO meta(k,v) VALUES('registry:schema_version',?) "
                        "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (str(SCHEMA_VERSION),))
        db.conn.commit()
    return rep


# ---------------------------------------------------------------------------------------------- the registry
class Registry:
    def __init__(self, db, manifest: dict | None = None, live: Iterable[str] = (), backup_dir: str | None = None,
                 legacy_state: Callable[[str], str | None] | None = None,
                 mirror: Callable[[str, str], None] | None = None):
        self.db = db
        self._lock = threading.RLock()
        self.report = migrate(db, backup_dir, manifest, live, legacy_state)
        self._mirror = mirror                # writes the old `feat:<id>` row too (registry_enabled=0 still works)
        self._rows: dict[str, dict] = {}
        self.listeners: list[Callable[[str, list[str]], None]] = []
        self.self_tests: dict[str, Callable[[], bool]] = {}
        self.before_change: list[Callable[[str, list], None]] = []   # wave 9: (kind, changes) before a batch is written
        self.checks: list[Callable[[str, object], list[str]]] = []   # wave 9: (kind, data) -> problems that block it
        self.gates: list[Callable[[list, int, str | None], None]] = []  # wave 9: (changes, by, surface) -> raise to stop
        self.on_auto_off: Callable[[str, str], None] | None = None   # (key, error) -> notify the admins
        self.reload()

    # ------------------------------------------------------------ reading
    def reload(self) -> None:
        with self._lock:
            rows = self.db.q("SELECT * FROM features")
            self._rows = {r["key"]: self._decode(r) for r in rows}

    @staticmethod
    def _decode(r) -> dict:
        d = dict(r)
        for k in ("surfaces", "requires", "conflicts"):
            try:
                d[k] = json.loads(d[k] or "[]")
            except ValueError:
                d[k] = []
        try:
            d["surface_states"] = json.loads(d["surface_states"] or "{}")
        except ValueError:
            d["surface_states"] = {}
        d["native_app_only"] = bool(d["native_app_only"])
        return d

    @property
    def enabled(self) -> bool:
        """`registry_enabled`: off = everything goes back to the old switches (`meta feat:<id>`)."""
        env = os.environ.get("REGISTRY_ENABLED", "").strip()
        if env in ("0", "1"):
            return env == "1"
        return self.db.meta_get("registry:enabled", "1") != "0"

    def set_enabled(self, on: bool, by: int = 0) -> None:
        self.db.meta_set("registry:enabled", "1" if on else "0")
        self._audit(self._batch(), by, "system", "registry_enabled", "", "1" if on else "0")
        self._changed("system", [])

    def keys(self) -> list[str]:
        return list(self._rows)

    def has(self, key: str) -> bool:
        return key in self._rows

    def get(self, key: str) -> dict:
        try:
            return self._rows[key]
        except KeyError:
            raise UnknownFeature(f"רעיון לא מוכר: {key}") from None

    def all(self) -> list[dict]:
        return list(self._rows.values())

    def state(self, key: str, surface: str | None = None) -> str:
        f = self.get(key)
        if surface and f["state"] == "on":
            s = f["surface_states"].get(surface)
            if s in STATES:
                return s
        return f["state"]

    def is_on(self, key: str, surface: str | None = None) -> bool:
        """On, on this surface, and everything it requires is on too (a dependency that was switched off stops it)."""
        if key not in self._rows:
            return False
        return self._effective(key, surface, set())

    def _effective(self, key: str, surface: str | None, seen: set) -> bool:
        if key in seen:                      # a cycle never counts as on
            return False
        if key not in self._rows or self.state(key, surface) != "on":
            return False
        seen = seen | {key}
        return all(self._effective(r, surface, seen) for r in self._rows[key]["requires"] if r in self._rows)

    def rev(self) -> int:
        return int(self.db.meta_get("features_rev", "0") or 0)

    def dependents(self, key: str, only_on: bool = True) -> list[str]:
        """Ideas that require `key` (directly or through others)."""
        out, todo = [], [key]
        while todo:
            k = todo.pop()
            for f in self._rows.values():
                if k in f["requires"] and f["key"] not in out and f["key"] != key:
                    if not only_on or f["state"] == "on":
                        out.append(f["key"])
                    todo.append(f["key"])
        return out

    def missing_requires(self, key: str) -> list[str]:
        """What has to be switched on before `key` (in the order to switch it on)."""
        out: list[str] = []

        def walk(k: str, seen: set):
            for r in self._rows.get(k, {}).get("requires", []):
                if r in seen or r not in self._rows:
                    continue
                walk(r, seen | {r})
                if self._rows[r]["state"] != "on" and r not in out:
                    out.append(r)
        walk(key, {key})
        return out

    def conflicts_on(self, key: str) -> list[str]:
        f = self.get(key)
        mine = set(f["conflicts"])
        out = [o for o in mine if o in self._rows and self._rows[o]["state"] == "on"]
        out += [o["key"] for o in self._rows.values() if key in o["conflicts"] and o["state"] == "on" and o["key"] not in out]
        return out

    def cycles(self) -> list[list[str]]:
        """Dependency cycles (each one listed once)."""
        found, seen_sets = [], set()

        def dfs(k, path):
            for r in self._rows.get(k, {}).get("requires", []):
                if r in path:
                    cyc = path[path.index(r):]
                    sig = frozenset(cyc)
                    if sig not in seen_sets:
                        seen_sets.add(sig)
                        found.append(cyc)
                elif r in self._rows and len(path) < 50:
                    dfs(r, path + [r])
        for k in self._rows:
            dfs(k, [k])
        return found

    def counts(self) -> dict:
        out = {s: 0 for s in STATES}
        for f in self._rows.values():
            out[f["state"]] = out.get(f["state"], 0) + 1
        out["built"] = sum(1 for f in self._rows.values() if f["build_status"] == "built")
        out["total"] = len(self._rows)
        return out

    def level_counts(self) -> dict:
        out = {lv: 0 for lv in LEVELS}
        for f in self._rows.values():
            out[f["user_control"]] = out.get(f["user_control"], 0) + 1
        return out

    # ------------------------------------------------------------ changing
    @staticmethod
    def _batch() -> str:
        return secrets.token_hex(5)

    def _audit(self, batch: str, by: int, kind: str, key: str, old: str, new: str, note: str = "") -> None:
        self.db.x("INSERT INTO audit_log(ts,by_uid,batch,kind,key,old,new,note) VALUES(?,?,?,?,?,?,?,?)",
                  (time.time(), int(by or 0), batch, kind, key, str(old), str(new), note[:300]))

    def _bump(self) -> int:
        with self.db._lock:
            self.db.conn.execute("INSERT INTO meta(k,v) VALUES('features_rev','1') "
                                 "ON CONFLICT(k) DO UPDATE SET v=CAST(v AS INTEGER)+1")
            self.db.conn.commit()
        return self.rev()

    def _before(self, kind: str, changes: list) -> None:
        for fn in list(self.before_change):
            try:
                fn(kind, changes)
            except Exception as e:  # noqa: BLE001 - a hook never breaks a change
                log.warning("registry before-change hook failed: %s", e)

    def problems(self, kind: str, data) -> list[str]:
        out: list[str] = []
        for fn in list(self.checks):
            try:
                out += fn(kind, data) or []
            except Exception as e:  # noqa: BLE001
                log.warning("registry check failed: %s", e)
        return out

    def _changed(self, kind: str, keys: list[str]) -> None:
        self._bump()
        for fn in list(self.listeners):
            try:
                fn(kind, keys)
            except Exception as e:  # noqa: BLE001 - a listener never breaks a change
                log.warning("registry listener failed: %s", e)

    def _write_state(self, key: str, state: str, by: int, surface: str | None = None) -> None:
        f = self._rows[key]
        if surface:
            ss = dict(f["surface_states"])
            if state == "on":
                ss.pop(surface, None)
            else:
                ss[surface] = state
            self.db.x("UPDATE features SET surface_states=?, updated_at=?, updated_by=? WHERE key=?",
                      (json.dumps(ss), time.time(), int(by or 0), key))
            f["surface_states"] = ss
            return
        self.db.x("UPDATE features SET state=?, updated_at=?, updated_by=?, fail_streak=CASE WHEN ?='on' THEN 0 "
                  "ELSE fail_streak END WHERE key=?", (state, time.time(), int(by or 0), state, key))
        f["state"] = state
        if state == "on":
            f["fail_streak"] = 0
        if self._mirror:
            try:
                self._mirror(key, state)
            except Exception as e:  # noqa: BLE001
                log.warning("mirror to old switches failed: %s", e)

    def plan(self, keys: list[str], state: str, with_deps: bool = False, force: bool = False,
             surface: str | None = None) -> dict:
        """What a change would do, without doing it (dry-run). -> {changes:[(key,old,new)], needs, dependents,
        conflicts, blocked}"""
        if state not in STATES:
            raise RegistryError("מצב לא מוכר")
        if surface and surface not in SURFACES:
            raise RegistryError("משטח לא מוכר")
        for k in keys:
            self.get(k)
        target = list(dict.fromkeys(keys))
        changes, needs, deps, confl = [], [], [], []
        if state == "on" and not surface:
            for k in target:
                for n in self.missing_requires(k):
                    if n not in target and n not in needs:
                        needs.append(n)
                for c in self.conflicts_on(k):
                    if c not in confl:
                        confl.append(c)
            if with_deps:
                target = needs + target
                needs = []
        elif state != "on":
            for k in target:
                for d in self.dependents(k):
                    if d not in target and d not in deps:
                        deps.append(d)
        for k in target:
            old = self.state(k, surface) if surface else self._rows[k]["state"]
            if old != state:
                changes.append((k, old, state))
        blocked = bool(confl) or (bool(needs) and not with_deps) or (bool(deps) and not force)
        return {"changes": changes, "needs": needs, "dependents": deps, "conflicts": confl, "blocked": blocked}

    def set_state(self, key: str, state: str, by: int = 0, with_deps: bool = False, force: bool = False,
                  surface: str | None = None) -> dict:
        return self.set_many([key], state, by, with_deps=with_deps, force=force, surface=surface)

    def set_many(self, keys: list[str], state: str, by: int = 0, with_deps: bool = False, force: bool = False,
                 surface: str | None = None, dry_run: bool = False) -> dict:
        """Atomic: all or nothing. Raises NeedsDeps / HasDependents / Conflict (unless with_deps / force).
        -> {batch, changes, undo_until, dependents_stopped}"""
        with self._lock:
            p = self.plan(keys, state, with_deps, force, surface)
            if dry_run:
                return {"dry_run": True, **p}
            if p["conflicts"]:
                raise Conflict(keys[0] if len(keys) == 1 else "הקבוצה", p["conflicts"])
            if p["needs"] and not with_deps:
                raise NeedsDeps(keys[0] if len(keys) == 1 else "הקבוצה", p["needs"])
            if p["dependents"] and not force:
                raise HasDependents(keys[0] if len(keys) == 1 else "הקבוצה", p["dependents"])
            if p["changes"]:
                for g in list(self.gates):
                    g(p["changes"], by, surface)       # adv_state_approval: may raise RegistryError
            batch = self._batch()
            if p["changes"]:
                self._before("state", p["changes"])
            snapshot = {k: (dict(self._rows[k]["surface_states"]), self._rows[k]["state"]) for k, _, _ in p["changes"]}
            try:
                with self.db._lock:
                    for k, old, new in p["changes"]:
                        self._write_state(k, new, by, surface)
                        self._audit(batch, by, "state" if not surface else f"state:{surface}", k, old, new)
            except Exception:
                for k, (ss, st) in snapshot.items():       # put the memory back as it was
                    self._rows[k]["surface_states"], self._rows[k]["state"] = ss, st
                self.reload()
                raise
            if p["changes"]:
                self._changed("state", [c[0] for c in p["changes"]])
            return {"batch": batch, "changes": p["changes"], "undo_until": time.time() + UNDO_WINDOW,
                    "dependents_stopped": p["dependents"]}

    def set_level(self, keys: list[str], level: str, by: int = 0, batch: str | None = None) -> dict:
        """User-control level of ideas (🔒 locked / 👁 hide / 🎛 arrange)."""
        if level not in LEVELS:
            raise RegistryError("רמה לא מוכרת")
        batch = batch or self._batch()
        changed = []
        with self._lock:
            for k in dict.fromkeys(keys):
                f = self.get(k)
                if f["user_control"] != level:
                    self.db.x("UPDATE features SET user_control=?, updated_at=?, updated_by=? WHERE key=?",
                              (level, time.time(), int(by or 0), k))
                    self._audit(batch, by, "level", k, f["user_control"], level)
                    f["user_control"] = level
                    changed.append(k)
        if changed:
            self._changed("level", changed)
        return {"batch": batch, "changed": changed, "undo_until": time.time() + UNDO_WINDOW}

    def undo(self, batch: str, by: int = 0, window: float = UNDO_WINDOW) -> dict:
        """Reverts one batch (state and level changes) if it is recent enough."""
        rows = self.db.q("SELECT * FROM audit_log WHERE batch=? AND undone=0 ORDER BY id DESC", (batch,))
        if not rows:
            raise RegistryError("אין מה לבטל")
        if time.time() - rows[0]["ts"] > window:
            raise RegistryError("עבר הזמן לביטול (30 שניות). אפשר לשנות בחזרה ידנית.")
        reverted = []
        with self._lock:
            for r in rows:
                kind, key = r["kind"], r["key"]
                if key not in self._rows:
                    continue
                if kind == "state":
                    self._write_state(key, r["old"], by)
                elif kind.startswith("state:"):
                    self._write_state(key, r["old"], by, kind.split(":", 1)[1])
                elif kind == "level":
                    self.db.x("UPDATE features SET user_control=? WHERE key=?", (r["old"], key))
                    self._rows[key]["user_control"] = r["old"]
                else:
                    continue
                reverted.append(key)
            self.db.x("UPDATE audit_log SET undone=1 WHERE batch=?", (batch,))
            if reverted:
                self._audit(self._batch(), by, "system", "undo", batch, ",".join(reverted)[:300])
        if reverted:
            self._changed("undo", reverted)
        return {"reverted": reverted}

    def audit(self, limit: int = 100, key: str | None = None) -> list[dict]:
        if key:
            rows = self.db.q("SELECT * FROM audit_log WHERE key=? ORDER BY id DESC LIMIT ?", (key, int(limit)))
        else:
            rows = self.db.q("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (int(limit),))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ export / import
    def export(self) -> dict:
        return {"version": 1, "exported_at": int(time.time()),
                "states": {k: f["state"] for k, f in self._rows.items()},
                "levels": {k: f["user_control"] for k, f in self._rows.items()},
                "surface_states": {k: f["surface_states"] for k, f in self._rows.items() if f["surface_states"]}}

    def import_(self, data: dict, by: int = 0) -> dict:
        """Applies an export (unknown keys are skipped). One batch: can be undone for 30 seconds."""
        if not isinstance(data, dict) or not isinstance(data.get("states", {}), dict):
            raise RegistryError("קובץ לא תקין")
        bad = self.problems("export", data)
        if bad:
            raise RegistryError("הקובץ לא עבר בדיקת מבנה: " + "; ".join(bad[:4]))
        pend = [(k, self._rows[k]["state"], st) for k, st in (data.get("states") or {}).items()
                if k in self._rows and st in STATES and self._rows[k]["state"] != st]
        if pend:
            self._before("import", pend)
        batch = self._batch()
        changed = []
        with self._lock:
            for k, st in (data.get("states") or {}).items():
                if k in self._rows and st in STATES and self._rows[k]["state"] != st:
                    self._audit(batch, by, "state", k, self._rows[k]["state"], st)
                    self._write_state(k, st, by)
                    changed.append(k)
            for k, lv in (data.get("levels") or {}).items():
                if k in self._rows and lv in LEVELS and self._rows[k]["user_control"] != lv:
                    self._audit(batch, by, "level", k, self._rows[k]["user_control"], lv)
                    self.db.x("UPDATE features SET user_control=? WHERE key=?", (lv, k))
                    self._rows[k]["user_control"] = lv
                    changed.append(k)
        if changed:
            self._changed("import", changed)
        return {"batch": batch, "changed": len(changed), "undo_until": time.time() + UNDO_WINDOW}

    # ------------------------------------------------------------ health (core_deps_conflicts)
    def report_failure(self, key: str, error: str = "") -> bool:
        """A crash of an idea. Three in a row: it is switched off, the admins are told, the rest keeps running.
        Returns True when it was switched off now."""
        if key not in self._rows:
            return False
        f = self._rows[key]
        f["fail_streak"] = int(f.get("fail_streak") or 0) + 1
        f["last_error"] = (error or "")[:500]
        self.db.x("UPDATE features SET fail_streak=?, last_error=? WHERE key=?", (f["fail_streak"], f["last_error"], key))
        log.warning("feature %s failed (%d in a row): %s", key, f["fail_streak"], error[:200])
        if f["fail_streak"] >= FAIL_LIMIT and f["state"] == "on":
            batch = self._batch()
            self._write_state(key, "off", 0)
            self._audit(batch, 0, "state", key, "on", "off", f"כובה אוטומטית אחרי {FAIL_LIMIT} קריסות: {error[:200]}")
            self._changed("auto_off", [key])
            if self.on_auto_off:
                try:
                    self.on_auto_off(key, error)
                except Exception:  # noqa: BLE001
                    pass
            return True
        return False

    def report_ok(self, key: str) -> None:
        f = self._rows.get(key)
        if f and f.get("fail_streak"):
            f["fail_streak"] = 0
            self.db.x("UPDATE features SET fail_streak=0 WHERE key=?", (key,))

    @contextmanager
    def guard(self, key: str, swallow: bool = True):
        """with registry.guard("my_idea"): ...  -> a crash is counted (and swallowed unless swallow=False)."""
        try:
            yield
        except Exception as e:  # noqa: BLE001
            self.report_failure(key, f"{type(e).__name__}: {e}")
            if not swallow:
                raise
        else:
            self.report_ok(key)

    def self_test(self, key: str, fn: Callable[[], bool]) -> None:
        self.self_tests[key] = fn

    def health(self) -> dict:
        broken = [f["key"] for f in self._rows.values()
                  if f["state"] == "on" and any(r in self._rows and self._rows[r]["state"] != "on" for r in f["requires"])]
        # (a requirement that is not an idea row, like core_smart_banner, is part of the core: always there, as in plan())
        conflicts = []
        for f in self._rows.values():
            if f["state"] == "on":
                for c in f["conflicts"]:
                    if self._rows.get(c, {}).get("state") == "on" and [c, f["key"]] not in conflicts:
                        conflicts.append([f["key"], c])
        failing = [{"key": f["key"], "streak": f["fail_streak"], "error": f["last_error"]}
                   for f in self._rows.values() if f.get("fail_streak")]
        tests = {}
        for k, fn in self.self_tests.items():
            if not self.is_on(k):
                continue
            try:
                tests[k] = bool(fn())
            except Exception as e:  # noqa: BLE001
                tests[k] = False
                self.report_failure(k, f"self_test: {e}")
        ok = not broken and not conflicts and not failing and not self.cycles() and all(tests.values())
        return {"ok": ok, "broken_deps": broken, "conflicts": conflicts, "cycles": self.cycles(),
                "failing": failing, "self_tests": tests, "counts": self.counts()}
