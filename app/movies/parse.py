"""Turn a file name and/or a Telegram caption into a catalog entry.

  "The.Dark.Knight.2008.1080p.BluRay.x264.mkv"            -> The Dark Knight · 2008 · 1080p
  "🎬 הנוקם האפל (2008) | מתורגם"                           -> הנוקם האפל · 2008
  "Breaking.Bad.S02E05.720p.WEB-DL.mkv"                    -> Breaking Bad · series · S2E5
  "פאודה עונה 3 פרק 4"                                      -> פאודה · series · S3E4

Nothing here talks to the network; it must be fast (tens of thousands of rows per catalog build).
"""
import re
import unicodedata

from .. import features

VIDEO_EXT = {"mkv", "mp4", "avi", "mov", "m4v", "wmv", "flv", "webm", "ts", "mpg", "mpeg", "3gp", "m2ts", "vob", "divx", "ogv"}

_HEB = re.compile(r"[֐-׿]")
_LAT = re.compile(r"[A-Za-z]")
_YEAR = re.compile(r"(?<![\d])(19\d\d|20[0-4]\d)(?![\d])(?![-_./]\d{1,2}[-_./]\d{1,2})")
_SXE = re.compile(r"(?<![a-z0-9])s(\d{1,2})[ ._-]?e(\d{1,3})(?![0-9])", re.I)
_NXN = re.compile(r"(?<![\d])(\d{1,2})x(\d{2,3})(?![\d])")
_SEASON_HE = re.compile(r"עונה\s*((?:19|20)\d\d|\d{1,2})(?!\d)")   # 2.51.2: "עונה 2026" is season 2026, not 20
_EP_HE = re.compile(r"פרק\s*(\d{1,3})")
# 2.40.3 episode_short_he: the short forms groups use - "ע3 פ41", "ע'3 פ'41", "ע׳3", "ע-3", "ע3פ41". The letter must stand
# alone (not the end of a word: "שבוע 3" is not a season) and a number follows at once (spaces / ' / - between are fine)
_SEASON_HE_S = re.compile(r"(?<![א-ת])ע\s*['׳\"״]?\s*[-.]?\s*(\d{1,2})(?!\d)")
_EP_HE_S = re.compile(r"(?<![א-ת])פ\s*['׳\"״]?\s*[-.]?\s*(?!(?:19|20)\d\d(?!\d))(\d{1,4})(?!\d)")   # (never a year)
_SEASON_EN = re.compile(r"\bseason\s*(\d{1,2})\b", re.I)
_SEASON_HE_R = re.compile(r"(?<![\w])(\d{1,2})\s*ע(?![א-ת])")      # 2.51.1: "6ע" (typed the other way round), with an episode
_MARK_TOKEN = re.compile(r"^(?:\d{1,4}[עפ]|[עפ]\d{1,4})$")
_EP_EN = re.compile(r"\b(?:episode|ep)\s*(\d{1,3})\b", re.I)
_PART = re.compile(r"(?:\bpart|\bcd|\bpt|חלק)\s*[._-]?\s*(\d)\b", re.I)
_QUALITY = re.compile(r"(?<![a-z0-9])(2160p|4k|uhd|1440p|2k|1080p|1080i|720p|576p|480p|360p|240p)(?![a-z0-9])", re.I)
# everything after the first of these tokens is release junk, not title
_JUNK = re.compile(
    r"(?<![a-z0-9])(2160p|4k|uhd|1080p|1080i|720p|576p|480p|360p|web[ ._-]?dl|web[ ._-]?rip|webrip|hdtv|hdrip|brrip|"
    r"bdrip|blu[ ._-]?ray|dvdrip|dvdscr|dvd|hdcam|camrip|cam|ts(?:rip)?|x26[45]|h[ ._]?26[45]|hevc|avc|xvid|divx|aac\d?|"
    r"ac3|dts|ddp?5[ ._]1|10bit|8bit|hdr10?|dv|imax|remux|proper|repack|extended|unrated|directors[ ._]cut|"
    r"multi|dual|nf|amzn|dsnp|hmax|atvp|yts|yify|rarbg|esub|subs?|hebsub|heb[ ._-]?sub|hebrew|eng|"
    r"internal|limited|complete)(?![a-z0-9])", re.I)
# Hebrew release words that end a title
_JUNK_HE = re.compile(r"(מתורגם|מדובב|תרגום|כתוביות|איכות|להורדה|לצפייה|צפייה ישירה|באיכות|גרסה מלאה|HD\b)")
_LABELLED = re.compile(r"(?:שם\s+ה?(?:סרט|סדרה)|ה?סרט|ה?סדרה|title|movie|series|film)\s*[:：\-–]\s*(.+)", re.I)
_NOISE_LINE = re.compile(r"(t\.me/|https?://|www\.|@\w{4,}|להצטרפות|הצטרפו|ערוץ|קבוצה|join|subscribe|תודה|צפייה מהנה|"
                         r"enjoy|לעוד סרטים|share|שתפו|בקשות|requests?)", re.I)
_GENERIC = {"סרט", "סרטים", "סדרה", "סדרות", "סרט חדש", "פרק", "עונה", "חדש", "video", "movie", "film", "new", "trailer",
            "טריילר", "קטע", "clip", "file", "document"}
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍←-⇿⌀-⏿■-◿]")


_DIGITS = {**{0x0660 + i: str(i) for i in range(10)}, **{0x06F0 + i: str(i) for i in range(10)}}


_BRACKETS = str.maketrans({"《": "(", "》": ")", "〈": "(", "〉": ")", "「": "(", "」": ")", "『": "(", "』": ")", "【": "[",
                           "】": "]", "〔": "(", "〕": ")", "﴾": "(", "﴿": ")"})


def digits(s: str) -> str:
    """bug_he_digits: Arabic-Indic and Persian digits (٢٠١٩ / ۲۰۱۹) count as ordinary digits. 2.51.2: and the other
    brackets ("רקסי המלך 《2019》") as ordinary ones."""
    return (s or "").translate(_DIGITS).translate(_BRACKETS)


def _strip_marks(s: str) -> str:
    s = _EMOJI.sub(" ", s)
    s = re.sub(r"[#*_~`|•►▶︎✔️✅❤️➖➡️⬅️]+", " ", s)
    return s


def _tidy(t: str) -> str:
    t = re.sub(r"[\[\(\{][^\]\)\}]{0,40}[\]\)\}]", " ", t)     # (2008) [HEVC] {group} ...
    t = re.sub(r"[._]+", " ", t)
    t = re.sub(r"\s*[-–|:,;/\\]+\s*$", "", t.strip())
    t = re.sub(r"^\s*[-–|:,;/\\]+\s*", "", t)
    t = re.sub(r"[\s(\[{]+$", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -–'\"")
    return t


def _cut(t: str) -> str:
    """Keep only the title part: cut at the year, at SxxEyy, at release words."""
    cuts = [len(t)]
    rxs = [_SXE, _NXN, _JUNK, _JUNK_HE, _SEASON_HE, _EP_HE, _SEASON_EN, _EP_EN, _PART]
    if features.on("episode_short_he"):
        rxs += [_SEASON_HE_S, _EP_HE_S]
    for rx in rxs:
        m = rx.search(t)
        if m:
            cuts.append(m.start())
    years = [m for m in _YEAR.finditer(t)]
    if years:                                       # a leading year can be the name itself ("1917", "2012")
        m = years[0] if years[0].start() > 1 else (years[1] if len(years) > 1 else None)
        if m:
            cuts.append(m.start())
    return t[:min(cuts)]


# group names, thanks and release leftovers that survive the first cleaning (feature: title_clean_extra)
_EXTRA_NOISE = re.compile(r"(צפייה מהנה|צפיה מהנה|צפייה נעימה|צפיה נעימה|שימו לב|dl[\s._-]?web|web[\s._-]?dl)", re.I)
_LEAD_WORD = re.compile(r"^(?:סרט|סדרה)\s+(?=\S+\s*\S)")
_DUAL = re.compile(r"\s*\\\s*|\s+/\s+")


def _extra_clean(t: str) -> str:
    if not t or not features.on("title_clean_extra"):
        return t
    if not re.search(r"\s", t):                    # "BreakingBad" -> "Breaking Bad" (only names with no spaces at all)
        t = re.sub(r"(?<=[a-z]{2})(?=[A-Z][a-z])|(?<=[a-z])(?=[A-Z][a-z]{2})", " ", t)      # bug_series_nospace: GameOfThrones
    t = _EXTRA_NOISE.sub(" ", t)
    t = _LEAD_WORD.sub("", _tidy(t))
    return _tidy(t)


def split_dual(title: str) -> tuple[str, str]:
    """\"Avengers \\ הנוקמים\" -> (hebrew part, latin part). One side may be empty. Only a mix of scripts is split."""
    parts = [p.strip() for p in _DUAL.split(title or "") if p.strip()]
    if len(parts) < 2:
        return "", ""
    he = next((p for p in parts if _HEB.search(p)), "")
    en = next((p for p in parts if _LAT.search(p) and not _HEB.search(p)), "")
    return (he, en) if he and en else ("", "")


def from_filename(name: str) -> str:
    stem = name.rsplit(".", 1)[0] if "." in name and name.rsplit(".", 1)[1].lower() in VIDEO_EXT else name
    stem = re.sub(r"^\s*[\[\(@][^\]\)]{0,30}[\]\)]\s*", "", stem)      # [Group] or (@channel) prefix
    stem = re.sub(r"^@\w+[\s._-]+", "", stem)
    return _extra_clean(_tidy(_cut(_tidy(stem.replace("_", " ").replace(".", " ")))))


def from_caption(caption: str) -> str:
    if not caption:
        return ""
    text = _strip_marks(caption)
    m = _LABELLED.search(text)
    lines = [m.group(1)] if m else []
    lines += [ln for ln in text.splitlines()]
    for ln in lines:
        ln = ln.strip()
        if not ln or _NOISE_LINE.search(ln):
            continue
        t = _extra_clean(_tidy(_cut(ln)))
        if len(t) < 2 or t.lower() in _GENERIC or not (_HEB.search(t) or _LAT.search(t)):
            continue
        if len(t) > 70:                              # a sentence, not a title
            continue
        return t
    return ""


def norm(title: str) -> str:
    t = unicodedata.normalize("NFKC", digits(title)).lower()
    t = re.sub(r"[֑-ׇ]", "", t)            # niqqud
    t = re.sub(r"['\"`׳״’]", "", t)
    t = re.sub(r"&", " and ", t)
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"^(the|a|an)\s+", "", t.strip())
    return re.sub(r"\s+", " ", t).strip()


def is_video(kind: str, mime: str, file_name: str) -> bool:
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    return kind == "video" or (mime or "").startswith("video/") or ext in VIDEO_EXT


def quality(*texts: str) -> str:
    for t in texts:
        m = _QUALITY.search(t or "")
        if m:
            q = m.group(1).lower()
            return {"4k": "4K", "uhd": "4K", "2160p": "4K", "2k": "1440p"}.get(q, q)
    return ""


def _he_words(t: str) -> set[str]:
    out = set()
    for w in norm(t).split():
        if len(w) < 2 or w.isdigit():
            continue
        out.add(w[1:] if len(w) > 3 and w[0] in "הובלמשכ" else w)
    return out


def clean_he_name(t: str) -> str:
    """2.51.1: a Hebrew file name's title without its loose letters and episode marks at the ends ("ז מ ... 6ע")."""
    w = (t or "").split()
    while w and (_MARK_TOKEN.match(w[-1]) or (len(w[-1]) == 1 and _HEB.search(w[-1]))):
        w.pop()
    while len(w) > 2 and len(w[0]) == 1 and _HEB.search(w[0]):
        w.pop(0)
    return " ".join(w)


_STOP_HE = {"סרט", "סרטים", "הסרט", "מדובב", "מדובבת", "מתורגם", "מתורגמת", "תרגום", "כתוביות", "עברית", "בעברית", "חדש",
            "חדשה", "מלא", "מלאה", "איכות", "גבוהה", "פרק", "פרקים", "עונה", "חלק", "צפייה", "לצפייה", "ישירה", "ישיר",
            "להורדה", "הורדה", "גרסה", "גירסה", "דיבוב", "תת", "סדרה", "הסדרה", "סדרת", "במאי", "קישור"}


_BRAND_HE = {"סרטים", "מדיה", "מדיות", "הפקות", "תרגומים", "פליקס", "טיוי", "קולנוע", "סטודיו"}
_STOP_EN = {"the", "a", "an", "of", "and", "in", "on", "to"}


def same_words(a: str, *others: str) -> bool:
    """2.51.1: two English titles share a word (one of the others)."""
    wa = {w for w in norm(a).split() if w not in _STOP_EN and len(w) > 1}
    if not wa:
        return True
    for o in others:
        wo = {w for w in norm(o or "").split() if w not in _STOP_EN and len(w) > 1}
        if wo and wa & wo:
            return True
    return not any(o for o in others)


def file_he_words(file_name: str, tags=()) -> list[str]:
    """2.51.1: the Hebrew words of a file's own name, in order: without the group's tag at its start (a word or two the
    group puts on every file, learned per group), loose letters, episode / year / quality marks and generic words."""
    stem = file_name or ""
    if "." in stem and stem.rsplit(".", 1)[1].lower() in VIDEO_EXT:
        stem = stem.rsplit(".", 1)[0]
    raw = [t for t in re.split(r"[\s._\-\[\]()]+", digits(stem)) if t]
    heb = [t for t in raw if _HEB.search(t) and not re.search(r"\d", t) and len(norm(t)) > 1 and not _LAT.search(t)]
    if len(heb) > 2 and norm(heb[1]) in _BRAND_HE:
        heb = heb[2:]                                # "נריה סרטים ...", "נתי מדיה ...": the uploader, not the title
    out = [t for t in heb if norm(t) not in _STOP_HE]
    for tag in sorted(tags or (), key=len, reverse=True):
        n = len(tag)
        if len(out) > n and tuple(norm(t) for t in out[:n]) == tuple(tag):
            out = out[n:]
            break
    return out


def caption_conflict(file_name: str, cap_title: str, tags=()) -> list[str]:
    """The file's own Hebrew words when they have not one word in common with the caption's Hebrew title (a file of
    one thing posted under another title's caption), else []."""
    if not cap_title or not _HEB.search(cap_title):
        return []
    fw = file_he_words(file_name, tags)
    if not fw or not any(len(norm(w)) >= 3 for w in fw):
        return []
    cw = _he_words(cap_title)
    if not cw or (_he_words(" ".join(fw)) & cw):
        return []
    return fw


def titles_conflict(a: str, b: str) -> bool:
    """Two Hebrew titles with not one word in common (a file of one thing posted under another one's caption)."""
    wa, wb = _he_words(a), _he_words(b)
    return len(wa) >= 2 and bool(wb) and not (wa & wb)


def parse(file_name: str = "", caption: str = "", tags=()) -> dict | None:
    """-> {title, title_he, title_en, year, type, season, episode, part, quality} or None if nothing usable.
    tags: the group's own tags at the start of its file names (2.51.1, learned per group)."""
    file_name = digits(file_name or "")
    caption = digits(caption or "")
    both = f"{file_name}\n{caption}"
    fn_title = from_filename(file_name) if file_name else ""
    cap_title = from_caption(caption)
    # a file name like "video_2024-01-01.mp4" or "IMG_1234" is not a title
    # "1917 (2019)", "300.2006" (bug_year_title): a number that is the name, with a real year next to it
    numeric_name = bool(re.fullmatch(r"\d{2,4}", fn_title)) and any(y != fn_title for y in _YEAR.findall(file_name))
    if fn_title and not numeric_name and (
            re.fullmatch(r"(video|vid|img|movie|file|document|clip|telegram|tg)[\s\d-]*", fn_title, re.I)
            or not (_HEB.search(fn_title) or _LAT.search(fn_title)) or fn_title.lower() in _GENERIC):
        fn_title = ""
    title_he = next((t for t in (cap_title, fn_title) if t and _HEB.search(t)), "")
    conflict = False
    if features.on("title_conflict_he") and cap_title and file_name:
        fw = caption_conflict(file_name, cap_title, tags)
        if fw:                                       # 2.51.1: the file says what it is; the caption is another title's
            title_he, conflict = " ".join(fw), True
            fn_title = title_he
    title_en = next((t for t in (fn_title, cap_title) if t and (_LAT.search(t) or numeric_name) and not _HEB.search(t)), "")
    if features.on("title_split_dual"):             # "Avengers \\ הנוקמים": each name is searched on its own
        for src in (title_he, title_en):
            he, en = split_dual(src)
            if he and en:
                title_he, title_en = he, en
                break
    title = title_he or title_en
    if not title:
        return None
    both = re.sub(r"[._]+", " ", both)
    season = episode = part = 0
    m = _SXE.search(both) or _NXN.search(both)
    if m:
        season, episode = int(m.group(1)), int(m.group(2))
    else:
        ms, me = _SEASON_HE.search(both) or _SEASON_EN.search(both), _EP_HE.search(both) or _EP_EN.search(both)
        if features.on("episode_short_he"):
            ms = ms or _SEASON_HE_S.search(both)
            me = me or _EP_HE_S.search(both)
        if me and not ms and features.on("title_conflict_he"):
            ms = _SEASON_HE_R.search(both)
        if ms:
            season = int(ms.group(1))
        if me:
            episode = int(me.group(1))
            season = season or 1
    if not season:
        mp = _PART.search(both)
        if mp:
            part = int(mp.group(1))
    first, second = (file_name, caption) if fn_title else (caption, file_name)
    years = [int(y) for y in _YEAR.findall(first)] or ([] if conflict else [int(y) for y in _YEAR.findall(second)])
    if numeric_name or (years and str(years[0]) == title):
        years = [y for y in years if str(y) != title]
    year = years[0] if years else 0
    return {"title": title, "title_he": title_he, "title_en": title_en, "year": year,
            "type": "series" if season or episode else "movie", "season": season, "episode": episode,
            "part": part, "quality": quality(file_name, caption)}
