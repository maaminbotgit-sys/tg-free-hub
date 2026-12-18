"""Ready-made provider templates (checked December 2026).

Model IDs change every few months. Nothing here is final:
  * every field stays editable (admin screen, /setmodel),
  * "fetch models" lists what the key can really use,
  * the router replaces a retired model by itself (see ai/models.py) and can move to newer versions
    of the same model family automatically (/automodel).

`models` is the curated menu shown in the model picker (/model). price = USD per 1M tokens (input, output).
free=True means the provider has a free tier for that model (price 0 is recorded while you stay on it).
paid=True means every call costs money: by default only admins can pick those models.
"""

PRESETS: dict[str, dict] = {
    "gemini": {
        "title": "Google Gemini",
        "type": "gemini",
        "base_url": "https://generativelanguage.googleapis.com",
        "model": "gemini-3.5-flash-lite",
        "priority": 10,
        "tier": "fast",
        "keys_url": "https://aistudio.google.com/apikey",
        "key_prefix": "AIza",
        "vision": True,
        "models": [
            {"id": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite", "tier": "fast", "price": (0, 0), "free": True},
            {"id": "gemini-3.8-flash", "label": "Gemini 3.8 Flash", "tier": "balanced", "price": (0, 0), "free": True},
            {"id": "gemini-3.6-flash", "label": "Gemini 3.6 Flash", "tier": "balanced", "price": (0, 0), "free": True},
            {"id": "gemini-4-argon", "label": "Gemini 4 Argon", "tier": "strong", "price": (4, 20), "paid": True},
        ],
    },
    "groq": {
        "title": "Groq",
        "type": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "openai/gpt-oss-120b",
        "priority": 20,
        "tier": "balanced",
        "keys_url": "https://console.groq.com/keys",
        "key_prefix": "gsk_",
        "models": [
            {"id": "openai/gpt-oss-120b", "label": "GPT-OSS 120B (Groq)", "tier": "balanced", "price": (0, 0), "free": True},
            {"id": "openai/gpt-oss-20b", "label": "GPT-OSS 20B (Groq)", "tier": "fast", "price": (0, 0), "free": True},
        ],
    },
    "cerebras": {
        "title": "Cerebras",
        "type": "openai",
        "base_url": "https://api.cerebras.ai/v1",
        "model": "gpt-oss-120b",
        "priority": 30,
        "tier": "fast",
        "keys_url": "https://cloud.cerebras.ai",
        "key_prefix": "csk-",
        "models": [
            {"id": "gpt-oss-120b", "label": "GPT-OSS 120B (Cerebras)", "tier": "fast", "price": (0, 0), "free": True},
            {"id": "qwen-3.8-27b", "label": "Qwen 3.8 27B (Cerebras)", "tier": "fast", "price": (0, 0), "free": True},
        ],
    },
    # 2.36.0: Cloudflare Workers AI. A key is the API token (cfut_ / cfat_) together with the Account ID: kept as
    # "ACCOUNT_ID:TOKEN", and the router puts the Account ID into the address ({account_id}).
    "cloudflare": {
        "title": "Cloudflare Workers AI",
        "type": "openai",
        "base_url": "https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1",
        "model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "priority": 35,
        "tier": "balanced",
        "keys_url": "https://dash.cloudflare.com/profile/api-tokens",
        "key_prefix": "cfut_",
        "key_prefixes": ("cfut_", "cfat_"),
        "needs_account": True,
        "models": [
            {"id": "@cf/meta/llama-3.3-70b-instruct-fp8-fast", "label": "Llama 3.3 70B (Cloudflare)", "tier": "balanced", "price": (0, 0), "free": True},
            {"id": "@cf/openai/gpt-oss-120b", "label": "GPT-OSS 120B (Cloudflare)", "tier": "balanced", "price": (0, 0), "free": True},
            {"id": "@cf/openai/gpt-oss-20b", "label": "GPT-OSS 20B (Cloudflare)", "tier": "fast", "price": (0, 0), "free": True},
        ],
    },
    "openrouter": {
        "title": "OpenRouter",
        "type": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "openai/gpt-oss-120b:free",
        "priority": 40,
        "tier": "balanced",
        "keys_url": "https://openrouter.ai/keys",
        "key_prefix": "sk-or-",
        "prefer_suffix": ":free",
        "models": [],
    },
    "huggingface": {
        "title": "Hugging Face",
        "type": "openai",
        "base_url": "https://router.huggingface.co/v1",
        "model": "openai/gpt-oss-120b",
        "priority": 50,
        "tier": "balanced",
        "keys_url": "https://huggingface.co/settings/tokens",
        "key_prefix": "hf_",
        "models": [],
    },
    "mistral": {
        "title": "Mistral",
        "type": "openai",
        "base_url": "https://api.mistral.ai/v1",
        "model": "mistral-small-latest",
        "priority": 60,
        "tier": "fast",
        "keys_url": "https://console.mistral.ai/api-keys",
        "models": [
            {"id": "mistral-small-latest", "label": "Mistral Small", "tier": "fast", "price": (0, 0), "free": True},
            {"id": "mistral-medium-latest", "label": "Mistral Medium", "tier": "balanced", "price": (0, 0), "free": True},
            {"id": "mistral-large-latest", "label": "Mistral Large", "tier": "strong", "price": (0, 0), "free": True},
        ],
    },
    "deepseek": {
        "title": "DeepSeek",
        "type": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "priority": 70,
        "tier": "balanced",
        "keys_url": "https://platform.deepseek.com/api_keys",
        "key_prefix": "sk-",
        "paid": True,
        "models": [
            {"id": "deepseek-chat", "label": "DeepSeek Chat", "tier": "balanced", "price": (0.30, 0.50), "paid": True},
            {"id": "deepseek-reasoner", "label": "DeepSeek Reasoner", "tier": "strong", "price": (0.30, 0.50), "paid": True},
        ],
    },
    "together": {
        "title": "Together AI",
        "type": "openai",
        "base_url": "https://api.together.xyz/v1",
        "model": "openai/gpt-oss-120b",
        "priority": 80,
        "tier": "balanced",
        "keys_url": "https://api.together.ai/settings/api-keys",
        "paid": True,
        "models": [],
    },
    "openai": {
        "title": "OpenAI (בתשלום)",
        "type": "openai",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6-luna",
        "priority": 90,
        "tier": "fast",
        "keys_url": "https://platform.openai.com/api-keys",
        "key_prefix": "sk-",
        "vision": True,
        "paid": True,
        "models": [
            {"id": "gpt-6-luna", "label": "GPT-6 Luna", "tier": "fast", "price": (0.10, 0.50), "paid": True},
            {"id": "gpt-6.1-terra", "label": "GPT-6.1 Terra", "tier": "balanced", "price": (1, 5), "paid": True},
            {"id": "gpt-6.1-sol", "label": "GPT-6.1 Sol", "tier": "strong", "price": (2, 10), "paid": True},
            {"id": "gpt-6-astra", "label": "GPT-6 Astra", "tier": "strong", "price": (10, 50), "paid": True},
        ],
    },
    "anthropic": {
        "title": "Anthropic Claude (בתשלום)",
        "type": "anthropic",
        "base_url": "https://api.anthropic.com",
        "model": "claude-haiku-5-5",
        "priority": 95,
        "tier": "fast",
        "keys_url": "https://console.anthropic.com/settings/keys",
        "key_prefix": "sk-ant-",
        "vision": True,
        "paid": True,
        "models": [
            {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5", "tier": "fast", "price": (0.10, 0.50), "paid": True},
            {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "tier": "balanced", "price": (2, 10), "paid": True},
            {"id": "claude-opus-5-5", "label": "Claude Opus 5.5", "tier": "strong", "price": (4, 20), "paid": True},
            {"id": "claude-fable-5-2", "label": "Claude Fable 5.2", "tier": "strong", "price": (8, 40), "paid": True},
        ],
    },
    "xai": {
        "title": "xAI Grok (בתשלום)",
        "type": "openai",
        "base_url": "https://api.x.ai/v1",
        "model": "grok-4.3",
        "priority": 96,
        "tier": "balanced",
        "keys_url": "https://console.x.ai",
        "key_prefix": "xai-",
        "vision": True,
        "paid": True,
        "models": [
            {"id": "grok-4.3", "label": "Grok 4.3", "tier": "balanced", "price": (1.25, 2.50), "paid": True},
            {"id": "grok-4.7", "label": "Grok 4.7", "tier": "strong", "price": (2, 6), "paid": True},
        ],
    },
    # כל שירות שמדבר בפורמט של OpenAI (Ollama, LM Studio, vLLM, LiteLLM, שרת פרטי...)
    "custom": {
        "title": "מותאם אישית (תואם OpenAI)",
        "type": "openai",
        "base_url": "",
        "model": "",
        "priority": 100,
        "keys_url": "",
        "models": [],
    },
}

# Old default model IDs that the providers already retired. A provider that still points at one of them is moved to
# the preset's current default on startup (before the first failed call). The live auto-replacement covers the rest.
RETIRED = {
    "gemini": {"gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash", "gemini-2.0-flash-lite",
               "gemini-1.5-flash", "gemini-1.5-pro", "gemini-3-pro-preview", "gemini-3.1-flash-lite-preview"},
    "groq": {"llama-3.3-70b-versatile", "llama-3.1-8b-instant", "llama3-70b-8192", "llama3-8b-8192",
             "mixtral-8x7b-32768", "gemma2-9b-it", "groq/compound", "groq/compound-mini"},
    "cerebras": {"llama-3.3-70b", "llama3.1-8b", "llama-4-scout-17b-16e-instruct"},
    "openai": {"gpt-4o-mini", "gpt-4o", "gpt-3.5-turbo"},
    "xai": {"grok-3", "grok-3-mini", "grok-4-0709", "grok-code-fast-1", "grok-4-1-fast-reasoning"},
}


def preset_for(name: str, base_url: str = "") -> tuple[str, dict] | tuple[None, None]:
    """Which preset a provider row came from: by name first, then by base URL."""
    if name in PRESETS and name != "custom":
        return name, PRESETS[name]
    host = (base_url or "").lower()
    for k, p in PRESETS.items():
        if p["base_url"] and k != "custom" and p["base_url"].lower().split("//")[-1].split("/")[0] in host:
            return k, p
    return None, None


def model_info(preset_key: str | None, model: str) -> dict | None:
    if not preset_key:
        return None
    for m in PRESETS.get(preset_key, {}).get("models", []):
        if m["id"] == model:
            return m
    return None


def split_account(key: str) -> tuple[str, str]:
    """2.36.0: "ACCOUNT_ID:TOKEN" -> (account id, token). A key without an account -> ("", key)."""
    acct, sep, tok = (key or "").partition(":")
    return (acct.strip(), tok.strip()) if sep and acct.strip() and tok.strip() else ("", key)


def detect_preset(key: str) -> str | None:
    """2.36.0: which ready provider a pasted key belongs to, by its prefix (the longest match wins). None when the
    prefix is shared (sk- is OpenAI and DeepSeek both) or unknown."""
    best, best_len = None, 0
    for name, p in PRESETS.items():
        for pre in p.get("key_prefixes") or ((p.get("key_prefix"),) if p.get("key_prefix") else ()):
            if key.startswith(pre) and len(pre) > best_len:
                best, best_len = name, len(pre)
    if best and PRESETS[best].get("key_prefix") == "sk-":
        return None
    return best


def key_problem(preset_key: str, key: str) -> str:
    """'' when the key looks right for the provider, otherwise a Hebrew explanation (never blocks: formats change)."""
    p = PRESETS.get(preset_key) or {}
    if p.get("needs_account"):
        acct, key = split_account(key)
        if not acct:
            return "ל-Cloudflare צריך גם את ה-Account ID: שלחו אותו בהודעה נפרדת, או /addkey cloudflare ACCOUNT_ID:המפתח"
        if any(key.startswith(x) for x in p.get("key_prefixes") or ()):
            return ""
    want = p.get("key_prefix") or ""
    # the other provider whose (longer) prefix matches best, e.g. sk-ant- is not an OpenAI key even though it starts with sk-
    best, best_len = None, len(want) if want and key.startswith(want) else 0
    for other, q in PRESETS.items():
        pre = q.get("key_prefix") or ""
        if other != preset_key and pre and key.startswith(pre) and len(pre) > best_len:
            best, best_len = other, len(pre)
    if best:
        return (f"המפתח לא נראה כמו מפתח של {p.get('title', preset_key)}. הוא נראה כמו מפתח של "
                f"{PRESETS[best]['title']}. להוספה שם: /addkey {best} המפתח")
    if not want or key.startswith(want):
        return ""
    hint = ""
    if preset_key == "groq" and key.lower().startswith(("grok", "xai")):
        hint = " נראה שזה מפתח של Grok (של xAI), וזה ספק אחר מ-Groq: /addkey xai המפתח"
    return f"המפתח לא נראה כמו מפתח של {p['title']} (המפתחות שלו מתחילים ב-{want}).{hint}"


def hint_problem(preset_key: str, first: str) -> str:
    """Same as key_problem, from only the first characters of a stored key (the hint)."""
    want = (PRESETS.get(preset_key) or {}).get("key_prefix") or ""
    if not want or not first:
        return ""
    n = min(len(want), len(first))
    if want[:n] == first[:n]:
        return ""
    return key_problem(preset_key, first)
