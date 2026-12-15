"""Core of the feature system: registry + state engine + user-control policy + layouts + surface adapter.

    core = Core(db, live=features.LIVE, backup_dir="data/backups", flags=hub.features)
    core.reg.is_on("x", "bot")          core.policy.effective(uid, "x", "app")
    core.ui_manifest(Viewer("app", uid, is_admin, version, caps))   -> what a surface shows (with an ETag)
"""
from __future__ import annotations

import hashlib
import json

from .layout import LAYOUT_SURFACES, Layouts, default_layout, validate  # noqa: F401
from .policy import LEVEL_HE, PRESETS, Locked, Policy  # noqa: F401
from .store import (FAIL_LIMIT, LEVELS, STATES, SURFACES, UNDO_WINDOW, Conflict, HasDependents,  # noqa: F401
                    NeedsDeps, Registry, RegistryError, UnknownFeature, load_manifest, migrate)
from . import surfaces as sf
from .surfaces import Viewer, cmd, register_feature, row  # noqa: F401

STATE_HE = {"on": "✅ פעיל", "off": "⬜ כבוי", "cancelled": "🚫 בטל"}
BUILD_HE = {"built": "⚡ נבנה", "planned": "🔧 ממתין לבנייה"}
FEATURE_PRESETS = {  # the admin panel's presets of states
    "basic": "בסיסי: רק מה שבנוי ובטוח",
    "full": "מלא: כל מה שבנוי",
    "kids": "ילדים: בלי AI, הורדות וחברתי",
}
KIDS_OFF_CATS = ("🧠", "💬", "🌱")


class Core:
    def __init__(self, db, live=(), backup_dir: str | None = None, flags=None, manifest: dict | None = None):
        legacy = None
        mirror = None
        if flags is not None:
            def legacy(key):            # the state the old switch already has (kept as is)
                raw = flags._raw(key) if key in flags_catalog() else {}
                return raw.get("s")

            def mirror(key, state):     # registry_enabled=0 must find the same states
                if key in flags_catalog():
                    raw = dict(flags._raw(key))
                    raw["s"] = state
                    flags._save(key, raw)
        self.reg = Registry(db, manifest, live, backup_dir, legacy, mirror)
        self.policy = Policy(self.reg)
        self.layouts = Layouts(self.reg)
        from .uc_ext import UcExt
        self.ucx = UcExt(self)
        self.extras: list = []            # callables(viewer) -> dict, merged into the manifest (shabbat, status …)
        self.post: list = []              # wave 9: callables(viewer, manifest) that adjust it (empty entries, folders …)
        self.layout_pick: list = []       # wave 9: callables(viewer, layout name) -> a layout for this viewer, or None
        register_core_entries()

    # ------------------------------------------------------------ the manifest every surface is built from
    def ui_manifest(self, v: Viewer) -> dict:
        active, needs = sf.active_keys(self.reg, self.policy, v)
        entries = sf.entries_for(self.reg, self.policy, v, active)
        layouts = {}
        for name, base in LAYOUT_SURFACES.items():
            if base != v.surface or (name == "admin_banner" and not v.is_admin):
                continue
            if v.surface == "app" and name.startswith("mini"):
                continue
            lay = None
            for fn in self.layout_pick:
                try:
                    lay = fn(v, name)
                except Exception:  # noqa: BLE001 - a broken variant never breaks the manifest
                    lay = None
                if lay is not None:
                    break
            layouts[name] = self.layouts.resolve(name, active, v.is_admin, entries, lay)
        personal_open = self.policy.open_for(v.surface)
        notices = self.ucx.pending_notices(v.uid)
        out = {
            "extras": self._extras(v),
            "notices": notices,
            "can_request": bool(self.ucx.requestable(v.uid, v.surface)) if v.uid else False,
            "rev": self.reg.rev(), "surface": v.surface, "features": sorted(active), "entries": entries,
            "layouts": layouts, "needs_update": needs,
            "personal": {"enabled": personal_open,
                         "count": len(self.policy.items_for(v.uid, v.surface)) if personal_open and v.uid else 0},
        }
        for fn in self.post:
            try:
                fn(v, out)
            except Exception:  # noqa: BLE001 - an adjustment never breaks the manifest
                pass
        return out

    def _extras(self, v: Viewer) -> dict:
        out = {}
        for fn in self.extras:
            try:
                out.update(fn(v) or {})
            except Exception:  # noqa: BLE001 - an extra never breaks the manifest
                pass
        return out

    def etag(self, v: Viewer) -> str:
        """Changes only when something the viewer sees can change: a switch, a layout, the policy, their own prefs,
        their role, or the app version / abilities."""
        prefs = self.policy.prefs_rev(v.uid) if v.uid else "0"
        ex = json.dumps(self._extras(v), sort_keys=True)
        raw = f"{ex}|{self.reg.rev()}|{v.surface}|{int(v.is_admin)}|{v.app_version}|{','.join(sorted(v.caps))}|{prefs}|{v.uid if prefs != '0' else ''}"
        return 'W/"' + hashlib.sha1(raw.encode()).hexdigest()[:20] + '"'

    # ------------------------------------------------------------ admin presets of states
    def apply_feature_preset(self, preset: str, by: int = 0, dry_run: bool = False) -> dict:
        if preset not in FEATURE_PRESETS:
            raise RegistryError("פריסט לא מוכר")
        on, off = [], []
        for f in self.reg.all():
            built = f["build_status"] == "built"
            if preset == "basic":
                want = "on" if built and f["key"] in DEFAULT_ON_HINT else "off"
            elif preset == "full":
                want = "on" if built else f["state"] if f["state"] == "cancelled" else "off"
            else:  # kids
                want = "off" if f["category"].startswith(KIDS_OFF_CATS) else ("on" if built else "off")
            if f["state"] == "cancelled":       # cancelled ones are left alone
                continue
            (on if want == "on" else off).append(f["key"])
        res_off = self.reg.set_many(off, "off", by, force=True, dry_run=dry_run) if off else {"changes": []}
        res_on = self.reg.set_many(on, "on", by, with_deps=True, dry_run=dry_run) if on else {"changes": []}
        return {"dry_run": dry_run, "changes": res_off["changes"] + res_on["changes"],
                "batches": [r.get("batch") for r in (res_off, res_on) if r.get("batch")]}

    # ------------------------------------------------------------ the smart banner (core_smart_banner)
    def banner(self, pending: int = 0, update_waiting: str = "") -> dict:
        reg = self.reg
        tips = []
        for f in reg.all():
            if f["state"] == "on":
                miss = [r for r in f["requires"] if reg.has(r) and reg.get(r)["state"] != "on"]
                if miss:
                    tips.append({"kind": "deps", "key": f["key"],
                                 "text": f"\"{f['name']}\" פעיל אבל לא עובד: צריך להפעיל גם {', '.join(miss)}"})
        active = {k for k in reg.keys() if reg.is_on(k)}
        tips += [{"kind": "layout", "text": t} for t in self.layouts.issues(active)]
        for f in reg.all():
            if f.get("fail_streak"):
                tips.append({"kind": "health", "key": f["key"],
                             "text": f"\"{f['name']}\" נכשל {f['fail_streak']} פעמים ברצף: {f['last_error'][:80]}"})
        if update_waiting:
            tips.append({"kind": "update", "text": f"עדכון ממתין: {update_waiting}"})
        return {"counts": reg.counts(), "levels": reg.level_counts(), "pending": pending, "rev": reg.rev(),
                "policy": self.policy.get(), "tips": tips[:8] + [{"kind": "policy", "text": t} for t in self.policy.suggestions(3)],
                "health_ok": not any(t["kind"] in ("deps", "health") for t in tips)}

    def item(self, key: str) -> dict:
        f = self.reg.get(key)
        return {**f, "effective": self.reg.is_on(key), "needs": self.reg.missing_requires(key),
                "dependents": self.reg.dependents(key)}


DEFAULT_ON_HINT: set[str] = set()


def flags_catalog() -> dict:
    from .. import features
    return features.CATALOG


def _personal_open(ctx) -> bool:
    v = ctx["viewer"]
    return bool(v.uid) and ctx["policy"] is not None and ctx["policy"].open_for(v.surface)


def register_core_entries() -> None:
    """Core screens (not switches) and the built ideas that have buttons or commands."""
    from .. import features
    DEFAULT_ON_HINT.clear()
    DEFAULT_ON_HINT.update(features.DEFAULT_ON)
    register_feature("core_user_personalization_ui", core=True, when=_personal_open,
                     bot=[cmd("my", "🎛 ההתאמה שלי", order=90)],
                     app=[row("my", "ההתאמה שלי", "sliders", "settings", "my.html", order=90, kind="settings_row")],
                     mini=[row("my", "ההתאמה שלי", "sliders", "settings", "my.html", order=90, kind="settings_row")])
    register_feature("credits_footer",            # (/about stays a core command, as before)
                     app=[row("credits", "קרדיטים", "info", "settings", "credits", order=99, kind="settings_row")],
                     mini=[row("credits", "קרדיטים", "info", "settings", "credits", order=99, kind="settings_row")])


def dumps(o) -> str:
    return json.dumps(o, ensure_ascii=False, separators=(",", ":"))
