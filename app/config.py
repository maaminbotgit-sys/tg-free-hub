import hashlib
import os
from dataclasses import dataclass, field


# 2.39.0 (section ט): the only user who sees the adult module. ADULT_USERNAME in .env can override it.
ADULT_USERNAME = "yy15yy26"


def adult_username() -> str:
    return (os.environ.get("ADULT_USERNAME") or ADULT_USERNAME).strip().lstrip("@")


def _ids(raw: str) -> set[int]:
    out = set()
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out


@dataclass
class Settings:
    bot_token: str = ""
    admin_ids: set[int] = field(default_factory=set)
    allowed_ids: set[int] = field(default_factory=set)
    allow_public: bool = False
    secret_key: str = "dev-secret-change-me"
    public_url: str = ""
    db_path: str = "data/hub.db"
    send_mode: str = "copy"
    context_messages: int = 10
    ai_timeout: float = 45.0
    cors_origins: list[str] = field(default_factory=lambda: ["*"])
    ai_keys_seed: str = ""
    enable_downloads: bool = True
    download_admin_only: bool = True
    video_admin_only: bool = False
    max_download_mb: int = 400
    tg_api_id: int = 0
    tg_api_hash: str = ""
    work_dir: str = ""
    video_brand: str = ""
    ai_rate_per_min: int = 20
    tg_user_session: str = ""
    phone_enabled: bool = False
    phone_serial: str = ""
    adb_path: str = "adb"
    phone_mode: str = "critical"            # critical = approve taps/typing/keys/app launches | all = approve everything
    phone_max_steps: int = 40
    phone_fake: bool = False                # simulated phone (demo / tests)
    phone_allowed_apps: list[str] = field(default_factory=list)
    phone_save_shots: bool = True
    tg_sync_groups: list[str] = field(default_factory=list)
    max_active_jobs: int = 3
    tmdb_api_key: str = ""                  # themoviedb.org key for posters/genres (or /settmdb in the bot)
    paid_models_for_all: bool = False       # False = only admins can pick paid models (Claude, GPT...) in /model
    apk_access: str = "admins"              # APK factory: admins | users (every allowed user, each with own GitHub)
    music_youtube: str = "all"              # music: new songs from YouTube - all (allowed users) | admins | off
    music_daily_quota: int = 20             # new songs from YouTube per user per day (0 = no limit). Admins: no limit
    dl_max_quality: str = "720"             # highest video quality regular users may pick: 360|480|720|1080|best

    @property
    def webhook_path(self) -> str:
        h = hashlib.sha256(("wh:" + self.bot_token + self.secret_key).encode()).hexdigest()[:24]
        return f"/webhook/{h}"

    @property
    def webhook_secret(self) -> str:
        return hashlib.sha256(("sec:" + self.bot_token + self.secret_key).encode()).hexdigest()[:32]


def _public_url(e) -> str:
    """PUBLIC_URL if set; otherwise detect it from the hosting platform (Railway / Render)."""
    explicit = (e("PUBLIC_URL", "") or "").strip().rstrip("/")
    if explicit:
        return explicit
    if e("RAILWAY_PUBLIC_DOMAIN"):
        return "https://" + e("RAILWAY_PUBLIC_DOMAIN").strip()
    if e("RENDER_EXTERNAL_URL"):
        return e("RENDER_EXTERNAL_URL").strip().rstrip("/")
    return ""


def _db_path(e) -> str:
    """DATABASE_PATH if set; on Railway with a Volume attached, keep the DB on the volume so it survives deploys."""
    if e("DATABASE_PATH"):
        return e("DATABASE_PATH")
    vol = e("RAILWAY_VOLUME_MOUNT_PATH")
    return os.path.join(vol, "hub.db") if vol else "data/hub.db"


def load_settings() -> Settings:
    e = os.environ.get
    return Settings(
        bot_token=e("BOT_TOKEN", ""),
        admin_ids=_ids(e("ADMIN_IDS", "")),
        allowed_ids=_ids(e("ALLOWED_USER_IDS", "")),
        allow_public=e("ALLOW_PUBLIC", "false").lower() == "true",
        secret_key=e("SECRET_KEY", "dev-secret-change-me"),
        public_url=_public_url(e),
        db_path=_db_path(e),
        send_mode=e("SEND_MODE", "copy"),
        context_messages=int(e("CHAT_CONTEXT_MESSAGES", "10")),
        ai_timeout=float(e("AI_TIMEOUT_SECONDS", "45")),
        cors_origins=[o.strip() for o in e("CORS_ORIGINS", "*").split(",") if o.strip()],
        ai_keys_seed=e("AI_KEYS_SEED", ""),
        enable_downloads=e("ENABLE_DOWNLOADS", "true").lower() == "true",
        download_admin_only=e("DOWNLOAD_ADMIN_ONLY", "true").lower() == "true",
        video_admin_only=e("VIDEO_ADMIN_ONLY", "false").lower() == "true",
        max_download_mb=int(e("MAX_DOWNLOAD_MB", "400")),
        tg_api_id=int(e("TG_API_ID", "0") or 0),
        tg_api_hash=e("TG_API_HASH", ""),
        work_dir=e("WORK_DIR", ""),
        video_brand=e("VIDEO_BRAND", ""),
        ai_rate_per_min=int(e("AI_RATE_PER_MIN", "20")),
        max_active_jobs=int(e("MAX_ACTIVE_JOBS", "3")),
        tmdb_api_key=e("TMDB_API_KEY", "").strip(),
        paid_models_for_all=e("PAID_MODELS_FOR_ALL", "false").lower() == "true",
        apk_access=e("APK_ACCESS", "admins").lower() if e("APK_ACCESS", "admins").lower() in ("admins", "users")
        else "admins",
        music_youtube=e("MUSIC_YOUTUBE", "all").lower() if e("MUSIC_YOUTUBE", "all").lower() in ("all", "admins", "off")
        else "all",
        music_daily_quota=int(e("MUSIC_DAILY_QUOTA", "20") or 0),
        dl_max_quality=e("DL_MAX_QUALITY", "720").lower() if e("DL_MAX_QUALITY", "720").lower() in
        ("360", "480", "720", "1080", "best") else "720",
        tg_user_session=e("TG_USER_SESSION", "").strip(),
        phone_enabled=e("PHONE_ENABLED", "false").lower() == "true",
        phone_serial=e("PHONE_SERIAL", "").strip(),
        adb_path=e("ADB_PATH", "adb").strip() or "adb",
        phone_mode="all" if e("PHONE_MODE", "critical").lower() == "all" else "critical",
        phone_max_steps=int(e("PHONE_MAX_STEPS", "40")),
        phone_fake=e("PHONE_FAKE", "false").lower() == "true",
        phone_allowed_apps=[a.strip() for a in e("PHONE_ALLOWED_APPS", "").split(",") if a.strip()],
        phone_save_shots=e("PHONE_SAVE_SHOTS", "true").lower() == "true",
        tg_sync_groups=[g.strip() for g in e("TG_SYNC_GROUPS", "").replace(";", ",").split(",") if g.strip()],
    )
