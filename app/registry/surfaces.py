"""The surface adapter (core_surface_adapter) and the native gate (core_native_gate).

Every idea declares its buttons, screens and commands once:

    register_feature("credits_footer",
        bot=[cmd("about", "ℹ️ אודות והקרדיטים")],
        app=[row("credits", "קרדיטים", "info", "settings")], mini=[...])

and every surface builds its interface from that: the bot's "/" menu and keyboards, the tab bar and the home rows of the
app and the Mini App. An idea that is ⬜ off or 🚫 cancelled has no entries anywhere, and comes back to its place when
it is ✅ on again.

Entry kinds: command, button, tab, home_row, settings_row, card, callback.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .store import SURFACES, ver_tuple

KINDS = ("command", "button", "tab", "home_row", "settings_row", "card", "callback")
CMD_RE = re.compile(r"^[a-z0-9_]{1,32}$")


@dataclass
class Entry:
    id: str                       # unique inside the feature
    kind: str
    label: str = ""
    icon: str = ""
    action: str = ""              # url / callback prefix / screen id
    slot: str = ""                # default slot in the layout (e.g. "home", "settings", "tabbar", "menu")
    roles: str = "all"            # all | admin
    order: int = 100

    def as_dict(self, key: str) -> dict:
        return {"key": key, "id": self.id, "kind": self.kind, "label": self.label, "icon": self.icon,
                "action": self.action, "slot": self.slot, "roles": self.roles, "order": self.order}


def cmd(name: str, label: str, roles: str = "all", order: int = 100) -> Entry:
    if not CMD_RE.match(name):
        raise ValueError(f"bad command name {name!r}")
    return Entry(name, "command", label, action="/" + name, slot="menu", roles=roles, order=order)


def button(id: str, label: str, callback: str, roles: str = "all", order: int = 100, slot: str = "main") -> Entry:
    if len(callback.encode()) > 64:
        raise ValueError("callback_data is limited to 64 bytes")
    return Entry(id, "button", label, action=callback, slot=slot, roles=roles, order=order)


def callback(prefix: str) -> Entry:
    """Callbacks that start with `prefix` belong to the idea: when it is off they answer "התכונה כבויה כרגע"."""
    return Entry(prefix, "callback", action=prefix, slot="")


def row(id: str, label: str, icon: str = "", slot: str = "home", action: str = "", roles: str = "all",
        order: int = 100, kind: str = "home_row") -> Entry:
    return Entry(id, kind, label, icon, action or id, slot, roles, order)


def tab(id: str, label: str, icon: str = "", action: str = "", roles: str = "all", order: int = 100) -> Entry:
    return Entry(id, "tab", label, icon, action or id, "tabbar", roles, order)


@dataclass
class Spec:
    key: str
    entries: dict[str, list[Entry]] = field(default_factory=dict)
    core: bool = False             # core screens: always there (their `when` decides)
    when: object = None            # callable(ctx) -> bool, extra condition (e.g. personalization open)


_SPECS: dict[str, Spec] = {}


def register_feature(key: str, bot=(), app=(), mini=(), core: bool = False, when=None) -> Spec:
    for e in [*bot, *app, *mini]:
        if e.kind not in KINDS:
            raise ValueError(f"unknown entry kind {e.kind}")
    spec = Spec(key, {"bot": list(bot), "app": list(app), "mini": list(mini)}, core, when)
    _SPECS[key] = spec
    return spec


def specs() -> dict[str, Spec]:
    return dict(_SPECS)


def clear() -> None:          # tests
    _SPECS.clear()


@dataclass
class Viewer:
    """Who is looking: decides what the manifest contains."""
    surface: str
    uid: int | None = None
    is_admin: bool = False
    app_version: str = ""
    caps: frozenset = frozenset()

    @classmethod
    def from_headers(cls, surface: str, uid, is_admin: bool, version: str | None, caps: str | None) -> "Viewer":
        if surface not in SURFACES:
            surface = "mini"
        cs = frozenset(c.strip().lower() for c in (caps or "").split(",") if c.strip())
        return cls(surface, uid, is_admin, (version or "").strip()[:20], cs)


def native_ok(f: dict, v: Viewer) -> tuple[bool, str]:
    """core_native_gate: an idea that needs the Android app runs only where the device can do it.
    -> (ok, reason)  reason: "" | "needs_app" | "needs_update" | "needs_capability"."""
    if not f.get("native_app_only"):
        return True, ""
    if v.surface != "app":
        return False, "needs_app"
    need = f.get("min_app_version") or ""
    if need and ver_tuple(v.app_version) < ver_tuple(need):
        return False, "needs_update"
    cap = (f.get("capability") or "").lower()
    if cap and cap not in v.caps:
        return False, "needs_capability"
    return True, ""


def active_keys(reg, policy, v: Viewer) -> tuple[set[str], list[dict]]:
    """Ideas that are on for this viewer (admin state AND user preference AND device). -> (keys, needs_update)"""
    hidden = policy.hidden_for(v.uid, v.surface) if policy else set()
    out, needs = set(), []
    for f in reg.all():
        k = f["key"]
        ov = policy.override(v.uid, k) if policy is not None and hasattr(policy, "override") else None
        if ov is False:                                   # per_feature_permission: closed for this user
            continue
        if not reg.is_on(k, v.surface) and not (ov and f["state"] != "cancelled"):
            continue
        if f["surfaces"] and v.surface not in f["surfaces"] and "server" not in f["surfaces"]:
            continue
        ok, why = native_ok(f, v)
        if not ok:
            if why in ("needs_update", "needs_capability"):
                needs.append({"key": k, "name": f["name"], "reason": why, "min_app_version": f.get("min_app_version", "")})
            continue
        if k in hidden:
            continue
        out.add(k)
    return out, needs


def entries_for(reg, policy, v: Viewer, active: set[str] | None = None) -> list[dict]:
    """The entries of everything that is active, filtered by role. Personal renames/order (🎛) applied."""
    if active is None:
        active, _ = active_keys(reg, policy, v)
    arr = policy.arrangement(v.uid, v.surface) if policy else {}
    out = []
    for key, spec in _SPECS.items():
        if spec.core:
            if spec.when and not spec.when({"viewer": v, "reg": reg, "policy": policy}):
                continue
        elif key not in active:
            continue
        for e in spec.entries.get(v.surface, []):
            if e.roles == "admin" and not v.is_admin:
                continue
            d = e.as_dict(key)
            p = arr.get(key)
            if p:
                if p.get("label") and e.kind not in ("command", "callback"):
                    d["label"] = p["label"]
                if p.get("order") is not None:
                    d["order"] = p["order"]
            out.append(d)
    out.sort(key=lambda d: (d["slot"], d["order"], d["key"], d["id"]))
    return out


def callback_owner(data: str) -> str | None:
    """The idea a callback belongs to (longest matching prefix), or None for core callbacks."""
    best, blen = None, 0
    for key, spec in _SPECS.items():
        if spec.core:
            continue
        for e in spec.entries.get("bot", []):
            if e.kind in ("callback", "button") and e.action and data.startswith(e.action) and len(e.action) > blen:
                best, blen = key, len(e.action)
    return best


def command_owner(name: str) -> str | None:
    for key, spec in _SPECS.items():
        if spec.core:
            continue
        for e in spec.entries.get("bot", []):
            if e.kind == "command" and e.id == name:
                return key
    return None


def bot_commands(reg, policy, is_admin: bool, uid: int | None = None) -> list[tuple[str, str]]:
    """Commands that ideas add to the "/" menu (those that are on)."""
    v = Viewer("bot", uid, is_admin)
    return [(e["id"], e["label"]) for e in entries_for(reg, policy, v) if e["kind"] == "command"]
