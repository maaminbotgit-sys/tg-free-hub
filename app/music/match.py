"""Finding the right YouTube video for a song, and recognizing the same song from two sources.

The catalog gives the exact length of the song. The video that is picked must be within a few seconds of it, so a
live show, a cover, a remix or a clip with a long intro is not taken by mistake. Official audio ("- Topic" channels
of YouTube Music) is preferred."""
import re

NIQQUD = re.compile("[֑-ׇ]")
EXTRA = re.compile(r"[\(\[][^\)\]]*\b(feat|ft|with|remaster(?:ed)?|version|radio edit|edit|official|explicit|"
                   r"mono|stereo|bonus|deluxe|prod)\b[^\)\]]*[\)\]]", re.I)
FEAT = re.compile(r"\s+(feat\.?|ft\.?|featuring|x|&|,|ו-?)\s+.*$", re.I)
NON_WORD = re.compile(r"[^\w֐-׿]+", re.U)

# words that mean "not the original recording", unless the song name itself has them
BAD = ("live", "cover", "remix", "karaoke", "instrumental", "8d", "slowed", "sped up", "speed up", "reverb",
       "nightcore", "reaction", "tutorial", "lesson", "1 hour", "10 hours", "loop", "full album", "acoustic",
       "קאבר", "לייב", "הופעה", "רמיקס", "קריוקי", "גרסה כיסוי", "מושר", "שיעור")
MILD = ("lyrics", "lyric", "מילים", "visualizer")
# not a song at all: recordings, talks, podcasts. Such results are never taken into the music library
SPEECH = re.compile(r"(הקלט[הת]|מוקלט|פודקא?סט|שיעור|הרצא[הת]|שיחת?\b|ראיון|דרשה|ספר שמע|פרק מלא|"
                    r"podcast|lecture|interview|sermon|audiobook|audio book|recording|voice ?(note|memo|message)|"
                    r"full episode|episode \d|\bep\.? ?\d|live ?stream|\b(\d+)\s*hours?\b)", re.I)
MAX_SONG_SECONDS = 15 * 60


def norm(s: str) -> str:
    s = NIQQUD.sub("", (s or "").lower()).replace("־", " ").replace("&", " and ")
    s = EXTRA.sub(" ", s)
    s = NON_WORD.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def main_artist(artist: str) -> str:
    return FEAT.sub("", (artist or "").strip()) or (artist or "")


def key(artist: str, title: str) -> str:
    """The same song from another source gets the same key."""
    t = norm(re.sub(r"\s+-\s+.*$", "", title or "")) or norm(title)
    return f"{norm(main_artist(artist))}|{t}"


def query(artist: str, title: str) -> str:
    return f"{main_artist(artist)} - {re.sub(EXTRA, '', title or '').strip()}".strip(" -")


def score(want: dict, cand: dict) -> float:
    """want: {title, artist, duration}  cand: {title, channel, duration}. Higher is better; below 0 = reject."""
    wt, wa = norm(want.get("title", "")), norm(main_artist(want.get("artist", "")))
    ct, ch = norm(cand.get("title", "")), (cand.get("channel") or "").lower()
    s = 0.0
    wd, cd = int(want.get("duration") or 0), int(cand.get("duration") or 0)
    if wd and cd:
        d = abs(wd - cd)
        if d > 25:
            return -100.0
        s += max(0.0, 30.0 - d * 2.0)
    elif wd and not cd:
        s += 5
    words = [w for w in wt.split() if len(w) > 1] or wt.split()
    if words:
        s += 30.0 * sum(1 for w in words if w in ct.split() or w in ct) / len(words)
    if wa and (wa in ct or wa in norm(ch)):
        s += 15
    if ch.endswith(" - topic"):
        s += 14
    elif "vevo" in ch:
        s += 8
    full = f"{cand.get('title', '')}".lower()
    if "official audio" in full or "אודיו רשמי" in full:
        s += 6
    want_full = f"{want.get('title', '')}".lower()
    for b in BAD:
        if b in full and b not in want_full:
            s -= 30
    for b in MILD:
        if b in full and b not in want_full:
            s -= 3
    return s


def is_song_like(cand: dict, want_title: str = "") -> bool:
    """A YouTube result that could be a song: has a length, at most 15 minutes, and its name does not say
    recording / podcast / lesson / interview (unless the song's own name says so)."""
    d = int(cand.get("duration") or 0)
    if d <= 0 or d > MAX_SONG_SECONDS:
        return False
    m = SPEECH.search(cand.get("title") or "")
    return not m or m.group(0).lower() in (want_title or "").lower()


def pick(want: dict, cands: list[dict], minimum: float = 40.0) -> tuple[dict | None, float]:
    best, best_s = None, -1e9
    for c in cands:
        if not is_song_like(c, want.get("title", "")):
            continue
        sc = score(want, c)
        if sc > best_s:
            best, best_s = c, sc
    if best is None or best_s < minimum:
        return None, best_s
    return best, best_s


def same_song(a: dict, b: dict, tolerance: int = 4) -> bool:
    if key(a.get("artist", ""), a.get("title", "")) != key(b.get("artist", ""), b.get("title", "")):
        return False
    da, db = int(a.get("duration") or 0), int(b.get("duration") or 0)
    return not (da and db) or abs(da - db) <= tolerance
