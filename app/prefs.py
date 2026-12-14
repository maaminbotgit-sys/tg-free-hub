"""Download preferences of every user: the default video quality, the audio format and its quality, and whether to
ask before each download. Used by downloads from links (bot and app) and by song downloads in the music page.

Regular users can pick up to the video quality the admin allows (setting dl_max_quality). Admins: no limit."""
import json

QUALITIES = ("360", "480", "720", "1080", "best")
QUALITY_HE = {"360": "360p", "480": "480p", "720": "720p", "1080": "1080p", "best": "הכי טובה שיש"}
AUDIO_FORMATS = ("mp3", "m4a", "opus")
AUDIO_HE = {"mp3": "MP3", "m4a": "M4A", "opus": "OPUS"}
AUDIO_NOTE = {"mp3": "מתנגן בכל מכשיר ונגן", "m4a": "הקובץ המקורי, בלי המרה, הכי מהיר",
              "opus": "הכי קטן באותה איכות, לא כל נגן תומך"}
BITRATES = (128, 192, 320)
DEFAULTS = {"video": "720", "audio": "mp3", "bitrate": 192, "ask": False}
META = "dlpref:{}"


def rank(q: str) -> int:
    return QUALITIES.index(q) if q in QUALITIES else QUALITIES.index("720")


def allowed_qualities(hub, uid: int) -> tuple[str, ...]:
    if hub.is_admin(uid):
        return QUALITIES
    cap = getattr(hub.s, "dl_max_quality", "720")
    return tuple(q for q in QUALITIES if rank(q) <= rank(cap))


def get(hub, uid: int) -> dict:
    try:
        saved = json.loads(hub.db.meta_get(META.format(uid), "") or "{}")
    except ValueError:
        saved = {}
    p = {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}
    if p["video"] not in QUALITIES:
        p["video"] = DEFAULTS["video"]
    if p["audio"] not in AUDIO_FORMATS:
        p["audio"] = DEFAULTS["audio"]
    if p["bitrate"] not in BITRATES:
        p["bitrate"] = DEFAULTS["bitrate"]
    p["ask"] = bool(p["ask"])
    allowed = allowed_qualities(hub, uid)
    if p["video"] not in allowed:           # the admin lowered the limit after the user picked a higher one
        p["video"] = allowed[-1]
    return p


def set_(hub, uid: int, **changes) -> dict:
    p = get(hub, uid)
    if "video" in changes:
        v = str(changes["video"])
        if v not in allowed_qualities(hub, uid):
            raise ValueError("האיכות הזו לא זמינה לך. המנהל קבע עד " + QUALITY_HE[allowed_qualities(hub, uid)[-1]] + ".")
        p["video"] = v
    if "audio" in changes:
        if changes["audio"] not in AUDIO_FORMATS:
            raise ValueError("פורמט לא מוכר.")
        p["audio"] = changes["audio"]
    if "bitrate" in changes:
        b = int(changes["bitrate"])
        if b not in BITRATES:
            raise ValueError("איכות לא מוכרת.")
        p["bitrate"] = b
    if "ask" in changes:
        p["ask"] = bool(changes["ask"])
    hub.db.meta_set(META.format(uid), json.dumps(p))
    return p


def view(hub, uid: int) -> dict:
    """What the apps show: the current choice and the options this user may pick."""
    p = get(hub, uid)
    return {**p, "qualities": [{"id": q, "label": QUALITY_HE[q]} for q in allowed_qualities(hub, uid)],
            "formats": [{"id": f, "label": AUDIO_HE[f], "note": AUDIO_NOTE[f]} for f in AUDIO_FORMATS],
            "bitrates": list(BITRATES), "max_quality": QUALITY_HE[allowed_qualities(hub, uid)[-1]]}


def audio_label(fmt: str, bitrate: int) -> str:
    return f"{AUDIO_HE.get(fmt, fmt)} {bitrate}" if fmt == "mp3" else AUDIO_HE.get(fmt, fmt)


def cap_quality(hub, uid: int, q: str | None) -> str:
    q = q if q in QUALITIES else get(hub, uid)["video"]
    allowed = allowed_qualities(hub, uid)
    return q if q in allowed else allowed[-1]
