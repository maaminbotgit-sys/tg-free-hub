"""Android device drivers.

AdbDevice  - real phone over ADB (USB or wireless). Needs the `adb` binary (Termux: pkg install android-tools).
FakeDevice - a simulated phone screen (PIL). Used for tests, demos and PHONE_FAKE=1, so the whole control flow
             can be tried with no phone at all.

Coordinates: the AI works in a 0..1000 grid (x to the right, y down) and `to_pixels()` converts to real pixels,
so it does not matter what resolution the phone has. When the screen's accessibility tree is available the AI can
pick an element by number instead, and the tap lands exactly on that element's centre.
"""
import asyncio
import base64
import io
import re
import shlex
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageFont


class DeviceError(Exception):
    """Safe-to-show (Hebrew) device error."""


KEYS = {"home": "KEYCODE_HOME", "back": "KEYCODE_BACK", "recent": "KEYCODE_APP_SWITCH", "enter": "KEYCODE_ENTER",
        "delete": "KEYCODE_DEL", "tab": "KEYCODE_TAB", "volume_up": "KEYCODE_VOLUME_UP",
        "volume_down": "KEYCODE_VOLUME_DOWN", "wake": "KEYCODE_WAKEUP"}
KNOWN_APPS = {"settings": "com.android.settings", "הגדרות": "com.android.settings", "chrome": "com.android.chrome",
              "כרום": "com.android.chrome", "whatsapp": "com.whatsapp", "וואטסאפ": "com.whatsapp",
              "telegram": "org.telegram.messenger", "טלגרם": "org.telegram.messenger", "gmail": "com.google.android.gm",
              "maps": "com.google.android.apps.maps", "youtube": "com.google.android.youtube",
              "camera": "com.android.camera", "phone": "com.android.dialer", "messages": "com.google.android.apps.messaging"}
CRASH_WORDS = re.compile(r"isn't responding|has stopped|keeps stopping|not responding|לא מגיב|נעצר|קרס", re.I)


@dataclass
class Element:
    index: int
    text: str
    desc: str
    rid: str
    clickable: bool
    x1: int
    y1: int
    x2: int
    y2: int
    package: str = ""

    @property
    def center(self) -> tuple[int, int]:
        return (self.x1 + self.x2) // 2, (self.y1 + self.y2) // 2

    def label(self) -> str:
        return (self.text or self.desc or self.rid.split("/")[-1] or "?")[:50]


def to_pixels(nx: float, ny: float, w: int, h: int) -> tuple[int, int]:
    """0..1000 grid -> pixels (clamped inside the screen)."""
    x = int(round(min(max(nx, 0), 1000) / 1000 * (w - 1)))
    y = int(round(min(max(ny, 0), 1000) / 1000 * (h - 1)))
    return x, y


def parse_ui_xml(xml_text: str, limit: int = 60) -> list[Element]:
    """uiautomator dump -> clickable / labelled elements with exact bounds."""
    start = xml_text.find("<?xml")
    end = xml_text.rfind("</hierarchy>")
    if start < 0 or end < 0:
        return []
    try:
        root = ET.fromstring(xml_text[start:end + len("</hierarchy>")])
    except ET.ParseError:
        return []
    out: list[Element] = []
    for n in root.iter("node"):
        m = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", n.get("bounds", ""))
        if not m:
            continue
        x1, y1, x2, y2 = map(int, m.groups())
        text, desc, clickable = n.get("text", ""), n.get("content-desc", ""), n.get("clickable") == "true"
        if x2 <= x1 or y2 <= y1 or not (clickable or text or desc):
            continue
        out.append(Element(len(out) + 1, text, desc, n.get("resource-id", ""), clickable, x1, y1, x2, y2,
                           n.get("package", "")))
        if len(out) >= limit:
            break
    return out


def jpeg(png: bytes, max_w: int = 720, quality: int = 78) -> bytes:
    im = Image.open(io.BytesIO(png)).convert("RGB")
    if im.width > max_w:
        im = im.resize((max_w, int(im.height * max_w / im.width)))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def frame_change(a_png: bytes, b_png: bytes) -> float:
    """Fraction (0..1) of the screen that changed between two screenshots."""
    a = Image.open(io.BytesIO(a_png)).convert("L").resize((90, 160))
    b = Image.open(io.BytesIO(b_png)).convert("L").resize((90, 160))
    diff = ImageChops.difference(a, b).point(lambda v: 255 if v > 24 else 0)
    return sum(1 for v in diff.getdata() if v) / (90 * 160)


def mark_target(png: bytes, points: list[tuple[int, int]] | None = None, box: tuple[int, int, int, int] | None = None,
                swipe: tuple[int, int, int, int] | None = None) -> bytes:
    """Draw where the agent is about to act (red marker), so the human can verify before approving."""
    im = Image.open(io.BytesIO(png)).convert("RGB")
    d = ImageDraw.Draw(im)
    r = max(18, im.width // 28)
    if box:
        d.rectangle(box, outline=(255, 40, 40), width=max(3, r // 5))
    for (x, y) in points or []:
        d.ellipse([x - r, y - r, x + r, y + r], outline=(255, 40, 40), width=max(4, r // 4))
        d.line([x - r * 2, y, x + r * 2, y], fill=(255, 40, 40), width=2)
        d.line([x, y - r * 2, x, y + r * 2], fill=(255, 40, 40), width=2)
    if swipe:
        x1, y1, x2, y2 = swipe
        d.line([x1, y1, x2, y2], fill=(255, 40, 40), width=max(6, r // 3))
        d.ellipse([x2 - r // 2, y2 - r // 2, x2 + r // 2, y2 + r // 2], fill=(255, 40, 40))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


# =============================================================================== real phone
class AdbDevice:
    def __init__(self, serial: str = "", adb_path: str = "adb"):
        self.serial, self.adb = serial, adb_path
        self._procs: set = set()
        self._size: tuple[int, int] | None = None
        self.released = False

    def _base(self) -> list[str]:
        return [self.adb] + (["-s", self.serial] if self.serial else [])

    async def _run(self, *args: str, timeout: float = 20, binary: bool = False):
        if self.released:
            raise DeviceError("השליטה במכשיר נותקה (עצירת חירום). התחל סשן חדש.")
        try:
            proc = await asyncio.create_subprocess_exec(*self._base(), *args, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.PIPE)
        except FileNotFoundError:
            raise DeviceError("הכלי adb לא מותקן. ב-Termux: pkg install android-tools")
        self._procs.add(proc)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise DeviceError("המכשיר לא הגיב בזמן (adb timeout). בדוק את החיבור.")
        except asyncio.CancelledError:
            proc.kill()
            raise
        finally:
            self._procs.discard(proc)
        if proc.returncode != 0:
            msg = (err or out).decode(errors="replace").strip().splitlines()[-1:] or ["?"]
            if "no devices" in msg[0] or "not found" in msg[0] or "offline" in msg[0] or "unauthorized" in msg[0]:
                raise DeviceError(f"המכשיר לא מחובר או לא מאושר ({msg[0]}). ראה PHONE_HE.md")
            raise DeviceError(f"adb נכשל: {msg[0][:150]}")
        return out if binary else out.decode(errors="replace")

    async def kill_all(self) -> None:
        for p in list(self._procs):
            try:
                p.kill()
            except ProcessLookupError:
                pass

    async def release(self) -> None:
        """Emergency stop: kill in-flight commands and refuse any further control."""
        self.released = True
        await self.kill_all()

    # --- observation
    async def check(self) -> str:
        out = await self._run("get-state", timeout=8)
        return out.strip()

    async def screenshot(self) -> bytes:
        data = await self._run("exec-out", "screencap", "-p", binary=True, timeout=15)
        if not data.startswith(b"\x89PNG"):
            raise DeviceError("לא התקבל צילום מסך תקין (ייתכן שהאפליקציה חוסמת צילומי מסך).")
        return data

    async def size(self) -> tuple[int, int]:
        if not self._size:
            out = await self._run("shell", "wm", "size")
            m = re.findall(r"(\d+)x(\d+)", out)
            if not m:
                raise DeviceError("לא הצלחתי לקרוא את גודל המסך")
            w, h = map(int, m[-1])                      # last = Override size if set
            self._size = (w, h)
        return self._size

    async def ui_elements(self) -> list[Element]:
        try:
            out = await self._run("exec-out", "uiautomator", "dump", "/dev/tty", timeout=15)
        except DeviceError:
            return []
        return parse_ui_xml(out)

    async def foreground(self) -> str:
        out = await self._run("shell", "dumpsys window | grep -E 'mCurrentFocus|mFocusedApp'", timeout=10)
        m = re.search(r"([a-zA-Z0-9_.]+)/[a-zA-Z0-9_.$]+", out)
        return m.group(1) if m else ""

    # --- actions
    async def tap(self, x: int, y: int) -> None:
        await self._run("shell", "input", "tap", str(x), str(y))

    async def long_press(self, x: int, y: int, ms: int = 800) -> None:
        await self._run("shell", "input", "swipe", str(x), str(y), str(x), str(y), str(ms))

    async def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 350) -> None:
        await self._run("shell", "input", "swipe", *map(str, (x1, y1, x2, y2, ms)))

    async def key(self, name: str) -> None:
        if name not in KEYS:
            raise DeviceError(f"מקש לא מותר: {name}")
        await self._run("shell", "input", "keyevent", KEYS[name])

    async def type_text(self, text: str) -> None:
        if text.isascii():
            safe = shlex.quote(text.replace(" ", "%s"))
            await self._run("shell", f"input text {safe}")
            return
        pk = await self._run("shell", "pm", "list", "packages", "com.android.adbkeyboard")
        if "adbkeyboard" not in pk:
            raise DeviceError("הקלדת עברית/אימוג'י דורשת את האפליקציה ADBKeyBoard (ראה PHONE_HE.md). ASCII עובד בלי.")
        b64 = base64.b64encode(text.encode()).decode()
        await self._run("shell", f"am broadcast -a ADB_INPUT_B64 --es msg {b64}")

    async def open_app(self, app: str) -> str:
        pkg = await self.resolve_package(app)
        await self._run("shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1")
        return pkg

    async def resolve_package(self, app: str) -> str:
        key = app.strip().lower()
        if key in KNOWN_APPS:
            return KNOWN_APPS[key]
        if re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)+", key):
            return key
        out = await self._run("shell", "pm", "list", "packages")
        pkgs = [l.split(":", 1)[1].strip() for l in out.splitlines() if ":" in l]
        hits = [p for p in pkgs if key in p.lower()]
        if len(hits) == 1:
            return hits[0]
        raise DeviceError(f"לא מצאתי אפליקציה '{app}'" + (f" (כמה אפשרויות: {', '.join(hits[:4])})" if hits else ""))


# =============================================================================== simulated phone
class FakeDevice:
    """A tiny simulated phone: home screen -> Settings -> Wi-Fi, with optional popup/crash/frozen behaviours."""

    W, H = 720, 1280

    def __init__(self):
        self.screen = "home"
        self.log: list[tuple] = []
        self.wifi_on = False
        self.popup_on_next_tap = False
        self.frozen = False             # taps do nothing (simulates a stuck screen)
        self.crash_on_open = False
        self.released = False
        self.typed = ""
        self.manual_count = 0

    SCREENS = {
        "home": [("הגדרות", (60, 140, 330, 340), "settings"), ("הודעות", (390, 140, 660, 340), "messages"),
                 ("כרום", (60, 400, 330, 600), "chrome")],
        "settings": [("Wi-Fi", (40, 200, 680, 330), "wifi"), ("בלוטות'", (40, 360, 680, 490), "bt"),
                     ("חזרה", (40, 1100, 300, 1200), "home")],
        "wifi": [("מתג Wi-Fi", (40, 200, 680, 330), "toggle"), ("חזרה", (40, 1100, 300, 1200), "settings")],
        "messages": [("שדה הודעה", (40, 1000, 680, 1100), "input"), ("חזרה", (40, 1150, 300, 1240), "home")],
        "chrome": [("חזרה", (40, 1100, 300, 1200), "home")],
        "popup": [("אישור", (200, 640, 520, 740), "back_from_popup")],
        "crash": [("סגור אפליקציה", (200, 640, 520, 740), "home")],
    }

    def _elements(self) -> list[Element]:
        out = []
        for i, (label, (x1, y1, x2, y2), _t) in enumerate(self.SCREENS.get(self.screen, []), 1):
            out.append(Element(i, label, "", f"fake:id/{i}", True, x1, y1, x2, y2, f"fake.{self.screen}"))
        return out

    def _png(self) -> bytes:
        im = Image.new("RGB", (self.W, self.H), (245, 247, 250))
        d = ImageDraw.Draw(im)
        try:
            f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 38)
        except OSError:
            f = ImageFont.load_default()
        title = {"home": "מסך הבית", "settings": "הגדרות", "wifi": f"Wi-Fi: {'פועל' if self.wifi_on else 'כבוי'}",
                 "messages": "הודעות: " + self.typed[:18], "chrome": "כרום", "popup": "התראה: האם להמשיך?",
                 "crash": "האפליקציה נעצרה"}.get(self.screen, self.screen)
        d.text((40, 50), title, font=f, fill=(20, 30, 50), direction="rtl") if _raqm() else d.text((40, 50), title[::-1], font=f, fill=(20, 30, 50))
        for label, (x1, y1, x2, y2), _ in self.SCREENS.get(self.screen, []):
            d.rounded_rectangle([x1, y1, x2, y2], 22, fill=(30, 120, 120))
            d.text((x1 + 24, y1 + (y2 - y1) // 2 - 22), label if _raqm() else label[::-1], font=f, fill="white",
                   **({"direction": "rtl"} if _raqm() else {}))
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()

    async def check(self) -> str:
        return "device"

    async def screenshot(self) -> bytes:
        self._guard()
        return self._png()

    async def size(self) -> tuple[int, int]:
        return self.W, self.H

    async def ui_elements(self) -> list[Element]:
        self._guard()
        return self._elements()

    async def foreground(self) -> str:
        return f"fake.{self.screen}"

    def _guard(self):
        if self.released:
            raise DeviceError("השליטה במכשיר נותקה (עצירת חירום). התחל סשן חדש.")

    async def tap(self, x: int, y: int) -> None:
        self._guard()
        self.log.append(("tap", x, y))
        if self.frozen:
            return
        if self.popup_on_next_tap:
            self.popup_on_next_tap, self.screen = False, "popup"
            return
        for _label, (x1, y1, x2, y2), target in self.SCREENS.get(self.screen, []):
            if x1 <= x <= x2 and y1 <= y <= y2:
                if target == "toggle":
                    self.wifi_on = not self.wifi_on
                elif target == "back_from_popup":
                    self.screen = "home"
                elif target != "input":
                    self.screen = target
                return

    async def long_press(self, x: int, y: int, ms: int = 800) -> None:
        self._guard()
        self.log.append(("long_press", x, y))

    async def swipe(self, x1, y1, x2, y2, ms: int = 350) -> None:
        self._guard()
        self.log.append(("swipe", x1, y1, x2, y2))

    async def key(self, name: str) -> None:
        self._guard()
        self.log.append(("key", name))
        if name == "home":
            self.screen = "home"
        elif name == "back" and self.screen in ("settings", "wifi", "messages", "chrome"):
            self.screen = "settings" if self.screen == "wifi" else "home"

    async def type_text(self, text: str) -> None:
        self._guard()
        self.log.append(("type", text))
        self.typed += text

    async def open_app(self, app: str) -> str:
        self._guard()
        self.log.append(("open", app))
        target = {"settings": "settings", "הגדרות": "settings", "messages": "messages", "הודעות": "messages",
                  "chrome": "chrome"}.get(app.strip().lower())
        if not target:
            raise DeviceError(f"לא מצאתי אפליקציה '{app}'")
        self.screen = "crash" if self.crash_on_open else target
        return f"fake.{target}"

    async def kill_all(self) -> None:
        pass

    async def release(self) -> None:
        self.released = True


def _raqm() -> bool:
    from PIL import features
    return features.check("raqm")
