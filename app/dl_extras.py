"""What is added to a file downloaded from a link, before it is sent (2.33.0, section 7 items 5-6).

music_link_tags  a song that came from a music link (Spotify / Deezer / Apple Music -> YouTube): the right name,
                 artist, album and cover are written into the file.
lyrics_embed     lyrics from LRCLIB are written into the song (synced when the database has them): mp3 USLT (+ SYLT),
                 m4a ©lyr, opus/ogg LYRICS. Players that show lyrics (Poweramp, Musicolet, foobar2000, ...) show them.
                 Telegram's own player does not show lyrics, and the bot says so once. lrc_file: also a .lrc file.
video_subs_dl    subtitles from the link (yt-dlp) in the language picked: a separate .srt file, or a subtitle track
                 inside the file that the player switches on and off. Never burned into the picture.
"""
from __future__ import annotations

import glob
import logging
import os
import re
import shutil

from . import features
from .media.common import MediaError, run

log = logging.getLogger("dl_extras")
AUDIO_EXT = (".mp3", ".m4a", ".opus", ".ogg", ".webm", ".flac", ".aac")
SAFE = re.compile(r"[^\w\-. ()א-ת]+", re.U)


def lrc_text(lines: list[dict]) -> str:
    out = []
    for x in lines:
        t = float(x["t"])
        out.append(f"[{int(t // 60):02d}:{t % 60:05.2f}]{x['text']}")
    return "\n".join(out)


def guess_song(name: str, meta: dict) -> tuple[str, str]:
    """(title, artist): from the music link's details, or 'Artist - Title' in the file name."""
    if meta.get("title"):
        return meta["title"], meta.get("artist", "")
    base = os.path.splitext(os.path.basename(name))[0]
    base = re.sub(r"[\(\[][^)\]]*(official|video|audio|lyrics?|קליפ|רשמי)[^)\]]*[\)\]]", "", base, flags=re.I).strip()
    if " - " in base:
        a, t = base.split(" - ", 1)
        return t.strip(), a.strip()
    return base, ""


def embed_lyrics_mutagen(path: str, plain: str, synced: list[dict]) -> bool:
    """Lyrics with mutagen (when it is installed). -> True when written."""
    try:
        import mutagen  # noqa: F401
    except ImportError:
        return False
    ext = path.lower().rsplit(".", 1)[-1]
    text = lrc_text(synced) if synced else plain
    try:
        if ext == "mp3":
            from mutagen.id3 import ID3, SYLT, USLT, ID3NoHeaderError
            try:
                tags = ID3(path)
            except ID3NoHeaderError:
                tags = ID3()
            tags.delall("USLT")
            tags.add(USLT(encoding=3, lang="und", desc="", text=plain or text))
            if synced:
                tags.delall("SYLT")
                tags.add(SYLT(encoding=3, lang="und", format=2, type=1, desc="",
                              text=[(x["text"], int(float(x["t"]) * 1000)) for x in synced]))
            tags.save(path, v2_version=3)
        elif ext in ("m4a", "mp4", "aac"):
            from mutagen.mp4 import MP4
            f = MP4(path)
            f["\xa9lyr"] = [text]
            f.save()
        elif ext in ("opus", "ogg", "flac"):
            import mutagen as mg
            f = mg.File(path)
            if f is None:
                return False
            f["LYRICS"] = [text]
            f.save()
        else:
            return False
        return True
    except Exception as e:  # noqa: BLE001 - a broken tag never stops the song from being sent
        log.info("lyrics with mutagen: %s", e)
        return False


def ffmpeg_lyrics_args(src: str, out: str, text: str) -> list[str]:
    """Without mutagen: ffmpeg writes the lyrics as metadata (m4a ©lyr / opus LYRICS / mp3 a text frame)."""
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-map", "0", "-c", "copy",
            "-metadata", f"lyrics={text}", out]


def subs_args(url: str, outtmpl: str, lang: str) -> list[str]:
    from .media import net
    return net.ytdlp_base() + ["--skip-download", "--write-subs", "--write-auto-subs", "--sub-langs", f"{lang}.*,{lang}",
                               "--sub-format", "srt/vtt/best", "--convert-subs", "srt", "-o", outtmpl, url]


def embed_subs_args(video: str, srt: str, out: str, lang: str) -> list[str]:
    """A subtitle track inside the file, off by default (the viewer turns it on). The picture is copied, not re-encoded:
    nothing is burned in."""
    mp4 = out.lower().endswith((".mp4", ".m4v", ".mov"))
    iso = {"he": "heb", "iw": "heb", "en": "eng", "ar": "ara", "ru": "rus", "fr": "fra", "es": "spa", "de": "deu"}.get(lang, lang)
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", video, "-i", srt, "-map", "0", "-map", "1",
            "-c", "copy", "-c:s", "mov_text" if mp4 else "srt", "-metadata:s:s:0", f"language={iso}",
            "-disposition:s:0", "0", out]


class DlExtras:
    def __init__(self, hub):
        self.hub = hub
        self.told: set[int] = set()

    _http = None                      # tests put a fake here

    @property
    def http(self):
        return self._http or self.hub.music.http

    async def finish(self, job, path: str, workdir: str, audio: bool = False, meta: dict | None = None,
                     subs: dict | None = None, url: str = "") -> tuple[str, list[str]]:
        meta = meta or {}
        sidecars: list[str] = []
        try:
            if audio or path.lower().endswith(AUDIO_EXT):
                path = await self._song(job, path, workdir, meta, sidecars)
            elif subs and subs.get("lang") and features.on("video_subs_dl"):
                path = await self._video_subs(job, path, workdir, url, subs, sidecars)
        except Exception as e:  # noqa: BLE001 - the extras never cost the user the file itself
            log.warning("download extras: %s", e)
        return path, sidecars

    # ------------------------------------------------------------------ songs
    async def _song(self, job, path: str, workdir: str, meta: dict, sidecars: list[str]) -> str:
        if meta.get("title") and features.on("music_link_tags"):
            path = await self._tag(path, workdir, meta)
        if not features.on("lyrics_embed"):
            return path
        title, artist = guess_song(path, meta)
        if not title:
            return path
        from .music import lyrics as L
        try:
            got = await L.fetch(self.http, title, artist, meta.get("album", ""), int(meta.get("duration") or 0))
        except Exception as e:  # noqa: BLE001
            log.info("lyrics: %s", e)
            return path
        if got["status"] not in ("synced", "plain"):
            return path
        job.detail = "מוסיף מילים לשיר…"
        if not embed_lyrics_mutagen(path, got["plain"], got["lines"]):
            out = os.path.join(workdir, "lyr_" + os.path.basename(path))
            try:
                await run(ffmpeg_lyrics_args(path, out, lrc_text(got["lines"]) if got["lines"] else got["plain"]), 120)
                os.replace(out, path)
            except (MediaError, OSError) as e:
                log.info("lyrics with ffmpeg: %s", e)
        if got["lines"] and features.on("lrc_file"):
            lrc = os.path.splitext(path)[0] + ".lrc"
            with open(lrc, "w", encoding="utf-8") as f:
                f.write(lrc_text(got["lines"]) + "\n")
            sidecars.append(lrc)
        if job.user_id not in self.told:
            self.told.add(job.user_id)
            job.note = ("🎤 המילים נכתבו בתוך קובץ השיר. הנגן של טלגרם לא מציג מילים; נגנים כמו Poweramp או "
                        "Musicolet מציגים אותן.")
        return path

    async def _tag(self, path: str, workdir: str, meta: dict) -> str:
        from .music import youtube
        cover = None
        if meta.get("cover"):
            try:
                r = await self.http.get(meta["cover"], timeout=20)
                if r.status_code == 200 and r.content:
                    cover = os.path.join(workdir, "cover.jpg")
                    with open(cover, "wb") as f:
                        f.write(r.content)
            except Exception:  # noqa: BLE001
                cover = None
        ext = path.lower().rsplit(".", 1)[-1]
        fmt = ext if ext in ("mp3", "m4a", "opus") else "m4a"
        name = SAFE.sub("", f"{meta.get('artist', '')} - {meta['title']}".strip(" -"))[:120] or "song"
        out = os.path.join(workdir, f"{name}.{fmt}")
        if os.path.abspath(out) == os.path.abspath(path):
            out = os.path.join(workdir, f"{name} (1).{fmt}")
        try:
            await youtube.tag(path, out, meta, cover, fmt)
            return out
        except MediaError as e:
            log.info("tag: %s", e)
            return path

    # ------------------------------------------------------------------ video subtitles
    async def _video_subs(self, job, path: str, workdir: str, url: str, subs: dict, sidecars: list[str]) -> str:
        lang = re.sub(r"[^A-Za-z\-]", "", subs["lang"])[:10]
        if not lang or not url:
            return path
        job.detail = "מוריד כתוביות…"
        sdir = os.path.join(workdir, "subs")
        os.makedirs(sdir, exist_ok=True)
        try:
            await run(subs_args(url, os.path.join(sdir, "s.%(ext)s"), lang), 300)
        except MediaError as e:
            log.info("subtitles: %s", e)
            return path
        found = sorted(glob.glob(os.path.join(sdir, "*.srt")), key=lambda p: (".orig" in p, len(p)))
        if not found:
            job.note = "💬 לא נמצאו בקישור כתוביות בשפה שבחרתם, אז הקובץ נשלח בלעדיהן."
            return path
        srt = found[0]
        if subs.get("mode") == "embed":
            out = os.path.splitext(path)[0] + ".subs" + os.path.splitext(path)[1]
            try:
                await run(embed_subs_args(path, srt, out, lang), 900)
                final = path
                os.replace(out, final)
                return final
            except (MediaError, OSError) as e:
                log.info("embed subtitles: %s; sending a file instead", e)
        side = os.path.splitext(path)[0] + f".{lang}.srt"
        shutil.copyfile(srt, side)
        sidecars.append(side)
        return path

