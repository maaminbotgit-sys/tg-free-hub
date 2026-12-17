"""running_card (2.31.0): "⚙️ רץ עכשיו" - everything that runs and everything that waits, with percents.

Scans of several groups together, music imports, downloads (their own line), the catalog, the account's pace
(tg_governor), the storage group's refresh, and the last errors the users saw (their technical details, for the admin).
In the bot: /running (a live card, refreshed every 3 seconds). In the admin app: GET /api/admin/running.
"""
from __future__ import annotations

import time

from .cards import Frame, bar

KEY = "running_card"


def snapshot(hub) -> dict:
    jobs = hub.jobs
    items = []
    for j in sorted(jobs.items.values(), key=lambda j: j.id):
        if not j.active:
            continue
        p = j.progress()
        items.append({"id": j.id, "kind": j.kind, "name": j.name(), "label": (j.title or jobs._label(j))[:60],
                      "status": j.status, "detail": j.detail[:120], "progress": round(p, 4) if p is not None else None,
                      "user": j.user_id, "since": int(time.time() - (j.started or j.created))})
    gov = hub.governor.status() if getattr(hub, "governor", None) else {}
    from . import vault_refresh
    from .errors_he import recent
    lanes = {"scan": jobs.lane_size("scan")}
    lw = getattr(hub, "loopwatch", None)
    return {"running": [i for i in items if i["status"] == "running"], "queued": [i for i in items if i["status"] == "queued"],
            "lanes": lanes, "governor": gov, "refresh": vault_refresh.status_text() if vault_refresh.running() else "",
            "loop": lw.status() if lw is not None else {}, "errors": recent(8)}


def frame(hub) -> Frame:
    s = snapshot(hub)
    lines = ["⚙️ רץ עכשיו", ""]
    if not s["running"] and not s["queued"]:
        lines.append("אין כרגע משימות שרצות או ממתינות.")
    for i in s["running"]:
        pct = f"  ·  {int(i['progress'] * 100)}%" if i["progress"] is not None else ""
        lines.append(f"⏳ {i['name']} · {i['label']}{pct}")
        if i["progress"] is not None:
            lines.append(f"     {bar(i['progress'])}")
        if i["detail"]:
            lines.append(f"     {i['detail'][:80]}")
    if s["queued"]:
        lines += ["", f"🕒 ממתינות ({len(s['queued'])}):"]
        for i in s["queued"][:10]:
            lines.append(f"     {i['name']} · {i['label']}")
    g = s["governor"]
    if g:
        line = f"\n🛡 קצב החשבון: {g['rate']} בקשות בשנייה · {g['requests']:,} בקשות"
        if g.get("halted_for"):
            line += f"\n⛔️ עצור עוד {g['halted_for'] // 60 + 1} דקות (בקשת טלגרם)"
        elif g.get("paused_for"):
            line += f" · ⏸ ממתין {g['paused_for']} שניות"
        lines.append(line)
    lines.append(f"🔀 סריקות במקביל: עד {s['lanes']['scan']}")
    lp = s.get("loop") or {}
    if lp.get("blocked_last_hour"):
        lines.append(f"🐢 השרת היה תפוס {lp['blocked_last_hour']} פעמים בשעה האחרונה (הכי ארוך: {lp['worst']} שניות)")
    if s["refresh"]:
        lines += ["", s["refresh"]]
    if s["errors"]:
        lines += ["", "🧾 שגיאות אחרונות (פרטים למנהל):"]
        for e in s["errors"][:4]:
            lines.append(f"     {time.strftime('%H:%M', time.localtime(e['t']))} {e['where'][:20]}: {e['text'][:90]}")
    active = bool(s["running"] or s["queued"])
    rows = [[{"text": "📋 המשימות שלי", "callback_data": "cj:all"}]]
    if active:
        lines += ["", "מתעדכן לבד כל 3 שניות."]
    return Frame("\n".join(lines), rows, not active)


async def show(hub, chat: int) -> None:
    fr = frame(hub)
    cards = hub.cards
    mid = await cards.send(chat, fr.text, fr.rows, kind="card")
    if mid and not fr.done:
        cards.live(chat, mid, lambda: frame(hub), key=f"running:{chat}", title="⚙️ רץ עכשיו")
