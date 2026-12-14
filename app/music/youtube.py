"""YouTube for songs that are not in the library yet: search (yt-dlp, no API key), download the original audio
(m4a, no conversion: fast and light on the server), and write the name, artist and cover into the file."""
import json
import os
import re
import sys

from ..media.common import MediaError, run

TIMEOUT_SEARCH = 60
TIMEOUT_DOWNLOAD = 300


def explain(text: str) -> str:
    t = (text or "").lower()
    if "sign in to confirm" in t or "not a bot" in t or "http error 429" in t:
        return "יוטיוב חוסם כרגע הורדות מהשרת. שירים שכבר בספרייה ממשיכים לעבוד; נסו שוב מאוחר יותר."
    if "private video" in t or "video unavailable" in t or "removed" in t:
        return "הסרטון ביוטיוב לא זמין."
    if "age" in t and "restrict" in t:
        return "הסרטון ביוטיוב מוגבל לגיל, ואי אפשר להוריד אותו בלי חשבון."
    if "max-filesize" in t or "larger than max" in t or "file is larger" in t:
        return "הקובץ גדול מדי לשיר."
    if "no module named yt_dlp" in t:
        return "yt-dlp לא מותקן בשרת."
    return "ההורדה מיוטיוב נכשלה. נסו שוב בעוד כמה דקות."


def _ytdlp() -> list[str]:
    return [sys.executable, "-m", "yt_dlp", "--no-warnings", "--no-playlist"]


def parse_search(out: str) -> list[dict]:
    try:
        data = json.loads(out)
    except ValueError:
        return []
    res = []
    for e in data.get("entries") or []:
        if not e or not e.get("id") or e.get("live_status") in ("is_live", "is_upcoming"):
            continue
        res.append({"id": e["id"], "title": e.get("title") or "", "channel": e.get("channel") or e.get("uploader") or "",
                    "duration": int(e.get("duration") or 0), "views": int(e.get("view_count") or 0),
                    "thumb": f"https://i.ytimg.com/vi/{e['id']}/hqdefault.jpg"})
    return res


async def search(q: str, n: int = 8) -> list[dict]:
    q = re.sub(r"\s+", " ", (q or "").strip())[:120]
    if not q:
        return []
    try:
        out, _ = await run(_ytdlp() + ["--flat-playlist", "--dump-single-json", f"ytsearch{int(n)}:{q}"], TIMEOUT_SEARCH)
    except MediaError as e:
        raise MediaError(explain(str(e))) from None
    return parse_search(out)


async def info(yt_id: str) -> dict:
    """Name and length of one video (a result the user picked from the YouTube search)."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", yt_id or ""):
        raise MediaError("מזהה סרטון לא תקין.")
    try:
        out, _ = await run(_ytdlp() + ["--dump-single-json", "--skip-download", f"https://www.youtube.com/watch?v={yt_id}"],
                           TIMEOUT_SEARCH)
        e = json.loads(out)
    except MediaError as ex:
        raise MediaError(explain(str(ex))) from None
    except ValueError:
        raise MediaError("לא הצלחתי לקרוא את פרטי הסרטון.") from None
    return {"id": yt_id, "title": e.get("track") or e.get("title") or "", "artist": e.get("artist") or e.get("channel") or "",
            "channel": e.get("channel") or "", "duration": int(e.get("duration") or 0),
            "thumb": f"https://i.ytimg.com/vi/{yt_id}/hqdefault.jpg"}


async def download_audio(yt_id: str, dest: str, max_mb: int = 60) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", yt_id or ""):
        raise MediaError("מזהה סרטון לא תקין.")
    cmd = _ytdlp() + ["-f", "bestaudio[ext=m4a]/bestaudio", "-x", "--audio-format", "m4a", "--max-filesize", f"{max_mb}M",
                      "-o", os.path.join(dest, "%(id)s.%(ext)s"), "--print", "after_move:filepath",
                      f"https://www.youtube.com/watch?v={yt_id}"]
    try:
        out, _ = await run(cmd, TIMEOUT_DOWNLOAD)
    except MediaError as e:
        raise MediaError(explain(str(e))) from None
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    if not lines or not os.path.exists(lines[-1]):
        raise MediaError("ההורדה מיוטיוב לא החזירה קובץ.")
    return lines[-1]


def ffmpeg_tag_args(src: str, out: str, meta: dict, cover: str | None, fmt: str = "m4a", bitrate: int = 192) -> list[str]:
    """ffmpeg command: write title/artist/album (+ cover where the format allows) and convert if needed."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src]
    use_cover = bool(cover) and fmt in ("m4a", "mp3")
    if use_cover:
        cmd += ["-i", cover, "-map", "0:a", "-map", "1:v"]
    else:
        cmd += ["-map", "0:a"]
    if fmt == "mp3":
        cmd += ["-c:a", "libmp3lame", "-b:a", f"{int(bitrate)}k", "-id3v2_version", "3"]
    elif fmt == "opus":
        cmd += ["-c:a", "libopus", "-b:a", "128k"]
    else:
        cmd += ["-c:a", "copy"]
    if use_cover:
        cmd += ["-c:v", "mjpeg" if fmt == "mp3" else "copy", "-disposition:v:0", "attached_pic"]
    for k in ("title", "artist", "album"):
        if meta.get(k):
            cmd += ["-metadata", f"{k}={meta[k]}"]
    return cmd + [out]


async def tag(src: str, out: str, meta: dict, cover: str | None, fmt: str = "m4a", bitrate: int = 192) -> str:
    try:
        await run(ffmpeg_tag_args(src, out, meta, cover, fmt, bitrate), 300)
    except MediaError:
        if not cover:
            raise
        await run(ffmpeg_tag_args(src, out, meta, None, fmt, bitrate), 300)     # a broken cover: without it
    return out
