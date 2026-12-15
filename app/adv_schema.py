"""adv_dev_schema_validate: a small JSON Schema checker (the subset we need: type, required, properties,
additionalProperties, items, enum, pattern, minLength/maxLength, minimum/maximum, maxItems) and the schemas of every
structure that gets published: the feature manifest, a layout, an export of the states and a snapshot.

    problems = check(LAYOUT, data)       # [] = fine, otherwise "slots[2].items[0].size: not one of s, m, l"
"""
from __future__ import annotations

import re

_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}


def _is(t: str, v) -> bool:
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    return isinstance(v, _TYPES[t])


def check(schema: dict, data, path: str = "", limit: int = 30) -> list[str]:
    out: list[str] = []
    _walk(schema, data, path or "$", out, limit)
    return out[:limit]


def _walk(s: dict, v, path: str, out: list, limit: int) -> None:
    if len(out) >= limit:
        return
    t = s.get("type")
    if t:
        kinds = t if isinstance(t, list) else [t]
        if not any(_is(k, v) for k in kinds):
            out.append(f"{path}: צריך להיות {'/'.join(kinds)}")
            return
    if "enum" in s and v not in s["enum"]:
        out.append(f"{path}: ערך לא מוכר ({str(v)[:30]})")
    if isinstance(v, str):
        if "maxLength" in s and len(v) > s["maxLength"]:
            out.append(f"{path}: ארוך מדי ({len(v)} > {s['maxLength']})")
        if "minLength" in s and len(v) < s["minLength"]:
            out.append(f"{path}: קצר מדי")
        if "pattern" in s and not re.search(s["pattern"], v):
            out.append(f"{path}: בפורמט לא נכון ({v[:30]})")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if "minimum" in s and v < s["minimum"]:
            out.append(f"{path}: קטן מ-{s['minimum']}")
        if "maximum" in s and v > s["maximum"]:
            out.append(f"{path}: גדול מ-{s['maximum']}")
    if isinstance(v, dict):
        for k in s.get("required", []):
            if k not in v:
                out.append(f"{path}.{k}: חסר")
        props = s.get("properties", {})
        extra = s.get("additionalProperties", True)
        for k, x in v.items():
            if k in props:
                _walk(props[k], x, f"{path}.{k}", out, limit)
            elif extra is False:
                out.append(f"{path}.{k}: שדה לא מוכר")
            elif isinstance(extra, dict):
                _walk(extra, x, f"{path}.{k}", out, limit)
    if isinstance(v, list):
        if "maxItems" in s and len(v) > s["maxItems"]:
            out.append(f"{path}: יותר מ-{s['maxItems']} פריטים")
        if "items" in s:
            for i, x in enumerate(v):
                _walk(s["items"], x, f"{path}[{i}]", out, limit)
                if len(out) >= limit:
                    return


KEY = {"type": "string", "pattern": r"^[a-z0-9_]{2,64}$"}
STATE = {"type": "string", "enum": ["on", "off", "cancelled"]}
LEVEL = {"type": "string", "enum": ["locked", "hide", "arrange"]}
SURF = {"type": "string", "enum": ["bot", "app", "mini", "server"]}

FEATURE = {
    "type": "object", "required": ["key", "name", "category", "surfaces", "requires"],
    "properties": {
        "key": KEY, "name": {"type": "string", "minLength": 1, "maxLength": 120}, "category": {"type": "string", "maxLength": 80},
        "origin": {"type": "string"}, "build_status": {"type": "string", "enum": ["built", "planned"]},
        "default_state": STATE, "surfaces": {"type": "array", "items": SURF},
        "requires": {"type": "array", "items": KEY, "maxItems": 30}, "conflicts": {"type": "array", "items": KEY},
        "native_app_only": {"type": "boolean"}, "min_app_version": {"type": ["string", "null"]},
        "capability": {"type": ["string", "null"]}, "tier": {"type": ["integer", "string", "null"]},
        "user_control": LEVEL,
    },
}
MANIFEST = {
    "type": "object", "required": ["features"],
    "properties": {"version": {"type": ["string", "integer"]}, "features": {"type": "array", "items": FEATURE}},
}
ITEM = {
    "type": "object", "required": ["feature_key", "entry"],
    "properties": {
        "feature_key": {"type": "string", "maxLength": 64}, "entry": {"type": "string", "maxLength": 64},
        "label": {"type": "string", "maxLength": 40}, "icon": {"type": "string", "maxLength": 40},
        "size": {"type": "string", "enum": ["s", "m", "l", "1x1", "2x1", "2x2", "4x1"]},
        "row": {"type": "integer", "minimum": 0, "maximum": 999}, "col": {"type": "integer", "minimum": 0, "maximum": 99},
        "roles": {"type": "string", "enum": ["all", "admin"]}, "rule": {"type": "string", "maxLength": 300},
    },
}
LAYOUT = {
    "type": "object", "required": ["slots"],
    "properties": {"slots": {"type": "array", "maxItems": 60, "items": {
        "type": "object", "required": ["id", "items"],
        "properties": {"id": {"type": "string", "maxLength": 60}, "title": {"type": "string", "maxLength": 40},
                       "icon": {"type": "string", "maxLength": 8}, "max": {"type": "integer", "minimum": 0},
                       "items": {"type": "array", "maxItems": 120, "items": ITEM}}}}},
}
EXPORT = {
    "type": "object",
    "properties": {"version": {"type": "integer"}, "exported_at": {"type": "integer"},
                   "states": {"type": "object", "additionalProperties": STATE},
                   "levels": {"type": "object", "additionalProperties": LEVEL},
                   "surface_states": {"type": "object", "additionalProperties": {"type": "object", "additionalProperties": STATE}}},
}
SNAPSHOT = {
    "type": "object", "required": ["states"],
    "properties": {"states": {"type": "object", "additionalProperties": STATE},
                   "levels": {"type": "object", "additionalProperties": LEVEL},
                   "surface_states": {"type": "object", "additionalProperties": {"type": "object"}},
                   "layouts": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}}},
}
SCHEMAS = {"manifest": MANIFEST, "layout": LAYOUT, "export": EXPORT, "snapshot": SNAPSHOT, "feature": FEATURE}
