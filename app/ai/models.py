"""Model-ID intelligence: keep every provider on a model that exists, and (optionally) on the newest one.

  family("gemini-3.5-flash-lite")  -> "gemini-#-flash-lite"   version -> (3, 5)
  family("claude-sonnet-5-5")      -> "claude-sonnet-#"       version -> (5, 5)
  family("llama-3.3-70b-versatile")-> "llama-#-70b-versatile" version -> (3, 3)

* newer(current, available)        -> the newest STABLE model of the same family, or None
* replacement(current, available, error_text, preset) -> what to use when `current` was retired
* is_retired_error(status, text)   -> True for "model no longer available / not found / decommissioned" errors
* suggestion(text)                 -> the model a provider tells you to use instead ("use models/gemini-3.5-flash-lite")
"""
import re

_NOT_CHAT = re.compile(
    r"embed|tts|audio|image|imagen|veo|lyria|whisper|transcri|moderation|rerank|guard|safeguard|"
    r"live|realtime|dall-?e|omni|computer|robotics|search|learnlm|aqa|banana|translate|native|"
    r"vision-preview|ocr|speech|voice|sora|codex|diffusion|clip|bge|e5-|nomic|instruct-embed", re.I)
_UNSTABLE = re.compile(r"(^|[-_.:/])(preview|exp|experimental|beta|alpha|rc\d*|test|dev|nightly)($|[-_.:/\d])", re.I)
_DATE = re.compile(r"[-_@](?:\d{8}|\d{4}-\d{2}-\d{2}|\d{2}-\d{4}|\d{2}-\d{2}|0\d{3}|1[0-2]\d{2})$")
_RETIRED = re.compile(
    r"no longer (available|supported|served)|not (be )?available to new users|has been (deprecated|decommissioned|"
    r"retired|shut ?down|removed|discontinued)|is (deprecated|decommissioned|retired|discontinued)|model_decommissioned|"
    r"model[_ ]not[_ ]found|(model|models/\S+).{0,60}(not found|does not exist|unknown|invalid|not supported)|"
    r"(unknown|invalid|unsupported) model|no endpoints found|does not exist or you do not have access", re.I)
_SUGGEST = re.compile(
    r"(?:use|switch to|migrate to|replaced by|replacement(?: model)?(?: is)?:?|try|instead,? use)\s+"
    r"(?:the\s+)?(?:model\s+)?[`'\"]?(?:models/)?([A-Za-z][\w.\-:/]*[\w])", re.I)


def clean(mid: str) -> str:
    return (mid or "").strip().removeprefix("models/")


def is_chat(mid: str) -> bool:
    return bool(mid) and not _NOT_CHAT.search(mid)


def is_stable(mid: str) -> bool:
    return not _UNSTABLE.search(mid)


def _strip_date(mid: str) -> tuple[str, bool]:
    m = _DATE.search(mid)
    return (mid[:m.start()], True) if m else (mid, False)


def parse(mid: str) -> tuple[str, tuple, bool]:
    """(family, version, dated). Version numbers are taken from the model id; sizes like 70b stay in the family."""
    mid = clean(mid).lower()
    base, dated = _strip_date(mid)
    prefix, _, last = base.rpartition("/")
    tokens = re.split(r"[-_]", last)
    fam, ver = [], []
    for t in tokens:
        if re.fullmatch(r"\d+(\.\d+)*", t) and not ver_done(fam, ver):
            ver += [int(x) for x in t.split(".")]
            if not fam or fam[-1] != "#":
                fam.append("#")
        elif re.fullmatch(r"v\d+(\.\d+)*", t) and not ver:
            ver += [int(x) for x in t[1:].split(".")]
            fam.append("#")
        elif re.fullmatch(r"(preview|exp|experimental|beta|alpha|rc\d*|test|dev|nightly)", t):
            continue                                    # preview/stable is tracked separately (is_stable)
        else:
            fam.append(t)
    family = (prefix + "/" if prefix else "") + "-".join(fam)
    return family, tuple(ver), dated


def ver_done(fam: list, ver: list) -> bool:
    """Version digits must be contiguous: 'llama-3.3-70b' -> 3.3 (70b is a size), 'claude-sonnet-5-5' -> 5.5."""
    return bool(ver) and bool(fam) and fam[-1] != "#"


def family(mid: str) -> str:
    return parse(mid)[0]


def version(mid: str) -> tuple:
    return parse(mid)[1]


def is_alias(mid: str) -> bool:
    return bool(re.search(r"(^|[-_:])latest$|^chat-latest$|/auto$", clean(mid), re.I))


def newer(current: str, available: list[str]) -> str | None:
    """The newest stable model of the same family as `current`, if it is newer than `current`."""
    current = clean(current)
    if not current or is_alias(current):
        return None
    fam, ver, _ = parse(current)
    if not ver:
        return None
    want_stable = is_stable(current)
    best, best_key = None, None
    for m in available:
        m = clean(m)
        if m == current or not is_chat(m):
            continue
        f, v, dated = parse(m)
        if f != fam or not v or v <= ver:
            continue
        if want_stable and not is_stable(m):
            continue
        key = (v, not dated, is_stable(m))
        if best_key is None or key > best_key:
            best, best_key = m, key
    return best


def suggestion(text: str) -> str | None:
    for m in _SUGGEST.finditer(text or ""):
        cand = clean(m.group(1)).rstrip(".")
        if re.search(r"\d", cand) or "-" in cand:     # looks like a model id, not an English word
            if not re.match(r"(the|a|an|our|your|this|it)$", cand, re.I):
                return cand
    return None


def is_retired_error(status: int, text: str) -> bool:
    return status in (400, 403, 404, 410, 422) and bool(_RETIRED.search(text or ""))


def _keywords(mid: str) -> set[str]:
    return {t for t in re.split(r"[-_./:]", clean(mid).lower()) if t and not t.isdigit() and not re.fullmatch(r"v?\d+(\.\d+)*", t)}


def replacement(current: str, available: list[str], error_text: str = "", preset: dict | None = None) -> str | None:
    """Pick a model to use instead of a retired one. `available` = what the key can use now (may be empty if the
    provider could not be asked; then only the provider's own suggestion or the preset default can be used)."""
    current = clean(current)
    avail = [clean(m) for m in available if is_chat(clean(m))]
    have = set(avail)
    sug = suggestion(error_text)
    if sug and sug != current and (not have or sug in have):
        return sug
    if have:
        n = newer(current, avail)
        if n:
            return n
        fam = family(current)
        same = [m for m in avail if family(m) == fam and m != current and is_stable(m)]
        if same:
            return max(same, key=lambda m: (version(m), not parse(m)[2]))
    if preset:
        menu = [preset.get("model")] + [m["id"] for m in preset.get("models", [])]
        for m in menu:
            if m and m != current and (not have or m in have):
                return m
    if not have:
        return None
    pool = avail
    suf = (preset or {}).get("prefer_suffix")
    if suf and any(m.endswith(suf) for m in pool):
        pool = [m for m in pool if m.endswith(suf)]
    stable = [m for m in pool if is_stable(m) and m != current] or [m for m in pool if m != current]
    if not stable:
        return None
    kw = _keywords(current)
    return max(stable, key=lambda m: (len(kw & _keywords(m)), version(m), not parse(m)[2], -len(m)))


def pretty(mid: str) -> str:
    """'gemini-3.5-flash-lite' -> 'Gemini 3.5 Flash-Lite' (for buttons when the preset has no label)."""
    mid = clean(mid)
    last = mid.split("/")[-1]
    words = []
    for t in last.split("-"):
        if re.fullmatch(r"\d+(\.\d+)*", t):
            if words and re.fullmatch(r"\d+(\.\d+)*", words[-1]):
                words[-1] += "." + t
            else:
                words.append(t)
        elif t in ("gpt", "oss", "ai"):
            words.append(t.upper())
        else:
            words.append(t[:1].upper() + t[1:])
    out = " ".join(words).replace("Flash Lite", "Flash-Lite")
    return out[:40]
