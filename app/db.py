import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS providers(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  type TEXT NOT NULL,                       -- openai | gemini | anthropic
  base_url TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL,
  priority INTEGER NOT NULL DEFAULT 100,    -- נמוך = קודם
  enabled INTEGER NOT NULL DEFAULT 1,
  tier TEXT NOT NULL DEFAULT 'balanced',    -- fast | balanced | strong
  price_in REAL NOT NULL DEFAULT 0,         -- USD למיליון טוקנים (0 = חינם)
  price_out REAL NOT NULL DEFAULT 0,
  daily_limit INTEGER NOT NULL DEFAULT 0,   -- טוקנים ליום (0 = בלי הגבלה)
  lat_ms REAL NOT NULL DEFAULT 0,           -- ממוצע מתגלגל של זמן תגובה
  fail_streak INTEGER NOT NULL DEFAULT 0,
  breaker_until REAL NOT NULL DEFAULT 0,
  vision INTEGER NOT NULL DEFAULT 0         -- 1 = המודל מקבל תמונות (נדרש לשליטה בטלפון)
);
CREATE TABLE IF NOT EXISTS usage_daily(
  day TEXT NOT NULL,
  provider_id INTEGER NOT NULL,
  calls INTEGER NOT NULL DEFAULT 0,
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  PRIMARY KEY(day, provider_id)
);
CREATE TABLE IF NOT EXISTS api_keys(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider_id INTEGER NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
  label TEXT NOT NULL DEFAULT '',
  key_enc TEXT NOT NULL,
  hint TEXT NOT NULL DEFAULT '',
  enabled INTEGER NOT NULL DEFAULT 1,
  cooldown_until REAL NOT NULL DEFAULT 0,
  uses INTEGER NOT NULL DEFAULT 0,
  fails INTEGER NOT NULL DEFAULT 0,
  last_used REAL NOT NULL DEFAULT 0,
  last_error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  file_unique_id TEXT UNIQUE,
  file_id TEXT NOT NULL,
  name TEXT NOT NULL,
  caption TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  mime TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,                       -- document | video | audio
  chat_id INTEGER NOT NULL,
  message_id INTEGER NOT NULL,
  added REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(
  name, caption, content='files', content_rowid='id', tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
  INSERT INTO files_fts(rowid, name, caption) VALUES (new.id, new.name, new.caption);
END;
CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
  INSERT INTO files_fts(files_fts, rowid, name, caption)
  VALUES('delete', old.id, old.name, old.caption);
END;
CREATE TABLE IF NOT EXISTS chat_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_hist ON chat_history(user_id, id);
CREATE TABLE IF NOT EXISTS otp(
  user_id INTEGER PRIMARY KEY,
  code TEXT NOT NULL,
  expires REAL NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS phone_sessions(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  goal TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'running',
  mode TEXT NOT NULL DEFAULT 'critical',
  device TEXT NOT NULL DEFAULT '',
  started REAL NOT NULL,
  ended REAL NOT NULL DEFAULT 0,
  summary TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS phone_log(          -- Audit trail: כל מה שקרה, בסדר כרונולוגי
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sid INTEGER NOT NULL,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,                          -- goal | observe | proposal | approved | rejected | action | result | anomaly | guidance | manual | stop | done | error
  text TEXT NOT NULL DEFAULT '',
  data TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_phonelog ON phone_log(sid, id);
CREATE TABLE IF NOT EXISTS phone_shots(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sid INTEGER NOT NULL,
  step INTEGER NOT NULL,
  ts REAL NOT NULL,
  jpg BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_log(          -- היסטוריית שיחות מלאה (בנפרד מחלון ההקשר ל-AI)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  role TEXT NOT NULL,                         -- user | assistant
  content TEXT NOT NULL,
  ts REAL NOT NULL,
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  tokens INTEGER NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_chatlog_user ON chat_log(user_id, id);
CREATE TABLE IF NOT EXISTS tg_groups(         -- קבוצות טלגרם שנשלפה להן היסטוריה
  chat_id INTEGER PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  last_id INTEGER NOT NULL DEFAULT 0,         -- ההודעה האחרונה ששמרנו (להמשך מדויק)
  total INTEGER NOT NULL DEFAULT 0,
  first_ts REAL NOT NULL DEFAULT 0,
  last_ts REAL NOT NULL DEFAULT 0,
  synced_at REAL NOT NULL DEFAULT 0,
  complete INTEGER NOT NULL DEFAULT 0         -- 1 = הסריקה מההתחלה עד הסוף הסתיימה
);
CREATE TABLE IF NOT EXISTS tg_messages(
  chat_id INTEGER NOT NULL,
  msg_id INTEGER NOT NULL,
  ts REAL NOT NULL,
  date TEXT NOT NULL,
  sender_id INTEGER,
  sender_name TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  reply_to INTEGER,
  kind TEXT NOT NULL DEFAULT 'text',
  PRIMARY KEY(chat_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_tgm_ts ON tg_messages(chat_id, ts);
CREATE TABLE IF NOT EXISTS src_keep(          -- 2.41.0: what is still read about a group file once its message row is gone
  chat_id INTEGER NOT NULL, msg_id INTEGER NOT NULL, cap TEXT NOT NULL DEFAULT '', w INTEGER NOT NULL DEFAULT 0,
  h INTEGER NOT NULL DEFAULT 0, doc INTEGER NOT NULL DEFAULT 0, grouped INTEGER NOT NULL DEFAULT 0,
  reply INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat_id, msg_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS adult_moved(       -- 2.41.0: adult titles that live only in the adult vault now
  movie_id INTEGER PRIMARY KEY, at REAL NOT NULL, msgs INTEGER NOT NULL DEFAULT 0, records INTEGER NOT NULL DEFAULT 0,
  tries INTEGER NOT NULL DEFAULT 0
);
-- 2.40.4: the full-text index of the scanned messages (tg_messages_fts) is gone with /groupsearch and the search box
-- inside a group: it was the biggest index on the disk and slowed every scan. Dropped in DB._migrate.
CREATE TABLE IF NOT EXISTS movies(           -- קטלוג הסרטים והסדרות (נבנה מהקבוצות ומהספרייה)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT UNIQUE NOT NULL,                  -- type:normalized-title[:year]
  type TEXT NOT NULL DEFAULT 'movie',        -- movie | series
  title TEXT NOT NULL,                       -- שם לתצוגה (עברית כשידוע)
  title_en TEXT NOT NULL DEFAULT '',
  orig_title TEXT NOT NULL DEFAULT '',       -- כמו שנקרא מהקובץ/הכיתוב
  year INTEGER NOT NULL DEFAULT 0,
  overview TEXT NOT NULL DEFAULT '',
  poster TEXT NOT NULL DEFAULT '',
  backdrop TEXT NOT NULL DEFAULT '',
  rating REAL NOT NULL DEFAULT 0,
  votes INTEGER NOT NULL DEFAULT 0,
  tmdb_id INTEGER NOT NULL DEFAULT 0,
  enriched INTEGER NOT NULL DEFAULT 0,       -- 0 עדיין לא, 1 נמצא ב-TMDB, 2 לא נמצא
  added REAL NOT NULL DEFAULT 0,             -- מתי הקובץ האחרון שלו פורסם
  n_sources INTEGER NOT NULL DEFAULT 0,
  quality TEXT NOT NULL DEFAULT '',
  hidden INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_movies_added ON movies(hidden, added);
CREATE TABLE IF NOT EXISTS movie_sources(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
  ref TEXT UNIQUE NOT NULL,                  -- g:chat:msg (קבוצה) | f:id (ספריית הבוט)
  src TEXT NOT NULL,                         -- grp | lib
  chat_id INTEGER NOT NULL DEFAULT 0,
  msg_id INTEGER NOT NULL DEFAULT 0,
  file_row INTEGER NOT NULL DEFAULT 0,       -- files.id: קבצי ספרייה, וגם קבצי קבוצה שכבר הועתקו לבוט
  name TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  duration INTEGER NOT NULL DEFAULT 0,
  quality TEXT NOT NULL DEFAULT '',
  season INTEGER NOT NULL DEFAULT 0,
  episode INTEGER NOT NULL DEFAULT 0,
  part INTEGER NOT NULL DEFAULT 0,
  ts REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ms_movie ON movie_sources(movie_id);
CREATE INDEX IF NOT EXISTS idx_ms_chat ON movie_sources(chat_id, movie_id);
CREATE TABLE IF NOT EXISTS movie_keys(        -- כל השמות שתחתם כותר מוכר (עברית, אנגלית, עם/בלי שנה)
  key TEXT PRIMARY KEY,
  movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS movie_genres(
  movie_id INTEGER NOT NULL REFERENCES movies(id) ON DELETE CASCADE,
  genre INTEGER NOT NULL,
  PRIMARY KEY(movie_id, genre)
);
CREATE INDEX IF NOT EXISTS idx_mg_genre ON movie_genres(genre, movie_id);
CREATE VIRTUAL TABLE IF NOT EXISTS movies_fts USING fts5(
  title, title_en, orig_title, content='movies', content_rowid='id', tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS movies_ai AFTER INSERT ON movies BEGIN
  INSERT INTO movies_fts(rowid, title, title_en, orig_title) VALUES (new.id, new.title, new.title_en, new.orig_title);
END;
CREATE TRIGGER IF NOT EXISTS movies_ad AFTER DELETE ON movies BEGIN
  INSERT INTO movies_fts(movies_fts, rowid, title, title_en, orig_title)
  VALUES('delete', old.id, old.title, old.title_en, old.orig_title);
END;
CREATE TRIGGER IF NOT EXISTS movies_au AFTER UPDATE OF title, title_en, orig_title ON movies BEGIN
  INSERT INTO movies_fts(movies_fts, rowid, title, title_en, orig_title)
  VALUES('delete', old.id, old.title, old.title_en, old.orig_title);
  INSERT INTO movies_fts(rowid, title, title_en, orig_title) VALUES (new.id, new.title, new.title_en, new.orig_title);
END;
CREATE TABLE IF NOT EXISTS versions(
  n INTEGER PRIMARY KEY,
  label TEXT NOT NULL,
  created REAL NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  files TEXT NOT NULL,                 -- JSON {plugin_name: source_code}
  parent INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'ai'    -- ai | user | fix
);
CREATE TABLE IF NOT EXISTS apk_apps(          -- מפעל ה-APK: אפליקציה = ריפו apk-<שם> בחשבון ה-GitHub של המשתמש
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,                  -- השם שמתחת לאייקון
  slug TEXT NOT NULL,                  -- הריפו: apk-<slug>
  repo TEXT NOT NULL,                  -- owner/apk-slug
  branch TEXT NOT NULL DEFAULT 'main',
  package TEXT NOT NULL,               -- com.owner.app - לא משתנה לעולם
  mode TEXT NOT NULL,                  -- url | web | ai | native
  url TEXT NOT NULL DEFAULT '',
  color TEXT NOT NULL DEFAULT '#334155',
  java TEXT NOT NULL DEFAULT '',
  version TEXT NOT NULL DEFAULT '',    -- הגרסה האחרונה שנבנתה בהצלחה
  build INTEGER NOT NULL DEFAULT 0,    -- versionCode האחרון שנוצל
  pending TEXT NOT NULL DEFAULT '',
  private INTEGER NOT NULL DEFAULT 1,
  keystore_enc TEXT NOT NULL DEFAULT '',  -- מפתח החתימה, מוצפן
  icon TEXT NOT NULL DEFAULT '',       -- אייקון קטן (PNG base64) למיני אפליקציה
  status TEXT NOT NULL DEFAULT 'new',  -- new | building | ok | failed
  last_error TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL,
  updated REAL NOT NULL,
  UNIQUE(user_id, repo)
);
CREATE TABLE IF NOT EXISTS apk_builds(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  app_id INTEGER NOT NULL REFERENCES apk_apps(id) ON DELETE CASCADE,
  version TEXT NOT NULL,
  code INTEGER NOT NULL,
  kind TEXT NOT NULL,                  -- create | ai | zip | url | icon | rebuild | fix | java
  note TEXT NOT NULL DEFAULT '',
  request_id TEXT NOT NULL,
  run_id INTEGER NOT NULL DEFAULT 0,
  run_url TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'queued',   -- queued | running | ok | failed
  error TEXT NOT NULL DEFAULT '',
  log_tail TEXT NOT NULL DEFAULT '',
  apk_url TEXT NOT NULL DEFAULT '',
  asset_id INTEGER NOT NULL DEFAULT 0,
  size INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL,
  finished REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_apk_builds_status ON apk_builds(status);
-- music: one row per song. The audio itself lives on Telegram (the bot's storage channel), never on the server.
-- Several rows can point to the same Telegram file (the same song found twice): it is uploaded only once.
CREATE TABLE IF NOT EXISTS music_tracks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  deezer_id INTEGER,
  yt_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  artist TEXT NOT NULL DEFAULT '',
  album TEXT NOT NULL DEFAULT '',
  duration INTEGER NOT NULL DEFAULT 0,
  cover TEXT NOT NULL DEFAULT '',
  key TEXT NOT NULL DEFAULT '',             -- normalized "artist|title", finds the same song from another source
  status TEXT NOT NULL DEFAULT 'new',       -- new | fetching | ready | failed
  error TEXT NOT NULL DEFAULT '',
  file_id TEXT NOT NULL DEFAULT '',
  file_unique_id TEXT NOT NULL DEFAULT '',
  chat_id INTEGER NOT NULL DEFAULT 0,
  message_id INTEGER NOT NULL DEFAULT 0,
  size INTEGER NOT NULL DEFAULT 0,
  mime TEXT NOT NULL DEFAULT '',
  ext TEXT NOT NULL DEFAULT '',
  plays INTEGER NOT NULL DEFAULT 0,
  added REAL NOT NULL,
  ready_at REAL NOT NULL DEFAULT 0,
  src TEXT NOT NULL DEFAULT ''              -- '' (catalog / YouTube) | store (the storage channel) | grp:<chat>:<msg>
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_music_deezer ON music_tracks(deezer_id);
CREATE INDEX IF NOT EXISTS idx_music_key ON music_tracks(key);
CREATE INDEX IF NOT EXISTS idx_music_yt ON music_tracks(yt_id);
CREATE INDEX IF NOT EXISTS idx_music_status ON music_tracks(status);
CREATE TABLE IF NOT EXISTS music_likes(
  user_id INTEGER NOT NULL,
  track_id INTEGER NOT NULL REFERENCES music_tracks(id) ON DELETE CASCADE,
  added REAL NOT NULL,
  PRIMARY KEY(user_id, track_id)
);
CREATE TABLE IF NOT EXISTS music_recent(
  user_id INTEGER NOT NULL,
  track_id INTEGER NOT NULL REFERENCES music_tracks(id) ON DELETE CASCADE,
  at REAL NOT NULL,
  PRIMARY KEY(user_id, track_id)
);
CREATE TABLE IF NOT EXISTS music_downloads(
  user_id INTEGER NOT NULL,
  track_id INTEGER NOT NULL REFERENCES music_tracks(id) ON DELETE CASCADE,
  fmt TEXT NOT NULL,
  at REAL NOT NULL,
  PRIMARY KEY(user_id, track_id, fmt)
);
CREATE TABLE IF NOT EXISTS music_usage(
  user_id INTEGER NOT NULL,
  day TEXT NOT NULL,
  fetches INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(user_id, day)
);
CREATE TABLE IF NOT EXISTS music_playlists(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL,
  name TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',          -- deezer | spotify | '' (made here)
  source_id TEXT NOT NULL DEFAULT '',
  cover TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS music_playlist_items(
  playlist_id INTEGER NOT NULL REFERENCES music_playlists(id) ON DELETE CASCADE,
  pos INTEGER NOT NULL,
  track_id INTEGER NOT NULL REFERENCES music_tracks(id) ON DELETE CASCADE,
  PRIMARY KEY(playlist_id, pos)
);
CREATE TABLE IF NOT EXISTS music_lyrics(
  track_id INTEGER PRIMARY KEY REFERENCES music_tracks(id) ON DELETE CASCADE,
  status TEXT NOT NULL,                     -- synced | plain | instrumental | none
  synced TEXT NOT NULL DEFAULT '[]',        -- [{"t": seconds, "text": line}]
  plain TEXT NOT NULL DEFAULT '',
  fetched REAL NOT NULL
);
-- downloads from links: the same link in the same quality is sent again from Telegram, not downloaded again
CREATE TABLE IF NOT EXISTS dl_cache(
  key TEXT PRIMARY KEY,                     -- yt:<id>:v720 | url:<sha1>:a-mp3-192 ...
  kind TEXT NOT NULL,                       -- video | audio | document
  file_id TEXT NOT NULL,
  file_unique_id TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0,
  added REAL NOT NULL
);
-- signing in to the movies / music pages outside Telegram (the Android app): approved with one tap in the bot
CREATE TABLE IF NOT EXISTS app_logins(
  code TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'pending',   -- pending | ok | denied | used
  created REAL NOT NULL
);
-- the bot's own messages in private chats (for "🧹 ניקוי הצ'אט"): files and results are kept, screens are not
CREATE TABLE IF NOT EXISTS bot_msgs(
  chat_id INTEGER NOT NULL,
  msg_id INTEGER NOT NULL,
  ts REAL NOT NULL,
  kind TEXT NOT NULL DEFAULT 'msg',         -- msg | screen | card | file | ai
  keep INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(chat_id, msg_id)
);
CREATE INDEX IF NOT EXISTS idx_bot_msgs_ts ON bot_msgs(ts);
-- cards that were refreshing when the bot stopped: marked as stopped on the next start
CREATE TABLE IF NOT EXISTS live_cards(
  chat_id INTEGER NOT NULL,
  msg_id INTEGER NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  started REAL NOT NULL,
  PRIMARY KEY(chat_id, msg_id)
);
"""


def _sql_functions(conn) -> None:
    """Defaults for the SQL functions of restrict (everything visible) until the hub binds the real ones."""
    conn.create_function("rvis", 1, lambda _mid: 1)
    conn.create_function("gvis", 1, lambda _gid: 1)


PRAGMAS = ("PRAGMA synchronous=NORMAL", "PRAGMA cache_size=-65536", "PRAGMA temp_store=MEMORY",
           "PRAGMA mmap_size=268435456", "PRAGMA busy_timeout=10000",
           "PRAGMA journal_size_limit=67108864")      # 2.40.4: the WAL file is cut back to 64MB after each checkpoint


class DB:
    """Tiny thread-safe sqlite wrapper (single connection, WAL)."""

    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        _sql_functions(self.conn)                 # 2.31.0 restrict: rvis() / gvis() exist on every connection
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
            for pragma in PRAGMAS:                # 2.39.0 (b.6): WAL + NORMAL = no fsync per commit, a big page cache
                try:
                    self.conn.execute(pragma)
                except sqlite3.DatabaseError:
                    pass
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.dirty = False

    def _migrate(self) -> None:
        """Older databases (already running on Railway / Termux) get the new columns added in place."""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(providers)")}
        for col, ddl in (("tier", "TEXT NOT NULL DEFAULT 'balanced'"), ("price_in", "REAL NOT NULL DEFAULT 0"),
                         ("price_out", "REAL NOT NULL DEFAULT 0"), ("daily_limit", "INTEGER NOT NULL DEFAULT 0"),
                         ("lat_ms", "REAL NOT NULL DEFAULT 0"), ("fail_streak", "INTEGER NOT NULL DEFAULT 0"),
                         ("breaker_until", "REAL NOT NULL DEFAULT 0"), ("vision", "INTEGER NOT NULL DEFAULT 0")):
            if col not in have:
                self.conn.execute(f"ALTER TABLE providers ADD COLUMN {col} {ddl}")
                if col == "vision":   # providers that already exist: the well-known multimodal ones
                    self.conn.execute("UPDATE providers SET vision=1 WHERE type IN ('gemini','anthropic') OR name='openai'")
        # file details of group messages (name, size, type, length) - needed by the movie catalog
        for ddl in ("DROP TRIGGER IF EXISTS tgm_ai", "DROP TRIGGER IF EXISTS tgm_ad", "DROP TABLE IF EXISTS tg_messages_fts"):
            self.conn.execute(ddl)                     # 2.40.4: no full-text index on the scanned messages any more
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(tg_messages)")}
        for col, ddl in (("file_name", "TEXT NOT NULL DEFAULT ''"), ("size", "INTEGER NOT NULL DEFAULT 0"),
                         ("mime", "TEXT NOT NULL DEFAULT ''"), ("duration", "INTEGER NOT NULL DEFAULT 0"),
                         # 2.32.0: the file's own id (duplicates), albums, the video's size
                         ("doc_id", "INTEGER NOT NULL DEFAULT 0"), ("grouped_id", "INTEGER NOT NULL DEFAULT 0"),
                         ("width", "INTEGER NOT NULL DEFAULT 0"), ("height", "INTEGER NOT NULL DEFAULT 0")):
            if col not in have:
                self.conn.execute(f"ALTER TABLE tg_messages ADD COLUMN {col} {ddl}")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_tgm_doc ON tg_messages(doc_id)")
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(music_tracks)")}
        if "src" not in have:                      # 2.5.0: songs from the storage channel and from music groups
            self.conn.execute("ALTER TABLE music_tracks ADD COLUMN src TEXT NOT NULL DEFAULT ''")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_music_src ON music_tracks(src)")
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(apk_apps)")}
        if "icon" not in have:                     # 2.1.0 databases
            self.conn.execute("ALTER TABLE apk_apps ADD COLUMN icon TEXT NOT NULL DEFAULT ''")
        self.conn.commit()

    on_query = None            # fn(sql, seconds) - slow_query_log (wave 8)
    on_reader = None           # fn(conn) - a new reader connection (2.31.0: the restrict functions)

    read_split = False         # bug_thread_lock (wave 8): reads on their own connection per thread (WAL), not behind the write lock

    def _reader(self):
        local = self.__dict__.setdefault("_local", threading.local())
        c = getattr(local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False, timeout=10)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA query_only=ON")
            for pragma in PRAGMAS[1:]:
                try:
                    c.execute(pragma)
                except sqlite3.DatabaseError:
                    pass
            _sql_functions(c)
            if self.on_reader is not None:
                self.on_reader(c)
            local.conn = c
        return c

    def q(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        t0 = time.perf_counter()
        if self.read_split and self.path != ":memory:" and not self._lock._is_owned() and sql.lstrip()[:6].upper() == "SELECT":
            try:
                rows = self._reader().execute(sql, args).fetchall()
                if self.on_query is not None:
                    self.on_query(sql, time.perf_counter() - t0)
                return rows
            except sqlite3.OperationalError:
                pass                                       # (a table made a moment ago on the main connection) -> the old way
        with self._lock:
            rows = self.conn.execute(sql, args).fetchall()
        if self.on_query is not None:
            self.on_query(sql, time.perf_counter() - t0)
        return rows

    def one(self, sql: str, args: tuple = ()):
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def q_side(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        """2.38.1: a long read (counting a big catalog) on its own connection, never behind the lock that every other
        query of the bot waits for (WAL: it sees what was committed). An in-memory database: the usual way."""
        if self.path != ":memory:" and not self._lock._is_owned():
            try:
                t0 = time.perf_counter()
                rows = self._reader().execute(sql, args).fetchall()
                if self.on_query is not None:
                    self.on_query(sql, time.perf_counter() - t0)
                return rows
            except sqlite3.OperationalError:
                pass
        return self.q(sql, args)

    def batch(self):
        """2.39.0: many writes in ONE transaction (x() inside does not commit; the end of the block does)."""
        import contextlib

        @contextlib.contextmanager
        def cm():
            with self._lock:
                depth = getattr(self, "_batch", 0)
                self._batch = depth + 1
                try:
                    yield self
                    if depth == 0:
                        self.conn.commit()
                except BaseException:
                    if depth == 0:
                        self.conn.rollback()
                    raise
                finally:
                    self._batch = depth
        return cm()

    def analyze(self) -> None:
        """After a big build: fresh statistics for the query planner."""
        with self._lock:
            try:
                self.conn.execute("ANALYZE")
                self.conn.commit()
            except sqlite3.DatabaseError:
                pass

    def x(self, sql: str, args: tuple = (), mark_dirty: bool = True) -> int:
        t0 = time.perf_counter()
        with self._lock:
            cur = self.conn.execute(sql, args)
            if not getattr(self, "_batch", 0):
                self.conn.commit()
            if mark_dirty:
                self.dirty = True
            rid = cur.lastrowid
        if self.on_query is not None:
            self.on_query(sql, time.perf_counter() - t0)
        return rid

    def meta_get(self, k: str, default: str = "") -> str:
        r = self.one("SELECT v FROM meta WHERE k=?", (k,))
        return r["v"] if r else default

    VOLATILE = ("seed", "perf:", "dlcount:", "last_backup", "backup:", "tgbackup:", "aix:", "groups:new_check", "purge:", "links:state", "snooze:",
                "movies_rowid", "movies_file", "demo:", "sec:dup_warned", "store_health", "translit", "catalog_updating", "mvstats:")

    def meta_set(self, k: str, v: str):
        # bug_dirty_meta: a changed setting (switches, branding, keys…) marks the database for the next backup;
        # counters and cursors that change all the time do not
        self.x(
            "INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (k, v),
            mark_dirty=not k.startswith(self.VOLATILE),
        )

    def maintain(self, today: str) -> str:
        """Weekly: integrity check, drop yesterday's download counters, VACUUM. Returns the integrity result."""
        with self._lock:
            res = self.conn.execute("PRAGMA integrity_check").fetchone()[0]
            self.conn.execute("DELETE FROM meta WHERE k LIKE 'dlcount:%' AND k NOT LIKE ?", (f"dlcount:%:{today}",))
            self.conn.commit()
            self.conn.execute("VACUUM")
        return res

    def snapshot(self, dest: str):
        with self._lock:
            out = sqlite3.connect(dest)
            self.conn.backup(out)
            out.close()

    def _copy_table(self, table: str) -> None:
        mine = [r["name"] for r in self.conn.execute(f"PRAGMA main.table_info({table})")]
        theirs = {r["name"] for r in self.conn.execute(f"PRAGMA bk.table_info({table})")}
        cols = ", ".join(c for c in mine if c in theirs)
        self.conn.execute(f"INSERT INTO main.{table}({cols}) SELECT {cols} FROM bk.{table}")

    def restore_from(self, backup_path: str) -> dict:
        """Merge providers/keys/files from a backup file into the live DB (replaces them). A .gz backup works too."""
        import sqlite3 as _s
        with open(backup_path, "rb") as f:
            head = f.read(2)
        if head == b"\x1f\x8b":                         # backup_compress (wave 8)
            import gzip
            import shutil as _sh
            plain = backup_path + ".plain"
            with gzip.open(backup_path, "rb") as src, open(plain, "wb") as dst:
                _sh.copyfileobj(src, dst)
            try:
                return self.restore_from(plain)
            finally:
                try:
                    import os as _os
                    _os.remove(plain)
                except OSError:
                    pass
        probe = _s.connect(backup_path)
        try:
            names = {r[0] for r in probe.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            probe.close()
        if not {"providers", "api_keys", "files"} <= names:
            raise ValueError("not a valid backup file")
        with self._lock:
            self.conn.execute("ATTACH DATABASE ? AS bk", (backup_path,))
            try:
                self.conn.execute("DELETE FROM api_keys")
                self.conn.execute("DELETE FROM providers")
                self.conn.execute("DELETE FROM files")
                self._copy_table("providers")
                self._copy_table("api_keys")
                self._copy_table("files")
                if "versions" in names:
                    self.conn.execute("DELETE FROM versions")
                    self._copy_table("versions")
                    self.conn.execute("INSERT OR REPLACE INTO meta SELECT * FROM bk.meta WHERE k='active_version'")
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
            finally:
                self.conn.execute("DETACH DATABASE bk")
        self.dirty = False
        return {
            "providers": self.one("SELECT COUNT(*) c FROM providers")["c"],
            "keys": self.one("SELECT COUNT(*) c FROM api_keys")["c"],
            "files": self.one("SELECT COUNT(*) c FROM files")["c"],
        }

    @staticmethod
    def now() -> float:
        return time.time()
