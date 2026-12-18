"""Dynamic multi-provider AI router.

* Providers and API keys live in the DB (keys encrypted) and can be added/removed at runtime.
* Three wire protocols cover practically every model on the market:
    openai    - any OpenAI-compatible endpoint (Groq, Cerebras, OpenRouter, HF, Mistral, DeepSeek, Ollama...)
    gemini    - Google Gemini native API
    anthropic - Anthropic Messages API
* Providers are tried by priority; inside a provider keys are rotated (least recently used first).
* 429 / quota / 5xx / timeouts put the key on a temporary cooldown and the router moves on.
"""
import base64
import contextvars
import json
import logging
import re
import time
from dataclasses import dataclass, field

import httpx

from ..db import DB
from ..security import decrypt, encrypt
from . import models as M
from . import smart
from .presets import PRESETS, RETIRED, model_info, preset_for

log = logging.getLogger("router")
MODELS_TTL = 6 * 3600          # how long a provider's model list is cached

TYPES = ("openai", "gemini", "anthropic")


class ProviderError(Exception):
    def __init__(self, status: int, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.retry_after = retry_after


class AllProvidersFailed(Exception):
    def __init__(self, attempts: list[dict]):
        super().__init__("all AI providers failed")
        self.attempts = attempts


_CALL_TIMEOUT: contextvars.ContextVar = contextvars.ContextVar("ai_call_timeout", default=None)


@dataclass
class ChatResult:
    text: str
    provider: str
    model: str
    attempts: list[dict] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    ms: int = 0
    cost: float = 0.0
    task: str = ""
    provider_id: int = 0
    fallback: bool = False          # the model the user picked failed and another one answered


ERR_HE = {
    "no_keys": "אין לספק מפתחות. הוסף עם /addkey",
    "all_off": "כל המפתחות של הספק כבויים",
}


def explain(attempt: dict) -> str:
    """One failed attempt, in plain Hebrew (for /testai and the admin screens)."""
    st, err = attempt.get("status"), attempt.get("error", "")
    if st in (401, 403):
        return f"המפתח {attempt.get('key', '')} נדחה על ידי הספק (לא תקף או בלי הרשאה). החלף אותו. ({_clip(err, 90)})"
    if st == 429:
        return f"המכסה נגמרה או שיש הגבלת קצב. ינסה שוב לבד. ({_clip(err, 90)})"
    if st in (400, 404) and M.is_retired_error(st, err):
        return f"המודל לא זמין יותר אצל הספק. ({_clip(err, 140)})"
    if st == 504:
        return "הספק לא ענה בזמן"
    return _clip(err, 200) or "נכשל"


def _clip(s: str, n: int = 300) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s[:n]


def _retry_after(resp: httpx.Response) -> float | None:
    v = resp.headers.get("retry-after")
    if v and v.replace(".", "", 1).isdigit():
        return float(v)
    return None


class AIRouter:
    def __init__(self, db: DB, secret: str, client: httpx.AsyncClient, timeout: float = 45.0):
        self.db = db
        self.secret = secret
        self.client = client
        self.timeout = timeout
        self.notify = None          # async fn(text, buttons) -> tells the admins about automatic model changes
        self.on_cooldown = None     # fn(provider, seconds, error) -> notify_key_exhausted (wave 6)
        self.budget_check = None    # fn() -> True when the month's budget is used up (monthly_ai_budget, wave 7)
        self.task_hook = None       # fn(task) -> (provider_id, model) | None  (ai_task_router, wave 8)
        self._quirks: dict[int, set] = {}   # provider id -> request tweaks learned from 400 errors

    # ---------------------------------------------------------------- management
    def add_provider(self, name: str, type_: str, base_url: str, model: str, priority: int = 100,
                     vision: bool = False) -> int:
        if type_ not in TYPES:
            raise ValueError(f"type must be one of {TYPES}")
        if not name.strip() or not model.strip():
            raise ValueError("name and model are required")
        if type_ == "openai" and not base_url.strip():
            raise ValueError("base_url is required for OpenAI-compatible providers")
        if self.db.one("SELECT 1 FROM providers WHERE name=?", (name,)):
            raise ValueError("provider name already exists")
        return self.db.x(
            "INSERT INTO providers(name,type,base_url,model,priority,vision) VALUES(?,?,?,?,?,?)",
            (name.strip(), type_, base_url.strip().rstrip("/"), model.strip(), priority, int(vision)),
        )

    @staticmethod
    def endpoint(p, key: str) -> tuple[str, str]:
        """2.36.0: (base address, key to send). A provider whose address holds {account_id} (Cloudflare) keeps its keys
        as "ACCOUNT_ID:TOKEN": the account goes into the address and only the token is sent."""
        base = (p["base_url"] or "").rstrip("/")
        if "{account_id}" in base:
            acct, _, tok = (key or "").partition(":")
            if tok:
                return base.replace("{account_id}", acct.strip()), tok.strip()
        return base, key

    def add_from_preset(self, preset: str, key: str | None = None, label: str = "") -> int:
        p = PRESETS.get(preset)
        if not p or preset == "custom":
            raise ValueError("unknown preset")
        row = self.db.one("SELECT id FROM providers WHERE name=?", (preset,))
        if row:
            pid = row["id"]
        else:
            pid = self.add_provider(preset, p["type"], p["base_url"], p["model"], p["priority"], bool(p.get("vision")))
            self._apply_model_meta(pid, preset, p["model"])
        if key:
            self.add_key(pid, key, label)
        return pid

    def update_provider(self, pid: int, **fields) -> None:
        allowed = {"model", "base_url", "priority", "enabled", "name", "tier", "price_in", "price_out", "daily_limit", "vision"}
        if fields.get("tier") is not None and fields["tier"] not in smart.TIERS:
            raise ValueError("tier must be fast / balanced / strong")
        for numeric in ("price_in", "price_out", "daily_limit"):
            if fields.get(numeric) is not None and float(fields[numeric]) < 0:
                raise ValueError(f"{numeric} cannot be negative")
        if fields.get("model"):
            self.set_model(pid, fields.pop("model"), "שינוי ידני")
        sets, args = [], []
        for k, v in fields.items():
            if k in allowed and v is not None:
                sets.append(f"{k}=?")
                args.append(v.strip().rstrip("/") if k == "base_url" else v)
        if sets:
            args.append(pid)
            self.db.x(f"UPDATE providers SET {', '.join(sets)} WHERE id=?", tuple(args))

    def _apply_model_meta(self, pid: int, preset_key: str | None, model: str) -> None:
        """tier + price of a known model (so 'smart' and 'cheapest' routing and the cost numbers are right)."""
        info = model_info(preset_key, model)
        if info:
            self.db.x("UPDATE providers SET tier=?, price_in=?, price_out=? WHERE id=?",
                      (info["tier"], float(info["price"][0]), float(info["price"][1]), pid))
        elif preset_key and PRESETS[preset_key].get("tier"):
            self.db.x("UPDATE providers SET tier=? WHERE id=?", (PRESETS[preset_key]["tier"], pid))

    def set_model(self, pid: int, model: str, reason: str = "") -> str:
        """Switch a provider's default model; remembers the previous one (undo). Returns the old model."""
        p = self.db.one("SELECT * FROM providers WHERE id=?", (pid,))
        if not p:
            raise ValueError("provider not found")
        old = p["model"]
        model = M.clean(model)
        if model and model != old:
            self.db.x("UPDATE providers SET model=? WHERE id=?", (model, pid))
            key, _ = preset_for(p["name"], p["base_url"])
            self._apply_model_meta(pid, key, model)
            self.db.meta_set(f"model_prev:{pid}", old)
            self._log_model_event(p["name"], old, model, reason)
        return old

    def _log_model_event(self, provider: str, old: str, new: str, reason: str) -> None:
        try:
            ev = json.loads(self.db.meta_get("model_events", "") or "[]")
        except ValueError:
            ev = []
        ev = (ev + [{"t": time.time(), "provider": provider, "old": old, "new": new, "reason": reason}])[-20:]
        self.db.meta_set("model_events", json.dumps(ev, ensure_ascii=False))

    def model_events(self, since: float = 0) -> list[dict]:
        try:
            return [e for e in json.loads(self.db.meta_get("model_events", "") or "[]") if e["t"] >= since]
        except (ValueError, KeyError, TypeError):
            return []

    def delete_provider(self, pid: int) -> None:
        self.db.x("DELETE FROM providers WHERE id=?", (pid,))

    def add_key(self, pid: int, key: str, label: str = "") -> int:
        key = key.strip()
        if len(key) < 8 or re.search(r"\s", key):
            raise ValueError("that does not look like an API key")
        if not self.db.one("SELECT 1 FROM providers WHERE id=?", (pid,)):
            raise ValueError("provider not found")
        for r in self.db.q("SELECT key_enc FROM api_keys WHERE provider_id=?", (pid,)):
            try:
                if decrypt(self.secret, r["key_enc"]) == key:
                    raise ValueError("this key already exists for the provider")
            except ValueError as e:
                if "already exists" in str(e):
                    raise
        shown = key.rsplit(":", 1)[-1] if ":" in key else key          # Cloudflare: the token, not the account
        hint = f"{shown[:4]}…{shown[-4:]}"
        return self.db.x(
            "INSERT INTO api_keys(provider_id,label,key_enc,hint) VALUES(?,?,?,?)",
            (pid, label.strip(), encrypt(self.secret, key), hint),
        )

    def update_key(self, kid: int, enabled: bool | None = None, label: str | None = None, reset: bool = False):
        if enabled is not None:
            self.db.x("UPDATE api_keys SET enabled=? WHERE id=?", (1 if enabled else 0, kid))
        if label is not None:
            self.db.x("UPDATE api_keys SET label=? WHERE id=?", (label, kid))
        if reset:
            self.db.x("UPDATE api_keys SET cooldown_until=0, fails=0, last_error='' WHERE id=?", (kid,))

    def delete_key(self, kid: int) -> None:
        self.db.x("DELETE FROM api_keys WHERE id=?", (kid,))

    def list_providers(self) -> list[dict]:
        now = time.time()
        out = []
        for p in self.db.q("SELECT * FROM providers ORDER BY priority, id"):
            keys = []
            for k in self.db.q("SELECT * FROM api_keys WHERE provider_id=? ORDER BY id", (p["id"],)):
                cd = max(0, int(k["cooldown_until"] - now))
                keys.append({
                    "id": k["id"], "label": k["label"], "hint": k["hint"], "enabled": bool(k["enabled"]),
                    "cooldown": cd, "uses": k["uses"], "fails": k["fails"], "last_error": k["last_error"],
                })
            u = self._today_usage().get(p["id"], {})
            out.append({
                "id": p["id"], "name": p["name"], "type": p["type"], "base_url": p["base_url"],
                "model": p["model"], "priority": p["priority"], "enabled": bool(p["enabled"]), "keys": keys,
                "tier": p["tier"], "price_in": p["price_in"], "price_out": p["price_out"],
                "daily_limit": p["daily_limit"], "lat_ms": int(p["lat_ms"]), "vision": bool(p["vision"]),
                "breaker": max(0, int(p["breaker_until"] - now)),
                "today": {"calls": u.get("calls", 0), "tokens": u.get("tokens_in", 0) + u.get("tokens_out", 0),
                          "cost": round(u.get("cost", 0.0), 4)},
            })
        return out

    # ---------------------------------------------------------------- routing mode / usage
    def mode(self) -> str:
        m = self.db.meta_get("router_mode", "smart")
        return m if m in smart.MODES else "smart"

    def set_mode(self, mode: str) -> None:
        if mode not in smart.MODES:
            raise ValueError("mode must be one of: " + ", ".join(smart.MODES))
        self.db.meta_set("router_mode", mode)

    @staticmethod
    def _day() -> str:
        return time.strftime("%Y-%m-%d")

    def _today_usage(self) -> dict:
        rows = self.db.q("SELECT * FROM usage_daily WHERE day=?", (self._day(),))
        return {r["provider_id"]: dict(r) for r in rows}

    def usage_report(self) -> list[dict]:
        """Lifetime + today per provider (for /usage and the admin screen)."""
        today = self._today_usage()
        out = []
        for p in self.db.q("SELECT * FROM providers ORDER BY priority, id"):
            tot = self.db.one("SELECT COALESCE(SUM(calls),0) c, COALESCE(SUM(tokens_in),0) i, COALESCE(SUM(tokens_out),0) o, "
                              "COALESCE(SUM(cost),0) k FROM usage_daily WHERE provider_id=?", (p["id"],))
            t = today.get(p["id"], {})
            out.append({"name": p["name"], "model": p["model"], "tier": p["tier"], "lat_ms": int(p["lat_ms"]),
                        "today_calls": t.get("calls", 0), "today_tokens": t.get("tokens_in", 0) + t.get("tokens_out", 0),
                        "today_cost": round(t.get("cost", 0.0), 4), "total_calls": tot["c"],
                        "total_tokens": tot["i"] + tot["o"], "total_cost": round(tot["k"], 4),
                        "daily_limit": p["daily_limit"], "breaker": max(0, int(p["breaker_until"] - time.time()))})
        return out

    def _record(self, p, tin: int, tout: int, ms: int, pin: float | None = None, pout: float | None = None) -> float:
        pin = p["price_in"] if pin is None else pin
        pout = p["price_out"] if pout is None else pout
        cost = (tin * pin + tout * pout) / 1_000_000
        lat = ms if not p["lat_ms"] else 0.7 * p["lat_ms"] + 0.3 * ms
        self.db.x("UPDATE providers SET lat_ms=?, fail_streak=0, breaker_until=0 WHERE id=?", (lat, p["id"]),
                  mark_dirty=False)
        self.db.x("INSERT INTO usage_daily(day,provider_id,calls,tokens_in,tokens_out,cost) VALUES(?,?,1,?,?,?) "
                  "ON CONFLICT(day,provider_id) DO UPDATE SET calls=calls+1, tokens_in=tokens_in+excluded.tokens_in, "
                  "tokens_out=tokens_out+excluded.tokens_out, cost=cost+excluded.cost",
                  (self._day(), p["id"], tin, tout, cost), mark_dirty=False)
        return cost

    def _provider_failed(self, p, err: "ProviderError") -> None:
        """Circuit breaker: repeated server/network failures take the provider out of the front of the line."""
        if err.status in (429, 400, 401, 403, 404):
            return  # key-level or request-level problems are handled per key
        streak = self.db.one("SELECT fail_streak FROM providers WHERE id=?", (p["id"],))["fail_streak"] + 1   # fresh value: p is a snapshot
        until = time.time() + min(120 * 2 ** max(0, streak - 3), 900) if streak >= 3 else 0
        self.db.x("UPDATE providers SET fail_streak=?, breaker_until=? WHERE id=?", (streak, until, p["id"]),
                  mark_dirty=False)

    def seed(self, spec: str) -> int:
        """spec = 'gemini:KEY,groq:KEY' - used once on first boot."""
        n = 0
        for part in (spec or "").split(","):
            if ":" not in part:
                continue
            preset, key = part.split(":", 1)
            try:
                self.add_from_preset(preset.strip(), key.strip(), "seed")
                n += 1
            except ValueError:
                pass
        return n

    def has_any_key(self) -> bool:
        return bool(self.db.one("SELECT 1 FROM api_keys WHERE enabled=1"))

    # ---------------------------------------------------------------- calling
    async def chat(self, messages: list[dict], system: str = "", only_provider: int | None = None,
                   max_tokens: int = 1024, task: str | None = None,
                   images: list[tuple[str, bytes]] | None = None,
                   prefer: tuple[int, str] | None = None, test: bool = False,
                   timeout: float | None = None) -> ChatResult:
        """images=[(mime, bytes)] are attached to the LAST user message. Image requests only go to providers
        flagged vision=1 (see /setvision).
        prefer=(provider_id, model): try exactly that model first (the user's pick in /model); if it fails the normal
        routing takes over and the result has fallback=True.
        test=True (connection test): keys that are resting after an error are tried too.
        timeout: seconds per provider call for long answers (an app written by the AI); default: AI_TIMEOUT."""
        token = _CALL_TIMEOUT.set(timeout)
        try:
            return await self._chat(messages, system, only_provider, max_tokens, task, images, prefer, test)
        finally:
            _CALL_TIMEOUT.reset(token)

    def _t(self) -> float:
        return max(self.timeout, _CALL_TIMEOUT.get() or 0)

    async def _chat(self, messages, system, only_provider, max_tokens, task, images, prefer, test) -> ChatResult:
        attempts: list[dict] = []
        if images:
            task = "vision"
        now = time.time()
        plan: list[tuple] = []                                   # (provider row, model override or None)
        if only_provider:                                        # connection test: no routing, no filters
            plan = [(p, None) for p in self.db.q("SELECT * FROM providers WHERE enabled=1 AND id=?", (only_provider,))]
            task = task or "simple"
        else:
            task = task or smart.classify(messages, system)
            if not prefer and self.task_hook is not None:       # ai_task_router: a model chosen for this kind of task
                try:
                    prefer = self.task_hook(task)
                except Exception:  # noqa: BLE001
                    prefer = None
            if prefer:
                row = self.db.one("SELECT * FROM providers WHERE enabled=1 AND id=?", (int(prefer[0]),))
                alias = self.db.meta_get(f"model_alias:{prefer[0]}:{M.clean(prefer[1])}", "")
                if alias:                                        # the picked model was retired earlier
                    prefer = (prefer[0], alias)
                if row and (task != "vision" or row["vision"] or self._model_vision(row, prefer[1])):
                    plan.append((row, M.clean(prefer[1]) or None))
                elif prefer:
                    attempts.append({"provider": f"#{prefer[0]}", "error": "המודל שבחרת לא זמין (הספק כבוי או נמחק)"})
            providers, skipped = smart.order(self.db.q("SELECT * FROM providers WHERE enabled=1"), self.mode(),
                                             task, self._today_usage(), now)
            attempts += [{"provider": n, "error": why} for n, why in skipped]
            plan += [(p, None) for p in providers]
        preferred = plan[0] if prefer and plan and plan[0][1] is not None else None
        seen: set = set()
        for p, override in plan:
            model = override or p["model"]
            if (p["id"], model) in seen:
                continue
            seen.add((p["id"], model))
            now = time.time()
            if not test and self.budget_check and (p["price_in"] + p["price_out"]) > 0 and self.budget_check():
                attempts.append({"provider": p["name"], "error": "התקציב החודשי נוצל (מודלים בתשלום עצורים)"})
                continue                              # monthly_ai_budget: only free models until next month
            if test:
                keys = self.db.q("SELECT * FROM api_keys WHERE provider_id=? AND enabled=1 ORDER BY last_used ASC, id ASC",
                                 (p["id"],))
            else:
                keys = self.db.q(
                    "SELECT * FROM api_keys WHERE provider_id=? AND enabled=1 AND cooldown_until<=? "
                    "ORDER BY last_used ASC, id ASC", (p["id"], now))
            if not keys:
                attempts.append({"provider": p["name"], "error": self._why_no_keys(p["id"])})
                continue
            tried = 0
            replaced = False
            for k in keys:
                if tried >= 3:
                    break
                tried += 1
                t0 = time.time()
                try:
                    api_key = decrypt(self.secret, k["key_enc"])
                    pm = dict(p)
                    pm["model"] = model
                    text, usage = await self._call(pm, api_key, messages, system, max_tokens, images)
                except ProviderError as e:
                    if not replaced and M.is_retired_error(e.status, e.message):
                        replaced = True
                        new = await self._replace_retired(p, model, api_key, e.message, is_default=override is None)
                        if new:
                            attempts.append({"provider": p["name"], "key": k["hint"], "status": e.status,
                                             "error": f"המודל {model} הוחלף ב-{new}"})
                            model = new
                            seen.add((p["id"], model))
                            try:
                                pm["model"] = model
                                t0 = time.time()
                                text, usage = await self._call(pm, api_key, messages, system, max_tokens, images)
                            except ProviderError as e2:
                                e = e2
                            else:
                                return self._success(p, model, k, t0, text, usage, messages, system, images,
                                                     attempts, task, preferred, override)
                    self._penalize(k, e)
                    self._provider_failed(p, e)
                    attempts.append({"provider": p["name"], "key": k["hint"], "status": e.status, "error": e.message})
                    if e.status in (400, 404):  # bad model / request: other keys won't help
                        break
                    continue
                except ValueError as e:  # decrypt failure
                    attempts.append({"provider": p["name"], "key": k["hint"], "error": str(e)})
                    continue
                return self._success(p, model, k, t0, text, usage, messages, system, images, attempts, task,
                                     preferred, override)
        raise AllProvidersFailed(attempts)

    async def stream(self, messages: list[dict], system: str = "", prefer: tuple[int, str] | None = None, on_delta=None,
                     max_tokens: int = 1024) -> ChatResult:
        """ai_streaming_reply: the answer as it is written (OpenAI-compatible providers only). on_delta(text_so_far) is awaited
        every few words. Any problem raises, and the caller falls back to chat()."""
        import json as _json
        task = smart.classify(messages, system)
        now = time.time()
        rows = []
        if prefer:
            r = self.db.one("SELECT * FROM providers WHERE enabled=1 AND id=?", (int(prefer[0]),))
            if r:
                rows.append((r, M.clean(prefer[1]) or None))
        providers, _ = smart.order(self.db.q("SELECT * FROM providers WHERE enabled=1"), self.mode(), task, self._today_usage(), now)
        rows += [(p, None) for p in providers]
        for p, override in rows:
            if p["type"] != "openai" or (p["price_in"] + p["price_out"] > 0 and self.budget_check and self.budget_check()):
                continue
            k = self.db.one("SELECT * FROM api_keys WHERE provider_id=? AND enabled=1 AND cooldown_until<=? ORDER BY last_used ASC, id ASC",
                            (p["id"], now))
            if not k:
                continue
            model = override or p["model"]
            if self._reasoning(model):
                continue                                    # thinking models: no live text worth showing
            key = decrypt(self.secret, k["key_enc"])
            body = {"model": model, "stream": True, "max_tokens": max_tokens,
                    "messages": ([{"role": "system", "content": system}] if system else []) + list(messages)}
            t0 = time.time()
            text, last = "", 0.0
            base, key = self.endpoint(p, key)
            async with self.client.stream("POST", base + "/chat/completions",
                                          headers={"Authorization": f"Bearer {key}"}, json=body, timeout=self._t()) as r:
                if r.status_code != 200:
                    raise ProviderError(r.status_code, "stream refused")
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        d = (_json.loads(data).get("choices") or [{}])[0].get("delta") or {}
                    except ValueError:
                        continue
                    piece = d.get("content") or ""
                    if piece:
                        text += piece
                        if on_delta and time.time() - last > 1.2:
                            last = time.time()
                            await on_delta(text)
            if not text.strip():
                raise ProviderError(502, "empty stream")
            preferred = (p, override) if override else None
            return self._success(p, model, k, t0, text, None, messages, system, None, [], task, preferred, override)
        raise AllProvidersFailed([{"provider": "-", "error": "no provider for streaming"}])

    def _success(self, p, model, k, t0, text, usage, messages, system, images, attempts, task, preferred, override):
        ms = int((time.time() - t0) * 1000)
        tin, tout = usage or (self._estimate(messages, system) + 1000 * len(images or []), max(1, len(text) // 3))
        pin, pout = p["price_in"], p["price_out"]
        if override and override != p["model"]:                  # a picked model has its own price
            key, _ = preset_for(p["name"], p["base_url"])
            info = model_info(key, override)
            if info:
                pin, pout = info["price"]
        cost = self._record(p, tin, tout, ms, pin, pout)
        self.db.x("UPDATE api_keys SET uses=uses+1, last_used=?, fails=0, last_error='' WHERE id=?",
                  (time.time(), k["id"]), mark_dirty=False)
        fallback = bool(preferred) and (p["id"], model) != (preferred[0]["id"], preferred[1])
        return ChatResult(text=text, provider=p["name"], model=model, attempts=attempts, tokens_in=tin,
                          tokens_out=tout, ms=ms, cost=cost, task=task, provider_id=p["id"], fallback=fallback)

    def _why_no_keys(self, pid: int) -> str:
        rows = self.db.q("SELECT * FROM api_keys WHERE provider_id=?", (pid,))
        if not rows:
            return ERR_HE["no_keys"]
        on = [r for r in rows if r["enabled"]]
        if not on:
            return ERR_HE["all_off"]
        wait = min(int(r["cooldown_until"] - time.time()) for r in on)
        bad = [r for r in on if r["last_error"].startswith(("401", "403"))]
        if bad and len(bad) == len(on):
            return (f"המפתח {bad[0]['hint']} נדחה על ידי הספק (לא תקף). החלף אותו או אפס אותו אחרי תיקון. "
                    f"({_clip(bad[0]['last_error'], 80)})")
        return f"כל המפתחות במנוחה אחרי שגיאה (עוד {max(wait, 0)} שניות)"

    def _model_vision(self, p, model: str) -> bool:
        key, preset = preset_for(p["name"], p["base_url"])
        return bool(preset and preset.get("vision"))

    async def _replace_retired(self, p, model: str, api_key: str, error_text: str, is_default: bool) -> str | None:
        """The provider says `model` is gone: find what to use instead, switch to it (if it was the provider's own
        model) and tell the admins. Returns the new model id or None."""
        key, preset = preset_for(p["name"], p["base_url"])
        try:
            avail = await self._fetch_models(p, api_key)
            self._cache_models(p["id"], avail)
        except Exception:  # noqa: BLE001 - the list is a bonus; the provider's own suggestion still works
            avail = []
        new = M.replacement(model, avail, error_text, preset)
        if not new or new == model:
            return None
        if not is_default:
            self.db.meta_set(f"model_alias:{p['id']}:{model}", new)
        if is_default:
            self.set_model(p["id"], new, "המודל הקודם הוצא משימוש אצל הספק")
            await self._tell(f"🔁 הספק {p['name']}: המודל {model} כבר לא זמין, ועברתי לבד ל-{new}.\n"
                             f"הסיבה מהספק: {_clip(error_text, 160)}",
                             [[{"text": f"↩️ החזר ל-{model}"[:60], "callback_data": f"ad:mdlundo:{p['id']}"}]])
        return new

    async def _tell(self, text: str, buttons=None) -> None:
        if self.notify:
            try:
                await self.notify(text, buttons)
            except Exception as e:  # noqa: BLE001
                log.warning("notify failed: %s", e)

    # ---------------------------------------------------------------- keeping models current
    def migrate_retired(self) -> list[tuple[str, str, str]]:
        """Startup: providers still on a model id we already know is retired move to the preset default."""
        out = []
        for p in self.db.q("SELECT * FROM providers"):
            key, preset = preset_for(p["name"], p["base_url"])
            if key and p["model"] in RETIRED.get(key, set()) and preset.get("model") and preset["model"] != p["model"]:
                self.set_model(p["id"], preset["model"], "המודל הוצא משימוש אצל הספק")
                out.append((p["name"], p["model"], preset["model"]))
        return out

    def auto_upgrade_on(self) -> bool:
        return self.db.meta_get("auto_model_upgrade", "1") == "1"

    def set_auto_upgrade(self, on: bool) -> None:
        self.db.meta_set("auto_model_upgrade", "1" if on else "0")

    def _cache_models(self, pid: int, ids: list[str]) -> None:
        if ids:
            self.db.meta_set(f"models_cache:{pid}", json.dumps({"t": time.time(), "ids": ids}))

    def cached_models(self, pid: int) -> list[str]:
        try:
            return json.loads(self.db.meta_get(f"models_cache:{pid}", "") or "{}").get("ids", [])
        except ValueError:
            return []

    async def refresh_models(self, upgrade: bool | None = None) -> list[dict]:
        """Ask every provider what it serves now. A provider whose model disappeared is moved to a replacement; with
        auto-upgrade on, a newer version of the same model family replaces the current one. Returns the changes."""
        upgrade = self.auto_upgrade_on() if upgrade is None else upgrade
        changes = []
        for p in self.db.q("SELECT * FROM providers WHERE enabled=1"):
            k = self.db.one("SELECT * FROM api_keys WHERE provider_id=? AND enabled=1 ORDER BY cooldown_until, id LIMIT 1",
                            (p["id"],))
            if not k:
                continue
            try:
                avail = await self._fetch_models(p, decrypt(self.secret, k["key_enc"]))
            except Exception as e:  # noqa: BLE001
                log.info("model list failed for %s: %s", p["name"], e)
                continue
            if not avail:
                continue
            self._cache_models(p["id"], avail)
            key, preset = preset_for(p["name"], p["base_url"])
            cur = p["model"]
            new, why = None, ""
            if key and cur not in avail and not M.is_alias(cur):     # known providers only: gateways list aliases
                new, why = M.replacement(cur, avail, "", preset), "המודל כבר לא מופיע אצל הספק"
            elif upgrade and key:
                new, why = M.newer(cur, avail), "גרסה חדשה יותר של אותו מודל"
            if new and new != cur:
                self.set_model(p["id"], new, why)
                changes.append({"provider": p["name"], "pid": p["id"], "old": cur, "new": new, "why": why})
        for c in changes:
            await self._tell(f"⬆️ {c['provider']}: עברתי מ-{c['old']} ל-{c['new']} ({c['why']}).",
                             [[{"text": f"↩️ החזר ל-{c['old']}"[:60], "callback_data": f"ad:mdlundo:{c['pid']}"}]])
        self.db.meta_set("models_checked", str(time.time()))
        return changes

    def undo_model(self, pid: int) -> tuple[str, str] | None:
        prev = self.db.meta_get(f"model_prev:{pid}", "")
        p = self.db.one("SELECT * FROM providers WHERE id=?", (pid,))
        if not prev or not p:
            return None
        cur = self.set_model(pid, prev, "החזרה ידנית")
        return cur, prev

    # ---------------------------------------------------------------- the model picker
    def catalog(self, admin: bool = True, paid_for_all: bool = False) -> list[dict]:
        """Every model a user can pick right now: the curated menu of each configured provider, plus its current
        model. paid models are offered to admins (or to everyone when paid_for_all)."""
        out = []
        for p in self.db.q("SELECT * FROM providers WHERE enabled=1 ORDER BY priority, id"):
            if not self.db.one("SELECT 1 FROM api_keys WHERE provider_id=? AND enabled=1", (p["id"],)):
                continue
            key, preset = preset_for(p["name"], p["base_url"])
            menu = list((preset or {}).get("models", []))
            cached = set(self.cached_models(p["id"]))
            if cached:                                   # hide curated models this key cannot use
                menu = [m for m in menu if m["id"] in cached]
            ids = [m["id"] for m in menu]
            if p["model"] not in ids:
                menu.insert(0, {"id": p["model"], "label": M.pretty(p["model"]), "tier": p["tier"],
                                "price": (p["price_in"], p["price_out"]),
                                "paid": (p["price_in"] + p["price_out"]) > 0 or bool((preset or {}).get("paid"))})
            for m in menu:
                paid = bool(m.get("paid"))
                if paid and not (admin or paid_for_all):
                    continue
                out.append({"provider_id": p["id"], "provider": p["name"],
                            "provider_title": (preset or {}).get("title", p["name"]).replace(" (בתשלום)", ""),
                            "model": m["id"], "label": m.get("label") or M.pretty(m["id"]),
                            "tier": m.get("tier", "balanced"), "paid": paid, "free": bool(m.get("free")),
                            "price": list(m.get("price", (0, 0))), "default": m["id"] == p["model"]})
        return out

    def get_pref(self, uid: int) -> tuple[int, str] | None:
        raw = self.db.meta_get(f"pref_model:{uid}", "")
        if "|" not in raw:
            return None
        pid, model = raw.split("|", 1)
        return (int(pid), model) if pid.isdigit() else None

    def set_pref(self, uid: int, pid: int | None, model: str = "") -> None:
        self.db.meta_set(f"pref_model:{uid}", f"{pid}|{model}" if pid else "")

    @staticmethod
    def _estimate(messages: list[dict], system: str) -> int:
        return max(1, (sum(len(m.get("content", "")) for m in messages) + len(system)) // 3)

    def _penalize(self, key_row, err: ProviderError) -> None:
        fails = key_row["fails"] + 1
        if err.status == 429:
            cd = err.retry_after or min(60 * (2 ** min(fails - 1, 5)), 3600)
        elif err.status in (401, 403):
            cd = 24 * 3600
        elif err.status in (400, 404):
            cd = 0
        else:
            cd = 30
        self.db.x(
            "UPDATE api_keys SET fails=?, cooldown_until=?, last_used=?, last_error=? WHERE id=?",
            (fails, time.time() + cd if cd else 0, time.time(), f"{err.status}: {err.message}"[:300], key_row["id"]),
            mark_dirty=False,
        )
        if cd and self.on_cooldown:
            try:
                p = self.db.one("SELECT name FROM providers WHERE id=?", (key_row["provider_id"],))
                self.on_cooldown(p["name"] if p else "?", cd, f"{err.status}: {err.message}"[:120])
            except Exception:  # noqa: BLE001 - a notification never breaks routing
                pass

    async def _call(self, p, api_key: str, messages: list[dict], system: str, max_tokens: int, images=None):
        """Returns (text, (tokens_in, tokens_out) | None)."""
        t = p["type"]
        try:
            if t == "openai":
                return await self._openai(p, api_key, messages, system, max_tokens, images)
            if t == "gemini":
                return await self._gemini(p, api_key, messages, system, max_tokens, images)
            if t == "anthropic":
                return await self._anthropic(p, api_key, messages, system, max_tokens, images)
        except httpx.TimeoutException:
            raise ProviderError(504, "timeout")
        except httpx.HTTPError as e:
            raise ProviderError(502, _clip(f"network error: {type(e).__name__}"))
        raise ProviderError(400, f"unknown provider type {t}")

    @staticmethod
    def _fail(resp: httpx.Response):
        msg = _clip(resp.text)
        try:
            j = resp.json()
            err = j.get("error", j) if isinstance(j, dict) else j
            if isinstance(err, dict):
                msg = _clip(str(err.get("message") or err))
        except ValueError:
            pass
        status = resp.status_code
        # Some providers signal quota exhaustion with 403/400; treat as rate limit.
        if status in (400, 403) and re.search(r"quota|rate.?limit|resource.?exhausted", msg, re.I):
            status = 429
        raise ProviderError(status, msg, _retry_after(resp))

    @staticmethod
    def _with_images_openai(messages, images):
        if not images:
            return list(messages)
        msgs = [dict(m) for m in messages]
        last = msgs[-1]
        parts = [{"type": "text", "text": last["content"]}]
        for mime, data in images:
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}})
        last["content"] = parts
        return msgs

    @staticmethod
    def _reasoning(model: str) -> bool:
        m = (model or "").lower().split("/")[-1]
        return "gpt-oss" in m or m.startswith(("gpt-5", "gpt-6", "gpt-7", "o1", "o3", "o4")) or "reasoner" in m

    async def _openai(self, p, key, messages, system, max_tokens, images=None):
        msgs = ([{"role": "system", "content": system}] if system else []) + self._with_images_openai(messages, images)
        model = p["model"]
        base, key = self.endpoint(p, key)
        quirks = self._quirks.setdefault(p["id"], set())
        if "api.openai.com" in (p["base_url"] or ""):
            quirks |= {"mct", "notemp"}
        for _ in range(4):
            body = {"model": model, "messages": msgs, "max_tokens": max_tokens, "temperature": 0.7}
            if self._reasoning(model):
                body["max_tokens"] = max_tokens + 1536          # thinking tokens come out of the same budget
                body.pop("temperature")
                if "noeffort" not in quirks and "gpt-oss" in model.lower():
                    body["reasoning_effort"] = "low"
            if "mct" in quirks:
                body["max_completion_tokens"] = body.pop("max_tokens")
            if "notemp" in quirks:
                body.pop("temperature", None)
            r = await self.client.post(
                base + "/chat/completions",
                headers={"Authorization": f"Bearer {key}"}, json=body, timeout=self._t(),
            )
            if r.status_code == 400:                       # learn what this endpoint refuses, then retry once per quirk
                t = (getattr(r, "text", "") or "").lower()
                learned = None
                if "max_completion_tokens" in t and "mct" not in quirks:
                    learned = "mct"
                elif "temperature" in t and "notemp" not in quirks and "temperature" in body:
                    learned = "notemp"
                elif "reasoning_effort" in t and "noeffort" not in quirks and "reasoning_effort" in body:
                    learned = "noeffort"
                if learned:
                    quirks.add(learned)
                    continue
            break
        if r.status_code != 200:
            self._fail(r)
        try:
            j = r.json()
            u = j.get("usage") or {}
            usage = (int(u["prompt_tokens"]), int(u["completion_tokens"])) if "prompt_tokens" in u else None
            text = j["choices"][0]["message"].get("content") or ""
            if isinstance(text, list):                     # some gateways return content parts
                text = "".join(x.get("text", "") for x in text if isinstance(x, dict))
            if not text.strip():
                raise ProviderError(502, "empty answer (the model used all its tokens for thinking)")
            return text, usage
        except (KeyError, IndexError, ValueError, TypeError, AttributeError):
            raise ProviderError(502, "unexpected response format")

    async def _gemini(self, p, key, messages, system, max_tokens, images=None):
        contents = [{"role": "user" if m["role"] == "user" else "model", "parts": [{"text": m["content"]}]}
                    for m in messages]
        for mime, data in (images or []):
            contents[-1]["parts"].append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}})
        quirks = self._quirks.setdefault(p["id"], set())
        gen = {"maxOutputTokens": max_tokens, "temperature": 0.7}
        ver = M.version(p["model"])
        if ver and ver[0] >= 3 and "nothink" not in quirks:      # Gemini 3+: think a little, answer fast
            gen["thinkingConfig"] = {"thinkingLevel": "low"}
            gen["maxOutputTokens"] = max_tokens + 2048
        body = {"contents": contents, "generationConfig": gen}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        base = p["base_url"] or "https://generativelanguage.googleapis.com"
        url = f"{base.rstrip('/')}/v1beta/models/{p['model']}:generateContent"
        r = await self.client.post(url, headers={"x-goog-api-key": key}, json=body, timeout=self._t())
        if r.status_code == 400 and "thinking" in (getattr(r, "text", "") or "").lower() and "thinkingConfig" in gen:
            quirks.add("nothink")
            gen.pop("thinkingConfig")
            gen["maxOutputTokens"] = max_tokens
            r = await self.client.post(url, headers={"x-goog-api-key": key}, json=body, timeout=self._t())
        if r.status_code != 200:
            self._fail(r)
        try:
            j = r.json()
            parts = j["candidates"][0]["content"]["parts"]
            u = j.get("usageMetadata") or {}
            usage = (int(u["promptTokenCount"]), int(u.get("candidatesTokenCount", 0)) + int(u.get("thoughtsTokenCount", 0))) \
                if "promptTokenCount" in u else None
            text = "".join(x.get("text", "") for x in parts if not x.get("thought"))
            if not text.strip():
                raise ProviderError(502, "empty or blocked response")
            return text, usage
        except (KeyError, IndexError, ValueError, TypeError):
            raise ProviderError(502, "empty or blocked response")

    async def _anthropic(self, p, key, messages, system, max_tokens, images=None):
        msgs = [dict(m) for m in messages]
        if images:
            parts = [{"type": "text", "text": msgs[-1]["content"]}]
            for mime, data in images:
                parts.append({"type": "image", "source": {"type": "base64", "media_type": mime,
                                                           "data": base64.b64encode(data).decode()}})
            msgs[-1]["content"] = parts
        while msgs and msgs[0]["role"] != "user":
            msgs.pop(0)
        body = {"model": p["model"], "max_tokens": max_tokens, "messages": msgs}
        if system:
            body["system"] = system
        base = p["base_url"] or "https://api.anthropic.com"
        r = await self.client.post(
            f"{base.rstrip('/')}/v1/messages",
            headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, json=body, timeout=self._t(),
        )
        if r.status_code != 200:
            self._fail(r)
        try:
            j = r.json()
            u = j.get("usage") or {}
            usage = (int(u["input_tokens"]), int(u.get("output_tokens", 0))) if "input_tokens" in u else None
            return "".join(b.get("text", "") for b in j["content"] if b.get("type") == "text"), usage
        except (KeyError, ValueError, TypeError):
            raise ProviderError(502, "unexpected response format")

    # ---------------------------------------------------------------- tools for the admin UI
    async def test_provider(self, pid: int) -> dict:
        t0 = time.time()
        try:
            res = await self.chat([{"role": "user", "content": "Reply with the single word: pong"}],
                                  only_provider=pid, max_tokens=20, test=True)
            return {"ok": True, "ms": int((time.time() - t0) * 1000), "reply": _clip(res.text, 80), "model": res.model,
                    "note": next((a["error"] for a in res.attempts if "הוחלף" in a.get("error", "")), "")}
        except AllProvidersFailed as e:
            last = e.attempts[-1] if e.attempts else {"error": "הספק לא נמצא או כבוי"}
            return {"ok": False, "error": explain(last)}

    async def _fetch_models(self, p, key: str) -> list[str]:
        if p["type"] == "gemini":
            base = p["base_url"] or "https://generativelanguage.googleapis.com"
            r = await self.client.get(f"{base.rstrip('/')}/v1beta/models?pageSize=200",
                                      headers={"x-goog-api-key": key}, timeout=20)
            if r.status_code != 200:
                self._fail(r)
            return sorted(
                m["name"].removeprefix("models/") for m in r.json().get("models", [])
                if "generateContent" in m.get("supportedGenerationMethods", [])
            )
        if p["type"] == "anthropic":
            base = p["base_url"] or "https://api.anthropic.com"
            r = await self.client.get(f"{base.rstrip('/')}/v1/models?limit=100",
                                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=20)
        elif "{account_id}" in (p["base_url"] or ""):              # Cloudflare: the account's text models
            base, tok = self.endpoint(p, key)
            r = await self.client.get(base.rsplit("/ai/v1", 1)[0] + "/ai/models/search",
                                      params={"task": "Text Generation", "per_page": 200},
                                      headers={"Authorization": f"Bearer {tok}"}, timeout=20)
            if r.status_code != 200:
                self._fail(r)
            return sorted(m["name"] for m in (r.json().get("result") or []) if m.get("name"))
        else:
            r = await self.client.get(p["base_url"].rstrip("/") + "/models",
                                      headers={"Authorization": f"Bearer {key}"}, timeout=20)
        if r.status_code != 200:
            self._fail(r)
        return sorted(m["id"] for m in r.json().get("data", []) if m.get("id"))

    async def list_models(self, pid: int) -> list[str]:
        p = self.db.one("SELECT * FROM providers WHERE id=?", (pid,))
        k = self.db.one("SELECT * FROM api_keys WHERE provider_id=? AND enabled=1 ORDER BY id LIMIT 1", (pid,))
        if not p or not k:
            raise ValueError("provider needs at least one key first")
        key = decrypt(self.secret, k["key_enc"])
        try:
            ids = await self._fetch_models(p, key)
        except httpx.HTTPError as e:
            raise ProviderError(502, f"network error: {type(e).__name__}")
        self._cache_models(pid, ids)
        return ids
