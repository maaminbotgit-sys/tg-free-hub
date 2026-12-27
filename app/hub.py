import logging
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

log = logging.getLogger("hub")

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
        from .registry import Core
        bdir = None          # 2.38.0: no copies on the server (the one-time pre-registry copy too); backups go to Telegram
        self.core = Core(db, live=features.LIVE | features.FIXED, backup_dir=bdir, flags=self.features)
        self.features.registry = self.core.reg
        self._seed_existing_on(db)                  # before the listeners: no menu refresh from inside __init__
        self.core.reg.listeners.append(self._registry_changed)
        self.core.reg.on_auto_off = self._feature_auto_off
        from . import wave3
        wave3.ensure(db)
        self.core.extras.append(lambda v: wave3.extras(self, v))
        self.tg = tg
        self.router = router
        from .restrict import Restrict
        self.restrict = Restrict(self)                   # 2.31.0: owner, 18+, minors, Asian titles, genre visibility
        from .tguser.governor import Governor
        self.governor = Governor(notify=self._governor_note)   # 2.31.0 tg_governor: one pace for the account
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
        from .vault import Vault
        self.vault = Vault(self)                         # 2.31.0 vault_group: the storage group with topics
        from .accuracy import Accuracy
        self.acc = Accuracy(self)                        # 2.32.0 movie_accuracy: score, rules, the review queue
        from .dups import Dups
        self.dups = Dups(self)                           # 2.32.0 vault_duplicates: ♊ in the storage group
        from .stream import Streamer
        from .subs import Subs
        from .dl_extras import DlExtras
        self.streamer = Streamer(self)                   # 2.33.0 stream_api: watching without downloading, 🚩 / ✏️
        self.subs = Subs(self)                           # 2.33.0 subs_sources: Wizdom, groups, OpenSubtitles, 💬
        self.dl_extras = DlExtras(self)                  # 2.33.0: lyrics in songs, subtitles in videos from links
        from .movies.cats import Cats
        from .movies.mindex import MovieIndex
        from .stickers import Stickers
        from .vault_copy import VaultCopy
        from .vault_posts import TitlePosts
        self.mindex = MovieIndex(self)                   # 2.34.0 phone_catalog: the catalog's copy on the phone
        self.cats = Cats(self)                           # 2.34.0: our own categories, genre combos, actor pages, Asia
        self.stickers = Stickers(self)                   # 2.34.0: separator stickers (seasons, movies, parts)
        self.vault_posts = TitlePosts(self)              # 2.34.0: title posts, the owner's group, genre groups
        self.vault_copy = VaultCopy(self)                # 2.34.0: copying into the storage group in the background
        from .speed import Speed
        from .vault_dedupe import Dedupe
        self.speed = Speed(self)                         # 2.40.0 vault_speed: 🐢 / ⚡ / 🚀 and the PEER_FLOOD brake
        self.dedupe = Dedupe(self)                       # 2.40.0: twins never sent, old ones cleaned, captions without links
        from .helper_bots import HelperBots
        self.helpers = HelperBots(self)                  # 2.40.4: more bots the main bot sends copies through
        from .vault_relayout import Relayout
        self.relayout = Relayout(self)                   # 2.40.3: a post per season, no replies - old posts rebuilt
        from .movies.tmdb_genres import GenreSync
        from .movies.adult import Adult
        self.genre_sync = GenreSync(self)                # 2.39.0 (a): every TMDB genre, kept up to date by the bot
        self.adult = Adult(self)                         # 2.39.0 (ט): the adult module (@yy15yy26 only)
        from .genre_channel import GenreChannel
        from .catalog_send import CatalogSend
        self.genre_channel = GenreChannel(self)          # 2.39.0 (ד): a channel of chosen genres (index / every title)
        self.catalog_send = CatalogSend(self)            # 2.39.0 (ה): "📤 שלח את כל הקטלוג"
        from .scan_select import ScanSelect
        from .v239 import Upkeep239
        self.scan_select = ScanSelect(self)              # 2.39.0 (ו): choosing groups for a full scan
        self.v239 = Upkeep239(self)                      # 2.39.0: genres daily, adult weekly, backfill, resumes
        from .images import ImagePool
        self.images = ImagePool(self)                    # 2.40.5: posters, backdrops, logos read straight from TMDB
        from .slim import Slim
        self.slim = Slim(self)                           # 2.40.5: no kept pictures, no group chatter, a small database
        from .placed_cleanup import PlacedCleanup
        self.placed = PlacedCleanup(self)                # 2.41.0: records of files the storage holds, exact twins
        from .adult_move import AdultMove
        self.adultmove = AdultMove(self)                 # 2.41.0: adult titles live only in the adult vault
        from .huge_split import HugeSplit
        self.split = HugeSplit(self)                     # 2.42.0: huge titles split into the real movies
        from .seasons import Seasons
        self.seasons = Seasons(self)                     # 2.43.0: every season: how many episodes out of how many
        from .added_digest import AddedDigest
        self.added = AddedDigest(self)                   # 2.43.0: "🍿 נוספו N סרטים וסדרות" in 📣
        from .bot_join import BotJoin
        self.botjoin = BotJoin(self)                     # 2.44.0: the bot in the source groups (it copies by itself)
        from .scan_setup import ScanSetup
        self.scansetup = ScanSetup(self)                 # 2.45.0: the scan account gets into the storage and the sources
        from .group_links import GroupLinks
        self.grouplinks = GroupLinks(self)               # 2.47.0: /grouplinks
        from .bot_links import BotLinks
        self.botlinks = BotLinks(self)                   # 2.51.0: /botlinks, the groups the bot itself is in
        from .adult_hunt import AdultHunt
        self.adulthunt = AdultHunt(self)                 # 2.51.0: adult titles from TMDB looked for by name
        from .title_fix import TitleFix
        self.titlefix = TitleFix(self)                   # 2.51.1: files that sat under another title's caption
        from .trusted_groups import TrustedGroups
        self.trusted = TrustedGroups(self)               # 2.51.6: safe groups ("קרטל"): their name for a file wins
        from .group_roles import GroupRoles
        self.roles = GroupRoles(self)                    # 2.51.4: what every group is, and changing it
        from .place_fix import PlaceFix
        self.placefix = PlaceFix(self)                   # 2.51.4: nothing in a forum's General, the adult group adult only
        from .scan_groups import ScanGroups
        self.scangroups = ScanGroups(self)               # 2.51.2: the scan account's own groups are read too
        from .orig_recap import OrigRecap
        self.origrecap = OrigRecap(self)                 # 2.49.0: the files already in the storage get their own captions
        from .storage_anon import StorageAnon
        self.anon = StorageAnon(self)                    # 2.50.0: 🕶 the accounts and bots anonymous in the storage
        from .storage_crew import StorageCrew
        self.crew = StorageCrew(self)                    # 2.49.0: helper bots made via BotFather, the storage rebuilt
        from .identify import Identify
        self.ident = Identify(self)                      # 2.35.0: which movie is this picture / video from
        self.updater = Updater(self)
        self.selfsync = SelfSync(self)
        self.router.notify = self.notify_admins
        from .community import Community
        self.community = Community(self)                 # wave 6 A: users, growth, social, admin notifications
        self.core.extras.append(lambda v: {"role": "admin"} if v.is_admin and features.on("role_ui_tint") else {})   # wave 6 B
        from .account import Account
        from .notifs import Notifs
        self.account = Account(self)                     # wave 6 D: profiles, prefs, export / import, delete, sessions
        self.notifs = Notifs(self)                       # wave 6 D: the notification center, support, FAQ, schedules
        from .groups_x import GroupsX
        self.groups = GroupsX(self)                      # wave 7 A: groups and scans
        from .admin_x import AdminX
        self.admin = AdminX(self)                        # wave 7 B: the admin panel
        from .sources import Sources
        self.sources = Sources(self)                     # 2.30.0 content_sources: groups for movies and music
        from .groups_v232 import Groups2
        self.g2 = Groups2(self)                          # 2.32.0: full scans, live, counters, search, joins, scan account
        self.core.extras.append(self.admin.extras)
        self.router.budget_check = self.admin.over_budget
        from .admin_more import AdminMore
        self.more = AdminMore(self)                      # wave 7 C + D: more admin tools, statistics
        from .ai_x import AIX
        self.aix = AIX(self)                             # wave 8 A: AI and smarts
        from .perf import Perf
        self.perf = Perf(self)                           # wave 8 B: performance and infrastructure
        from .tgbackup import TgBackup
        self.tgbackup = TgBackup(self)                   # 2.38.0: the backup goes to Telegram only, nothing kept here
        from .sec import Sec
        self.sec = Sec(self)                             # wave 8 C: security and privacy
        from .devtools import Dev, apply_logging, migrate
        self.dev = Dev(self)                             # wave 8 D: development tools
        from .adv import Adv
        self.adv = Adv(self)                             # wave 9: advanced extensions of the core
        from .adv_more import AdvMore
        self.advm = AdvMore(self)                        # wave 9 B: more of them
        from .adv_c import AdvC
        self.advc = AdvC(self)                           # wave 9 C: personal control, experiments, operations, developers
        from .adv_d import AdvD
        self.advd = AdvD(self)                           # wave 9 D: AI, A/B, rollouts, staging, canary, SDK
        from .apk_x import ApkX
        self.apkx = ApkX(self)                           # wave 10: the bot's own Android apps
        if features.on("schema_migrate"):
            try:
                done = migrate(self.db)
                if done:
                    log.info("migrations: %s", done)
            except Exception as e:  # noqa: BLE001
                log.warning("migrations: %s", e)
        apply_logging()
        self.db.on_query = self.perf.query_hook
        try:
            self.perf.tune_db()
        except Exception as e:  # noqa: BLE001
            log.warning("db tune: %s", e)
        try:
            self.tg.perf = self.perf
        except AttributeError:
            pass
        self.router.task_hook = self.aix.task_model
        self.core.policy.override_hook = self._override
        self.router.on_cooldown = lambda prov, secs, err: self._spawn(self.community.key_cooldown(prov, secs, err))
        from .requests_banner import RequestsBanner
        self.requests_banner = RequestsBanner(self)      # 2.40.4: every request in one banner
        self.movies.personal.on_request = lambda uid, q: self._spawn(
            self.requests_banner.post() if self.requests_banner.on() else self.community.on_request(uid, q))
        try:                                             # 2.30.0: waves 9 and 10 on by default (once, never over an admin's choice)
            from .newdefaults import apply as _new_defaults
            _new_defaults(self)
        except Exception as e:  # noqa: BLE001
            log.warning("new defaults: %s", e)

    # ------------------------------------------------------------ registry events (core_live_sync)
    def _spawn(self, coro) -> None:
        import asyncio
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:                   # no loop (tests, scripts): nothing to refresh live
            coro.close()
            return
        t = loop.create_task(coro)
        self._bg = getattr(self, "_bg", set())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)

    def _registry_changed(self, kind: str, keys: list[str]) -> None:
        """A switch, a layout or the policy changed: the bot's "/" menu is rebuilt (once, a moment later).
        The apps see the new features_rev on their next check (every 30 seconds, on focus and on navigation)."""
        try:
            self.movies._home_hit = None        # rows of the home screen follow the switches
        except AttributeError:
            pass
        if getattr(self, "_cmd_refresh_pending", False):
            return
        self._cmd_refresh_pending = True
        self._spawn(self._refresh_commands_soon())

    async def _refresh_commands_soon(self, delay: float = 2.0) -> None:
        import asyncio
        try:
            await asyncio.sleep(delay)
            self._cmd_refresh_pending = False
            await self.refresh_commands()
        except Exception:  # noqa: BLE001 - never break the change itself
            self._cmd_refresh_pending = False

    async def refresh_commands(self) -> None:
        from .polling import setup_commands
        if self.s.bot_token:
            await setup_commands(self.tg, self.s.admin_ids, self.s.apk_access == "users", core=self.core)

    def _seed_existing_on(self, db) -> None:
        """Once: what already worked before its switch existed stays on after the update (an admin's later choice is kept)."""
        reg = self.core.reg
        old_done = bool(db.meta_get("seed:existing_on:2.12", ""))      # (2.12 seeded its 9 music ideas in one go)
        todo = [k for k in sorted(features.EXISTING_ON) if not db.meta_get(f"seed:on:{k}", "")]
        keys = [k for k in todo if reg.has(k) and reg.state(k) == "off"
                and not (old_done and k in {"repeat_shuffle", "liked_songs", "recently_played", "artist_pages", "album_pages",
                                            "gapless_prefetch", "lock_screen_controls", "synced_lyrics", "mini_player"})]
        if keys:
            try:
                reg.set_many(keys, "on", 0, with_deps=True)
            except Exception as e:  # noqa: BLE001 - a missing dependency must not stop the start
                print("seed existing_on:", e)
        for k in todo:
            db.meta_set(f"seed:on:{k}", "1")

    def _feature_auto_off(self, key: str, error: str) -> None:
        name = self.core.reg.get(key)["name"] if self.core.reg.has(key) else key
        self._spawn(self.notify_admins(f"⚠️ התכונה \"{name}\" ({key}) קרסה 3 פעמים ברצף וכובתה אוטומטית.\n"
                                       f"השגיאה: {error[:300]}\nשאר הבוט ממשיך לעבוד. להפעלה מחדש: /feat {key} on"))

    async def music_follow_loop(self, every: float = 600) -> None:
        """follow_artist: every 10 minutes, new songs of followed artists are told to their followers."""
        import asyncio
        from . import features as _f
        while True:
            try:
                await asyncio.sleep(every)
                if not _f.on("follow_artist"):
                    continue
                for uid, text in self.music.x.new_for_followers()[:300]:
                    await self.notifs.send(uid, "songs", text)      # (quiet when muted; kept in the center)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass

    async def notify_admins(self, text: str, buttons=None) -> None:
        """Automatic changes (a retired model was replaced, a newer one was picked) are reported to every admin.
        quiet_hours / notify_digest_mode: messages without buttons wait and go out together."""
        adm = getattr(self, "admin", None)
        if adm and not buttons and not adm.notify_allowed(text):       # admin_notify_prefs
            return
        cm = getattr(self, "community", None)
        if cm and not buttons and cm.hold_admin(text):
            return
        for a in sorted(self.s.admin_ids):
            try:
                await self.tg.send_message(a, text, **({"reply_markup": {"inline_keyboard": buttons}} if buttons else {}))
            except Exception:  # noqa: BLE001 - a notification must never break the caller
                pass

    async def _governor_note(self, text: str) -> None:
        """tg_governor: a long wait of Telegram stops the account; the admins and 📣 hear about it."""
        await self.notify_admins(text)
        v = getattr(self, "vault", None)
        if v is not None and v.ready():
            await v.news(text)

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
        if uid in self.s.admin_ids:
            return True
        adm = getattr(self, "admin", None)               # roles (wave 7): a sub-admin is an admin too
        return bool(adm and adm.role(uid) == "sub_admin")

    def _override(self, uid: int, key: str):
        """per_feature_permission (an explicit permission for this user), then time_based_access (outside the hours: off)."""
        p = self.admin.perm(uid, key)
        if p is False:
            return False
        if self.more.window_closed(uid, key):
            return False
        if p is None:
            am = getattr(self, "advm", None)
            if am is not None:
                p = am.override(uid, key)                # adv_state_per_user: user > tag > role
        if p is None:
            ac = getattr(self, "advc", None)
            if ac is not None:
                p = ac.override(uid, key)                # adv_exp_early_access_codes, adv_exp_beta_group
        if p is None:
            ad = getattr(self, "advd", None)
            if ad is not None:
                p = ad.rollout_override(uid, key)        # adv_state_rollout: 5% -> 25% -> 100%
                if p is None:
                    p = ad.exp_override(uid, key)        # adv_exp_ab_tests: B = on
        return p

    def is_owner(self, uid: int) -> bool:
        return uid in self.s.admin_ids

    def is_allowed(self, uid: int) -> bool:
        adm = getattr(self, "admin", None)
        if adm and uid not in self.s.admin_ids and adm.is_blocked(uid):       # user_block
            return False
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
        ax = getattr(self, "aix", None)
        n = ax.context_len(uid) if ax else max(1, self.s.context_messages)          # ai_context_length (wave 8)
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
            (uid, uid, max(self.s.context_messages, 40) * 2), mark_dirty=False)

    async def chat(self, uid: int, text: str, on_delta=None) -> dict:
        """Returns {reply, provider, model, files, movies}. Raises AllProvidersFailed / RateLimited / AILimit.
        on_delta(text_so_far): the answer while it is written (ai_streaming_reply), when a provider can stream."""
        self.rate_limit(uid)
        ax = self.aix
        ax.check(uid)                                              # ai_rate_limit_user
        msgs = self.history(uid)
        # collapse to a valid alternating list ending with the new user message
        msgs.append({"role": "user", "content": text})
        system = ax.system(uid, text, SYSTEM_PROMPT)               # persona, safe mode, translation, the catalog, the guides
        prefer = self.model_pref(uid) or ax.role_model(uid)        # the user's pick, then the model for the role
        res = None
        if on_delta is not None and features.on("ai_streaming_reply"):
            try:
                res = await self.router.stream(msgs, system=system, prefer=prefer, on_delta=on_delta)
            except Exception as e:  # noqa: BLE001 - no streaming here: the normal way
                log.info("stream fallback: %s", e)
                res = None
        if res is None:
            res = await self.router.chat(msgs, system=system, prefer=prefer)
        ax.on_result(res)                                          # ai_fallback_notice
        m = SEARCH_CMD.match(res.text or "")
        if m:
            found = filelib.search(self.db, m.group(1), 10)
            movies = self.movies.search(m.group(1), 6)
            n = len(found) + len(movies)
            reply = (f"🔎 חיפשתי \"{m.group(1)}\" ומצאתי {n} תוצאות:" if n
                     else f"🔎 לא מצאתי קבצים או סרטים עבור \"{m.group(1)}\".")
            out = {"reply": reply, "files": found, "movies": movies}
        else:
            reply, cards = ax.post(uid, (res.text or "").strip())     # catalog_aware_ai + ai_ground_check, safe mode
            out = {"reply": reply, "files": [], "movies": cards}
        self._remember(uid, "user", text)
        self._remember(uid, "assistant", out["reply"])
        conversations.log(self.db, uid, "user", text)
        conversations.log(self.db, uid, "assistant", out["reply"], res.provider, res.model,
                          res.tokens_in + res.tokens_out, res.cost)
        out.update(provider=res.provider, model=res.model, ms=res.ms, tokens=res.tokens_in + res.tokens_out,
                   fallback=res.fallback)
        return out
