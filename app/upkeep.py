"""Background upkeep shared by the web server (main.py) and the bot-only mode (standalone.py)."""
import asyncio
import logging

log = logging.getLogger("upkeep")


async def startup_models(hub) -> None:
    """Providers still on a model id that was retired move to a current one; then every 12 hours the providers are
    asked what they serve now (retired models are replaced; with /automodel on, newer versions are adopted)."""
    try:
        moved = hub.router.migrate_retired()
        for name, old, new in moved:
            await hub.notify_admins(f"🔁 עדכון גרסה: הספק {name} עבר מ-{old} (הוצא משימוש) ל-{new}.")
    except Exception as e:  # noqa: BLE001
        log.warning("model migration failed: %s", e)
    await asyncio.sleep(90)
    while True:
        try:
            await hub.router.refresh_models()
        except Exception as e:  # noqa: BLE001
            log.warning("model refresh failed: %s", e)
        await asyncio.sleep(12 * 3600)


async def apk_loop(hub) -> None:
    """APK factory: follows the builds running on GitHub and sends each APK when it is ready."""
    from .apk import apk_loop as _loop
    await _loop(hub)


async def catalog_loop(hub) -> None:
    """Keeps the movie catalog current: new files from the groups (the live listener stores them) every 20 minutes,
    and posters for new titles when a TMDB key is set."""
    await asyncio.sleep(45)
    while True:
        try:
            if not hub.jobs.active("catalog"):
                await hub.movies.build_async()
                if hub.movies.tmdb():
                    await hub.movies.enrich(limit=150)
        except Exception as e:  # noqa: BLE001
            log.warning("catalog refresh failed: %s", e)
        await weekly_upkeep(hub)
        await asyncio.sleep(1200)


async def weekly_upkeep(hub) -> None:
    """Switch `db_weekly_vacuum`: once a week check the database and shrink it; also drops old daily counters."""
    import time as _t
    from . import features
    if not features.on("db_weekly_vacuum"):
        return
    last = float(hub.db.meta_get("upkeep:last", "0") or 0)
    if _t.time() - last < 7 * 86400:
        return
    hub.db.meta_set("upkeep:last", str(_t.time()))
    try:
        await asyncio.to_thread(hub.db.maintain, features.today())
    except Exception as e:  # noqa: BLE001
        log.warning("weekly upkeep failed: %s", e)
        await hub.notify_admins(f"⚠️ תחזוקת המסד השבועית נכשלה: {str(e)[:120]}")
