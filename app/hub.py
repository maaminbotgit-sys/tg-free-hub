import re
import time
from collections import defaultdict, deque

from . import conversations
from . import files as filelib
from .ai.router import AIRouter
from .apk import Factory
from .cards import Cards
from .config import Settings
from . import features
from .db import DB
from .movies import Movies
from .music import Music
from .phone.agent import PhoneController
from .plugins.manager import PluginManager
from .selfdev.monitor import Monitor
from .selfdev.service import SelfDev
from .tguser.manager import TgUser
from .telegram import TG
from .selfsync import SelfSync
from .updater import Updater

SYSTEM_PROMPT = (
    "אתה עוזר אישי חכם בתוך בוט טלגרם. ענה בשפה שבה פונה אליך המשתמש (ברירת מחדל: עברית), "
    "בקצרה ובבהירות. אם המשתמש מבקש למצוא קובץ, סרט, סדרה או מסמך מהספרייה שלו, ענה אך ורק בשורה אחת "
    "בפורמט הזה, בלי שום טקסט נוסף: [[search: מילות חיפוש]]  (את שם הסרט כתוב כמו שהמשתמש כתב אותו)"
)
SEARCH_CMD = re.compile(r"^\s*\[\[search:\s*(.+?)\s*\]\]\s*$", re.S | re.I)


class RateLimited(Exception):
    pass


class Hub:
    def __init__(self, settings: Settings, db: DB, tg: TG, router: AIRouter):
        self.s = settings
        self.db = db
        self.features = features.Flags(db)
        features.install(self.features)
        self.tg = tg
        self.router = router
        self._hits: dict[int, deque] = defaultdict(deque)
        self.cards = Cards(self)
        self.plugins = PluginManager(self)
        self.monitor = Monitor(self)
        self.selfdev = SelfDev(self)
        self.tguser = TgUser(self)
        self.phone = PhoneController(self)
        self.movies = Movies(self)
        self.music = Music(self)
        self.apk = Factory(self)
        self.updater = Updater(self)
        self.selfsync = SelfSync(self)
        self.router.notify = self.notify_admins

    async def notify_admins(self, text: str, buttons=None) -> None:
        """Automatic changes (a retired model was replaced, a newer one was picked) are reported to every admin."""
        for a in sorted(self.s.admin_ids):
            try:
                await self.tg.send_message(a, text, **({"reply_markup": {"inline_keyboard": buttons}} if buttons else {}))
            except Exception:  # noqa: BLE001 - a notification must never break the caller
                pass

    async def bot_username(self) -> str:
        """The bot's @name (for t.me links). Asked from Telegram once."""
        if not getattr(self, "_bot_username", ""):
            try:
                me = await self.tg.call("getMe")
                self._bot_username = me.get("username", "") or ""
            except Exception:  # noqa: BLE001 - offline: no link, the caller says so
                return ""
        return self._bot_username

    def model_pref(self, uid: int):
        """The model this user picked in /model, if it is still allowed for them (paid models: admins only by default)."""
        pref = self.router.get_pref(uid)
        if not pref:
            return None
        allowed = self.router.catalog(admin=self.is_admin(uid), paid_for_all=self.s.paid_models_for_all)
        if any(c["provider_id"] == pref[0] and c["model"] == pref[1] for c in allowed):
            return pref
        p = self.db.one("SELECT id FROM providers WHERE id=? AND enabled=1", (pref[0],))
        if p and (self.is_admin(uid) or self.s.paid_models_for_all):
            return pref                       # a model id the admin typed that is not in the menu
        return None

    # ------------------------------------------------------------ access
    def is_admin(self, uid: int) -> bool:
        return uid in self.s.admin_ids

    def is_allowed(self, uid: int) -> bool:
        return self.s.allow_public or uid in self.s.allowed_ids or self.is_admin(uid)

    def rate_limit(self, uid: int, per_minute: int | None = None) -> None:
        per_minute = self.s.ai_rate_per_min if per_minute is None else per_minute
        if per_minute <= 0:   # 0 = unlimited
            return
        now = time.time()
        q = self._hits[uid]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= per_minute:
            raise RateLimited()
        q.append(now)

    # ------------------------------------------------------------ chat
    def history(self, uid: int) -> list[dict]:
        n = max(1, self.s.context_messages)
        rows = self.db.q(
            "SELECT role, content FROM (SELECT * FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT ?) "
            "ORDER BY id", (uid, n))
        return [{"role": r["role"], "content": r["content"]} for r in rows]

    def reset_history(self, uid: int) -> None:
        self.db.x("DELETE FROM chat_history WHERE user_id=?", (uid,), mark_dirty=False)

    def _remember(self, uid: int, role: str, content: str) -> None:
        self.db.x("INSERT INTO chat_history(user_id,role,content,ts) VALUES(?,?,?,?)",
                  (uid, role, content, time.time()), mark_dirty=False)
        # keep only the most recent messages -> saves tokens and disk
        self.db.x(
            "DELETE FROM chat_history WHERE user_id=? AND id NOT IN "
            "(SELECT id FROM chat_history WHERE user_id=? ORDER BY id DESC LIMIT ?)",
            (uid, uid, self.s.context_messages * 2), mark_dirty=False)

    async def chat(self, uid: int, text: str) -> dict:
        """Returns {reply, provider, model, files}. Raises AllProvidersFailed / RateLimited."""
        self.rate_limit(uid)
        msgs = self.history(uid)
        # collapse to a valid alternating list ending with the new user message
        msgs.append({"role": "user", "content": text})
        res = await self.router.chat(msgs, system=SYSTEM_PROMPT, prefer=self.model_pref(uid))
        m = SEARCH_CMD.match(res.text or "")
        if m:
            found = filelib.search(self.db, m.group(1), 10)
            movies = self.movies.search(m.group(1), 6)
            n = len(found) + len(movies)
            reply = (f"🔎 חיפשתי \"{m.group(1)}\" ומצאתי {n} תוצאות:" if n
                     else f"🔎 לא מצאתי קבצים או סרטים עבור \"{m.group(1)}\".")
            out = {"reply": reply, "files": found, "movies": movies}
        else:
            out = {"reply": (res.text or "").strip() or "…", "files": [], "movies": []}
        self._remember(uid, "user", text)
        self._remember(uid, "assistant", out["reply"])
        conversations.log(self.db, uid, "user", text)
        conversations.log(self.db, uid, "assistant", out["reply"], res.provider, res.model,
                          res.tokens_in + res.tokens_out, res.cost)
        out.update(provider=res.provider, model=res.model, ms=res.ms, tokens=res.tokens_in + res.tokens_out,
                   fallback=res.fallback)
        return out
