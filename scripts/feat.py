#!/usr/bin/env python3
"""adv_dev_cli: a small command line for the feature switches, over the API with a key (adv_dev_api_public).

    export HUB_URL=https://bot.example.com   HUB_KEY=hub_...      (a key from 🧩 ← 🛰 מתקדם ← מפתחות API)
    feat list [filter]                 the ideas and their states
    feat on <key> | feat off <key> | feat cancel <key>
    feat layout export <surface>       the live layout as JSON (app_home, mini_home, bot_menu …)
    feat snapshot save [name]          a snapshot of all the switches and layouts
    feat telemetry [days]              anonymous totals

Only the Python standard library. Exit code 1 on an error (the server's message is printed)."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request


def call(method: str, path: str, body: dict | None = None) -> dict:
    base = os.environ.get("HUB_URL", "").rstrip("/")
    key = os.environ.get("HUB_KEY", "")
    if not base or not key:
        sys.exit("צריך HUB_URL ו-HUB_KEY (מפתח API מהפאנל)")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"X-Api-Key": key, "Content-Type": "application/json", "X-Requested-With": "hub"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("detail", "")
        except Exception:  # noqa: BLE001
            msg = ""
        sys.exit(f"שגיאה {e.code}: {msg or e.reason}")
    except urllib.error.URLError as e:
        sys.exit(f"אין חיבור: {e.reason}")


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "list":
        q = (rest[0] if rest else "").lower()
        icon = {"on": "✅", "off": "⬜", "cancelled": "🚫"}
        for f in call("GET", "/api/ext/features")["items"]:
            if q in f["key"].lower() or q in f["name"].lower():
                print(f"{icon.get(f['state'], '?')} {f['key']:<40} {f['name']}" + ("" if f["effective"] or f["state"] != "on" else "  (תלות כבויה)"))
        return 0
    if cmd in ("on", "off", "cancel") and rest:
        r = call("POST", f"/api/ext/features/{rest[0]}", {"state": "cancelled" if cmd == "cancel" else cmd})
        print(f"{r['key']}: {r['state']}")
        return 0
    if cmd == "layout" and rest[:1] == ["export"] and len(rest) > 1:
        print(json.dumps(call("GET", f"/api/ext/layouts/{rest[1]}"), ensure_ascii=False, indent=2))
        return 0
    if cmd == "snapshot" and rest[:1] == ["save"]:
        r = call("POST", "/api/ext/snapshots", {"name": " ".join(rest[1:])})
        print(f"נשמר צילום מצב #{r['id']}")
        return 0
    if cmd == "telemetry":
        print(json.dumps(call("GET", f"/api/ext/telemetry?days={int(rest[0]) if rest else 30}"), ensure_ascii=False, indent=2))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
