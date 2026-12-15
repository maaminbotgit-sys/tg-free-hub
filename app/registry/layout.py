"""Layouts (core_layout_store) and their validation (core_layout_editor: only defined slots, Telegram limits).

A layout of a surface is a list of slots, each with items:
    {"slots": [{"id": "home", "title": "בית", "max": 0, "items": [
        {"feature_key": "...", "entry": "...", "label": "", "icon": "", "size": "m", "row": 0, "col": 0,
         "roles": "all"}]}]}
Versions: every save is a new version (draft); publishing marks one version as the live one. An idea that is switched
off disappears from the screen, but its item stays in the layout, so it comes back to exactly the same place.
Ideas that are not placed yet appear in the slot "new" (or in their default slot).
"""
from __future__ import annotations

import json
import time

from .store import RegistryError
from . import surfaces as sf

LAYOUT_SURFACES = {
    "bot_menu": "bot", "bot_keyboards": "bot", "app_tabbar": "app", "app_home": "app",
    "mini_tabbar": "mini", "mini_home": "mini", "admin_banner": "app",
}
# which entry kinds go to which layout, and their slots
LAYOUT_KINDS = {
    "bot_menu": ("command",), "bot_keyboards": ("button",), "app_tabbar": ("tab",), "mini_tabbar": ("tab",),
    "app_home": ("home_row", "card", "settings_row"), "mini_home": ("home_row", "card", "settings_row"),
    "admin_banner": ("card",),
}
SLOT_TITLES = {"menu": "תפריט /", "main": "מקלדת ראשית", "tabbar": "סרגל תחתון", "home": "בית", "settings": "הגדרות",
               "cards": "כרטיסים", "new": "🆕 חדש"}
TG_ROW_MAX = 8
TG_BUTTONS_MAX = 100
TG_COMMANDS_MAX = 100
TABBAR_MAX = 5
SIZES = ("s", "m", "l")


def _grid_sizes() -> tuple:
    """adv_layout_widgets_home: phone-home-screen sizes for the home slots."""
    try:
        from .. import features
        return GRID_SIZES if features.on("adv_layout_widgets_home") else ()
    except Exception:  # noqa: BLE001
        return ()


GRID_SIZES = ("1x1", "2x1", "2x2", "4x1")


def _item(e: dict) -> dict:
    return {"feature_key": e["key"], "entry": e["id"], "label": "", "icon": "", "size": "m", "row": 0, "col": 0,
            "roles": e.get("roles", "all")}


def default_layout(surface: str) -> dict:
    """Derived from what is registered: one slot per default slot of the entries, plus "new"."""
    kinds = LAYOUT_KINDS[surface]
    slots: dict[str, list[dict]] = {}
    for key, spec in sf.specs().items():
        for e in spec.entries.get(LAYOUT_SURFACES[surface], []):
            if e.kind in kinds:
                slots.setdefault(e.slot or "main", []).append(_item(e.as_dict(key)))
    out = []
    for sid, items in slots.items():
        for i, it in enumerate(items):
            it["row"] = i
        out.append({"id": sid, "title": SLOT_TITLES.get(sid, sid), "max": _slot_max(surface, sid), "items": items})
    out.append({"id": "new", "title": SLOT_TITLES["new"], "max": 0, "items": []})
    return {"slots": out}


def _slot_max(surface: str, slot: str) -> int:
    if surface.endswith("tabbar"):
        return TABBAR_MAX
    if surface == "bot_menu":
        return TG_COMMANDS_MAX
    if surface == "bot_keyboards":
        return TG_BUTTONS_MAX
    return 0


def validate(surface: str, layout: dict) -> list[str]:
    """Problems that block publishing (empty list = fine)."""
    errs: list[str] = []
    if surface not in LAYOUT_SURFACES:
        return ["משטח לא מוכר"]
    if not isinstance(layout, dict) or not isinstance(layout.get("slots"), list):
        return ["מבנה פריסה לא תקין"]
    allowed_slots = {s["id"] for s in default_layout(surface)["slots"]} | {"new"}
    known = {(k, e.id) for k, sp in sf.specs().items() for e in sp.entries.get(LAYOUT_SURFACES[surface], [])}
    seen, total = set(), 0
    for slot in layout["slots"]:
        sid = slot.get("id")
        if sid not in allowed_slots and not str(sid).startswith("folder:"):
            errs.append(f"אזור לא מוגדר: {sid}")
            continue
        items = slot.get("items") or []
        if not isinstance(items, list):
            errs.append(f"אזור {sid}: רשימת פריטים לא תקינה")
            continue
        mx = slot.get("max") or _slot_max(surface, sid)
        if mx and len(items) > mx:
            errs.append(f"באזור {SLOT_TITLES.get(sid, sid)} יש {len(items)} פריטים, המקסימום {mx}")
        rows: dict[int, int] = {}
        for it in items:
            if not isinstance(it, dict):
                errs.append("פריט לא תקין")
                continue
            ref = (it.get("feature_key"), it.get("entry"))
            if ref not in known:
                errs.append(f"פריט לא מוכר: {ref[0]}/{ref[1]}")
            if ref in seen:
                errs.append(f"פריט כפול: {ref[0]}/{ref[1]}")
            seen.add(ref)
            if len(str(it.get("label", ""))) > 40:
                errs.append(f"שם ארוך מדי: {str(it.get('label'))[:20]}…")
            if it.get("size", "m") not in SIZES + _grid_sizes():
                errs.append("גודל לא תקין")
            r = int(it.get("row") or 0)
            rows[r] = rows.get(r, 0) + 1
            total += 1
        if surface == "bot_keyboards":
            for r, n in rows.items():
                if n > TG_ROW_MAX:
                    errs.append(f"בשורה {r + 1} יש {n} כפתורים, טלגרם מאפשרת עד {TG_ROW_MAX}")
    if surface == "bot_keyboards" and total > TG_BUTTONS_MAX:
        errs.append(f"{total} כפתורים, טלגרם מאפשרת עד {TG_BUTTONS_MAX}")
    if surface == "bot_menu" and total > TG_COMMANDS_MAX:
        errs.append(f"{total} פקודות, טלגרם מאפשרת עד {TG_COMMANDS_MAX}")
    return errs


class Layouts:
    def __init__(self, reg):
        self.reg = reg
        self.db = reg.db

    def versions(self, surface: str) -> list[dict]:
        rows = self.db.q("SELECT id, surface, version, published, created_by, created_at, note FROM layouts "
                         "WHERE surface=? ORDER BY version DESC LIMIT 50", (surface,))
        return [dict(r) for r in rows]

    def get(self, surface: str, version: int | None = None, draft: bool = False) -> dict:
        """The published layout (or a given version, or the newest draft). Falls back to the default."""
        if surface not in LAYOUT_SURFACES:
            raise RegistryError("משטח לא מוכר")
        if version is not None:
            r = self.db.one("SELECT * FROM layouts WHERE surface=? AND version=?", (surface, int(version)))
        elif draft:
            r = self.db.one("SELECT * FROM layouts WHERE surface=? ORDER BY version DESC LIMIT 1", (surface,))
        else:
            r = self.db.one("SELECT * FROM layouts WHERE surface=? AND published=1 ORDER BY version DESC LIMIT 1",
                            (surface,))
        if not r:
            return {"surface": surface, "version": 0, "published": True, "layout": default_layout(surface)}
        return {"surface": surface, "version": r["version"], "published": bool(r["published"]),
                "layout": json.loads(r["json"])}

    def save(self, surface: str, layout: dict, by: int = 0, note: str = "") -> dict:
        """A new draft version (validated: a broken layout is not even saved)."""
        errs = validate(surface, layout) or self.reg.problems("layout", (surface, layout))
        if errs:
            raise RegistryError("הפריסה לא תקינה: " + "; ".join(errs[:5]))
        for g in getattr(self, "save_guards", []):           # wave 9: a slot another admin is editing right now
            g(surface, layout, by)
        last = self.db.one("SELECT MAX(version) v FROM layouts WHERE surface=?", (surface,))
        v = (last["v"] or 0) + 1 if last else 1
        self.db.x("INSERT INTO layouts(surface,version,json,published,created_by,created_at,note) VALUES(?,?,?,0,?,?,?)",
                  (surface, v, json.dumps(layout, ensure_ascii=False), int(by or 0), time.time(), note[:200]))
        self.reg._audit(self.reg._batch(), by, "layout", surface, "", f"draft {v}")
        return {"surface": surface, "version": v, "published": False}

    def publish(self, surface: str, version: int, by: int = 0) -> dict:
        r = self.db.one("SELECT * FROM layouts WHERE surface=? AND version=?", (surface, int(version)))
        if not r:
            raise RegistryError("אין גרסה כזו")
        lay = json.loads(r["json"])
        errs = validate(surface, lay) or self.reg.problems("layout", (surface, lay))
        if errs:
            raise RegistryError("אי אפשר לפרסם: " + "; ".join(errs[:5]))
        cur = self.get(surface)
        with self.db._lock:
            self.db.conn.execute("UPDATE layouts SET published=0 WHERE surface=?", (surface,))
            self.db.conn.execute("UPDATE layouts SET published=1 WHERE surface=? AND version=?", (surface, int(version)))
            self.db.conn.commit()
        self.reg._audit(self.reg._batch(), by, "layout", surface, str(cur["version"]), str(version), "publish")
        self.reg._changed("layout", [surface])
        return {"surface": surface, "version": int(version), "published": True}

    def reset(self, surface: str, by: int = 0) -> dict:
        """Back to the default layout (published as a new version, so it can be rolled back too)."""
        d = self.save(surface, default_layout(surface), by, "איפוס לברירת מחדל")
        return self.publish(surface, d["version"], by)

    def resolve(self, surface: str, active: set[str], is_admin: bool, entries: list[dict] | None = None,
                layout: dict | None = None) -> dict:
        """The layout as a viewer sees it: only active ideas, roles applied, unplaced active entries in "new".
        `layout`: a variant chosen for this viewer (wave 9: schedule, role, tag, device, per admin)."""
        lay = layout if layout is not None else self.get(surface)["layout"]
        base = LAYOUT_SURFACES[surface]
        kinds = LAYOUT_KINDS[surface]
        avail = {}
        if entries is not None:                    # from entries_for: active, roles, core conditions, personal labels
            for d in entries:
                if d["kind"] in kinds:
                    avail[(d["key"], d["id"])] = dict(d)
        else:
            for key, spec in sf.specs().items():
                if spec.core or key not in active:
                    continue
                for e in spec.entries.get(base, []):
                    if e.kind in kinds and (e.roles != "admin" or is_admin):
                        avail[(key, e.id)] = e.as_dict(key)
        placed, slots = set(), []
        for slot in lay.get("slots", []):
            items = []
            for it in slot.get("items", []):
                ref = (it.get("feature_key"), it.get("entry"))
                if ref in avail and (it.get("roles", "all") != "admin" or is_admin):
                    e = avail[ref]
                    d = {**e, "label": it.get("label") or e["label"], "icon": it.get("icon") or e["icon"],
                         "size": it.get("size", "m"), "row": it.get("row", 0), "col": it.get("col", 0)}
                    if it.get("gestures"):
                        d["gestures"] = it["gestures"]
                    items.append(d)
                    placed.add(ref)
            out = {"id": slot.get("id"), "title": slot.get("title", ""), "items": items}
            if str(slot.get("id", "")).startswith("folder:"):           # adv_layout_folders: a drawer of buttons
                out.update(kind="folder", icon=slot.get("icon", "📁"))
            slots.append(out)
        skip = {tuple(x) for x in lay.get("_skip", [])}          # hidden by the user in their own layout (wave 9)
        new = [{**e, "size": "m", "row": i, "col": 0} for i, (ref, e) in enumerate(sorted(avail.items(), key=lambda x: (x[1]["order"], x[0])))
               if ref not in placed and ref not in skip]
        if new:
            dest = next((s for s in slots if s["id"] == "new"), None)
            if dest is None:
                dest = {"id": "new", "title": SLOT_TITLES["new"], "items": []}
                slots.append(dest)
            dest["items"].extend(new)
        slots = [s for s in slots if s["items"]]           # an empty slot (tab, row) disappears by itself
        return {"surface": surface, "slots": slots}

    def issues(self, active: set[str]) -> list[str]:
        """For the smart banner: placed buttons of ideas that are off, entries that were never placed."""
        out = []
        for surface in LAYOUT_SURFACES:
            lay = self.get(surface)
            if not lay["version"]:
                continue
            off, placed = 0, set()
            for slot in lay["layout"].get("slots", []):
                for it in slot.get("items", []):
                    placed.add((it.get("feature_key"), it.get("entry")))
                    if it.get("feature_key") not in active and not sf.specs().get(it.get("feature_key"), sf.Spec("")).core:
                        off += 1
            if off:
                out.append(f"בפריסה {surface} יש {off} כפתורים של תכונות כבויות (מוסתרים, יחזרו כשיופעלו).")
            base = LAYOUT_SURFACES[surface]
            unplaced = sum(1 for k, sp in sf.specs().items() if k in active
                           for e in sp.entries.get(base, []) if e.kind in LAYOUT_KINDS[surface] and (k, e.id) not in placed)
            if unplaced:
                out.append(f"{unplaced} כפתורים חדשים ב-{surface} עוד לא מוקמו (מופיעים באזור \"חדש\").")
        return out
