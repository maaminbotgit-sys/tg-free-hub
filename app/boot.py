"""Starts the bot and keeps it running. Also what makes "send the bot a zip to update it" safe.

This is the container's main process (Dockerfile: python -m app.boot). The bot runs as a child process from:
  - the code baked into the image (/srv/app), or
  - a newer version installed from Telegram, kept in data/releases/<version>/ - inside the bot's own folder.
A new version gets a trial: it must answer the health check within HUB_BOOT_TRIAL seconds (default 150).
If it does not, or it keeps crashing, the previous version is started again and the reason (the end of its
output) is saved in data/releases/state.json, so the bot can explain in Hebrew why the version did not come up.
Nothing here touches anything outside the bot's folder.
"""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
RESTART_CODES = (0, 75)                                 # 75 = "restart me" (an update or /restart)

CODE = Path(__file__).resolve().parent.parent           # this code: the image (/srv) or an installed release
# A version installed from Telegram runs from <data>/releases/<version>/. Its own folder is NOT the image: the image
# and the data folder are found from where the release sits (2.4.5 took its own folder for both, so an update sent
# from inside a release was written to a copy of the data folder that the launcher never reads).
IN_RELEASE = CODE.parent.name == "releases" and bool(VERSION_RE.match(CODE.name))
ROOT = Path(os.environ.get("HUB_IMAGE_ROOT") or CODE.parents[2]) if IN_RELEASE else CODE   # /srv in the Docker image


def data_dir() -> Path:
    if os.environ.get("HUB_DATA_DIR"):
        return Path(os.environ["HUB_DATA_DIR"])
    return CODE.parent.parent if IN_RELEASE else ROOT / "data"


def stray_copies() -> list[Path]:
    """Data folders that 2.4.5 created by mistake inside releases (releases/<v>/data): safe to delete."""
    rel = releases_dir()
    try:
        return [d / "data" for d in rel.iterdir() if d.is_dir() and VERSION_RE.match(d.name) and (d / "data").is_dir()]
    except OSError:
        return []


def releases_dir() -> Path:
    return data_dir() / "releases"


def state_path() -> Path:
    return releases_dir() / "state.json"


def read_version(code_dir: Path) -> str:
    try:
        m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', (Path(code_dir) / "app" / "version.py").read_text("utf-8"))
        return m.group(1) if m else ""
    except OSError:
        return ""


def vtuple(v: str) -> tuple:
    return tuple(int(x) for x in v.split(".")) if v and VERSION_RE.match(v) else (0, 0, 0)


def load_state() -> dict:
    try:
        st = json.loads(state_path().read_text("utf-8"))
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(st: dict) -> None:
    releases_dir().mkdir(parents=True, exist_ok=True)
    tmp = state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, state_path())


def release_ok(v: str) -> bool:
    return bool(v and VERSION_RE.match(v) and read_version(releases_dir() / v) == v)


def pick(st: dict, baked: str) -> str:
    """The installed release to run, or '' for the code in the image (also when the image is newer)."""
    v = st.get("active", "")
    if release_ok(v) and vtuple(v) >= vtuple(baked):
        return v
    return ""


def child_command(v: str, mode: str, port: str) -> tuple[list[str], str, dict]:
    code = releases_dir() / v if v else ROOT
    paths = [str(code)]
    if v and (code / "_deps").is_dir():
        paths.append(str(code / "_deps"))
    if mode == "standalone":
        run = "runpy.run_module('app.standalone', run_name='__main__', alter_sys=True)"
    elif mode.startswith("module:"):                       # tests
        run = f"runpy.run_module({mode[7:]!r}, run_name='__main__', alter_sys=True)"
    else:
        # --app-dir: uvicorn puts this folder first on the import path (its default is the working folder, /srv,
        # which would load the code baked into the image instead of the installed version)
        run = (f"sys.argv = ['uvicorn', 'app.main:app', '--host', '0.0.0.0', '--port', {port!r}, "
               f"'--app-dir', {str(code)!r}]; runpy.run_module('uvicorn', run_name='__main__', alter_sys=True)")
    script = f"import sys, runpy; sys.path[:0] = {paths!r}; {run}"
    env = dict(os.environ, HUB_BOOT="1", HUB_CODE_VERSION=v or read_version(ROOT), PYTHONUNBUFFERED="1")
    # the working folder stays /srv: data/hub.db and the other relative paths keep pointing at the same files
    return [sys.executable, "-c", script], str(ROOT), env


class Launcher:
    def __init__(self, mode: str = "web", port: str = "8000", trial: float | None = None, health=None,
                 out=None, sleep=time.sleep, max_restarts: int | None = None):
        self.mode = mode
        self.port = str(port)
        self.trial_s = float(trial if trial is not None else os.environ.get("HUB_BOOT_TRIAL", "150"))
        self.health = health or self._health
        self.out = out or sys.stdout
        self.sleep = sleep
        self.stopping = False
        self.proc: subprocess.Popen | None = None
        self.max_restarts = max_restarts                  # tests: stop after N child runs
        self.runs = 0
        self.seen = ""                                    # the version that answered /health last

    def log(self, msg: str) -> None:
        self.out.write(f"[boot] {msg}\n")
        self.out.flush()

    # ------------------------------------------------------------------ health
    def _health(self, v: str, started: float) -> bool:
        if self.mode != "web":
            return time.time() - started > 45            # bot-only mode: 45 seconds alive = it works
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health", timeout=2) as r:
                self.seen = str(json.loads(r.read().decode() or "{}").get("version") or "")
                return self.seen == v
        except Exception:  # noqa: BLE001 - not up yet
            return False

    # ------------------------------------------------------------------ state changes
    def _confirm(self, v: str) -> None:
        st = load_state()
        if st.get("trial") == v:
            st["trial"] = ""
        st.setdefault("confirmed", {})[v] = time.time()
        save_state(st)
        self.log(f"version {v} is healthy")

    def _revert(self, v: str, reason: str, tail) -> None:
        st = load_state()
        prev = st.get("previous", "")
        st["failed"] = {"version": v, "reason": reason, "log": "".join(tail)[-6000:], "at": time.time(),
                        "back_to": prev or read_version(ROOT), "reported": False}
        st["active"] = prev if prev != v and release_ok(prev) else ""
        st["trial"] = ""
        st["previous"] = ""
        st.pop("announce", None)
        save_state(st)
        self.log(f"version {v} failed ({reason}); going back to {st['active'] or 'the image version'}")

    # ------------------------------------------------------------------ main loop
    def stop(self, *_a) -> None:
        self.stopping = True
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass

    def run(self) -> int:
        try:
            signal.signal(signal.SIGTERM, self.stop)
            signal.signal(signal.SIGINT, self.stop)
        except ValueError:                                 # not the main thread (tests)
            pass
        crashes: deque = deque()
        while not self.stopping:
            if self.max_restarts is not None and self.runs >= self.max_restarts:
                return 0
            self.runs += 1
            st = load_state()
            baked = read_version(ROOT)
            if st.get("trial") and not release_ok(st["trial"]):
                self._revert(st["trial"], "התיקייה של הגרסה חסרה או פגומה", [])
                st = load_state()
            v = pick(st, baked)
            if st.get("trial") and st["trial"] != v:          # the image itself is newer: nothing to try
                st["trial"] = ""
                st.pop("announce", None)
                save_state(st)
            trial = bool(v) and st.get("trial") == v
            argv, cwd, env = child_command(v, self.mode, self.port)
            self.log(f"starting {v or baked} ({'trial' if trial else 'installed update' if v else 'image'})")
            started = time.time()
            self.seen = ""
            tail: deque = deque(maxlen=150)
            self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, bufsize=1, errors="replace")

            def pump(p=self.proc, t=tail):
                for line in p.stdout:
                    t.append(line)
                    self.out.write(line)
                self.out.flush()
            reader = threading.Thread(target=pump, daemon=True)
            reader.start()
            confirmed, reason = not trial, ""
            while self.proc.poll() is None:
                if self.stopping:
                    break
                if not confirmed:
                    if self.health(v, started):
                        confirmed = True
                        self._confirm(v)
                    elif time.time() - started > self.trial_s:
                        reason = (f"עלתה הגרסה {self.seen} במקום {v}. המפעיל שבשרת ישן מדי כדי להריץ גרסה שהותקנה "
                                  "מהבוט: צריך להתקין פעם אחת מהשרת (deploy/docker-update.sh)"
                                  if self.seen and self.seen != v else
                                  f"הגרסה לא ענתה לבדיקת התקינות תוך {int(self.trial_s)} שניות")
                        self.proc.kill()
                        break
                self.sleep(1)
            try:
                rc = self.proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                rc = self.proc.wait()
            reader.join(timeout=5)
            if self.stopping:
                return 0
            if not confirmed:
                self._revert(v, reason or f"התהליך נסגר עם קוד {rc} לפני שעלה", tail)
                continue
            if rc in RESTART_CODES:
                crashes.clear()
                continue
            now = time.time()
            crashes.append(now)
            while crashes and now - crashes[0] > 300:
                crashes.popleft()
            if v and len(crashes) >= 3:
                self._revert(v, f"הגרסה קרסה 3 פעמים תוך 5 דקות (קוד {rc})", tail)
                crashes.clear()
                continue
            wait = min(30, 2 ** len(crashes))
            self.log(f"the bot stopped with code {rc}; starting again in {wait}s")
            self.sleep(wait)
        return 0


def main() -> int:
    mode = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("HUB_BOOT_MODE", "web")).strip().lower()
    return Launcher(mode=mode, port=os.environ.get("PORT", "8000")).run()


if __name__ == "__main__":
    sys.exit(main())
