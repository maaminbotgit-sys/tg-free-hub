"""link_probe (2.31.0): what a link really contains, read without downloading (`yt-dlp -J`).

* video qualities that exist, each with an estimated size (the video stream + the best audio)
* audio only: the formats and bit rates of the SOURCE (a conversion never makes audio better, so these are offered
  as they are; an MP3 conversion is offered once, marked as a conversion)
* the languages of subtitles the link has (and of automatic captions, apart)
"""
from __future__ import annotations

import json

from .common import MediaError, run
from . import net

TIMEOUT = 75


def _size(f: dict, duration: float) -> int:
    n = f.get("filesize") or f.get("filesize_approx")
    if n:
        return int(n)
    tbr = f.get("tbr") or ((f.get("vbr") or 0) + (f.get("abr") or 0))
    return int(tbr * 1000 / 8 * duration) if tbr and duration else 0


def human(n: int) -> str:
    if not n:
        return "גודל לא ידוע"
    if n >= 2**30:
        return f"~{n / 2**30:.1f}GB"
    if n >= 2**20:
        return f"~{n / 2**20:.0f}MB"
    return f"~{max(1, n // 1024)}KB"


def summarize(info: dict) -> dict:
    """yt-dlp's JSON -> {title, duration, videos[], audios[], subs[], auto_subs[], live}."""
    dur = float(info.get("duration") or 0)
    fmts = [f for f in info.get("formats") or [] if f.get("format_id") and f.get("protocol") not in ("mhtml",)]
    audios_raw = [f for f in fmts if f.get("vcodec") in ("none", None) and f.get("acodec") not in ("none", None)]
    best_audio = max(audios_raw, key=lambda f: (f.get("abr") or 0, _size(f, dur)), default=None)
    a_size = _size(best_audio, dur) if best_audio else 0
    by_h: dict[int, dict] = {}
    for f in fmts:
        h = int(f.get("height") or 0)
        if not h or f.get("vcodec") in ("none", None):
            continue
        has_audio = f.get("acodec") not in ("none", None)
        size = _size(f, dur) + (0 if has_audio else a_size)
        cand = {"height": h, "fmt": f["format_id"], "ext": f.get("ext") or "", "vcodec": (f.get("vcodec") or "").split(".")[0],
                "fps": int(f.get("fps") or 0), "size": size, "muxed": has_audio}
        cur = by_h.get(h)
        # per height: prefer mp4/avc (plays everywhere), then the higher bit rate
        rank = (cand["vcodec"] in ("avc1", "h264"), cand["ext"] == "mp4", f.get("tbr") or 0)
        if cur is None or rank > cur["_rank"]:
            cand["_rank"] = rank
            by_h[h] = cand
    videos = [dict((k, v) for k, v in x.items() if k != "_rank") for x in sorted(by_h.values(), key=lambda x: -x["height"])]
    seen = set()
    audios = []
    for f in sorted(audios_raw, key=lambda f: -(f.get("abr") or 0)):
        codec = (f.get("acodec") or "").split(".")[0]
        abr = int(round(f.get("abr") or 0))
        k = (codec, abr // 8)
        if k in seen:
            continue
        seen.add(k)
        audios.append({"fmt": f["format_id"], "ext": f.get("ext") or "", "codec": codec, "abr": abr,
                       "size": _size(f, dur), "lang": f.get("language") or ""})
    subs = sorted((info.get("subtitles") or {}).keys())
    auto = sorted(k for k in (info.get("automatic_captions") or {}).keys() if "-" not in k)
    return {"title": info.get("title") or "", "uploader": info.get("uploader") or info.get("channel") or "",
            "duration": int(dur), "videos": videos, "audios": audios[:6], "subs": [s for s in subs if s != "live_chat"],
            "auto_subs": auto, "live": info.get("live_status") in ("is_live", "is_upcoming"),
            "extractor": info.get("extractor_key") or ""}


CODEC_HE = {"opus": "Opus", "mp4a": "AAC", "aac": "AAC", "mp3": "MP3", "vorbis": "Vorbis", "flac": "FLAC", "ac-3": "AC3",
            "ec-3": "E-AC3"}


def audio_label(a: dict) -> str:
    codec = CODEC_HE.get(a["codec"], a["codec"].upper() or a["ext"].upper())
    return f"{codec} {a['abr']}k" if a["abr"] else codec


def video_label(v: dict) -> str:
    h = v["height"]
    name = "4K" if h >= 2160 else "2K" if h >= 1440 else f"{h}p"
    return f"{name}" + (f" {v['fps']}fps" if v.get("fps", 0) > 30 else "")


async def probe(url: str) -> dict:
    """Read the link without downloading. Raises MediaError (raw text; the caller translates)."""
    net.check_url(url)
    if net.is_direct(url):
        return {"title": url.rsplit("/", 1)[-1][:80], "duration": 0, "videos": [], "audios": [], "subs": [], "auto_subs": [],
                "live": False, "direct": True}
    out, _ = await run(net.ytdlp_base() + ["-J", "--skip-download", url], TIMEOUT)
    try:
        info = json.loads(out)
    except ValueError:
        raise MediaError("could not read the link details") from None
    if info.get("_type") == "playlist":
        entries = [e for e in info.get("entries") or [] if e]
        if not entries:
            raise MediaError("playlist is empty")
        info = entries[0]
    return summarize(info)
