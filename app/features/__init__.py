"""Feature switches: every idea of the roadmap is a switch the admin turns on, off or cancels from the admin panel.

States:   on (פעיל) · off (כבוי) · cancelled (בוטל: מוסתר מהרשימה הרגילה, אפשר להחזיר)
Ideas that are already built (LIVE) change the behaviour of the bot when switched. The rest are registered so that
the switch exists from day one: whoever builds the idea later wraps it in `features.on("<id>")` and the panel
controls it with no further work. See IDEAS_HE.md for how to build each one.

Stored in the `meta` table as `feat:<id>` = {"s": state, "cfg": {...}}. Pure Python, no network.
"""
import json
from dataclasses import dataclass
from pathlib import Path

STATES = ("on", "off", "cancelled")
STATE_HE = {"on": "פעיל", "off": "כבוי", "cancelled": "בוטל"}
STATE_ICON = {"on": "✅", "off": "⬜", "cancelled": "🚫"}

# built in this version; everything else in the catalog is "planned"
LIVE = {"feature_flags_core", "title_clean_extra", "title_split_dual", "search_typo_tolerance", "home_cache",
        "daily_dl_limit", "maintenance_mode", "custom_welcome", "db_weekly_vacuum", "credits_footer"}
# bugs that were fixed in the code itself (no switch needed)
FIXED = {"bug_unused_imports", "bug_fstring_noplace"}
# switched on out of the box: safe fixes only. Everything that changes what users can do starts off.
DEFAULT_ON = {"feature_flags_core", "title_clean_extra", "title_split_dual", "search_typo_tolerance", "home_cache",
              "db_weekly_vacuum", "credits_footer"}
# settings of the built features (the type of the default decides how a value is read)
CFG_DEFAULTS = {
    "daily_dl_limit": {"limit": 5},
    "maintenance_mode": {"text": "הבוט בתחזוקה קצרה. נחזור בקרוב 🙏"},
    "custom_welcome": {"text": ""},
    "home_cache": {"ttl": 60},
}


@dataclass(frozen=True)
class Feature:
    id: str
    cat: str
    name: str
    desc: str
    how: str

    @property
    def live(self) -> bool:
        return self.id in LIVE

    @property
    def fixed(self) -> bool:
        return self.id in FIXED

    @property
    def default(self) -> str:
        return "on" if self.id in DEFAULT_ON else "off"


def _load() -> tuple[dict[str, tuple[str, str]], dict[str, Feature]]:
    cats: dict[str, tuple[str, str]] = {}
    feats: dict[str, Feature] = {}
    cur = ""
    for fname in ("ideas_a.txt", "ideas_b.txt"):
        for raw in (Path(__file__).parent / fname).read_text(encoding="utf-8").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            if raw.startswith("#"):
                cid, _, title = raw[1:].strip().partition("|")
                cur = cid.strip()
                cats[cur] = (title.strip(), title.strip().split(" ", 1)[0])
                continue
            fid, name, desc, how = (raw.split("|") + ["", "", ""])[:4]
            feats[fid.strip()] = Feature(fid.strip(), cur, name.strip(), desc.strip(), how.strip())
    return cats, feats


CATS, CATALOG = _load()


class Flags:
    META = "feat:{}"

    def __init__(self, db):
        self.db = db
        self._cache: dict[str, dict] = {}

    def _raw(self, fid: str) -> dict:
        if fid not in self._cache:
            try:
                self._cache[fid] = json.loads(self.db.meta_get(self.META.format(fid), "") or "{}")
            except ValueError:
                self._cache[fid] = {}
        return self._cache[fid]

    def _save(self, fid: str, raw: dict) -> None:
        self._cache[fid] = raw
        # an ordinary write (not meta_set): the switches count as a change, so the next auto-backup includes them
        self.db.x("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (self.META.format(fid), json.dumps(raw, ensure_ascii=False)))

    @staticmethod
    def _check(fid: str) -> Feature:
        if fid not in CATALOG:
            raise KeyError(fid)
        return CATALOG[fid]

    def state(self, fid: str) -> str:
        f = self._check(fid)
        s = self._raw(fid).get("s")
        return s if s in STATES else f.default

    def on(self, fid: str) -> bool:
        try:
            return self.state(fid) == "on"
        except KeyError:
            return False

    def set_state(self, fid: str, state: str) -> str:
        self._check(fid)
        if state not in STATES:
            raise ValueError("מצב לא מוכר")
        raw = dict(self._raw(fid))
        raw["s"] = state
        self._save(fid, raw)
        return state

    def reset(self, fid: str) -> str:
        self._check(fid)
        self._save(fid, {})
        return self.state(fid)

    def cfg(self, fid: str, key: str, default=None):
        base = CFG_DEFAULTS.get(fid, {})
        val = (self._raw(fid).get("cfg") or {}).get(key, base.get(key, default))
        return val

    def set_cfg(self, fid: str, **changes) -> dict:
        self._check(fid)
        base = CFG_DEFAULTS.get(fid, {})
        raw = dict(self._raw(fid))
        cfg = dict(raw.get("cfg") or {})
        for k, v in changes.items():
            if k not in base:
                raise ValueError(f"אין הגדרה בשם {k} לתכונה הזו")
            kind = type(base[k])
            try:
                cfg[k] = kind(v) if kind is not str else str(v)[:500]
            except (TypeError, ValueError):
                raise ValueError("ערך לא תקין") from None
            if kind is int and cfg[k] < 0:
                raise ValueError("הערך חייב להיות 0 או יותר")
        raw["cfg"] = cfg
        self._save(fid, raw)
        return {k: self.cfg(fid, k) for k in base}

    def counts(self) -> dict:
        out = {"on": 0, "off": 0, "cancelled": 0}
        for fid in CATALOG:
            out[self.state(fid)] += 1
        return out

    def view(self, cat: str | None = None) -> list[dict]:
        items = []
        for f in CATALOG.values():
            if cat and f.cat != cat:
                continue
            base = CFG_DEFAULTS.get(f.id, {})
            items.append({"id": f.id, "cat": f.cat, "name": f.name, "desc": f.desc, "how": f.how,
                          "live": f.live, "fixed": f.fixed, "state": self.state(f.id), "default": f.default,
                          "cfg": {k: self.cfg(f.id, k) for k in base}})
        return items

    def public(self) -> dict:
        """What the apps get: only the built features, as on/off."""
        return {fid: self.state(fid) == "on" for fid in LIVE}


def today() -> str:
    """The date in Israel (a day that starts at midnight there, not at 02:00/03:00), as 2026-12-15."""
    from datetime import datetime, timezone
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()
    except Exception:  # noqa: BLE001 - no tz database on some small hosts
        return datetime.now(timezone.utc).date().isoformat()


_current: Flags | None = None


def install(flags: Flags | None) -> None:
    global _current
    _current = flags


def on(fid: str) -> bool:
    """True when the feature is on. Before the hub exists (and in plain unit tests) the built-in default decides."""
    if _current is not None:
        return _current.on(fid)
    return fid in DEFAULT_ON


def cfg(fid: str, key: str, default=None):
    if _current is not None:
        return _current.cfg(fid, key, default)
    return CFG_DEFAULTS.get(fid, {}).get(key, default)
