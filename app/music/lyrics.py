"""Song lyrics from LRCLIB (lrclib.net): a free, open lyrics database, no key and no account.

Time-synced lyrics (a time on every line) when the database has them, otherwise the plain text. The song is
looked up by name, artist, album and its exact length (from the catalog), so the right version is found.
Lyrics are text only (a few KB) and are kept with the song, so each song is asked about once."""
import re
import time

API = "https://lrclib.net/api"
UA = "tg-free-hub/2.4 (self-hosted Telegram bot, music player)"
RETRY_NONE = 7 * 86400            # a song without lyrics is asked about again after a week (people add lyrics)
TAG = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
META = re.compile(r"^\s*\[(ar|ti|al|by|offset|length|re|ve|au):", re.I)


def parse_lrc(text: str) -> list[dict]:
    """'[01:02.50]line' (a line may carry several times) -> [{"t": 62.5, "text": "line"}] sorted by time."""
    out = []
    for raw in (text or "").splitlines():
        if META.match(raw):
            continue
        times = TAG.findall(raw)
        if not times:
            continue
        words = TAG.sub("", raw).strip()
        for m, s, frac in times:
            t = int(m) * 60 + int(s) + (int(frac) / (10 ** len(frac)) if frac else 0)
            out.append({"t": round(t, 2), "text": words})
    out.sort(key=lambda x: x["t"])
    return out


def from_record(rec: dict) -> dict:
    if rec.get("instrumental"):
        return {"status": "instrumental", "lines": [], "plain": ""}
    lines = parse_lrc(rec.get("syncedLyrics") or "")
    plain = (rec.get("plainLyrics") or "").strip()
    if lines:
        return {"status": "synced", "lines": lines, "plain": plain}
    if plain:
        return {"status": "plain", "lines": [], "plain": plain}
    return {"status": "none", "lines": [], "plain": ""}


async def fetch(http, title: str, artist: str, album: str = "", duration: int = 0) -> dict:
    """-> {"status": synced | plain | instrumental | none, "lines": [...], "plain": str}. Network trouble raises."""
    headers = {"User-Agent": UA}
    params = {"track_name": title, "artist_name": artist}
    if album:
        params["album_name"] = album
    if duration:
        params["duration"] = int(duration)
    r = await http.get(API + "/get", params=params, headers=headers, timeout=15)
    if r.status_code == 200:
        got = from_record(r.json())
        if got["status"] != "none":
            return got
    elif r.status_code != 404:
        raise RuntimeError(f"lrclib {r.status_code}")
    # not found exactly: search by name and artist, take the version with the right length (synced first)
    r = await http.get(API + "/search", params={"track_name": title, "artist_name": artist}, headers=headers, timeout=15)
    if r.status_code != 200:
        raise RuntimeError(f"lrclib {r.status_code}")
    best, best_key = None, None
    for rec in r.json() or []:
        d = int(rec.get("duration") or 0)
        if duration and d and abs(d - duration) > 4:
            continue
        key = (0 if rec.get("syncedLyrics") else 1, abs(d - duration) if duration and d else 9)
        if best_key is None or key < best_key:
            best, best_key = rec, key
    return from_record(best) if best else {"status": "none", "lines": [], "plain": ""}


class Lyrics:
    """Kept in the database next to the songs (table music_lyrics)."""

    def __init__(self, db, http_getter):
        self.db = db
        self._http = http_getter

    def cached(self, tid: int) -> dict | None:
        r = self.db.one("SELECT * FROM music_lyrics WHERE track_id=?", (tid,))
        if not r:
            return None
        if r["status"] == "none" and time.time() - r["fetched"] > RETRY_NONE:
            return None
        import json
        return {"status": r["status"], "lines": json.loads(r["synced"] or "[]"), "plain": r["plain"]}

    def save(self, tid: int, got: dict) -> None:
        import json
        self.db.x("INSERT INTO music_lyrics(track_id,status,synced,plain,fetched) VALUES(?,?,?,?,?) "
                  "ON CONFLICT(track_id) DO UPDATE SET status=excluded.status, synced=excluded.synced, "
                  "plain=excluded.plain, fetched=excluded.fetched",
                  (tid, got["status"], json.dumps(got["lines"], ensure_ascii=False), got["plain"][:20000], time.time()),
                  mark_dirty=False)

    async def get(self, row) -> dict:
        hit = self.cached(row["id"])
        if hit:
            return hit
        got = await fetch(self._http(), row["title"], row["artist"], row["album"], row["duration"])
        self.save(row["id"], got)
        return got
