"""🔄 רענון in the storage group (vault_refresh).

On the pinned control message (in 📣): a refresh of the whole storage.
  1. new files in every source group (also what the live listener missed)
  2. copying what waits to be copied (vault_bg_copy)
  3. updating every title post and its table of contents (vault_posts)
  4. files that were deleted: marked, and another source is looked for
Progress is shown in the same message, every 3 seconds; at the end a summary (added, updated, missing).

On a title post: "🔄" refreshes only that title (TMDB details again, new files, order) - see vault_posts.

Only the bot's admins can press (others get a short popup). While a refresh runs, another press only shows it.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import features

log = logging.getLogger("vault.refresh")

_state: dict = {"task": None, "step": "", "started": 0.0, "done": {}}


def running() -> bool:
    t = _state.get("task")
    return bool(t and not t.done())


def status_text() -> str:
    el = int(time.time() - (_state.get("started") or time.time()))
    d = _state.get("done") or {}
    lines = [f"🔄 רענון רץ · {el // 60:02d}:{el % 60:02d}", _state.get("step") or "מתחיל…"]
    if d:
        lines.append(f"➕ נוספו {d.get('added', 0):,} · ✏️ עודכנו {d.get('updated', 0):,} · ⚠️ חסרים {d.get('missing', 0):,}")
    return "\n".join(lines)


async def refresh_press(hub, uid: int, cb_id: str) -> None:
    tg = hub.tg
    if running():
        await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="רענון כבר רץ עכשיו. ההתקדמות למעלה בהודעה.")
        return
    await tg.call("answerCallbackQuery", callback_query_id=cb_id, text="מתחיל רענון…")
    _state.update(task=asyncio.create_task(run(hub, uid)), step="מתחיל…", started=time.time(), done={})


async def run(hub, uid: int) -> dict:
    v = hub.vault
    done = {"added": 0, "updated": 0, "missing": 0, "copied": 0}
    _state["done"] = done
    stop = asyncio.Event()

    async def ticker():
        while not stop.is_set():
            try:
                await v.control_message(extra=status_text())
            except Exception as e:  # noqa: BLE001
                log.info("refresh progress: %s", e)
            try:
                await asyncio.wait_for(stop.wait(), 3)
            except asyncio.TimeoutError:
                pass

    tick = asyncio.create_task(ticker())
    err = ""
    try:
        # 1. new files in the source groups
        _state["step"] = "1/4 · בודק קבצים חדשים בקבוצות המקור…"
        before = hub.db.one("SELECT COUNT(*) c FROM movies")["c"]
        try:
            await hub.movies.run_all(scan=True, progress=lambda t: _state.__setitem__("step", "1/4 · " + str(t)[:120]),
                                     ai=False)
        except Exception as e:  # noqa: BLE001
            log.warning("refresh scan: %s", e)
            err = str(e)
        done["added"] = max(0, hub.db.one("SELECT COUNT(*) c FROM movies")["c"] - before)
        # 2. waiting copies
        bg = getattr(hub, "vault_copy", None)
        if bg is not None and features.on("vault_bg_copy"):
            _state["step"] = "2/4 · מעתיק את מה שממתין להעתקה…"
            try:
                done["copied"] = await bg.run_batch(limit=int(features.cfg("vault_bg_copy", "per_refresh", 40) or 40))
            except Exception as e:  # noqa: BLE001
                log.warning("refresh copy: %s", e)
        # 3. the title posts
        posts = getattr(hub, "vault_posts", None)
        if posts is not None and features.on("vault_posts"):
            _state["step"] = "3/4 · מעדכן את הפוסטים ותוכן העניינים…"
            try:
                done["updated"] = await posts.refresh_all(progress=lambda t: _state.__setitem__("step", "3/4 · " + t))
            except Exception as e:  # noqa: BLE001
                log.warning("refresh posts: %s", e)
        # 4. deleted files
        _state["step"] = "4/4 · בודק קבצים שנמחקו ומחפש מקור חלופי…"
        try:
            r = await hub.perf.check_sources(int(features.cfg("vault_refresh", "check", 60) or 60))
            done["missing"] = int(r.get("dead", 0) or 0)
            if r.get("replaced"):
                await hub.vault.news(f"♻️ נמצא מקור חלופי ל-{r['replaced']:,} קבצים שנמחקו.")
        except Exception as e:  # noqa: BLE001
            log.info("refresh dead check: %s", e)
    finally:
        stop.set()
        await asyncio.gather(tick, return_exceptions=True)
    summary = (f"✅ הרענון הסתיים\n➕ נוספו {done['added']:,} · ✏️ עודכנו {done['updated']:,} · "
               f"⚠️ חסרים {done['missing']:,}" + (f" · 📥 הועתקו {done['copied']:,}" if done["copied"] else ""))
    if err:
        from .errors_he import friendly
        summary += "\n⚠️ " + friendly(err, "vault refresh")
    _state["step"] = summary
    try:
        await v.control_message(extra=summary)
        await v.news(summary)
    except Exception as e:  # noqa: BLE001
        log.info("refresh summary: %s", e)
    return done
