import asyncio
import json
import os
import sys
import time
import unittest
from types import SimpleNamespace

os.environ.setdefault("HUB_DISABLE_TTS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import _httpx_stub  # noqa: E402

_httpx_stub.install()
from app.ai.router import AIRouter, AllProvidersFailed  # noqa: E402
from app.bot import BTN_PHONE, BTN_STOP, Bot  # noqa: E402
from app.phone import agent as A  # noqa: E402
from app.phone import device as D  # noqa: E402
from app.phone.agent import PhoneController, PhoneError  # noqa: E402
from tests.test_core import FakeClient, R  # noqa: E402
from tests.test_features import FakeTG4, make_hub, ok  # noqa: E402


def run(c):
    return asyncio.run(c)


def act(**kw):
    return {"screen_state": kw.pop("state", "normal"), "observation": kw.pop("obs", "מסך"),
            "why": kw.pop("why", "כי צריך"), "action": kw}


class ScriptRouter:
    """Plays back a list of decisions (dict -> JSON, str -> raw text). Records every prompt + image count."""

    def __init__(self, script):
        self.script, self.prompts, self.images = list(script), [], []

    def has_any_key(self):
        return True

    async def chat(self, messages, system="", images=None, **kw):
        self.prompts.append(messages[-1]["content"])
        self.images.append(len(images or []))
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        text = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
        return SimpleNamespace(text=text, provider="fake", model="v", tokens_in=1, tokens_out=1, ms=1, cost=0)


async def fast(_):
    await asyncio.sleep(0)


def build(script, device=None, mode="critical", **hubkw):
    hub = make_hub()
    hub.s.phone_enabled = True
    hub.s.phone_mode = mode
    hub.router = ScriptRouter(script)
    device = device or D.FakeDevice()
    ctrl = PhoneController(hub, device_factory=lambda: (setattr(device, "released", False) or device), settle_min=0.0, settle_max=0.15,
                           approval_timeout=5, sleep=fast)
    hub.phone = ctrl
    events = []

    async def listener(ev):
        events.append(ev)
    ctrl.add_listener(listener)
    return hub, ctrl, device, events


async def until(ctrl, state, t=5):
    end = time.time() + t
    while ctrl.state != state:
        if time.time() > end:
            raise AssertionError(f"state stayed {ctrl.state!r}, wanted {state!r}")
        await asyncio.sleep(0.005)


async def next_proposal(ctrl, after_step, t=5):
    end = time.time() + t
    while not (ctrl.state == "awaiting_approval" and ctrl.pending and ctrl.pending["step"] > after_step):
        if time.time() > end:
            raise AssertionError(f"no new proposal after step {after_step}; state={ctrl.state}")
        await asyncio.sleep(0.005)


async def approve_all(ctrl, n=10):
    for _ in range(n):
        while ctrl.state not in ("awaiting_approval", "done", "stopped", "error", "needs_help"):
            await asyncio.sleep(0.005)
        if ctrl.state != "awaiting_approval":
            return
        await ctrl.approve(ctrl.pending["step"])
        await asyncio.sleep(0.01)


HAPPY = [act(action="open_app", app="settings"),
         act(action="tap", element=1, why="ל-Wi-Fi"),
         act(action="tap", element=1, why="להפעיל"),
         act(action="done", summary="Wi-Fi הופעל")]


class FlowTests(unittest.TestCase):
    def test_happy_path_nothing_happens_before_approval_and_audit_is_complete(self):
        hub, ctrl, dev, events = build(HAPPY)

        async def go():
            await ctrl.start("פתח הגדרות והפעל Wi-Fi", chat=1)
            await until(ctrl, "awaiting_approval")
            self.assertEqual(dev.log, [])                                          # the agent has NOT touched the phone yet
            p = ctrl.pending
            self.assertIn("לפתוח את האפליקציה", p["what"])
            self.assertTrue(p["jpg"][:2] == b"\xff\xd8")                            # marked screenshot attached
            await ctrl.approve(p["step"])
            await next_proposal(ctrl, p["step"])
            self.assertEqual(dev.log[0][0], "open")
            self.assertIn("Wi-Fi", ctrl.pending["what"])                           # names the element it will tap
            self.assertEqual(dev.screen, "settings")
            step = ctrl.pending["step"]
            await ctrl.approve(step)
            await next_proposal(ctrl, step)
            await ctrl.approve(ctrl.pending["step"])
            await until(ctrl, "done")
        run(go())
        self.assertTrue(dev.wifi_on)
        self.assertEqual(ctrl.status()["state"], "done")
        kinds = [r["kind"] for r in ctrl.audit()]
        for k in ("goal", "observe", "proposal", "approved", "action", "result", "done"):
            self.assertIn(k, kinds)
        self.assertEqual(kinds[0], "goal")
        self.assertIn("Wi-Fi הופעל", A.render_audit(ctrl.audit()))
        self.assertTrue(all(n == 1 for n in hub.router.images))                     # every decision looked at a screenshot
        self.assertGreaterEqual(len([e for e in events if e["type"] == "frame"]), 3)
        self.assertIn(hub.db.one("SELECT COUNT(*) c FROM phone_shots")["c"], range(3, 10))

    def test_reject_replans_and_guidance_reaches_the_ai(self):
        script = [act(action="open_app", app="chrome"), act(action="open_app", app="chrome"),
                  act(action="open_app", app="settings"), act(action="done", summary="ok")]
        hub, ctrl, dev, _ = build(script)

        async def go():
            await ctrl.start("תפתח משהו", chat=1)
            await until(ctrl, "awaiting_approval")
            step = ctrl.pending["step"]
            await ctrl.reject(step, "לא כרום")
            await next_proposal(ctrl, step)
            step = ctrl.pending["step"]
            await ctrl.guide("תשתמש בהגדרות")                                      # guidance instead of approving: re-plan
            await next_proposal(ctrl, step)
            await ctrl.approve(ctrl.pending["step"])
            await until(ctrl, "done")
        # guidance while awaiting resolves the wait with ("guide") -> next prompt carries it
        run(go())
        self.assertEqual([x[0] for x in dev.log], ["open"])                         # chrome was never opened
        self.assertIn("המשתמש דחה", hub.router.prompts[1])
        self.assertIn("לא כרום", hub.router.prompts[1])
        self.assertIn("תשתמש בהגדרות", hub.router.prompts[2])
        self.assertEqual(len(hub.router.prompts), 4)      # chrome, chrome (after reject), settings (after guidance), done

    def test_scroll_needs_approval_only_in_all_mode(self):
        for mode, expect_wait in (("critical", False), ("all", True)):
            hub, ctrl, dev, _ = build([act(action="scroll", direction="down"), act(action="done", summary="x")], mode=mode)

            async def go():
                await ctrl.start("גלול", chat=1)
                if expect_wait:
                    await until(ctrl, "awaiting_approval")
                    await ctrl.approve(ctrl.pending["step"])
                await until(ctrl, "done")
            run(go())
            self.assertEqual(dev.log[0][0], "swipe")

    def test_disabled_by_default_and_input_validation(self):
        hub = make_hub()
        with self.assertRaises(PhoneError):
            run(hub.phone.start("עשה משהו", chat=1))
        hub, ctrl, *_ = build(HAPPY)
        with self.assertRaises(PhoneError):
            run(ctrl.start("x", chat=1))

    def test_stale_card_cannot_approve_a_different_step(self):
        hub, ctrl, dev, _ = build(HAPPY)

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await until(ctrl, "awaiting_approval")
            with self.assertRaises(PhoneError):
                await ctrl.approve(ctrl.pending["step"] + 5)
            await ctrl.stop()
        run(go())
        self.assertEqual(dev.log, [])


class SafetyTests(unittest.TestCase):
    def test_emergency_stop_while_waiting_blocks_everything(self):
        hub, ctrl, dev, events = build(HAPPY)

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await until(ctrl, "awaiting_approval")
            step = ctrl.pending["step"]
            await ctrl.stop()
            self.assertEqual(ctrl.state, "stopped")
            self.assertFalse(ctrl.running)
            with self.assertRaises(PhoneError):
                await ctrl.approve(step)
            with self.assertRaises(D.DeviceError):
                await dev.tap(1, 1)                                                 # device refuses any further control
        run(go())
        self.assertEqual(dev.log, [])
        self.assertTrue(dev.released)
        self.assertIn("stop", [r["kind"] for r in ctrl.audit()])

    def test_emergency_stop_interrupts_an_action_in_flight(self):
        class Slow(D.FakeDevice):
            async def tap(self, x, y):
                self.started = True
                await asyncio.sleep(30)

        dev = Slow()
        hub, ctrl, _, _ = build([act(action="tap", element=1), act(action="done", summary="x")], device=dev)

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await until(ctrl, "awaiting_approval")
            await ctrl.approve(ctrl.pending["step"])
            await until(ctrl, "executing")
            t0 = time.time()
            await ctrl.stop()
            return time.time() - t0
        self.assertLess(run(go()), 2)
        self.assertEqual(ctrl.state, "stopped")

    def test_manual_override_and_hand_back(self):
        hub, ctrl, dev, _ = build([act(action="open_app", app="chrome"), act(action="open_app", app="settings"),
                                   act(action="done", summary="ok")])

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await until(ctrl, "awaiting_approval")
            await ctrl.manual(True)
            await until(ctrl, "manual")
            await ctrl.manual_action("tap", x=270, y=190)                           # user taps the Settings icon himself
            self.assertEqual(dev.screen, "settings")
            with self.assertRaises(PhoneError):
                await ctrl.guide("")
            await ctrl.manual(False)                                                # hand control back
            await until(ctrl, "awaiting_approval")
            self.assertIn("ביצע ידנית", hub.router.prompts[-1])
            await ctrl.stop()
        run(go())
        self.assertEqual(dev.log[0][0], "tap")
        kinds = [r["text"] for r in ctrl.audit() if r["kind"] == "manual"]
        self.assertTrue(any("שליטה" in t for t in kinds))

    def test_manual_actions_refused_when_not_in_manual_mode(self):
        hub, ctrl, dev, _ = build(HAPPY)

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await until(ctrl, "awaiting_approval")
            with self.assertRaises(PhoneError):
                await ctrl.manual_action("tap", x=1, y=1)
            await ctrl.stop()
        run(go())

    def test_allowed_apps_list_is_enforced(self):
        hub, ctrl, dev, _ = build([act(action="open_app", app="whatsapp"), act(action="done", summary="x")])
        hub.s.phone_allowed_apps = ["settings"]

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await until(ctrl, "needs_help")
            self.assertIn("ברשימת האפליקציות המותרות", ctrl.pending["what"])
            await ctrl.stop()
        run(go())
        self.assertEqual(dev.log, [])


class RecoveryTests(unittest.TestCase):
    def helps(self, script, device=None, approve=True, mode="critical"):
        hub, ctrl, dev, events = build(script, device, mode)

        async def go():
            await ctrl.start("g" * 5, chat=1)
            if approve:
                await approve_all(ctrl)
            await until(ctrl, "needs_help")
            text = ctrl.pending["what"]
            await ctrl.stop()
            return text
        return run(go()), dev, ctrl, events

    def test_unexpected_popup_stops_and_alerts_before_any_blind_tap(self):
        text, dev, ctrl, events = self.helps([act(action="tap", element=1, state="popup", obs="נפתח חלון פרסומת")])
        self.assertIn("פופ-אפ", text)
        self.assertIn("פרסומת", text)
        self.assertEqual(dev.log, [])                                               # nothing was tapped
        self.assertIn("anomaly", [r["kind"] for r in ctrl.audit()])
        self.assertTrue([e for e in events if e["type"] == "problem" and e["jpg"]])  # screenshot shown with the alert

    def test_crash_loading_error_and_sensitive_states_are_detected(self):
        for st, word in (("crash", "קרסה"), ("error", "שגיאה"), ("sensitive", "רגיש"), ("locked", "נעול")):
            text, *_ = self.helps([act(action="tap", element=1, state=st)])
            self.assertIn(word, text)
        text, *_ = self.helps([act(action="wait", seconds=1, state="loading")] * 5)
        self.assertIn("תקוע בטעינה", text)

    def test_frozen_screen_is_noticed_after_two_taps_with_no_effect(self):
        dev = D.FakeDevice()
        dev.frozen = True
        hub, ctrl, _, _ = build([act(action="tap", element=1)] * 3 + [act(action="done", summary="x")], dev)

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await approve_all(ctrl, 3)
            await until(ctrl, "needs_help")
            t = ctrl.pending["what"]
            await ctrl.stop()
            return t
        self.assertIn("לא הגיב", run(go()))

    def test_app_that_crashes_on_launch_is_caught(self):
        dev = D.FakeDevice()
        dev.crash_on_open = True
        text, *_ = self.helps([act(action="open_app", app="settings")], dev)
        self.assertIn("לא נפתחה", text)

    def test_garbage_from_the_ai_asks_the_user_instead_of_guessing(self):
        text, dev, *_ = self.helps(["not json at all", "still { not valid"], approve=False)
        self.assertIn("לא הצלחתי להבין", text)
        self.assertEqual(dev.log, [])

    def test_repeating_the_same_action_is_stopped(self):
        class Flip(D.FakeDevice):                      # every key press changes the screen, so it is not "frozen"
            async def key(self, name):
                self.screen = "settings" if self.screen == "home" else "home"
        text, *_ = self.helps([act(action="key", key="back")] * 6, Flip())
        self.assertIn("חוזר על אותה פעולה", text)

    def test_recovery_with_new_guidance_continues_the_task(self):
        script = [act(action="tap", element=1, state="popup", obs="חלון"), act(action="open_app", app="settings"),
                  act(action="done", summary="הושלם")]
        hub, ctrl, dev, _ = build(script)

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await until(ctrl, "needs_help")
            await ctrl.guide("תסגור את החלון ותפתח הגדרות")
            await until(ctrl, "awaiting_approval")
            await ctrl.approve(ctrl.pending["step"])
            await until(ctrl, "done")
        run(go())
        self.assertIn("תסגור את החלון", hub.router.prompts[1])
        self.assertEqual(dev.log[0][0], "open")

    def test_no_vision_model_gives_actionable_message(self):
        hub, ctrl, dev, _ = build(HAPPY)

        class NoVision:
            def has_any_key(self): return True
            async def chat(self, *a, **k): raise AllProvidersFailed([{"provider": "groq", "error": "לא מוגדר כתומך בתמונות"}])
        hub.router = NoVision()

        async def go():
            await ctrl.start("g" * 5, chat=1)
            await until(ctrl, "needs_help")
            t = ctrl.pending["what"]
            await ctrl.stop()
            return t
        self.assertIn("/setvision", run(go()))


class PureFunctionTests(unittest.TestCase):
    def test_parse_and_validate(self):
        d = A.parse_decision('xx {"screen_state":"normal","action":{"action":"tap","x":1500,"y":-5},"why":"w"} yy')
        self.assertEqual((d["action"]["x"], d["action"]["y"]), (1000, 0))           # clamped
        for bad in ('{"action":{"action":"format_disk"}}', '{"action":{"action":"tap"}}',
                    '{"action":{"action":"scroll","direction":"sideways"}}', '{"action":{"action":"type"}}',
                    '{"action":{"action":"key","key":"power"}}', '{"action":{"action":"open_app","app":" "}}', "{}"):
            with self.assertRaises(PhoneError, msg=bad):
                A.parse_decision(bad)

    def test_coordinates_land_on_the_target_for_any_resolution(self):
        self.assertEqual(D.to_pixels(500, 500, 1080, 2400), (540, 1200))
        self.assertEqual(D.to_pixels(0, 1000, 720, 1280), (0, 1279))
        els = [D.Element(1, "שלח", "", "", True, 100, 200, 300, 400)]
        r = A.resolve({"action": "tap", "element": 1}, els, 1080, 2400)
        self.assertEqual((r["px"], r["label"]), ((200, 300), "שלח"))
        with self.assertRaises(PhoneError):
            A.resolve({"action": "tap", "element": 9}, els, 1080, 2400)
        r = A.resolve({"action": "scroll", "direction": "down"}, [], 1000, 2000)
        self.assertGreater(r["px"][1], r["px2"][1])                                 # scroll down = finger swipes up

    def test_hebrew_descriptions_and_risk_flags(self):
        r = {"label": "שלח", "px": (1, 2)}
        self.assertIn("«שלח»", A.describe({"action": "tap"}, r)[0])
        self.assertIn("נקודה המסומנת", A.describe({"action": "tap"}, {"label": "", "px": (5, 6)})[0])
        self.assertIn("שלום", A.describe({"action": "type", "text": "שלום", "submit": True}, r)[0])
        self.assertTrue(A.risk_flags({"action": "type", "text": "4111 1111 1111 1111"}))
        self.assertTrue(A.risk_flags({"action": "type", "text": "123456"}))
        self.assertEqual(A.risk_flags({"action": "type", "text": "שלום"}), [])

    def test_ui_xml_parsing(self):
        xml = ('<?xml version="1.0"?><hierarchy><node text="שלח" content-desc="" resource-id="a:id/send" clickable="true" '
               'bounds="[100,200][300,400]" package="p"/><node text="" content-desc="" clickable="false" bounds="[0,0][5,5]"/>'
               '<node text="כותרת" clickable="false" bounds="[0,0][50,50]"/></hierarchy>UI hierchary dumped to: /dev/tty')
        els = D.parse_ui_xml(xml)
        self.assertEqual([(e.index, e.label(), e.center) for e in els], [(1, "שלח", (200, 300)), (2, "כותרת", (25, 25))])

    def test_screen_change_detection_and_marker(self):
        dev = D.FakeDevice()
        a = run(dev.screenshot())
        run(dev.tap(200, 240))                                                      # open settings
        b = run(dev.screenshot())
        self.assertGreater(D.frame_change(a, b), 0.05)
        self.assertEqual(D.frame_change(a, a), 0)
        self.assertNotEqual(D.mark_target(a, points=[(100, 100)]), a)


class AdbTests(unittest.TestCase):
    def make(self):
        d = D.AdbDevice("192.168.1.5:5555")
        calls = []

        async def fake_run(*args, **kw):
            calls.append(args)
            if args[:2] == ("shell", "wm"):
                return "Physical size: 1080x2400\nOverride size: 720x1600\n"
            if args[:3] == ("shell", "pm", "list") and "adbkeyboard" in " ".join(args):
                return ""
            if args[:3] == ("shell", "pm", "list"):
                return "package:com.example.notes\npackage:com.example.notebook\n"
            return ""
        d._run = fake_run
        return d, calls

    def test_commands_are_built_correctly(self):
        d, calls = self.make()

        async def go():
            await d.tap(10, 20)
            await d.swipe(1, 2, 3, 4)
            await d.key("home")
            await d.type_text("hello world; rm -rf /")
            self.assertEqual(await d.size(), (720, 1600))                           # the override size is what taps use
            self.assertEqual(await d.open_app("settings"), "com.android.settings")
            self.assertEqual(await d.open_app("com.my.app"), "com.my.app")
            with self.assertRaises(D.DeviceError):
                await d.key("power")                                                # not an allowed key
            with self.assertRaises(D.DeviceError):
                await d.type_text("שלום")                                           # needs ADBKeyBoard -> clear message
            with self.assertRaises(D.DeviceError):
                await d.open_app("note")                                            # ambiguous: notes / notebook
        run(go())
        self.assertEqual(calls[0], ("shell", "input", "tap", "10", "20"))
        self.assertEqual(calls[2], ("shell", "input", "keyevent", "KEYCODE_HOME"))
        self.assertIn("'hello%sworld;%srm%s-rf%s/'", calls[3][1])                   # shell-quoted: no injection

    def test_missing_adb_and_release(self):
        d = D.AdbDevice("x", adb_path="/definitely/not/adb")
        with self.assertRaises(D.DeviceError) as cm:
            run(d.check())
        self.assertIn("android-tools", str(cm.exception))
        run(d.release())
        with self.assertRaises(D.DeviceError) as cm:
            run(d.tap(1, 1))
        self.assertIn("נותקה", str(cm.exception))


class VisionRouterTests(unittest.TestCase):
    def setUp(self):
        self.hub = make_hub([("generativelanguage", [R(200, {"candidates": [{"content": {"parts": [{"text": "gem"}]}}]})]),
                             ("anthropic.com", [R(200, {"content": [{"type": "text", "text": "claude"}]})]),
                             ("openai.com", [ok("gpt")]), ("groq", [ok("g")])])
        self.r = self.hub.router
        self.img = [("image/jpeg", b"\xff\xd8abc")]

    def test_image_payload_for_each_protocol(self):
        self.r.add_from_preset("gemini", "AIza_key_aaaa1")
        res = run(self.r.chat([{"role": "user", "content": "מה רואים?"}], images=self.img))
        part = self.r.client.calls[-1]["json"]["contents"][-1]["parts"][1]["inline_data"]
        self.assertEqual(part["mime_type"], "image/jpeg")
        self.hub.db.x("DELETE FROM providers")
        self.r.add_from_preset("anthropic", "sk-ant-key-1")
        run(self.r.chat([{"role": "user", "content": "x"}], images=self.img))
        blk = self.r.client.calls[-1]["json"]["messages"][-1]["content"][1]
        self.assertEqual((blk["type"], blk["source"]["type"]), ("image", "base64"))
        self.hub.db.x("DELETE FROM providers")
        self.r.add_from_preset("openai", "sk-openai-key1")
        run(self.r.chat([{"role": "user", "content": "x"}], images=self.img))
        c = self.r.client.calls[-1]["json"]["messages"][-1]["content"]
        self.assertTrue(c[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    def test_images_only_go_to_vision_providers(self):
        self.r.add_from_preset("groq", "gsk_key_aaaa1")                              # text-only by default
        with self.assertRaises(AllProvidersFailed) as cm:
            run(self.r.chat([{"role": "user", "content": "x"}], images=self.img))
        self.assertIn("setvision", cm.exception.attempts[0]["error"])
        self.r.update_provider(self.hub.db.one("SELECT id FROM providers")["id"], vision=1)
        self.assertEqual(run(self.r.chat([{"role": "user", "content": "x"}], images=self.img)).provider, "groq")
        run(self.r.chat([{"role": "user", "content": "just text"}]))                  # plain text unaffected


class TelegramUITests(unittest.TestCase):
    def setUp(self):
        self.hub, self.ctrl, self.dev, _ = build(HAPPY)
        self.bot = Bot(self.hub)                       # created AFTER build(): it attaches to the scripted controller

    def msg(self, uid, text):
        return {"message": {"message_id": 5, "chat": {"id": uid, "type": "private"}, "from": {"id": uid}, "text": text}}

    def cb(self, uid, data):
        return {"callback_query": {"id": "c", "from": {"id": uid}, "data": data, "message": {"chat": {"id": uid}}}}

    def buttons(self, photo):
        return [b["callback_data"] for row in photo[3]["inline_keyboard"] for b in row]

    def test_full_approval_flow_through_telegram_with_hebrew_card(self):
        async def go():
            await self.bot.handle(self.msg(1, "/phone פתח הגדרות והפעל Wi-Fi"))
            self.assertIn("שום דבר לא יבוצע בלי אישור", self.hub.tg.sent[-1][1])
            await until(self.ctrl, "awaiting_approval")
            await asyncio.sleep(0.02)
            photo = self.hub.tg.photos[-1]
            self.assertEqual(photo[0], 1)
            self.assertTrue(photo[1][:2] == b"\xff\xd8")
            for word in ("אני עומד", "למה", "מה אתה מאשר", "שום דבר לא יבוצע לפני שתאשר"):
                self.assertIn(word, photo[2])
            ok = next(b for b in self.buttons(photo) if b.startswith("ph:ok:"))
            labels = [b["text"] for row in photo[3]["inline_keyboard"] for b in row]
            for want in ("✅ אשר ביצוע", "❌ דחה", "✏️ הנחיה חדשה", "🖐 שליטה ידנית", "🛑 עצירת חירום"):
                self.assertIn(want, labels)
            self.assertEqual(self.dev.log, [])
            await self.bot.handle(self.cb(1, ok))
            await next_proposal(self.ctrl, int(ok.split(":")[3]))
            await self.bot.handle(self.cb(1, ok))                                  # the OLD card is now stale
            self.assertEqual(len(self.dev.log), 1)                                  # nothing extra executed
            await self.bot.handle(self.cb(1, self.buttons(self.hub.tg.photos[-1])[0]))
            await self.ctrl.stop()
        run(go())

    def test_emergency_stop_button_command_and_keyboard(self):
        async def go():
            await self.bot.handle(self.msg(1, "/phone x" * 3))
            await until(self.ctrl, "awaiting_approval")
            await self.bot.handle(self.msg(1, BTN_STOP))                            # persistent keyboard button
            self.assertEqual(self.ctrl.state, "stopped")
            self.assertIn("אין שליטה", self.hub.tg.sent[-1][1])
            await self.bot.handle(self.msg(1, "/phone שוב נסה משהו"))
            await until(self.ctrl, "awaiting_approval")
            await self.bot.handle(self.msg(1, "/stop"))
            self.assertEqual(self.ctrl.state, "stopped")
            await self.bot.handle(self.msg(1, "/phone ושוב"))
            await until(self.ctrl, "awaiting_approval")
            await self.bot.handle(self.cb(1, f"ph:stop:{self.ctrl.sid}:0"))         # inline stop button
            self.assertEqual(self.ctrl.state, "stopped")
        run(go())
        self.assertEqual(self.dev.log, [])

    def test_guidance_and_manual_panel_via_telegram(self):
        async def go():
            await self.bot.handle(self.msg(1, "/phone תעשה משהו"))
            await until(self.ctrl, "awaiting_approval")
            step = self.ctrl.pending["step"]
            await self.bot.handle(self.cb(1, f"ph:guide:{self.ctrl.sid}:{step}"))
            await self.bot.handle(self.msg(1, "תפתח את כרום"))                      # next plain message = the guidance
            await next_proposal(self.ctrl, step)
            self.assertIn("תפתח את כרום", self.hub.router.prompts[-1])
            await self.bot.handle(self.cb(1, f"ph:man:{self.ctrl.sid}:{self.ctrl.pending['step']}"))
            await until(self.ctrl, "manual")
            self.assertIn("שליטה ידנית", self.hub.tg.sent[-1][1])
            await self.bot.handle(self.cb(1, "phm:key:home"))
            self.assertEqual(self.dev.log[-1], ("key", "home"))
            await self.bot.handle(self.cb(1, "phm:back:0"))
            await self.ctrl.stop()
        run(go())

    def test_problem_card_and_summary_with_log_button(self):
        hub, ctrl, dev, _ = build([act(action="tap", element=1, state="popup", obs="פרסומת"),
                                   act(action="done", summary="הכול בסדר")])
        bot = Bot(hub)

        async def go():
            await bot.handle(self.msg(1, "/phone תנסה משהו"))
            await until(ctrl, "needs_help")
            await asyncio.sleep(0.02)
            photo = hub.tg.photos[-1]
            self.assertIn("עצרתי", photo[2])
            self.assertIn("פרסומת", photo[2])
            data = self.buttons(photo)
            await bot.handle(self.cb(1, next(b for b in data if b.startswith("ph:retry:"))))
            await until(ctrl, "done")
            await asyncio.sleep(0.02)
            last = hub.tg.sent[-1]
            self.assertIn("המשימה הסתיימה", last[1])
            self.assertTrue(any("ph:log:" in b["callback_data"] for row in last[2]["reply_markup"]["inline_keyboard"] for b in row))
            await bot.handle(self.cb(1, f"ph:log:{ctrl.sid}:0"))
            self.assertIn("חריגה", hub.tg.sent[-1][1])
        run(go())

    def test_only_admins_and_feature_flag(self):
        async def go():
            await self.bot.handle(self.msg(2, "/phone פתח הגדרות"))                 # regular user
            self.assertIn("פקודה לא מוכרת", self.hub.tg.sent[-1][1])
            await self.bot.handle(self.cb(2, "ph:stop:1:0"))
            await self.bot.handle(self.msg(2, BTN_PHONE))
            self.assertIn("למנהלים בלבד", self.hub.tg.sent[-1][1])
            self.hub.s.phone_enabled = False
            await self.bot.handle(self.msg(1, "/phone פתח הגדרות"))
            self.assertIn("כבויה", self.hub.tg.sent[-1][1])
            await self.bot.handle(self.msg(1, BTN_PHONE))
            self.assertIn("הפיצ'ר כבוי", self.hub.tg.sent[-1][1])
        run(go())
        self.assertEqual(self.ctrl.state, "idle")

    def test_goal_button_flow_and_phonelog_command(self):
        async def go():
            await self.bot.handle(self.msg(1, BTN_PHONE))
            self.assertIn("שליטה בטלפון", self.hub.tg.sent[-1][1])
            await self.bot.handle(self.cb(1, "ph:new:0:0"))
            await self.bot.handle(self.msg(1, "פתח הגדרות"))
            await until(self.ctrl, "awaiting_approval")
            await self.bot.handle(self.msg(1, "/phonelog"))
            self.assertIn("משימה", self.hub.tg.sent[-1][1])
            await self.ctrl.stop()
        run(go())


if __name__ == "__main__":
    unittest.main(verbosity=2)
