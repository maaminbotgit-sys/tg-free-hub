"""Genres: TMDB genre ids (so TMDB data maps 1:1) with Hebrew names, plus a few local "smart" categories.
Without TMDB, genres come from words in the captions (most Israeli movie channels write "ז'אנר: אקשן")."""
import re

NAMES: dict[int, str] = {
    28: "אקשן", 12: "הרפתקאות", 16: "אנימציה", 35: "קומדיה", 80: "פשע", 99: "דוקומנטרי", 18: "דרמה",
    10751: "משפחה", 14: "פנטזיה", 36: "היסטוריה", 27: "אימה", 10402: "מוזיקה", 9648: "מסתורין", 10749: "רומנטיקה",
    878: "מדע בדיוני", 10770: "סרט טלוויזיה", 53: "מתח", 10752: "מלחמה", 37: "מערבון",
    10762: "ילדים", 10764: "ריאליטי", 10766: "אופרת סבון", 10767: "אירוח", 10763: "חדשות",
    90001: "ישראלי", 90002: "מדובב לעברית",
    90003: "קוריאני", 90004: "טורקי", 90005: "הודי", 90006: "אנימה",
    90018: "18+",                      # 2.31.0: the owner only (restrict)
}
ADULT_ID = 90018
# 2.34.0 custom_categories: our own categories (id 91000 + n), filled by movies.cats
CUSTOM: dict[int, str] = {}
# every TMDB genre (movies and TV; TV-only ones are folded into their movie twins by TV_MAP), for the genres page
ALL_TMDB = [28, 12, 16, 35, 80, 99, 18, 10751, 14, 36, 27, 10402, 9648, 10749, 878, 10770, 53, 10752, 37,
            10762, 10763, 10764, 10766, 10767]
# genre_extra_langs: the original language of the title adds a genre of its own
LANG_GENRES = {"ko": 90003, "tr": 90004, "hi": 90005, "ta": 90005, "te": 90005, "ml": 90005}

# TV genre ids that have no movie twin -> movie ids
TV_MAP = {10759: (28, 12), 10765: (878, 14), 10768: (10752,)}

# rows on the home screen, in this order (the ones with enough titles are shown)
ORDER = [28, 35, 53, 18, 27, 878, 16, 10751, 90002, 80, 12, 14, 10749, 9648, 90001, 99, 10752, 36, 10762, 10402, 37, 10764,
         90003, 90004, 90005, 90006]

_WORDS = [
    (28, r"אקשן|פעולה|\baction\b"),
    (12, r"הרפתק|\badventure"),
    (16, r"אנימצי|מצויר|\banimat|\banime\b|אנימה"),
    (35, r"קומדי|קומי\b|\bcomedy"),
    (80, r"פשע|מאפיה|\bcrime\b|\bgangster"),
    (99, r"דוקו|תיעודי|\bdocumentar"),
    (18, r"דרמה|דרמטי|\bdrama\b"),
    (10751, r"משפחתי|לכל המשפחה|\bfamily\b"),
    (14, r"פנטזי|\bfantasy"),
    (36, r"היסטורי|\bhistor(y|ical)\b|ביוגרפי|\bbiograph"),
    (27, r"אימה|\bhorror"),
    (10402, r"מחזמר|מוזיקלי|\bmusical\b"),
    (9648, r"מסתורין|תעלומ|\bmystery"),
    (10749, r"רומנטי|\bromance|\bromantic"),
    (878, r"מדע בדיוני|מד\"?ב\b|מדב\b|\bsci[- ]?fi\b|science fiction"),
    (53, r"מתח\b|מותחן|\bthriller|\bsuspense"),
    (10752, r"מלחמה|\bwar\b"),
    (37, r"מערבון|\bwestern\b"),
    (10762, r"ילדים|לילדים|\bkids\b"),
    (10764, r"ריאליטי|\breality\b"),
    (90001, r"ישראלי|\bisraeli\b"),
    (90002, r"מדובב|דיבוב|\bdubbed\b"),
]
_RX = [(g, re.compile(rx, re.I)) for g, rx in _WORDS]
_LABEL = re.compile(r"(?:ז'?אנר(?:ים)?|ז׳אנר(?:ים)?|genres?|קטגורי(?:ה|ות))\s*[:：\-–]\s*([^\n]{1,80})", re.I)


def from_text(text: str) -> list[int]:
    """Genres written in a caption. A labelled line ("ז'אנר: אקשן, מתח") is trusted alone; otherwise hashtags and a
    few unmistakable words anywhere in the caption."""
    if not text:
        return []
    m = _LABEL.search(text)
    hay = m.group(1) if m else " ".join(re.findall(r"#(\w+)", text)) + " " + text
    found = []
    for g, rx in _RX:
        if rx.search(hay) and g not in found:
            found.append(g)
    if not m:   # without a label line, only trust the strongest words (avoid "war" in a title, etc.)
        found = [g for g in found if g in (16, 27, 35, 878, 90002, 99, 10762)]
    return found[:4]


def from_tmdb(ids: list[int], lang: str = "", countries: list[str] | None = None) -> list[int]:
    out = []
    for i in ids or []:
        for g in TV_MAP.get(i, (i,)):
            if g in NAMES and g not in out:
                out.append(g)
    if lang == "he" or "IL" in (countries or []):
        out.append(90001)
    try:
        from .. import features
        extra = features.on("genre_extra_langs")
    except Exception:  # noqa: BLE001
        extra = False
    if extra:
        if lang in LANG_GENRES and LANG_GENRES[lang] not in out:
            out.append(LANG_GENRES[lang])
        if lang == "ja" and 16 in out and 90006 not in out:
            out.append(90006)
    return out


def name(gid: int) -> str:
    return NAMES.get(int(gid), "") or CUSTOM.get(int(gid), "")
