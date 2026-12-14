"""Phone agent with a human in the loop.

One loop, one action at a time:   observe screen -> AI proposes ONE action -> you approve -> it executes ->
wait for the screen to settle -> verify -> repeat.

You can always: approve, reject, give new guidance, take manual control, or hit EMERGENCY STOP.
When something looks wrong (crash, popup, frozen/loading screen, repeated failures, sensitive screen) the agent
stops by itself and asks you, instead of tapping blindly.
"""
import asyncio
import json
import logging
import re
import time

from ..ai.router import AllProvidersFailed
from . import device as dev
from .device import DeviceError, Element, frame_change, jpeg, mark_target, to_pixels

log = logging.getLogger("phone")

CRITICAL = {"tap", "long_press", "swipe", "type", "key", "open_app"}     # need approval in the default mode
ACTIONS = CRITICAL | {"scroll", "wait", "done", "ask_user", "report_problem"}
KEY_HE = {"home": "בית", "back": "חזרה", "recent": "אפליקציות אחרונות", "enter": "Enter", "delete": "מחיקה",
          "tab": "Tab", "volume_up": "הגברת קול", "volume_down": "הנמכת קול", "wake": "הערת המסך"}
DIR_HE = {"up": "למעלה", "down": "למטה", "left": "שמאלה", "right": "ימינה"}
STATE_HE = {"loading": "המסך תקוע בטעינה", "popup": "הופיע חלון/פופ-אפ לא צפוי", "error": "מסך שגיאה",
            "crash": "האפליקציה קרסה או לא מגיבה", "sensitive": "מסך רגיש (סיסמה, תשלום או קוד אימות)",
            "locked": "המכשיר נעול"}

SYSTEM = """You control an Android phone for a user who approves every step. You see a screenshot each turn.
Choose exactly ONE next action. Rules:
- Prefer {"action":"tap","element":N} using the numbered UI ELEMENTS list. If the element is not listed, give x,y on a
  0..1000 grid (x right, y down) pointing at the CENTRE of the target.
- Never type passwords, card numbers, bank details or one-time codes, and never confirm purchases, deletions, sending
  money or sending messages unless the goal explicitly says so; if you reach such a screen use ask_user.
- If the screen is loading, use wait (max 10s). If an unexpected popup/ad/permission dialog/error/crash appears, use
  report_problem and describe it. Do not tap blindly.
- If the goal is finished use done with a short Hebrew summary. If you need information from the user use ask_user.
- Explain in Hebrew: "why" = one short sentence.
Reply with JSON only (no markdown):
{"screen_state":"normal|loading|popup|error|crash|sensitive|locked","observation":"<Hebrew, one short sentence>",
 "action":{"action":"open_app|tap|long_press|swipe|scroll|type|key|wait|done|ask_user|report_problem",
   "app":"<name or package>","element":<int>,"x":<0-1000>,"y":<0-1000>,"x2":<0-1000>,"y2":<0-1000>,
   "direction":"up|down|left|right","text":"<to type>","submit":<true|false>,"key":"home|back|recent|enter|delete",
   "seconds":<1-10>,"summary":"<Hebrew>","question":"<Hebrew>","description":"<Hebrew>"},
 "why":"<Hebrew>"}"""


class PhoneError(Exception):
    """Safe-to-show (Hebrew) error."""


# ---------------------------------------------------------------------- parsing & description
def parse_decision(text: str) -> dict:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise PhoneError("ה-AI לא החזיר תשובה במבנה תקין")
    try:
        d = json.loads(m.group(0))
        a = d["action"]
        if isinstance(a, str):
            a = {"action": a}
    except (ValueError, KeyError, TypeError):
        raise PhoneError("ה-AI החזיר פעולה במבנה לא תקין")
    kind = str(a.get("action", "")).strip().lower()
    if kind not in ACTIONS:
        raise PhoneError(f"פעולה לא מוכרת: {kind or '?'}")
    a["action"] = kind
    for k in ("x", "y", "x2", "y2"):
        if k in a:
            try:
                a[k] = min(max(float(a[k]), 0), 1000)
            except (TypeError, ValueError):
                a.pop(k)
    if "element" in a:
        try:
            a["element"] = int(a["element"])
        except (TypeError, ValueError):
            a.pop("element")
    if kind == "tap" or kind == "long_press":
        if "element" not in a and not ("x" in a and "y" in a):
            raise PhoneError("הלחיצה חסרה יעד (אלמנט או קואורדינטות)")
    if kind == "swipe" and not all(k in a for k in ("x", "y", "x2", "y2")):
        raise PhoneError("ההחלקה חסרה נקודות")
    if kind == "scroll" and a.get("direction") not in DIR_HE:
        raise PhoneError("הגלילה חסרה כיוון")
    if kind == "type" and not str(a.get("text", "")):
        raise PhoneError("ההקלדה חסרה טקסט")
    if kind == "key" and a.get("key") not in dev.KEYS:
        raise PhoneError(f"מקש לא מותר: {a.get('key')}")
    if kind == "open_app" and not str(a.get("app", "")).strip():
        raise PhoneError("חסר שם אפליקציה")
    state = str(d.get("screen_state", "normal")).lower()
    return {"screen_state": state if state in ("normal", "loading", "popup", "error", "crash", "sensitive", "locked") else "normal",
            "observation": str(d.get("observation", ""))[:200], "action": a, "why": str(d.get("why", ""))[:200]}


def resolve(action: dict, elements: list[Element], w: int, h: int) -> dict:
    """Turn an action into concrete pixels (+ the element it targets, if any)."""
    out = {"kind": action["action"], "label": "", "px": None, "px2": None, "box": None}
    k = out["kind"]
    if k in ("tap", "long_press"):
        el = next((e for e in elements if e.index == action.get("element")), None)
        if el:
            out.update(px=el.center, label=el.label(), box=(el.x1, el.y1, el.x2, el.y2))
        elif "x" in action:
            out["px"] = to_pixels(action["x"], action["y"], w, h)
        else:
            raise PhoneError(f"האלמנט {action.get('element')} לא קיים במסך")
    elif k == "swipe":
        out["px"] = to_pixels(action["x"], action["y"], w, h)
        out["px2"] = to_pixels(action["x2"], action["y2"], w, h)
    elif k == "scroll":
        cx, cy, dx, dy = w // 2, h // 2, int(w * 0.3), int(h * 0.3)
        d = action["direction"]       # scrolling "down" = content moves up = finger swipes up
        out["px"], out["px2"] = {"down": ((cx, cy + dy), (cx, cy - dy)), "up": ((cx, cy - dy), (cx, cy + dy)),
                                 "right": ((cx + dx, cy), (cx - dx, cy)), "left": ((cx - dx, cy), (cx + dx, cy))}[d]
    return out


def describe(action: dict, r: dict) -> tuple[str, str]:
    """(what I'm about to do, what you are approving) - generated locally, in Hebrew, never by the model."""
    k = action["action"]
    if k == "open_app":
        return f"לפתוח את האפליקציה «{action['app']}»", "שזו האפליקציה הנכונה"
    if k in ("tap", "long_press"):
        verb = "ללחוץ לחיצה ארוכה" if k == "long_press" else "ללחוץ"
        target = f"על «{r['label']}»" if r["label"] else f"בנקודה המסומנת (x={r['px'][0]}, y={r['px'][1]})"
        return f"{verb} {target}", "שהסימון האדום נמצא בדיוק על הכפתור שאתה רוצה"
    if k == "swipe":
        return "להחליק על המסך מהנקודה המסומנת אל סוף הקו", "שהכיוון נכון"
    if k == "scroll":
        return f"לגלול {DIR_HE[action['direction']]}", "שהגלילה לא תפעיל משהו לא רצוי"
    if k == "type":
        t = str(action["text"])
        return f"להקליד את הטקסט: «{t[:120]}»" + (" ואז Enter" if action.get("submit") else ""), "שהטקסט המדויק נכון ושהוא לא מכיל מידע רגיש"
    if k == "key":
        return f"ללחוץ על הכפתור «{KEY_HE.get(action['key'], action['key'])}»", "שזה הכפתור הנכון"
    if k == "wait":
        return f"להמתין {action.get('seconds', 3)} שניות", ""
    return k, ""


def risk_flags(action: dict) -> list[str]:
    flags = []
    if action["action"] == "type":
        t = str(action["text"])
        if re.search(r"\b\d{13,19}\b", t.replace(" ", "").replace("-", "")):
            flags.append("הטקסט נראה כמו מספר כרטיס אשראי")
        if re.search(r"password|סיסמ", t, re.I):
            flags.append("הטקסט מזכיר סיסמה")
        if re.fullmatch(r"\d{4,8}", t.strip()):
            flags.append("הטקסט נראה כמו קוד אימות")
    return flags


# ---------------------------------------------------------------------- controller
class PhoneController:
    def __init__(self, hub, device_factory=None, settle_min: float = 0.4, settle_max: float = 6.0,
                 approval_timeout: float = 900, sleep=asyncio.sleep):
        self.hub = hub
        self.s = hub.s
        self.db = hub.db
        self.factory = device_factory
        self.settle_min, self.settle_max, self.approval_timeout, self.sleep = settle_min, settle_max, approval_timeout, sleep
        self.device = None
        self.task: asyncio.Task | None = None
        self.state = "idle"        # idle|thinking|awaiting_approval|executing|manual|needs_help|stopped|done|error
        self.sid = 0
        self.goal = ""
        self.step = 0
        self.mode = "critical"
        self.chat = 0
        self.pending: dict | None = None
        self.listeners: list = []
        self.last_png: bytes | None = None
        self._future: asyncio.Future | None = None
        self._manual_event = asyncio.Event()
        self._manual_req = False
        self._queued_guidance: list[str] = []
        self.history: list[str] = []
        self._no_change = 0
        self._loading = 0
        self._sigs: list[str] = []

    # ------------------------------------------------------------ plumbing
    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def add_listener(self, fn) -> None:
        self.listeners.append(fn)

    def remove_listener(self, fn) -> None:
        if fn in self.listeners:
            self.listeners.remove(fn)

    async def emit(self, ev_type: str, /, **data) -> None:
        ev = {"type": ev_type, "sid": self.sid, "state": self.state, "step": self.step, **data}
        for fn in list(self.listeners):
            try:
                await fn(ev)
            except Exception:  # noqa: BLE001 - a broken listener must never break the agent
                log.exception("phone listener failed")

    def log_event(self, kind: str, text: str = "", data: dict | None = None) -> None:
        if self.sid:
            self.db.x("INSERT INTO phone_log(sid,ts,kind,text,data) VALUES(?,?,?,?,?)",
                      (self.sid, time.time(), kind, text[:2000], json.dumps(data or {}, ensure_ascii=False)),
                      mark_dirty=False)

    async def _set(self, state: str, **extra) -> None:
        self.state = state
        self.db.x("UPDATE phone_sessions SET state=? WHERE id=?", (state, self.sid), mark_dirty=False)
        await self.emit("state", **extra)

    def status(self) -> dict:
        return {"state": self.state, "sid": self.sid, "goal": self.goal, "step": self.step, "mode": self.mode,
                "running": self.running, "pending": None if not self.pending else {
                    k: v for k, v in self.pending.items() if k not in ("jpg",)}}

    def _save_shot(self, step: int, jpg: bytes) -> None:
        if not self.s.phone_save_shots:
            return
        self.db.x("INSERT INTO phone_shots(sid,step,ts,jpg) VALUES(?,?,?,?)", (self.sid, step, time.time(), jpg), mark_dirty=False)
        self.db.x("DELETE FROM phone_shots WHERE sid=? AND id NOT IN (SELECT id FROM phone_shots WHERE sid=? "
                  "ORDER BY id DESC LIMIT 100)", (self.sid, self.sid), mark_dirty=False)

    # ------------------------------------------------------------ public control
    async def start(self, goal: str, chat: int = 0, mode: str | None = None) -> int:
        if not self.s.phone_enabled:
            raise PhoneError("שליטה בטלפון כבויה. הגדר PHONE_ENABLED=true (ראה PHONE_HE.md)")
        if self.running:
            raise PhoneError("כבר רץ סשן. עצור אותו קודם (🛑).")
        goal = goal.strip()
        if len(goal) < 3:
            raise PhoneError("כתוב מה לעשות בטלפון, למשל: פתח הגדרות והפעל Wi-Fi")
        if not self.hub.router.has_any_key():
            raise PhoneError("אין מפתח AI. הוסף עם /addkey")
        self.device = self._make_device()
        try:
            await self.device.check()
        except DeviceError as e:
            self.device = None
            raise PhoneError(str(e))
        self.mode = mode or self.s.phone_mode
        self.goal, self.chat, self.step = goal, chat, 0
        self.history, self._no_change, self._loading, self._sigs = [], 0, 0, []
        self._queued_guidance, self._manual_req, self.pending = [], False, None
        self._manual_event.set()
        self.sid = self.db.x("INSERT INTO phone_sessions(goal,state,mode,device,started) VALUES(?,?,?,?,?)",
                             (goal, "running", self.mode, self.s.phone_serial or ("fake" if self.s.phone_fake else "adb"), time.time()),
                             mark_dirty=False)
        self.log_event("goal", goal, {"mode": self.mode})
        self.task = asyncio.create_task(self._run())
        return self.sid

    def _make_device(self):
        if self.factory:
            return self.factory()
        if self.s.phone_fake:
            return dev.FakeDevice()
        return dev.AdbDevice(self.s.phone_serial, self.s.adb_path)

    def _resolve_future(self, value) -> None:
        if self._future and not self._future.done():
            self._future.set_result(value)

    def _check_step(self, step: int) -> None:
        if self.state not in ("awaiting_approval", "needs_help") or not self.pending or step != self.pending["step"] \
                or not self._future or self._future.done():
            raise PhoneError("הכרטיס הזה כבר לא רלוונטי (הצעד השתנה או הסשן הסתיים).")

    async def approve(self, step: int) -> None:
        self._check_step(step)
        if self.state != "awaiting_approval":
            raise PhoneError("אין מה לאשר כרגע. אפשר ללחוץ 'נסה שוב'.")
        self._resolve_future(("approve", ""))

    async def retry(self, step: int) -> None:
        self._check_step(step)
        self._resolve_future(("retry", ""))

    async def reject(self, step: int, note: str = "") -> None:
        self._check_step(step)
        self._resolve_future(("reject", note))

    async def guide(self, text: str) -> None:
        text = text.strip()
        if not self.running or not text:
            raise PhoneError("אין סשן פעיל או שההנחיה ריקה.")
        if self._future and not self._future.done():
            self._resolve_future(("guide", text))
        else:
            self._queued_guidance.append(text)

    async def manual(self, on: bool) -> None:
        if not self.running:
            raise PhoneError("אין סשן פעיל.")
        if on:
            self._manual_req = True
            self._manual_event.clear()
            self._resolve_future(("manual", ""))     # if we are waiting for you right now; otherwise it takes effect
                                                     # as soon as the current step finishes
        else:
            self._manual_req = False
            self._manual_event.set()

    async def manual_action(self, kind: str, **kw) -> None:
        """Direct control while in manual mode (from the web dashboard)."""
        if self.state != "manual" or not self.device:
            raise PhoneError("השליטה הידנית כבויה. לחץ '🖐 קח שליטה' קודם.")
        w, h = await self.device.size()
        if kind == "tap":
            x, y = to_pixels(kw["x"], kw["y"], w, h)
            await self.device.tap(x, y)
        elif kind == "swipe":
            await self.device.swipe(*to_pixels(kw["x"], kw["y"], w, h), *to_pixels(kw["x2"], kw["y2"], w, h))
        elif kind == "key":
            await self.device.key(kw["key"])
        elif kind == "type":
            await self.device.type_text(str(kw["text"]))
        else:
            raise PhoneError("פעולה ידנית לא מוכרת")
        self.log_event("manual", f"{kind} {json.dumps({k: v for k, v in kw.items() if k != 'text'}, ensure_ascii=False)}")
        self.history.append(f"המשתמש ביצע ידנית: {kind}")

    async def stop(self, reason: str = "עצירת חירום") -> None:
        """EMERGENCY STOP: cancel the loop, kill any command in flight, and refuse further control of the device."""
        if not self.running and self.state not in ("awaiting_approval", "needs_help", "manual", "thinking", "executing"):
            return
        dv = self.device
        if dv:
            await dv.release()
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self.log_event("stop", reason)
        await self._finish("stopped", reason)

    async def _finish(self, state: str, summary: str = "") -> None:
        self.db.x("UPDATE phone_sessions SET ended=?, summary=? WHERE id=?", (time.time(), summary[:500], self.sid), mark_dirty=False)
        self.pending, self.device = None, None
        await self._set(state, summary=summary)

    # ------------------------------------------------------------ the loop
    async def _run(self) -> None:
        try:
            w, h = await self.device.size()
            while self.step < self.s.phone_max_steps:
                if self._manual_req:
                    if not await self._manual_wait():
                        return
                self.step += 1
                step = self.step
                await self._set("thinking")
                png, elements = await self._observe()
                try:
                    decision = await self._decide(png, elements, w, h)
                except PhoneError as e:
                    if not await self._needs_help(f"לא הצלחתי להבין את המסך: {e}", png):
                        return
                    continue
                self.log_event("observe", decision["observation"], {"screen_state": decision["screen_state"]})
                anomaly = self._anomaly(decision, elements)
                if anomaly:
                    if not await self._needs_help(anomaly, png):
                        return
                    continue
                self._loading = self._loading + 1 if decision["screen_state"] == "loading" else 0
                a = decision["action"]
                kind = a["action"]
                if kind == "done":
                    summary = str(a.get("summary", "המשימה הושלמה"))[:400]
                    self.log_event("done", summary)
                    await self._finish("done", summary)
                    return
                if kind in ("ask_user", "report_problem"):
                    text = str(a.get("question") or a.get("description") or "הסוכן צריך עזרה")
                    if not await self._needs_help(text, png, question=kind == "ask_user"):
                        return
                    continue
                if kind == "wait":
                    secs = min(max(float(a.get("seconds", 3) or 3), 1), 10)
                    self.history.append(f"{step}: המתנה {secs:g}ש׳ ({decision['observation']})")
                    await self.sleep(secs)
                    continue
                sig = json.dumps(a, sort_keys=True, ensure_ascii=False)
                self._sigs = (self._sigs + [sig])[-3:]
                if len(self._sigs) == 3 and len(set(self._sigs)) == 1:
                    self._sigs = []
                    if not await self._needs_help("הסוכן חוזר על אותה פעולה שוב ושוב בלי התקדמות", png):
                        return
                    continue
                try:
                    r = resolve(a, elements, w, h)
                except PhoneError as e:
                    self.history.append(f"{step}: פעולה לא תקינה ({e})")
                    continue
                if kind == "open_app" and not self._app_allowed(a["app"]):
                    if not await self._needs_help(f"הסוכן ביקש לפתוח את «{a['app']}» שאינה ברשימת האפליקציות המותרות", png):
                        return
                    continue
                outcome = "approve"
                if kind in CRITICAL or self.mode == "all":          # scroll needs approval only in 'all' mode
                    outcome, note = await self._ask_approval(step, a, r, decision, png)
                    if outcome == "stop":
                        return
                    if outcome == "manual":
                        if not await self._manual_wait():
                            return
                        continue
                    if outcome == "reject":
                        self.history.append(f"{step}: המשתמש דחה את «{describe(a, r)[0]}»" + (f" ({note})" if note else ""))
                        self.log_event("rejected", note)
                        continue
                    if outcome == "guide":
                        self._queued_guidance.append(note)
                        self.log_event("guidance", note)
                        continue
                await self._execute(step, a, r, png, decision, w, h)
            self.log_event("stop", "הגעה למגבלת צעדים")
            await self._finish("stopped", f"הגעתי למגבלת {self.s.phone_max_steps} צעדים בלי להשלים. אפשר להתחיל מחדש עם הנחיה מדויקת יותר.")
        except asyncio.CancelledError:
            raise
        except DeviceError as e:
            self.log_event("error", str(e))
            await self._finish("error", str(e))
            await self.emit("alert", text=f"❌ בעיה במכשיר: {e}")
        except Exception as e:  # noqa: BLE001
            log.exception("phone loop crashed")
            self.log_event("error", f"{type(e).__name__}: {e}")
            await self._finish("error", f"שגיאה פנימית: {type(e).__name__}")
            await self.emit("alert", text=f"❌ שגיאה פנימית: {type(e).__name__}")
            await self.hub.monitor.report(e, "שליטה בטלפון")

    def _app_allowed(self, app: str) -> bool:
        allowed = [a.lower() for a in self.s.phone_allowed_apps]
        return not allowed or any(a in app.lower() or app.lower() in a for a in allowed)

    async def _observe(self) -> tuple[bytes, list[Element]]:
        png = await self.device.screenshot()
        elements = await self.device.ui_elements()
        self.last_png = png
        await self.emit("frame", jpg=jpeg(png, 480, 60))
        return png, elements

    async def _decide(self, png: bytes, elements: list[Element], w: int, h: int) -> dict:
        els = "\n".join(
            f'{e.index}. "{e.label()}"{" [לחיצה]" if e.clickable else ""} at=({int(e.center[0] * 1000 / w)},{int(e.center[1] * 1000 / h)})'
            for e in elements) or "none available: use x,y coordinates"
        guidance = "\n".join(f"- {g}" for g in self._queued_guidance) or "none"
        self._queued_guidance = []
        prompt = (f"GOAL: {self.goal}\nSCREEN: {w}x{h}px\nUI ELEMENTS:\n{els}\n\nHISTORY (latest last):\n"
                  + ("\n".join(self.history[-8:]) or "(first step)") + f"\n\nUSER GUIDANCE:\n{guidance}\n\nChoose the next action.")
        last_err = None
        for _ in range(2):                                   # one retry on malformed output
            try:
                res = await self.hub.router.chat([{"role": "user", "content": prompt}], system=SYSTEM, max_tokens=600,
                                                 images=[("image/jpeg", jpeg(png, 720, 72))])
            except AllProvidersFailed as e:
                why = "; ".join(f"{a['provider']}: {a['error']}" for a in e.attempts[:3])
                raise PhoneError("אין מודל AI זמין עם תמיכה בתמונות. הפעל /setvision לספק מתאים (Gemini/Claude/GPT-4o). " + why)
            try:
                return parse_decision(res.text)
            except PhoneError as e:
                last_err = e
                prompt += "\n\nYour last reply was invalid JSON. Reply with the JSON object only."
        raise last_err

    def _anomaly(self, decision: dict, elements: list[Element]) -> str | None:
        st = decision["screen_state"]
        if st in ("popup", "error", "crash", "sensitive", "locked"):
            return STATE_HE[st] + (f": {decision['observation']}" if decision["observation"] else "")
        if any(dev.CRASH_WORDS.search(e.text + " " + e.desc) for e in elements):
            return STATE_HE["crash"]
        if st == "loading" and self._loading >= 2:
            return STATE_HE["loading"] + " (3 בדיקות רצופות)"
        return None

    # ------------------------------------------------------------ waiting for the human
    async def _wait_decision(self) -> tuple[str, str]:
        self._future = asyncio.get_running_loop().create_future()
        while True:
            try:
                return await asyncio.wait_for(asyncio.shield(self._future), self.approval_timeout)
            except asyncio.TimeoutError:
                await self.emit("alert", text="⏳ עדיין ממתין לתגובה שלך. שום דבר לא יבוצע בלי אישור.")

    async def _ask_approval(self, step: int, a: dict, r: dict, decision: dict, png: bytes) -> tuple[str, str]:
        what, approve_what = describe(a, r)
        marked = mark_target(png, points=[r["px"]] if r["px"] and a["action"] != "swipe" else None, box=r["box"],
                             swipe=(*r["px"], *r["px2"]) if a["action"] in ("swipe", "scroll") else None)
        jpg = jpeg(marked, 720, 72)
        flags = risk_flags(a)
        self.pending = {"step": step, "what": what, "why": decision["why"], "approve_what": approve_what,
                        "observation": decision["observation"], "flags": flags, "jpg": jpg, "kind": "approval"}
        self._save_shot(step, jpg)
        self.log_event("proposal", what, {"action": a, "why": decision["why"], "flags": flags})
        await self._set("awaiting_approval")
        await self.emit("proposal", **self.pending)
        outcome, note = await self._wait_decision()
        if outcome == "retry":
            outcome = "reject"
        self.pending = None
        if outcome == "approve":
            self.log_event("approved", what)
        elif outcome == "reject":
            await self._set("thinking")
        return outcome, note

    async def _needs_help(self, text: str, png: bytes | None, question: bool = False) -> bool:
        """Stop the sequence, show the problem, wait for the human. Returns False if the session ended."""
        self._no_change, self._loading, self._sigs = 0, 0, []
        jpg = jpeg(png, 720, 72) if png else b""
        self.pending = {"step": self.step, "what": text, "why": "", "approve_what": "", "observation": "", "flags": [],
                        "jpg": jpg, "kind": "question" if question else "problem"}
        self.log_event("anomaly", text)
        if jpg:
            self._save_shot(self.step, jpg)
        await self._set("needs_help")
        await self.emit("problem", **self.pending)
        outcome, note = await self._wait_decision()
        self.pending = None
        if outcome == "guide":
            self._queued_guidance.append(note)
            self.history.append(f"המשתמש הנחה: {note}")
            self.log_event("guidance", note)
        elif outcome == "manual":
            return await self._manual_wait()
        elif outcome == "retry":
            self.history.append("המשתמש ביקש לנסות שוב")
        return True

    async def _manual_wait(self) -> bool:
        await self._set("manual")
        self.log_event("manual", "המשתמש לקח שליטה")
        self._manual_req = True
        await self._manual_event.wait()
        self._manual_req = False
        self.history.append("המשתמש החזיר את השליטה אחרי פעולה ידנית. נדרשת תצפית מחדש.")
        self.log_event("manual", "השליטה הוחזרה לסוכן")
        return True

    # ------------------------------------------------------------ doing it
    async def _execute(self, step: int, a: dict, r: dict, before: bytes, decision: dict, w: int, h: int) -> None:
        await self._set("executing")
        what = describe(a, r)[0]
        self.log_event("action", what, {"action": a, "px": r["px"]})
        k = a["action"]
        expected_pkg = ""
        try:
            if k == "open_app":
                expected_pkg = await self.device.open_app(str(a["app"]))
            elif k == "tap":
                await self.device.tap(*r["px"])
            elif k == "long_press":
                await self.device.long_press(*r["px"])
            elif k in ("swipe", "scroll"):
                await self.device.swipe(*r["px"], *r["px2"])
            elif k == "type":
                await self.device.type_text(str(a["text"]))
                if a.get("submit"):
                    await self.device.key("enter")
            elif k == "key":
                await self.device.key(a["key"])
        except DeviceError as e:
            self.history.append(f"{step}: {what} ← נכשל: {e}")
            self.log_event("result", f"נכשל: {e}")
            if not await self._needs_help(f"הפעולה נכשלה: {e}", before):
                raise asyncio.CancelledError
            return
        after = await self._settle()
        changed = frame_change(before, after)
        result = "המסך השתנה" if changed >= 0.003 else "המסך לא השתנה"
        self.history.append(f"{step}: {what} ← {result}")
        self.log_event("result", result, {"changed": round(changed, 4)})
        await self.emit("frame", jpg=jpeg(after, 480, 60))
        if k in ("tap", "swipe", "type", "key", "open_app") and changed < 0.003:
            self._no_change += 1
            if self._no_change >= 2:
                await self._needs_help("המסך לא הגיב ללחיצות האחרונות (ייתכן שהוא תקוע)", after)
        else:
            self._no_change = 0
        if k == "open_app" and expected_pkg:
            fg = await self.device.foreground()
            if fg and fg != expected_pkg:
                await self._needs_help(f"האפליקציה «{a['app']}» לא נפתחה כצפוי (במקומה: {fg})", after)

    async def _settle(self) -> bytes:
        """Smart delay: wait until the screen stops changing (or a ceiling), instead of a fixed sleep."""
        await self.sleep(self.settle_min)
        deadline = time.monotonic() + self.settle_max
        prev, stable, png = None, 0, await self.device.screenshot()
        while time.monotonic() < deadline:
            if prev is not None and frame_change(prev, png) < 0.004:
                stable += 1
                if stable >= 2:
                    break
            else:
                stable = 0
            prev = png
            await self.sleep(0.35)
            png = await self.device.screenshot()
        self.last_png = png
        return png

    # ------------------------------------------------------------ viewing without a session
    async def snapshot(self, max_w: int = 480) -> bytes:
        """Current screen as JPEG, for the live view (works with or without a running session)."""
        d = self.device
        if d is None:
            if not self.s.phone_enabled:
                raise PhoneError("שליטה בטלפון כבויה (PHONE_ENABLED).")
            d = self._make_device()
        try:
            return jpeg(await d.screenshot(), max_w, 60)
        except DeviceError as e:
            raise PhoneError(str(e))

    # ------------------------------------------------------------ audit trail
    def audit(self, sid: int | None = None, limit: int = 200) -> list[dict]:
        sid = sid or self.sid
        rows = self.db.q("SELECT ts,kind,text FROM phone_log WHERE sid=? ORDER BY id DESC LIMIT ?", (sid, limit))
        return [dict(r) for r in reversed(rows)]


KIND_HE = {"goal": "🎯 משימה", "observe": "👁 תצפית", "proposal": "💡 הצעה", "approved": "✅ אושר", "rejected": "❌ נדחה",
           "action": "▶️ בוצע", "result": "📋 תוצאה", "anomaly": "⚠️ חריגה", "guidance": "✏️ הנחיה", "manual": "🖐 ידני",
           "stop": "🛑 עצירה", "done": "🏁 הסתיים", "error": "❌ שגיאה"}


def render_audit(rows: list[dict]) -> str:
    return "\n".join(f"{time.strftime('%H:%M:%S', time.localtime(r['ts']))} {KIND_HE.get(r['kind'], r['kind'])}: {r['text'][:160]}"
                     for r in rows) or "אין רישומים."
