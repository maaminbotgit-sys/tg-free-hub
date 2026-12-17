"""Wave 8, part A (2.20.0): AI and smarts. Every idea is behind its own switch.

The assistant:  catalog_aware_ai, ai_ground_check, ai_persona, ai_context_length, ai_clear_memory, ai_safe_mode, ai_translate_msg,
                ai_help_bot, ai_intent, ai_rate_limit_user, ai_model_per_role, ai_task_router, ai_fallback_notice, ai_cost_estimate,
                ai_streaming_reply, ai_chat_export, ai_prompt_library, ai_group_mode, voice_command, ai_image_understand
Titles:         ai_summarize_title, ai_spoiler_free, ai_explain_ending, ai_glossary, ai_quick_review, ai_compare_titles,
                ai_translate_overview, ai_short_desc, ai_mood_tags, ai_kids_classify, ai_name_fixer, ai_genre_fixer
Finding:        personal_recs, smart_search_tmdb, ai_chat_search, ai_search_fallback, ai_trivia
Music:          ai_song_fixer, ai_playlist_cover
Messages:       weekly_digest, ai_user_weekly, ai_daily_tip
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import random
import re
import time
from datetime import datetime

from . import features

on = features.on
log = logging.getLogger("hub.aix")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SCHEMA = """
CREATE TABLE IF NOT EXISTS ai_prefs(user_id INTEGER PRIMARY KEY, persona TEXT NOT NULL DEFAULT '', ctx INTEGER NOT NULL DEFAULT 0,
  safe INTEGER NOT NULL DEFAULT -1);
CREATE TABLE IF NOT EXISTS ai_cache(kind TEXT NOT NULL, ref TEXT NOT NULL, text TEXT NOT NULL, ts REAL NOT NULL, PRIMARY KEY(kind, ref));
CREATE TABLE IF NOT EXISTS ai_prompts(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, name TEXT NOT NULL, text TEXT NOT NULL,
  ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ai_suggest(id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, ref INTEGER NOT NULL, value TEXT NOT NULL,
  old TEXT NOT NULL DEFAULT '', conf REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'new', ts REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_suggest ON ai_suggest(kind, ref);
CREATE TABLE IF NOT EXISTS mood_tags(kind TEXT NOT NULL, ref INTEGER NOT NULL, tag TEXT NOT NULL, PRIMARY KEY(kind, ref, tag));
CREATE TABLE IF NOT EXISTS ai_optin(user_id INTEGER NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(user_id, kind));
CREATE TABLE IF NOT EXISTS trivia(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, question TEXT NOT NULL, options TEXT NOT NULL,
  answer INTEGER NOT NULL, movie_id INTEGER NOT NULL DEFAULT 0, answered INTEGER NOT NULL DEFAULT -1, ts REAL NOT NULL);
"""

PERSONAS = {"": ("⚖️ רגיל", ""),
            "formal": ("🎩 רשמי", "Answer in a polite, formal register."),
            "friendly": ("😊 חברי", "Answer warmly and casually, like a friend. A light emoji now and then is fine."),
            "short": ("✂️ קצר", "Answer as briefly as possible: one or two sentences, no lists unless asked.")}
MOODS = {"calm": "😌 רגוע", "tense": "😬 מותח", "happy": "😄 שמח", "sad": "😢 עצוב", "romantic": "💕 רומנטי", "dark": "🌑 אפל",
         "inspiring": "✨ מעורר השראה", "funny": "😂 מצחיק", "energetic": "⚡ אנרגטי"}
TIPS = ["כתבו שם של סרט בצ'אט עם הבוט והוא ימצא אותו בספרייה.", "שלחו קישור מיוטיוב ותקבלו את הסרטון או השיר כקובץ.",
        "באפליקציית הסרטים אפשר לסמן ❤️ ולשמור לרשימה שלכם.", "לחיצה ארוכה על הכותרת בדפים פותחת משוב מהיר למנהל.",
        "בנגן המוזיקה יש טיימר שינה, ואפשר לשמור שירים לפלייליסט.", "שלחו לבוט תמונה של פוסטר והוא ינסה לזהות את הסרט.",
        "‏/history מראה את מה שקיבלתם לאחרונה, ואפשר לשלוח שוב בלחיצה.", "אפשר לבחור מודל AI אחר בלחיצה על 🧠 בצ'אט."]
SAFE_RX = re.compile(r"\b(fuck|shit|porn|xxx|sex)\w*|זיון|כוס\s*אמ|פורנו|סקס", re.I)
REC_RX = re.compile(r"תמליץ|המלצ|מה (?:לראות|כדאי)|משהו (?:טוב|לראות)|recommend|suggest|what (?:should|to) watch|בא לי (?:סרט|סדרה)|תציע", re.I)
HELP_RX = re.compile(r"(?:איך|מה|איפה|למה|אפשר).{0,40}(?:בוט|אפליקצי|ה?תכונ|הורד|פלייליסט|רשימה|מנוי|התראות|פרופיל|לחפש)|how (?:do|can) i", re.I)
TRANSLATE_RX = re.compile(r"^\s*(?:תרגם|תתרגם|translate)\b", re.I)
NEXT_EP_RX = re.compile(r"(?:תן|תשלח|שלח|תביא)\s+(?:לי\s+)?(?:את\s+)?ה?פרק\s+ה?(?:בא|הבא|הקודם|האחרון)\s+(?:של|ב)\s*(.+)", re.I)
SONG_RX = re.compile(r"^\s*(?:תשמיע|תנגן|נגן|שיר)\s+(?:לי\s+)?(?:את\s+)?(.+)", re.I)
GENRES_HE = {"action": 28, "comedy": 35, "thriller": 53, "drama": 18, "horror": 27, "scifi": 878, "animation": 16, "family": 10751,
             "crime": 80, "adventure": 12, "fantasy": 14, "romance": 10749, "mystery": 9648, "documentary": 99, "war": 10752,
             "history": 36, "music": 10402, "western": 37}


class AILimit(Exception):
    pass


def jparse(text: str):
    """The first JSON object / array in a model's answer (models like to wrap it in ```json)."""
    if not text:
        return None
    m = re.search(r"(\{.*\}|\[.*\])", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


class AIX:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.db
        with self.db._lock:
            c = self.db.conn
            c.executescript(SCHEMA)
            have = {r["name"] for r in c.execute("PRAGMA table_info(movies)")}
            for col in ("overview_he", "tagline_ai"):
                if have and col not in have:
                    c.execute(f"ALTER TABLE movies ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            c.commit()
        self._fb: dict[str, float] = {}
        self._docs: list[tuple[str, str]] | None = None

    # ================================================================ helpers
    def _has(self, t: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM sqlite_master WHERE name=?", (t,)))

    def cached(self, kind: str, ref) -> str | None:
        r = self.db.one("SELECT text FROM ai_cache WHERE kind=? AND ref=?", (kind, str(ref)))
        return r["text"] if r else None

    def put(self, kind: str, ref, text: str) -> str:
        self.db.x("INSERT OR REPLACE INTO ai_cache(kind,ref,text,ts) VALUES(?,?,?,?)", (kind, str(ref), text, time.time()), mark_dirty=False)
        return text

    async def ask(self, prompt: str, system: str = "", max_tokens: int = 400, task: str = "simple", timeout: float = 30) -> str:
        res = await self.hub.router.chat([{"role": "user", "content": prompt}], system=system, max_tokens=max_tokens, task=task, timeout=timeout)
        self.on_result(res)
        return (res.text or "").strip()

    def movie(self, mid: int) -> dict:
        r = self.db.one("SELECT * FROM movies WHERE id=?", (mid,))
        if not r:
            raise ValueError("הכותר לא נמצא")
        return dict(r)

    def genres_of(self, mid: int) -> list[str]:
        from .movies import genres as G
        return [G.name(r["genre"]) for r in self.db.q("SELECT genre FROM movie_genres WHERE movie_id=?", (mid,)) if G.name(r["genre"])]

    def card(self, mid: int) -> dict | None:
        r = self.db.one("SELECT id, title, year, type, poster, rating, quality FROM movies WHERE id=? AND hidden=0 AND rvis(id)", (mid,))
        return dict(r, genres=self.genres_of(mid)) if r else None

    # ================================================================ prefs: ai_persona, ai_context_length, ai_safe_mode
    def prefs(self, uid: int) -> dict:
        r = self.db.one("SELECT * FROM ai_prefs WHERE user_id=?", (uid,))
        p = {"persona": r["persona"] if r else "", "ctx": r["ctx"] if r else 0, "safe": r["safe"] if r else -1}
        out = {}
        if on("ai_persona"):
            out["persona"] = p["persona"]
            out["personas"] = {k: v[0] for k, v in PERSONAS.items()}
        if on("ai_context_length"):
            out["ctx"] = p["ctx"] or self.hub.s.context_messages
            out["ctx_max"] = 40
        if on("ai_safe_mode"):
            out["safe"] = self.safe_for(uid)
        if on("ai_rate_limit_user") and not self.hub.is_admin(uid):
            out["left_today"] = self.left_today(uid)
        return out

    def set_prefs(self, uid: int, persona: str | None = None, ctx: int | None = None, safe: bool | None = None) -> dict:
        self.db.x("INSERT OR IGNORE INTO ai_prefs(user_id) VALUES(?)", (uid,))
        if persona is not None:
            if not on("ai_persona") or persona not in PERSONAS:
                raise ValueError("סגנון לא מוכר")
            self.db.x("UPDATE ai_prefs SET persona=? WHERE user_id=?", (persona, uid))
        if ctx is not None:
            if not on("ai_context_length"):
                raise ValueError("התכונה כבויה כרגע")
            self.db.x("UPDATE ai_prefs SET ctx=? WHERE user_id=?", (max(2, min(40, int(ctx))), uid))
        if safe is not None:
            if not on("ai_safe_mode"):
                raise ValueError("התכונה כבויה כרגע")
            self.db.x("UPDATE ai_prefs SET safe=? WHERE user_id=?", (1 if safe else 0, uid))
        return self.prefs(uid)

    def context_len(self, uid: int) -> int:
        if on("ai_context_length"):
            r = self.db.one("SELECT ctx FROM ai_prefs WHERE user_id=?", (uid,))
            if r and r["ctx"]:
                return r["ctx"]
        return max(1, self.hub.s.context_messages)

    def safe_for(self, uid: int) -> bool:
        if not on("ai_safe_mode"):
            return False
        try:
            if self.hub.movies.personal.kids_max_age(uid) is not None:        # a kids profile: always safe
                return True
        except Exception:  # noqa: BLE001
            pass
        r = self.db.one("SELECT safe FROM ai_prefs WHERE user_id=?", (uid,))
        return bool(r and r["safe"] == 1)

    def safe_text(self, text: str) -> str:
        return SAFE_RX.sub("***", text)

    # ================================================================ ai_rate_limit_user
    def used_today(self, uid: int) -> int:
        from .community import now_il
        d = now_il().replace(hour=0, minute=0, second=0, microsecond=0)
        return self.db.one("SELECT COUNT(*) c FROM chat_log WHERE user_id=? AND role='user' AND ts>=?", (uid, d.timestamp()))["c"]

    def limit(self) -> int:
        try:
            return max(1, int(features.cfg("ai_rate_limit_user", "per_day", 30) or 30))
        except (TypeError, ValueError):
            return 30

    def left_today(self, uid: int) -> int:
        return max(0, self.limit() - self.used_today(uid))

    def check(self, uid: int) -> None:
        if on("ai_rate_limit_user") and not self.hub.is_admin(uid) and self.left_today(uid) <= 0:
            raise AILimit(f"🧠 הגעת למכסת השאלות לעוזר להיום ({self.limit()}). המכסה מתחדשת בחצות.")

    # ================================================================ the system prompt
    def system(self, uid: int, text: str, base: str) -> str:
        parts = [base]
        if on("ai_persona"):
            r = self.db.one("SELECT persona FROM ai_prefs WHERE user_id=?", (uid,))
            if r and r["persona"] in PERSONAS and PERSONAS[r["persona"]][1]:
                parts.append(PERSONAS[r["persona"]][1])
        if on("ai_translate_msg"):
            parts.append("If the user asks to translate a text (תרגם / translate), reply with the translation only. "
                         "From Hebrew translate to English, from any other language to Hebrew, unless the user names a language.")
        if self.safe_for(uid):
            parts.append("Safe mode: the user may be a child. Keep every answer suitable for all ages; refuse sexual, violent or "
                         "otherwise adult content politely, and never recommend adult titles.")
        if on("catalog_aware_ai") and REC_RX.search(text or ""):
            ctx = self.catalog_context(uid, text)
            if ctx:
                parts.append(ctx)
        if on("ai_help_bot") and HELP_RX.search(text or ""):
            h = self.help_context(text)
            if h:
                parts.append("Facts about this bot (answer usage questions only from these, in Hebrew):\n" + h)
        return "\n\n".join(p for p in parts if p)

    def catalog_context(self, uid: int, text: str) -> str:
        """catalog_aware_ai: the titles we really have, for the model to recommend from."""
        from .movies import genres as G
        gids = G.from_text(text or "")
        kids = None
        try:
            kids = self.hub.movies.personal.kids_max_age(uid)
        except Exception:  # noqa: BLE001
            pass
        where, args = ["m.hidden=0 AND rvis(m.id)"], []
        if gids:
            where.append(f"m.id IN (SELECT movie_id FROM movie_genres WHERE genre IN ({','.join('?' * len(gids))}))")
            args += gids
        if "סדר" in (text or "") or "series" in (text or "").lower():
            where.append("m.type='series'")
        elif "סרט" in (text or "") or "movie" in (text or "").lower():
            where.append("m.type='movie'")
        if kids is not None:
            where.append("m.age BETWEEN 0 AND ?")
            args.append(kids)
        seen = {r["movie_id"] for r in self.db.q("SELECT DISTINCT movie_id FROM sent_log WHERE user_id=?", (uid,))} if self._has("sent_log") else set()
        rows = [r for r in self.db.q(f"SELECT m.id, m.title, m.year, m.type, m.rating FROM movies m WHERE {' AND '.join(where)} "
                                     "ORDER BY m.rating DESC, m.added DESC LIMIT 80", tuple(args)) if r["id"] not in seen][:40]
        if not rows:
            return ""
        lines = "\n".join(f"{r['id']}: {r['title']} ({r['year'] or '?'}, {'סדרה' if r['type'] == 'series' else 'סרט'}, {r['rating'] or '-'})" for r in rows)
        return ("When the user asks for a recommendation, recommend ONLY from this list of titles that exist in the library "
                "(id: title). Write a short friendly answer, and end it with one line exactly like: [[movies: id, id, id]] "
                "(up to 6 ids from the list).\n" + lines)

    def post(self, uid: int, text: str) -> tuple[str, list[dict]]:
        """[[movies: ...]] -> title cards (ai_ground_check: only ids that exist and are visible)."""
        cards: list[dict] = []
        m = re.search(r"\[\[\s*movies?\s*:\s*([^\]]*)\]\]", text or "", re.I)
        if m:
            ids = [int(x) for x in re.findall(r"\d+", m.group(1))][:8]
            cards = [c for c in (self.card(i) for i in ids) if c]          # only ids that exist and are visible
            text = (text[:m.start()] + text[m.end():]).strip()
            if on("ai_ground_check"):
                # list lines that name something we do not have are dropped (the model may still "remember" other titles)
                names = [c["title"].lower() for c in cards]
                keep = []
                for line in text.splitlines():
                    item = re.match(r"^\s*(?:[-•*]|\d+[.)])\s+", line)
                    if item and not any(n and n in line.lower() for n in names):
                        continue
                    keep.append(line)
                text = "\n".join(keep).strip()
                if not cards:
                    text = (text + "\n\n" if text else "") + "(לא מצאתי בספרייה כותרים שמתאימים בדיוק)"
        if self.safe_for(uid):
            text = self.safe_text(text)
        return text or "…", cards

    # ================================================================ models: ai_model_per_role, ai_task_router, ai_fallback_notice
    def role_model(self, uid: int):
        if not on("ai_model_per_role"):
            return None
        key = "ai_model:admin" if self.hub.is_admin(uid) else "ai_model:user"
        v = self.db.meta_get(key, "")
        if not v or ":" not in v:
            return None
        pid, model = v.split(":", 1)
        return (int(pid), model) if pid.isdigit() else None

    def set_role_model(self, role: str, pid: int | None, model: str = "") -> None:
        if role not in ("admin", "user"):
            raise ValueError("תפקיד לא מוכר")
        if pid and not self.db.one("SELECT 1 FROM providers WHERE id=?", (pid,)):
            raise ValueError("הספק לא נמצא")
        self.db.meta_set(f"ai_model:{role}", f"{pid}:{model}" if pid else "")

    TASKS = {"simple": "שאלות פשוטות", "complex": "שאלות מורכבות / קוד", "vision": "תמונות", "fast": "משימות רקע קצרות"}

    def task_model(self, task: str):
        if not on("ai_task_router"):
            return None
        try:
            m = json.loads(self.db.meta_get("ai_task_models", "") or "{}")
        except ValueError:
            return None
        v = m.get(task)
        if not v or ":" not in v:
            return None
        pid, model = v.split(":", 1)
        return (int(pid), model) if pid.isdigit() else None

    def set_task_model(self, task: str, pid: int | None, model: str = "") -> dict:
        if task not in self.TASKS:
            raise ValueError("משימה לא מוכרת")
        try:
            m = json.loads(self.db.meta_get("ai_task_models", "") or "{}")
        except ValueError:
            m = {}
        if pid:
            m[task] = f"{pid}:{model}"
        else:
            m.pop(task, None)
        self.db.meta_set("ai_task_models", json.dumps(m))
        return m

    def on_result(self, res) -> None:
        """ai_fallback_notice: a model that failed and another one answered -> one message to the admins (once an hour per model)."""
        if not on("ai_fallback_notice") or not res:
            return
        failed = [a for a in (getattr(res, "attempts", None) or []) if a.get("status") or a.get("key")]
        if not failed:
            return
        names = sorted({a.get("provider", "?") for a in failed})
        key = ",".join(names)
        if time.time() - self._fb.get(key, 0) < 3600:
            return
        self._fb[key] = time.time()
        why = "; ".join(f"{a.get('provider')}: {str(a.get('error', ''))[:80]}" for a in failed[:3])
        self.hub._spawn(self.hub.notify_admins(f"🔁 מעבר מודל: {key} נכשל, ענה {res.provider} ({res.model}).\n{why}"))

    # ================================================================ ai_cost_estimate
    def estimate(self, uid: int, text: str) -> dict:
        pref = self.hub.model_pref(uid) or self.role_model(uid)
        if not pref:
            return {"paid": False}
        p = self.db.one("SELECT * FROM providers WHERE id=?", (pref[0],))
        if not p:
            return {"paid": False}
        pin, pout = p["price_in"], p["price_out"]
        try:
            from .ai.models import model_info
            from .ai.presets import preset_for
            key, _ = preset_for(p["name"], p["base_url"])
            info = model_info(key, pref[1])
            if info:
                pin, pout = info["price"]
        except Exception:  # noqa: BLE001
            pass
        if not (pin or pout):
            return {"paid": False}
        tin = (sum(len(m["content"]) for m in self.hub.history(uid)) + len(text or "") + 600) // 3
        usd = (tin * pin + 400 * pout) / 1e6
        return {"paid": True, "usd": round(usd, 5), "model": pref[1]}

    # ================================================================ ai_prompt_library, ai_chat_export
    def prompts(self, uid: int) -> list[dict]:
        return [dict(r) for r in self.db.q("SELECT id, name, text FROM ai_prompts WHERE user_id=? ORDER BY name", (uid,))]

    def save_prompt(self, uid: int, name: str, text: str) -> int:
        name, text = name.strip()[:40], text.strip()[:2000]
        if not name or not text:
            raise ValueError("צריך שם וטקסט")
        if self.db.one("SELECT COUNT(*) c FROM ai_prompts WHERE user_id=?", (uid,))["c"] >= 50:
            raise ValueError("אפשר לשמור עד 50 פרומפטים")
        return self.db.x("INSERT INTO ai_prompts(user_id,name,text,ts) VALUES(?,?,?,?)", (uid, name, text, time.time()))

    def del_prompt(self, uid: int, pid: int) -> None:
        self.db.x("DELETE FROM ai_prompts WHERE id=? AND user_id=?", (pid, uid))

    def export(self, uid: int) -> str:
        rows = self.db.q("SELECT role, content, model, ts FROM chat_log WHERE user_id=? ORDER BY ts", (uid,))
        lines = [f"שיחה עם העוזר · {datetime.now().strftime('%d/%m/%Y %H:%M')}", ""]
        for r in rows:
            who = "אני" if r["role"] == "user" else "העוזר" + (f" ({r['model']})" if r["model"] else "")
            lines.append(f"[{datetime.fromtimestamp(r['ts']).strftime('%d/%m %H:%M')}] {who}:\n{r['content']}\n")
        return "\n".join(lines)

    # ================================================================ ai_help_bot: answers from the project's own guides
    def docs(self) -> list[tuple[str, str]]:
        if self._docs is None:
            out = []
            for name in ("FEATURES_HE.md", "START_HERE_HE.md", "MOVIES_HE.md", "MUSIC_HE.md", "README_HE.md"):
                try:
                    txt = open(os.path.join(ROOT, name), encoding="utf-8").read()
                except OSError:
                    continue
                for sec in re.split(r"\n(?=#{1,3} )", txt):
                    sec = re.sub(r"<[^>]+>", "", sec).strip()
                    if len(sec) > 40:
                        out.append((name, sec[:1500]))
            self._docs = out
        return self._docs

    def help_context(self, text: str, n: int = 3) -> str:
        words = {w for w in re.findall(r"[\w֐-׿]{3,}", (text or "").lower()) if w not in ("איך", "אפשר", "בבוט", "הבוט", "מה")}
        if not words:
            return ""
        scored = []
        for name, sec in self.docs():
            low = sec.lower()
            s = sum(low.count(w) + (2 if w in low[:80] else 0) for w in words)
            if s:
                scored.append((s, sec))
        scored.sort(key=lambda x: -x[0])
        return "\n---\n".join(s for _, s in scored[:n])

    # ================================================================ ai_intent
    async def intent(self, uid: int, text: str) -> dict | None:
        """Free text that is really an action: the next episode of a series, a song. -> {"kind", ...} or None."""
        if not on("ai_intent"):
            return None
        m = NEXT_EP_RX.search(text or "")
        if m:
            return self.next_episode(uid, m.group(1).strip(" ?.!"))
        m = SONG_RX.match(text or "")
        if m and len(m.group(1)) > 1:
            return {"kind": "song", "q": m.group(1).strip(" ?.!")}
        return None

    def next_episode(self, uid: int, name: str) -> dict:
        hits = [c for c in self.hub.movies.search(name, 8) if c.get("type") == "series"]
        if not hits:
            return {"kind": "none", "text": f"🤔 לא מצאתי סדרה בשם \"{name}\"."}
        sid = hits[0]["id"]
        last = self.db.one("SELECT season, episode FROM sent_log WHERE user_id=? AND movie_id=? ORDER BY ts DESC LIMIT 1", (uid, sid)) \
            if self._has("sent_log") else None
        s, e = (last["season"], last["episode"]) if last else (0, 0)
        nxt = self.db.one("SELECT id, season, episode FROM movie_sources WHERE movie_id=? AND (season>? OR (season=? AND episode>?)) "
                          "ORDER BY season, episode, part LIMIT 1", (sid, s, s, e))
        if not nxt:
            return {"kind": "none", "text": f"✅ ראית כבר את כל הפרקים של {hits[0]['title']} שיש בספרייה."}
        return {"kind": "episode", "source_id": nxt["id"], "title": hits[0]["title"], "season": nxt["season"], "episode": nxt["episode"]}

    # ================================================================ personal_recs
    def recs(self, uid: int, n: int = 12) -> list[dict]:
        if not self._has("sent_log"):
            return []
        seen = {r["movie_id"] for r in self.db.q("SELECT DISTINCT movie_id FROM sent_log WHERE user_id=?", (uid,))}
        nope = {r["movie_id"] for r in self.db.q("SELECT movie_id FROM user_marks WHERE user_id=? AND kind IN ('nope','watched')", (uid,))} \
            if self._has("user_marks") else set()
        top = [r["genre"] for r in self.db.q("SELECT g.genre, COUNT(*) c FROM sent_log s JOIN movie_genres g ON g.movie_id=s.movie_id "
                                             "WHERE s.user_id=? GROUP BY g.genre ORDER BY c DESC LIMIT 3", (uid,))]
        if not top:
            return []
        rows = self.db.q(f"SELECT m.id, COUNT(g.genre) hits, m.rating FROM movies m JOIN movie_genres g ON g.movie_id=m.id "
                         f"WHERE m.hidden=0 AND rvis(m.id) AND g.genre IN ({','.join('?' * len(top))}) GROUP BY m.id ORDER BY hits DESC, m.rating DESC, m.added DESC LIMIT 200",
                         tuple(top))
        out = []
        for r in rows:
            if r["id"] in seen or r["id"] in nope:
                continue
            c = self.card(r["id"])
            if c:
                out.append(c)
            if len(out) >= n:
                break
        return out

    # ================================================================ titles: summaries and friends
    KINDS = {"summary": ("ai_summarize_title", 260), "spoiler_free": ("ai_spoiler_free", 260), "ending": ("ai_explain_ending", 500),
             "glossary": ("ai_glossary", 500), "review": ("ai_quick_review", 350), "short": ("ai_short_desc", 80),
             "overview_he": ("ai_translate_overview", 500)}

    def _prompt(self, kind: str, m: dict) -> tuple[str, str]:
        about = (f"Title: {m['title']}" + (f" / {m['title_en']}" if m.get("title_en") and m["title_en"] != m["title"] else "")
                 + f" ({m['year'] or '?'}, {'TV series' if m['type'] == 'series' else 'movie'}). Genres: {', '.join(self.genres_of(m['id'])) or '?'}. "
                 + (f"Rating: {m['rating']}. " if m.get("rating") else "") + (f"Known overview: {m['overview'][:900]}" if m.get("overview") else ""))
        sys_he = "Answer in Hebrew only. If you do not know this exact title, say so in one short Hebrew sentence and do not invent facts."
        prompts = {"summary": "Write a short Hebrew plot summary (2-3 sentences, no spoilers).",
                   "spoiler_free": "Write a Hebrew summary of the premise only: the setting and the starting situation. Reveal nothing "
                                   "that happens after the first act. 2-3 sentences.",
                   "ending": "The user has already watched it. Explain the ending and its meaning in Hebrew, clearly, in up to 6 sentences.",
                   "glossary": "List up to 8 terms, names, places or concepts a viewer of this series should know, each with a one-line "
                               "Hebrew explanation, as '• term: explanation'. No spoilers beyond the first season.",
                   "review": "Write a quick Hebrew review: exactly three lines starting with '👍' (strengths) and three lines starting "
                             "with '👎' (weaknesses). No spoilers.",
                   "short": "Write ONE catchy Hebrew sentence (up to 15 words) that makes people want to watch it. No spoilers, no quotes.",
                   "overview_he": "Translate this overview to natural Hebrew. Reply with the translation only."}
        if kind == "overview_he":
            return m.get("overview") or "", prompts[kind]
        return about, sys_he + " " + prompts[kind]

    async def title_text(self, mid: int, kind: str, refresh: bool = False) -> str:
        if kind not in self.KINDS:
            raise ValueError("לא מוכר")
        key, mx = self.KINDS[kind]
        if not on(key):
            raise ValueError("התכונה כבויה כרגע")
        m = self.movie(mid)
        if kind == "glossary" and m["type"] != "series":
            raise ValueError("מילון מונחים זמין לסדרות")
        if kind == "overview_he":
            if m.get("overview_he") and not refresh:
                return m["overview_he"]
            if not m.get("overview") or re.search(r"[א-ת]", m["overview"][:80]):
                return m.get("overview") or ""
        if kind == "short" and m.get("tagline_ai") and not refresh:
            return m["tagline_ai"]
        if not refresh:
            c = self.cached(kind, mid)
            if c:
                return c
        prompt, system = self._prompt(kind, m)
        text = await self.ask(prompt, system, max_tokens=mx * 2, task="simple")
        text = text.strip().strip('"')
        if not text:
            raise ValueError("ה-AI לא ענה. נסו שוב.")
        if kind == "overview_he":
            self.db.x("UPDATE movies SET overview_he=? WHERE id=?", (text[:2000], mid))
        elif kind == "short":
            self.db.x("UPDATE movies SET tagline_ai=? WHERE id=?", (text[:200], mid))
        return self.put(kind, mid, text[:3000])

    async def compare(self, a: int, b: int) -> str:
        if not on("ai_compare_titles"):
            raise ValueError("התכונה כבויה כרגע")
        if a == b:
            raise ValueError("בחרו שני כותרים שונים")
        ref = f"{min(a, b)}:{max(a, b)}"
        c = self.cached("compare", ref)
        if c:
            return c
        ma, mb = self.movie(a), self.movie(b)
        pa, _ = self._prompt("summary", ma)
        pb, _ = self._prompt("summary", mb)
        text = await self.ask(f"A) {pa}\nB) {pb}", "Compare the two titles for someone choosing what to watch. Answer in Hebrew: "
                                                  "3-5 short bullet points ('•') about tone, genre, pace and audience, then one line "
                                                  "'🎯 למי מתאים מה'. No spoilers.", max_tokens=600)
        return self.put("compare", ref, text)

    def item_extras(self, it: dict) -> dict:
        """For the title page: ready texts and which AI buttons are on."""
        mid = it["id"]
        out = {"ai": {k: on(v[0]) for k, v in self.KINDS.items()}}
        out["ai"]["compare"] = on("ai_compare_titles")
        if on("ai_translate_overview"):
            r = self.db.one("SELECT overview_he FROM movies WHERE id=?", (mid,))
            if r and r["overview_he"]:
                out["overview_he"] = r["overview_he"]
        if on("ai_short_desc"):
            r = self.db.one("SELECT tagline_ai FROM movies WHERE id=?", (mid,))
            if r and r["tagline_ai"]:
                out["tagline_ai"] = r["tagline_ai"]
        if on("ai_summarize_title") and not it.get("overview"):
            c = self.cached("summary", mid)
            if c:
                out["summary"] = c
        if on("ai_mood_tags"):
            out["moods"] = [MOODS.get(r["tag"], r["tag"]) for r in self.db.q("SELECT tag FROM mood_tags WHERE kind='movie' AND ref=?", (mid,))]
        return out

    # ================================================================ finding: smart_search_tmdb, ai_chat_search, ai_search_fallback
    async def smart_tmdb(self, q: str) -> dict:
        """A misspelled name or an actor: TMDB knows -> the titles we have."""
        if not on("smart_search_tmdb"):
            return {}
        t = self.hub.movies.tmdb()
        if not t or len(q.strip()) < 2:
            return {}
        try:
            r = await t.get("/search/multi", query=q, language="he-IL", include_adult="false")
        except Exception:  # noqa: BLE001
            return {}
        res = r.get("results") or []
        ids, names = [], []
        for x in res[:6]:
            if x.get("media_type") == "person":
                ids += [k.get("id") for k in (x.get("known_for") or []) if k.get("id")]
                names.append(x.get("name", ""))
            elif x.get("id"):
                ids.append(x["id"])
                names.append(x.get("title") or x.get("name") or "")
        found = []
        if ids:
            for row in self.db.q(f"SELECT id FROM movies WHERE hidden=0 AND rvis(id) AND tmdb_id IN ({','.join('?' * len(ids))})", tuple(ids)):
                c = self.card(row["id"])
                if c:
                    found.append(c)
        return {"items": found[:24], "names": [n for n in names if n][:5]}

    async def chat_search(self, uid: int, q: str) -> dict:
        """ai_chat_search: "something like X but funny" -> filters -> titles from the catalog."""
        if not on("ai_chat_search"):
            raise ValueError("התכונה כבויה כרגע")
        sysmsg = ("Turn the user's request for something to watch into a JSON filter for a movie library. Reply with JSON only: "
                  '{"genres": [english genre keys from: ' + ", ".join(GENRES_HE) + '], "type": "movie" | "series" | "", '
                  '"year_from": 0, "year_to": 0, "person": "actor or director name or empty", "keywords": "title words or empty", '
                  '"min_rating": 0}')
        f = jparse(await self.ask(q, sysmsg, max_tokens=200, task="fast")) or {}
        if not isinstance(f, dict):
            f = {}
        where, args = ["m.hidden=0 AND rvis(m.id)"], []
        gids = [GENRES_HE[g] for g in (f.get("genres") or []) if g in GENRES_HE][:3]
        for g in gids:
            where.append("m.id IN (SELECT movie_id FROM movie_genres WHERE genre=?)")
            args.append(g)
        if f.get("type") in ("movie", "series"):
            where.append("m.type=?")
            args.append(f["type"])
        for k, op in (("year_from", ">="), ("year_to", "<=")):
            try:
                v = int(f.get(k) or 0)
            except (TypeError, ValueError):
                v = 0
            if 1880 < v < 2100:
                where.append(f"m.year{op}?")
                args.append(v)
        try:
            mr = float(f.get("min_rating") or 0)
        except (TypeError, ValueError):
            mr = 0
        if 0 < mr <= 10:
            where.append("m.rating>=?")
            args.append(mr)
        person = str(f.get("person") or "").strip()
        if person and self._has("movie_people"):
            where.append("m.id IN (SELECT movie_id FROM movie_people WHERE name LIKE ?)")
            args.append(f"%{person}%")
        kw = str(f.get("keywords") or "").strip()
        if kw:
            where.append("(m.title LIKE ? OR m.title_en LIKE ? OR m.overview LIKE ?)")
            args += [f"%{kw}%"] * 3
        rows = self.db.q(f"SELECT m.id FROM movies m WHERE {' AND '.join(where)} ORDER BY m.rating DESC, m.added DESC LIMIT 30", tuple(args))
        items = [c for c in (self.card(r["id"]) for r in rows) if c]
        return {"filters": {"genres": [g for g in (f.get("genres") or []) if g in GENRES_HE], "type": f.get("type") or "", "person": person,
                            "year_from": f.get("year_from") or 0, "year_to": f.get("year_to") or 0, "keywords": kw}, "items": items}

    async def search_fallback(self, q: str) -> dict:
        """ai_search_fallback: nothing found -> the AI suggests similar names, and we keep those we have."""
        if not on("ai_search_fallback") or len(q.strip()) < 2:
            return {}
        ref = q.strip().lower()[:80]
        c = self.cached("fallback", ref)
        if c is not None:
            names = json.loads(c)
        else:
            text = await self.ask(q, "The user searched a movie / TV library and found nothing. Suggest up to 5 likely intended titles "
                                     "(spelling fixes, the Hebrew or English name, the original title). JSON array of strings only.",
                                  max_tokens=150, task="fast")
            names = [str(x)[:80] for x in (jparse(text) or []) if isinstance(x, str)][:5] if isinstance(jparse(text), list) else []
            self.put("fallback", ref, json.dumps(names, ensure_ascii=False))
        items, seen = [], set()
        for n in names:
            for c2 in self.hub.movies.search(n, 4):
                if c2["id"] not in seen:
                    seen.add(c2["id"])
                    items.append(c2)
        return {"names": names, "items": items[:12]}

    # ================================================================ ai_trivia
    async def trivia(self, uid: int) -> dict:
        if not on("ai_trivia"):
            raise ValueError("התכונה כבויה כרגע")
        rows = self.db.q("SELECT id, title, year, overview, type FROM movies WHERE hidden=0 AND rvis(id) AND overview!='' ORDER BY RANDOM() LIMIT 4")
        if len(rows) < 4:
            raise ValueError("צריך עוד כותרים בספרייה בשביל חידון")
        right = rows[0]
        people = [p["name"] for p in self.db.q("SELECT name FROM movie_people WHERE movie_id=? LIMIT 4", (right["id"],))] \
            if self._has("movie_people") else []
        q = ""
        try:
            q = await self.ask(f"Title: {right['title']} ({right['year']}). Overview: {right['overview'][:600]}. Cast/crew: {', '.join(people)}",
                               "Write one short Hebrew trivia question whose answer is this title's name, without saying the name. "
                               "One sentence, no answer, no quotes.", max_tokens=120, task="fast")
        except Exception:  # noqa: BLE001
            q = ""
        q = q.strip() or f"באיזה {'סדרה' if right['type'] == 'series' else 'סרט'} מדובר? {right['overview'][:140]}…"
        opts = [r["title"] for r in rows]
        random.shuffle(opts)
        ans = opts.index(right["title"])
        tid = self.db.x("INSERT INTO trivia(user_id,question,options,answer,movie_id,ts) VALUES(?,?,?,?,?,?)",
                        (uid, q[:400], json.dumps(opts, ensure_ascii=False), ans, right["id"], time.time()))
        return {"id": tid, "question": q, "options": opts}

    def trivia_answer(self, uid: int, tid: int, choice: int) -> dict:
        r = self.db.one("SELECT * FROM trivia WHERE id=? AND user_id=?", (tid, uid))
        if not r:
            raise ValueError("השאלה לא נמצאה")
        if r["answered"] < 0:
            self.db.x("UPDATE trivia SET answered=? WHERE id=?", (choice, tid))
        ok = int(choice) == r["answer"]
        score = self.db.one("SELECT SUM(answered=answer) c, COUNT(*) n FROM trivia WHERE user_id=? AND answered>=0", (uid,))
        return {"ok": ok, "answer": json.loads(r["options"])[r["answer"]], "movie_id": r["movie_id"], "score": score["c"] or 0, "played": score["n"]}

    # ================================================================ batch helpers for the admin (with approval)
    def suggestions(self, kind: str = "", status: str = "new") -> list[dict]:
        rows = self.db.q("SELECT * FROM ai_suggest WHERE status=?" + (" AND kind=?" if kind else "") + " ORDER BY conf DESC, id DESC LIMIT 200",
                         (status, kind) if kind else (status,))
        return [dict(r) for r in rows]

    def _suggest(self, kind: str, ref: int, value: str, old: str, conf: float) -> None:
        self.db.x("INSERT INTO ai_suggest(kind,ref,value,old,conf,ts) VALUES(?,?,?,?,?,?) ON CONFLICT(kind,ref) DO UPDATE SET value=excluded.value, "
                  "old=excluded.old, conf=excluded.conf, status='new', ts=excluded.ts", (kind, ref, value[:300], old[:300], conf, time.time()))

    def decide(self, sid: int, accept: bool, by: int = 0) -> dict:
        r = self.db.one("SELECT * FROM ai_suggest WHERE id=?", (sid,))
        if not r:
            raise ValueError("ההצעה לא נמצאה")
        if accept:
            if r["kind"] == "name":
                self.hub.movies.admin.edit(r["ref"], {"title": r["value"]}, by)
            elif r["kind"] == "genre":
                from .movies import genres as G
                gids = [int(x) for x in json.loads(r["value"]) if G.name(int(x))]
                self.hub.movies.admin.set_genres(r["ref"], gids, by)
            elif r["kind"] == "kids":
                age = int(r["value"])
                self.db.x("UPDATE movies SET age=? WHERE id=?", (age, r["ref"]))
            elif r["kind"] == "song":
                v = json.loads(r["value"])
                self.db.x("UPDATE music_tracks SET artist=?, title=? WHERE id=?", (v["artist"][:120], v["title"][:200], r["ref"]))
        self.db.x("UPDATE ai_suggest SET status=? WHERE id=?", ("accepted" if accept else "rejected", sid))
        return {"ok": True}

    async def fix_names(self, limit: int = 25) -> int:
        """ai_name_fixer: suspicious names -> a clean name, with the model's confidence."""
        if not on("ai_name_fixer"):
            raise ValueError("התכונה כבויה כרגע")
        done = {r["ref"] for r in self.db.q("SELECT ref FROM ai_suggest WHERE kind='name'")}
        rows = [m for m in self.hub.admin.review()["suspicious"] if m["id"] not in done][:limit]
        if not rows:
            return 0
        lst = "\n".join(f"{m['id']}: {self.movie(m['id'])['orig_title'] or m['title']}" for m in rows)
        text = await self.ask(lst, "Each line is 'id: messy file / caption name' of a movie or TV series. Reply with a JSON array of "
                                   '{"id": id, "name": "the clean title as people know it (keep Hebrew if Hebrew)", "conf": 0.0-1.0}. '
                                   "JSON only.", max_tokens=1500, task="fast", timeout=60)
        n = 0
        for x in jparse(text) or []:
            if isinstance(x, dict) and str(x.get("id", "")).isdigit() and x.get("name"):
                mid = int(x["id"])
                old = next((m["title"] for m in rows if m["id"] == mid), None)
                if old is not None and x["name"].strip() and x["name"].strip() != old:
                    self._suggest("name", mid, x["name"].strip(), old, float(x.get("conf") or 0.5))
                    n += 1
        return n

    async def fix_genres(self, limit: int = 25) -> int:
        """ai_genre_fixer: titles with no genre (and no TMDB match) -> the AI suggests, the admin approves."""
        if not on("ai_genre_fixer"):
            raise ValueError("התכונה כבויה כרגע")
        from .movies import genres as G
        rows = self.db.q("SELECT m.id, m.title, m.year, m.type FROM movies m WHERE m.hidden=0 AND rvis(m.id) AND (m.tmdb_id=0 OR m.tmdb_id IS NULL) AND NOT EXISTS "
                         "(SELECT 1 FROM movie_genres g WHERE g.movie_id=m.id) AND m.id NOT IN (SELECT ref FROM ai_suggest WHERE kind='genre') "
                         "ORDER BY m.added DESC LIMIT ?", (limit,))
        if not rows:
            return 0
        names = {k: G.name(v) for k, v in GENRES_HE.items()}
        lst = "\n".join(f"{r['id']}: {r['title']} ({r['year'] or '?'}, {r['type']})" for r in rows)
        text = await self.ask(lst, "For each title pick 1-3 genres from these keys: " + ", ".join(GENRES_HE) + '. Reply with a JSON object '
                                   '{"id": ["key", ...]} only. If you do not know a title, leave it out.', max_tokens=1200, task="fast", timeout=60)
        n = 0
        got = jparse(text)
        if isinstance(got, dict):
            for k, v in got.items():
                if str(k).isdigit() and isinstance(v, list):
                    gids = [GENRES_HE[g] for g in v if g in GENRES_HE][:3]
                    if gids:
                        self._suggest("genre", int(k), json.dumps(gids), ", ".join(names[g] for g in v if g in names), 0.6)
                        n += 1
        return n

    async def kids_classify(self, limit: int = 25) -> int:
        """ai_kids_classify: the AI (with the age rating when TMDB gave one) suggests which titles are for kids; the admin approves."""
        if not on("ai_kids_classify"):
            raise ValueError("התכונה כבויה כרגע")
        rows = self.db.q("SELECT id, title, year, type, age, overview FROM movies WHERE hidden=0 AND rvis(id) AND COALESCE(age,-1)<0 AND id NOT IN "
                         "(SELECT ref FROM ai_suggest WHERE kind='kids') ORDER BY added DESC LIMIT ?", (limit,))
        if not rows:
            return 0
        lst = "\n".join(f"{r['id']}: {r['title']} ({r['year'] or '?'}) {(r['overview'] or '')[:160]}" for r in rows)
        text = await self.ask(lst, 'For each title give the minimum suitable age: 0 (everyone), 6, 9, 12, 15 or 18. JSON object {"id": age} '
                                   "only. Leave out titles you do not know.", max_tokens=800, task="fast", timeout=60)
        n = 0
        got = jparse(text)
        if isinstance(got, dict):
            for k, v in got.items():
                if str(k).isdigit() and str(v).isdigit() and int(v) in (0, 6, 9, 12, 15, 18):
                    self._suggest("kids", int(k), str(int(v)), "", 0.6)
                    n += 1
        return n

    async def fix_songs(self, limit: int = 25) -> int:
        """ai_song_fixer: a messy file name -> artist and title."""
        if not on("ai_song_fixer"):
            raise ValueError("התכונה כבויה כרגע")
        rows = self.db.q("SELECT id, title, artist FROM music_tracks WHERE status='ready' AND (artist='' OR title LIKE '%.mp3%' OR title LIKE '%_%' "
                         "OR title GLOB '*[0-9][0-9]*' ) AND id NOT IN (SELECT ref FROM ai_suggest WHERE kind='song') ORDER BY id DESC LIMIT ?", (limit,))
        if not rows:
            return 0
        lst = "\n".join(f"{r['id']}: {r['artist']} | {r['title']}" for r in rows)
        text = await self.ask(lst, "Each line is 'id: artist | title' from a messy song file. Reply with a JSON array of "
                                   '{"id": id, "artist": "...", "title": "...", "conf": 0.0-1.0} only (keep Hebrew names in Hebrew).',
                              max_tokens=1500, task="fast", timeout=60)
        n = 0
        for x in jparse(text) or []:
            if isinstance(x, dict) and str(x.get("id", "")).isdigit() and x.get("title"):
                r = next((r for r in rows if r["id"] == int(x["id"])), None)
                if r and (x["title"].strip(), (x.get("artist") or "").strip()) != (r["title"], r["artist"]):
                    self._suggest("song", r["id"], json.dumps({"artist": (x.get("artist") or "").strip(), "title": x["title"].strip()}, ensure_ascii=False),
                                  f"{r['artist']} | {r['title']}", float(x.get("conf") or 0.5))
                    n += 1
        return n

    async def tag_moods(self, limit: int = 30) -> int:
        """ai_mood_tags: titles (and songs) get mood tags. Runs at night in small batches."""
        if not on("ai_mood_tags"):
            return 0
        rows = self.db.q("SELECT id, title, year, overview FROM movies WHERE hidden=0 AND rvis(id) AND id NOT IN (SELECT ref FROM mood_tags WHERE kind='movie') "
                         "ORDER BY send_count DESC, added DESC LIMIT ?", (limit,)) if self._has("movies") else []
        n = 0
        if rows:
            lst = "\n".join(f"{r['id']}: {r['title']} ({r['year'] or '?'}) {(r['overview'] or '')[:140]}" for r in rows)
            got = jparse(await self.ask(lst, "Tag each title with 1-2 moods from: " + ", ".join(MOODS) + '. JSON object {"id": ["mood", ...]} only.',
                                        max_tokens=900, task="fast", timeout=60))
            if isinstance(got, dict):
                for k, v in got.items():
                    if str(k).isdigit() and isinstance(v, list):
                        for t in [t for t in v if t in MOODS][:2]:
                            self.db.x("INSERT OR IGNORE INTO mood_tags(kind,ref,tag) VALUES('movie',?,?)", (int(k), t), mark_dirty=False)
                            n += 1
        songs = self.db.q("SELECT id, title, artist FROM music_tracks WHERE status='ready' AND id NOT IN (SELECT ref FROM mood_tags WHERE kind='song') "
                          "ORDER BY plays DESC LIMIT ?", (limit,))
        if songs:
            lst = "\n".join(f"{r['id']}: {r['artist']} - {r['title']}" for r in songs)
            got = jparse(await self.ask(lst, "Tag each song with 1-2 moods from: " + ", ".join(MOODS) + '. JSON object {"id": ["mood", ...]} only. '
                                        "Leave out songs you do not know.", max_tokens=900, task="fast", timeout=60))
            if isinstance(got, dict):
                for k, v in got.items():
                    if str(k).isdigit() and isinstance(v, list):
                        for t in [t for t in v if t in MOODS][:2]:
                            self.db.x("INSERT OR IGNORE INTO mood_tags(kind,ref,tag) VALUES('song',?,?)", (int(k), t), mark_dirty=False)
                            n += 1
        return n

    def by_mood(self, kind: str, tag: str, n: int = 30) -> list[dict]:
        if tag not in MOODS:
            raise ValueError("מצב רוח לא מוכר")
        ids = [r["ref"] for r in self.db.q("SELECT ref FROM mood_tags WHERE kind=? AND tag=? LIMIT ?", (kind, tag, n))]
        if kind == "movie":
            return [c for c in (self.card(i) for i in ids) if c]
        return [dict(r) for r in self.db.q(f"SELECT id, title, artist, cover, duration FROM music_tracks WHERE id IN ({','.join('?' * len(ids)) or 'NULL'})",
                                           tuple(ids))] if ids else []

    # ================================================================ ai_playlist_cover
    def playlist_cover(self, pid: int) -> bytes:
        """Four covers of the playlist in a 2x2 square (Pillow)."""
        if not on("ai_playlist_cover"):
            raise ValueError("התכונה כבויה כרגע")
        from PIL import Image, ImageDraw
        rows = self.db.q("SELECT t.cover, t.title FROM music_playlist_items i JOIN music_tracks t ON t.id=i.track_id WHERE i.playlist_id=? "
                         "ORDER BY i.pos LIMIT 12", (pid,)) if self._has("music_playlist_items") else []
        size = 600
        img = Image.new("RGB", (size, size), (28, 32, 44))
        covers: list[bytes] = []
        for r in rows:
            b = self._cover_bytes(r["cover"])
            if b:
                covers.append(b)
            if len(covers) == 4:
                break
        half = size // 2
        if covers:
            for i in range(4):
                b = covers[i % len(covers)]
                try:
                    tile = Image.open(io.BytesIO(b)).convert("RGB").resize((half, half))
                except Exception:  # noqa: BLE001
                    continue
                img.paste(tile, ((i % 2) * half, (i // 2) * half))
        else:
            d = ImageDraw.Draw(img)
            random.seed(pid)
            for i in range(4):
                col = tuple(random.randint(60, 200) for _ in range(3))
                d.rectangle([(i % 2) * half, (i // 2) * half, (i % 2) * half + half, (i // 2) * half + half], fill=col)
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
        return out.getvalue()

    def _cover_bytes(self, url: str) -> bytes | None:
        """Covers cached on disk by the music service (thumb cache), or nothing. No network in the request path."""
        if not url:
            return None
        d = os.path.join(os.path.dirname(os.path.abspath(self.db.path)) if self.db.path != ":memory:" else "/tmp", "cover_cache")
        import hashlib
        p = os.path.join(d, hashlib.sha1(url.encode()).hexdigest() + ".jpg")
        try:
            with open(p, "rb") as f:
                return f.read()
        except OSError:
            return None

    async def warm_covers(self, pid: int) -> None:
        """Fetch the playlist's covers to the disk cache (in the background, so the next cover has pictures)."""
        import hashlib
        rows = self.db.q("SELECT t.cover FROM music_playlist_items i JOIN music_tracks t ON t.id=i.track_id WHERE i.playlist_id=? AND t.cover LIKE 'http%' "
                         "ORDER BY i.pos LIMIT 4", (pid,)) if self._has("music_playlist_items") else []
        d = os.path.join(os.path.dirname(os.path.abspath(self.db.path)) if self.db.path != ":memory:" else "/tmp", "cover_cache")
        os.makedirs(d, exist_ok=True)
        for r in rows:
            p = os.path.join(d, hashlib.sha1(r["cover"].encode()).hexdigest() + ".jpg")
            if os.path.exists(p):
                continue
            try:
                resp = await self.hub.router.client.get(r["cover"], timeout=15)
                if resp.status_code == 200 and len(resp.content) < 3 * 2**20:
                    with open(p, "wb") as f:
                        f.write(resp.content)
            except Exception:  # noqa: BLE001
                continue

    # ================================================================ voice_command
    async def transcribe(self, data: bytes, mime: str = "audio/ogg", name: str = "voice.ogg") -> str:
        """Speech to text through a Whisper-compatible endpoint of a provider that has one (Groq / OpenAI)."""
        from .security import decrypt
        rows = self.db.q("SELECT * FROM providers WHERE enabled=1 AND (base_url LIKE '%api.groq.com%' OR base_url LIKE '%api.openai.com%') ORDER BY priority")
        for p in rows:
            k = self.db.one("SELECT * FROM api_keys WHERE provider_id=? AND enabled=1 AND cooldown_until<=? ORDER BY last_used LIMIT 1", (p["id"], time.time()))
            if not k:
                continue
            model = "whisper-large-v3-turbo" if "groq" in p["base_url"] else "whisper-1"
            try:
                key = decrypt(self.hub.router.secret, k["key_enc"])
                r = await self.hub.router.client.post(p["base_url"].rstrip("/") + "/audio/transcriptions", headers={"Authorization": f"Bearer {key}"},
                                                      files={"file": (name, data, mime)}, data={"model": model, "language": "he"}, timeout=60)
                if r.status_code == 200:
                    return (r.json().get("text") or "").strip()
                log.warning("transcribe %s: %s", p["name"], r.status_code)
            except Exception as e:  # noqa: BLE001
                log.warning("transcribe %s: %s", p["name"], e)
        raise ValueError("אין ספק AI עם תמלול (צריך מפתח Groq או OpenAI).")

    # ================================================================ weekly_digest, ai_user_weekly, ai_daily_tip
    def optin(self, uid: int, kind: str, val: bool | None = None) -> bool:
        if kind not in ("weekly_digest", "ai_user_weekly"):
            raise ValueError("לא מוכר")
        if val is not None:
            if val:
                self.db.x("INSERT OR IGNORE INTO ai_optin(user_id,kind) VALUES(?,?)", (uid, kind))
            else:
                self.db.x("DELETE FROM ai_optin WHERE user_id=? AND kind=?", (uid, kind))
        return bool(self.db.one("SELECT 1 FROM ai_optin WHERE user_id=? AND kind=?", (uid, kind)))

    def tip(self, day: str | None = None) -> str:
        day = day or features.today()
        extra = [t for t in (self.db.meta_get("ai_tips", "") or "").splitlines() if t.strip()]
        tips = TIPS + extra
        return tips[sum(map(ord, day)) % len(tips)]

    def digest_text(self) -> str:
        rows = self.db.q("SELECT id, title, type, year FROM movies WHERE hidden=0 AND rvis(id) AND added>? ORDER BY rating DESC, added DESC LIMIT 12",
                         (time.time() - 7 * 86400,))
        n = self.db.one("SELECT COUNT(*) c FROM movies WHERE hidden=0 AND rvis(id) AND added>?", (time.time() - 7 * 86400,))["c"]
        songs = self.db.one("SELECT COUNT(*) c FROM music_tracks WHERE status='ready' AND ready_at>?", (time.time() - 7 * 86400,))["c"]
        if not n and not songs:
            return ""
        lines = [f"🗞 השבוע נוספו {n} כותרים" + (f" ו-{songs} שירים" if songs else "") + ":"]
        lines += [f"{'📺' if r['type'] == 'series' else '🎬'} {r['title']}" + (f" ({r['year']})" if r["year"] else "") for r in rows]
        return "\n".join(lines)

    async def user_weekly_text(self, uid: int) -> str:
        since = time.time() - 7 * 86400
        titles = self.db.one("SELECT COUNT(*) c FROM sent_log WHERE user_id=? AND ts>?", (uid, since))["c"] if self._has("sent_log") else 0
        plays = self.db.one("SELECT COUNT(*) c FROM music_plays WHERE user_id=? AND ts>?", (uid, since))["c"] if self._has("music_plays") else 0
        mins = self.db.one("SELECT SUM(minutes) c FROM sent_log WHERE user_id=? AND ts>?", (uid, since))["c"] or 0 if self._has("sent_log") else 0
        if not titles and not plays:
            return ""
        rec = (self.recs(uid, 1) or [None])[0]
        line = ""
        try:
            line = await self.ask(f"This week the user got {titles} titles (~{mins} minutes) and played {plays} songs.",
                                  "Write one warm, short Hebrew sentence summarizing the user's week. No emojis overload, no numbers invented.",
                                  max_tokens=80, task="fast")
        except Exception:  # noqa: BLE001
            pass
        out = f"📅 השבוע שלך: {titles} כותרים" + (f" (~{mins} דקות)" if mins else "") + f", {plays} שירים."
        if line:
            out += "\n" + line
        if rec:
            out += f"\n🎯 המלצה: {rec['title']}" + (f" ({rec['year']})" if rec.get("year") else "")
        return out

    async def weekly(self) -> int:
        """Sunday evening: the weekly digest (who opted in) and the personal weekly summary (who opted in)."""
        from .community import now_il
        d = now_il()
        wk = d.strftime("%G-%V")
        if d.weekday() != 6 or d.hour < 18 or self.db.meta_get("aix:weekly", "") == wk:
            return 0
        self.db.meta_set("aix:weekly", wk)
        n = 0
        if on("weekly_digest"):
            text = self.digest_text()
            if text:
                for r in self.db.q("SELECT user_id FROM ai_optin WHERE kind='weekly_digest'"):
                    if await self.hub.notifs.send(r["user_id"], "digest", text):
                        n += 1
        if on("ai_user_weekly"):
            for r in self.db.q("SELECT user_id FROM ai_optin WHERE kind='ai_user_weekly'"):
                try:
                    text = await self.user_weekly_text(r["user_id"])
                except Exception:  # noqa: BLE001
                    text = ""
                if text and await self.hub.notifs.send(r["user_id"], "digest", text):
                    n += 1
        return n

    async def loop(self) -> None:
        await asyncio.sleep(180 + random.random() * 60)
        while True:
            try:
                await self.weekly()
                from .community import now_il
                h = now_il().hour
                if on("ai_mood_tags") and 2 <= h < 5 and self.db.meta_get("aix:moods", "") != features.today():
                    self.db.meta_set("aix:moods", features.today())
                    await self.tag_moods(40)
            except Exception as e:  # noqa: BLE001
                log.warning("aix loop: %s", e)
            await asyncio.sleep(900)
