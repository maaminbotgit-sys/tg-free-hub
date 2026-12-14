"""Working files: every download / conversion gets its own folder under one place that belongs to the bot only
(<WORK_DIR or the system temp>/tg-free-hub-work). Each folder is deleted right after its file is sent.

If the bot stops in the middle (a crash, a restart, the server going down), a folder could stay behind. So at every
start the whole place is emptied, and every hour anything older than 3 hours is removed. Nothing outside it is
ever touched, even when WORK_DIR points to a folder that has other things in it."""
import asyncio
import logging
import os
import shutil
import tempfile
import time

log = logging.getLogger("tmpclean")
NAME = "tg-free-hub-work"
STALE = 3 * 3600
EVERY = 3600


def work_root(s) -> str:
    base = os.path.join(getattr(s, "work_dir", "") or tempfile.gettempdir(), NAME)
    os.makedirs(base, exist_ok=True)
    return base


def make_workdir(s, prefix: str) -> str:
    return tempfile.mkdtemp(prefix=prefix, dir=work_root(s))


def _size(path: str) -> int:
    total = 0
    for dp, _dn, fn in os.walk(path):
        for f in fn:
            try:
                total += os.lstat(os.path.join(dp, f)).st_size
            except OSError:
                pass
    return total


def usage(s) -> tuple[int, int]:
    """(leftover folders and files right now, their bytes)."""
    root = work_root(s)
    items = os.listdir(root)
    return len(items), sum(_size(os.path.join(root, x)) if os.path.isdir(os.path.join(root, x))
                           else os.lstat(os.path.join(root, x)).st_size for x in items)


def sweep(s, older_than: float = STALE) -> tuple[int, int]:
    """Delete what is older than `older_than` seconds (0 = everything). -> (removed, bytes)."""
    root = work_root(s)
    now = time.time()
    n = freed = 0
    for name in os.listdir(root):
        p = os.path.join(root, name)
        try:
            if now - os.lstat(p).st_mtime < older_than:
                continue
            size = _size(p) if os.path.isdir(p) and not os.path.islink(p) else os.lstat(p).st_size
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p, ignore_errors=True)
            else:
                os.unlink(p)
            n += 1
            freed += size
        except OSError:
            continue
    return n, freed


async def loop(hub) -> None:
    try:
        n, freed = await asyncio.to_thread(sweep, hub.s, 0)       # at start nothing is running yet
        if n:
            log.info("removed %d leftover work folders (%d bytes)", n, freed)
    except Exception as e:  # noqa: BLE001
        log.warning("work folder cleanup failed: %s", e)
    while True:
        await asyncio.sleep(EVERY)
        try:
            await asyncio.to_thread(sweep, hub.s, STALE)
        except Exception as e:  # noqa: BLE001
            log.warning("work folder cleanup failed: %s", e)
