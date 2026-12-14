"""Smart routing: decides WHICH provider to try first.

modes
  smart     - simple questions go to fast/cheap tiers, complex ones (code, long, analysis) to strong tiers;
              free providers are always tried before paid ones
  priority  - plain priority order (the old behaviour)
  fastest   - lowest recent latency first
  cheapest  - lowest price first (free = 0)
  balanced  - spread the load: fewest calls today first

Always applied: a provider over its daily token limit is skipped; a provider whose circuit breaker is open
(repeated server errors) is tried last, not first.
"""
import re

MODES = ("smart", "priority", "fastest", "cheapest", "balanced")
MODE_HE = {"smart": "חכם (לפי סוג השאלה)", "priority": "לפי עדיפות", "fastest": "הכי מהיר",
           "cheapest": "הכי זול", "balanced": "פיזור עומסים"}
TIERS = ("fast", "balanced", "strong")
TIER_HE = {"fast": "מהיר וזול", "balanced": "מאוזן", "strong": "חזק"}

_COMPLEX = re.compile(
    r"```|\bdef \b|\bclass \b|\bimport \b|traceback|exception|שגיא|קוד|תכתוב|תתקן|נתח|ניתוח|הסבר בפירוט|תכנן|"
    r"אלגוריתם|analy[sz]e|debug|implement|refactor|prove|step by step|essay|בפירוט|השווה|סכם את", re.I)


def classify(messages: list[dict], system: str = "") -> str:
    """'simple' | 'complex' - cheap heuristic, no model call."""
    if not messages:
        return "simple"
    last = messages[-1].get("content", "")
    total = sum(len(m.get("content", "")) for m in messages)
    if len(last) > 500 or total > 4000 or _COMPLEX.search(last):
        return "complex"
    return "simple"


def order(rows: list, mode: str, task: str, usage: dict, now: float) -> tuple[list, list[tuple[str, str]]]:
    """rows: provider rows; usage: {provider_id: {calls, tokens_in, tokens_out}} for today.
    Returns (ordered providers, skipped [(name, reason)])."""
    ok, tripped, skipped = [], [], []
    for p in rows:
        if task == "vision" and not p["vision"]:
            skipped.append((p["name"], "לא מוגדר כתומך בתמונות (/setvision)"))
            continue
        u = usage.get(p["id"]) or {}
        limit = p["daily_limit"]
        if limit and (u.get("tokens_in", 0) + u.get("tokens_out", 0)) >= limit:
            skipped.append((p["name"], "הגיע למגבלת הטוקנים היומית"))
            continue
        (tripped if p["breaker_until"] > now else ok).append(p)

    def pri(p):
        return (p["priority"], p["id"])

    if mode == "fastest":
        def key(p): return (p["lat_ms"] or 1500, *pri(p))
    elif mode == "cheapest":
        def key(p): return (p["price_in"] + p["price_out"], *pri(p))
    elif mode == "balanced":
        def key(p): return ((usage.get(p["id"]) or {}).get("calls", 0), *pri(p))
    elif mode == "smart":
        want = (0, 1, 2) if task == "simple" else (2, 1, 0)      # complex and vision: strongest first
        rank = {t: i for i, t in enumerate(TIERS)}

        # free providers first (a paid model answers only when the free ones cannot, or when the user picks it)
        def key(p): return ((p["price_in"] + p["price_out"]) > 0, want.index(rank.get(p["tier"], 1)), *pri(p))
    else:
        key = pri
    return sorted(ok, key=key) + sorted(tripped, key=key), skipped
