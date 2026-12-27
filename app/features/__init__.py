"""Feature switches: every idea of the roadmap is a switch the admin turns on, off or cancels from the admin panel.

States:   on (פעיל) · off (כבוי) · cancelled (בוטל: מוסתר מהרשימה הרגילה, אפשר להחזיר)
Ideas that are already built (LIVE) change the behaviour of the bot when switched. The rest are registered so that
the switch exists from day one: whoever builds the idea later wraps it in `features.on("<id>")` and the panel
controls it with no further work. See IDEAS_HE.md for how to build each one.

Stored in the `meta` table as `feat:<id>` = {"s": state, "cfg": {...}}. Pure Python, no network.
"""
import json
from dataclasses import dataclass
from pathlib import Path

STATES = ("on", "off", "cancelled")
STATE_HE = {"on": "פעיל", "off": "כבוי", "cancelled": "בוטל"}
STATE_ICON = {"on": "✅", "off": "⬜", "cancelled": "🚫"}

# built in this version; everything else in the catalog is "planned"
LIVE = {"feature_flags_core", "title_clean_extra", "title_split_dual", "search_typo_tolerance", "home_cache",
        "daily_dl_limit", "maintenance_mode", "custom_welcome", "db_weekly_vacuum", "credits_footer",
        # 2.8.0 - wave 2: user-control extensions
        "adv_uc_presets", "adv_uc_per_group", "adv_uc_request_access", "adv_uc_user_reset", "adv_uc_sync_devices",
        "adv_uc_limits", "adv_uc_preview_as_user", "adv_uc_usage_report", "adv_uc_forced_notices",
        # 2.9.0 - wave 3: quick and felt (convenience, accessibility, small features)
        "hide_keyboard", "scroll_hide_tabbar", "dark_light_theme", "font_size_setting", "rtl_polish",
        "skeleton_loading", "lazy_images", "pull_to_refresh_all", "haptics", "empty_states", "offline_banner",
        "toast_undo", "grid_density", "language_switch", "accessibility_labels", "keyboard_shortcuts",
        "recent_searches_chips", "fab_quick_actions", "card_long_press", "onboarding_tour", "bot_menu_buttons",
        "card_progress_eta", "tts_read", "high_contrast", "xl_text", "screen_reader_mode", "focus_visible",
        "tap_target_min", "no_gesture_alt", "player_keyboard", "image_alt_text", "reduce_flash", "contextual_help",
        "plain_language", "friendly_errors", "confirm_destructive", "toast_duration", "one_hand_mode", "bidi_fix",
        "search_highlight", "copy_link_btn", "back_to_top", "scroll_restore", "infinite_scroll", "results_count",
        "relative_time", "he_number_format", "human_size", "hebrew_date", "shabbat_mode", "surprise_me",
        "form_autosave", "send_receipt", "quick_forward", "paste_to_search", "bot_aliases", "last_chat_memory",
        "bot_dnd", "status_chip", "settings_version", "clear_cache_btn", "print_view", "quick_feedback_btn",
        "button_loading", "unsaved_warn",
        # 2.10.0 - wave 4 (part 1): personal catalog, discovery, TMDB extras, sharing
        "il_trending", "quality_badges", "year_filter", "rating_filter", "sort_options", "runtime_info",
        "age_rating", "similar_titles", "directors_page", "new_badge", "missing_episodes", "real_seasons",
        "movie_synopsis", "collections", "next_episode_btn", "send_whole_season", "share_link", "inline_share",
        "my_list", "movie_requests", "new_episode_alert", "kids_mode", "continue_watching", "watched_mark",
        "send_history", "resend_last", "random_movie", "movie_of_day", "ratings_by_users", "comments_on_title",
        "report_broken_file", "auto_fix_broken", "share_card_image", "title_detail_sheet", "inline_trailer",
        "watch_providers", "home_genre_rows", "recently_added_row", "mood_browse", "tonight_picker",
        "watch_time_stats", "not_interested", "follow_series", "year_in_review", "taste_clusters",
        "shared_watchlist", "most_sent_sort", "seasonal_rows", "kids_age_groups", "featured_row", "merge_duplicates",
        # 2.11.0 - wave 4 (part 2): the admin's catalog tools
        "logo_poster_detect", "poster_manual_replace", "genre_tmdb_only", "genre_confirm", "genre_review_list",
        "genre_extra_langs", "exclude_podcasts", "last_update_info", "net_count", "audio_lang_badges",
        "hide_by_rule", "min_file_size", "sample_filter", "rename_rules", "catalog_export", "catalog_import",
        "undo_catalog_edit", "movie_notes", "missing_poster_list", "file_tags", "pick_quality_auto",
        "search_history_user", "season_deeplink",
        # 2.12.0 - wave 5: music
        "user_playlists", "radio_mode", "sleep_timer", "lyrics_search", "queue_manage", "crossfade", "equalizer",
        "repeat_shuffle", "liked_songs", "recently_played", "top_charts_il", "artist_pages", "album_pages",
        "download_album", "lyrics_translate", "song_share_link", "mood_playlists", "ai_playlist", "song_info_card",
        "failed_songs_log", "replace_song_file", "duplicate_songs", "music_quota_view", "gapless_prefetch",
        "lock_screen_controls", "karaoke_view", "synced_lyrics", "daily_mix", "discover_weekly", "music_home_rows",
        "autoplay_similar", "song_resume_pos", "skip_silence", "volume_normalize", "mini_player", "cover_theme",
        "waveform_seek", "song_bookmarks", "song_in_playlists", "quick_add_playlist", "playlist_share",
        "collab_playlist", "playlist_sort", "playlist_drag_order", "playlist_stats", "playlist_search",
        "follow_artist", "artist_hebrew_sort", "song_tags", "listen_stats", "song_of_week", "song_link_time",
        "car_mode", "song_title_clean",
        # 2.13.0 - wave 6 (part A): growth and community, social, notifications to the admins
        "invite_links", "download_page", "public_status_page", "changelog_in_app", "feedback_form", "rating_prompt",
        "leaderboard_inviters", "welcome_back_msg", "community_requests_vote", "share_bot_button", "telegram_channel_news",
        "trial_period", "referral_rewards", "watch_together", "friends_recs", "public_lists", "profile_card", "badges",
        "daily_streak", "polls", "group_bot_commands", "quote_of_day", "anonymous_feedback", "notify_new_user",
        "notify_scan_done", "notify_error_burst", "notify_disk_low", "notify_key_exhausted", "notify_user_requests",
        "notify_catalog_changes", "quiet_hours", "notify_digest_mode", "notify_user_job_done",
        # 2.14.0 - wave 6 (part B): look and design
        "color_themes", "auto_theme_schedule", "amoled_black", "card_radius_setting", "motion_setting", "page_transitions",
        "branded_loader", "icon_set_unify", "hebrew_font", "title_text_fit", "blur_backdrop", "tablet_layout", "landscape_layout",
        "bottom_nav_edit", "tab_active_indicator", "thumb_friendly", "compact_mode", "list_view_toggle", "poster_fallback_art",
        "badge_color_system", "role_ui_tint", "bot_message_style", "bot_button_icons", "theme_preview",
        # 2.15.0 - wave 6 (part C): search and discovery
        "search_autocomplete", "search_by_actor", "search_by_plot", "he_fuzzy_search", "translit_search", "partial_word_search",
        "combo_filters", "filter_chips", "saved_search", "search_alert", "global_search_bar", "image_search_poster", "hum_search",
        "grouped_results", "did_you_mean", "search_ranking", "search_in_my_list", "search_history_clear",
        # 2.16.0 - wave 6 (part D): users and profiles, notifications and communication
        "multi_profiles", "profile_avatar", "profile_pin", "prefs_cloud_sync", "display_name", "membership_status", "quota_meter",
        "activity_feed", "export_my_lists", "import_lists", "delete_account", "link_devices", "logout_all", "genre_prefs",
        "content_lang_pref", "user_quiet_hours", "sync_tg_profile", "whoami_card", "notif_center", "unread_badge", "notif_types",
        "daily_digest_user", "resume_reminder", "bot_scheduled_msgs", "notif_quick_actions", "snooze_notifs",
        "request_fulfilled_alert", "system_msgs_he", "support_ticket", "faq_section", "report_problem", "support_autoreply",
        # 2.17.0 - wave 7 (part A): groups and scans
        "group_ranking", "group_search_name", "group_last_info", "scheduled_scan", "group_pause", "group_priority", "group_blacklist",
        "group_health", "group_new_alert", "scan_resume", "scan_speed_adapt", "scan_dry_run", "scan_report", "channel_forward_rules",
        "store_health_check",
        # 2.18.0 - wave 7 (part B): the admin panel
        "live_dashboard", "users_panel", "user_block", "per_feature_permission", "personal_quota", "roles", "catalog_editor",
        "review_lists", "music_library_panel", "stores_panel", "ai_costs_panel", "monthly_ai_budget", "broadcast",
        "broadcast_templates", "reports_panel", "zero_result_searches", "audit_log", "device_sessions", "login_attempts",
        "version_rollback_ui", "daily_auto_backup", "restore_from_panel", "live_log", "health_check_page", "restart_button",
        "branding", "edit_all_texts", "admin_notify_prefs", "admin_search_everything", "settings_import_export",
        "feature_presets", "announcement_banner", "usage_heatmap", "top_users_board", "db_browser",
        # 2.19.0 - wave 7 (parts C + D): more admin tools, statistics
        "admin_home_cards", "admin_todo_queue", "admin_user_lookup", "admin_user_card", "admin_user_notes", "admin_user_tags",
        "targeted_broadcast", "scheduled_broadcast", "broadcast_drafts", "broadcast_preview", "broadcast_progress",
        "purge_blocked_users", "jobs_board", "scan_history", "catalog_diff", "bulk_edit", "bulk_find_replace", "saved_filters",
        "review_mark_seen", "release_notes_admin", "link_health_scan", "log_download", "view_as_user", "time_based_access",
        "demo_mode", "new_user_template", "admin_quick_actions", "admin_id_search",
        "top_watched", "peak_hours", "retention_chart", "join_source", "top_searches", "wanted_no_file", "send_success_rate",
        "cost_per_user", "weekly_trends", "monthly_report_export",
        # 2.20.0 - wave 8 (part A): AI and smarts
        "catalog_aware_ai", "personal_recs", "smart_search_tmdb", "voice_command", "weekly_digest", "ai_summarize_title", "ai_name_fixer",
        "ai_genre_fixer", "ai_daily_tip", "ai_translate_msg", "ai_persona", "ai_context_length", "ai_clear_memory", "ai_image_understand",
        "ai_rate_limit_user", "ai_model_per_role", "ai_fallback_notice", "ai_prompt_library", "ai_safe_mode", "ai_cost_estimate",
        "ai_streaming_reply", "ai_chat_export", "ai_group_mode", "ai_search_fallback", "ai_chat_search", "ai_spoiler_free",
        "ai_explain_ending", "ai_glossary", "ai_mood_tags", "ai_kids_classify", "ai_translate_overview", "ai_short_desc", "ai_help_bot",
        "ai_intent", "ai_song_fixer", "ai_playlist_cover", "ai_user_weekly", "ai_quick_review", "ai_trivia", "ai_compare_titles",
        "ai_ground_check", "ai_task_router",
        # 2.21.0 - wave 8 (part B): performance and infrastructure
        "auto_source_fallback", "dead_file_check", "api_response_cache", "gzip_responses", "thumb_cache_disk", "sqlite_wal",
        "index_review", "slow_query_log", "job_retry", "graceful_shutdown", "memory_guard", "disk_guard", "telegram_flood_guard",
        "webhook_dedupe", "tmp_cleanup_often", "startup_selfcheck", "request_timeouts", "home_progressive", "fts_incremental",
        "responsive_images", "webp_images", "tg_send_queue", "worker_split", "concurrency_limit", "smart_prefetch", "sampled_file_check",
        "startup_stagger", "latency_metrics", "backup_compress", "cache_prune", "lite_mode_server", "deps_check",
        # 2.22.0 - wave 8 (part C): security and privacy
        "rate_limit_api", "secret_scan_logs", "admin_2step", "session_expiry", "ip_throttle_login", "cors_tighten", "upload_zip_scan",
        "env_secrets_audit", "privacy_forget_me", "data_export_user", "admin_action_confirm", "safe_downloads", "block_executables",
        "token_rotation", "hide_user_ids", "audit_download_urls", "age_gate", "content_report", "two_admin_approval", "takedown_requests",
        "terms_privacy_pages", "signed_urls", "anti_scrape", "dup_account_guard", "security_headers", "input_validation", "csrf_admin",
        "suspicious_login", "encrypt_secrets_db", "admin_allowlist", "dep_vuln_scan", "hide_stack_traces", "sanitize_free_text",
        # 2.23.0 - wave 8 (part D): development tools (the two bug fixes that change behavior keep a switch)
        "dry_run_updates", "auto_tests_on_update", "config_schema", "structured_logging", "metrics_endpoint", "plugin_examples",
        "docs_in_bot", "schema_migrate", "run_tests_panel", "debug_mode", "api_docs_page", "auto_changelog", "docs_link_check",
        "config_diff", "version_everywhere", "bug_thread_lock", "bug_cors_wildcard",
        # 2.24.0 - wave 9 (part A, ⭐): advanced extensions of the banner, layouts, states and operations
        "adv_banner_command_palette", "adv_banner_health_lights", "adv_banner_pending_changes", "adv_banner_scenes",
        "adv_layout_time_travel", "adv_layout_templates", "adv_layout_folders", "adv_state_schedule", "adv_state_per_surface",
        "adv_state_kill_switch", "adv_state_dry_run", "adv_state_snapshots", "adv_adapt_empty_hide", "adv_adapt_migrate_layout",
        "adv_ops_audit_diff", "adv_ops_one_click_rollback", "adv_ops_auto_backup_on_change", "adv_dev_schema_validate",
        # 2.25.0 - wave 9 (part B): the regular extensions of the banner, layouts, states and the surface adapter
        "adv_banner_live_viewers", "adv_banner_tips", "adv_banner_widgets", "adv_banner_per_admin", "adv_layout_schedule",
        "adv_layout_per_role", "adv_layout_per_device", "adv_layout_snap_grid", "adv_layout_widgets_home", "adv_layout_gesture_map",
        "adv_layout_copy_between", "adv_state_per_user", "adv_state_expire", "adv_state_graph", "adv_state_cost_aware",
        "adv_state_approval", "adv_state_webhooks", "adv_adapt_usage_rank", "adv_adapt_smart_defaults", "adv_adapt_low_bandwidth",
        "adv_adapt_conflict_resolve", "adv_adapt_self_heal", "adv_adapt_text_i18n", "adv_adapt_dark_aware",
        "adv_adapt_onboarding_gen", "adv_adapt_whatsnew_gen",
        # 2.26.0 - wave 9 (part C): personal control, experiments, operations and the developer ecosystem
        "adv_user_own_toggles", "adv_user_own_layout", "adv_exp_funnels", "adv_exp_feedback_inline", "adv_exp_beta_group",
        "adv_exp_early_access_codes", "adv_exp_auto_sunset", "adv_ops_change_windows", "adv_ops_status_page_features",
        "adv_ops_rate_by_feature", "adv_ops_perf_budget", "adv_dev_cli", "adv_dev_api_public", "adv_dev_git_sync",
        "adv_dev_playground", "adv_dev_telemetry_export",
        # 2.27.0 - wave 9 (part D, 🚀): AI assistant, voice, A/B, rollouts, staging, canary, plugin SDK, generator
        "adv_banner_ai_assistant", "adv_banner_voice", "adv_layout_ab", "adv_layout_conditional", "adv_layout_ai_arrange",
        "adv_layout_live_collab", "adv_state_rollout", "adv_adapt_context", "adv_exp_ab_tests", "adv_exp_heatmap_taps",
        "adv_exp_session_replay_lite", "adv_ops_staging", "adv_ops_canary_bot", "adv_ops_chaos_test", "adv_dev_plugin_sdk",
        "adv_dev_generator",
        # 2.28.0 - wave 10: the bot's own Android apps (Capacitor). The native ones need a new build of the apps
        "apk_smart_back", "apk_double_back_exit", "apk_deep_links", "apk_push_fcm", "apk_local_notifs", "apk_bg_audio",
        "apk_media_session", "apk_pip_video", "apk_cast", "apk_service_worker", "apk_offline_songs", "apk_native_splash",
        "apk_statusbar_theme", "apk_keep_awake", "apk_rotate_fullscreen", "apk_immersive", "apk_adaptive_icon", "apk_update_check",
        "apk_force_update", "apk_biometric", "apk_native_share", "apk_clipboard_hint", "apk_network_aware", "apk_data_saver",
        "apk_crash_report", "apk_shrink", "apk_server_fallback", "apk_offline_autoretry", "apk_per_app_locale", "apk_edge_polish",
        # wave 3 ideas that waited for the APK pipeline
        "shortcuts_home_screen", "share_target", "splash_branding",
        # 2.29.0
        "panel_prev_next",
        # 2.30.0
        "content_sources",
        # 2.31.0: fixes and infrastructure
        "fast_replies", "music_links_youtube", "failed_links_grouped", "media_scan_default", "scan_parallel", "home_rows_fix",
        "mtproto_telethon", "link_ask", "link_probe", "vault_group", "vault_link_cache", "vault_refresh", "running_card",
        "restricted_content", "genre_visibility", "tg_governor", "yt_gentle",
        # 2.32.0: scanning and accuracy engines
        "live_all_sources", "doc_dedupe", "search_counters", "ondemand_search", "movie_accuracy", "filter_rules",
        "movie_ai_middle", "group_templates", "music_accuracy", "set_check_spotify", "auto_join", "auto_leave",
        "scan_account", "quality_order", "vault_duplicates", "full_scan_groups",
        # 2.33.0: watching and subtitles
        "stream_api", "watch_button", "mx_intent", "format_check", "rename_report", "subs_sources", "subs_wizdom",
        "subs_opensubtitles", "subs_groups", "subs_store", "lyrics_embed", "lrc_file", "music_link_tags", "video_subs_dl",
        # 2.34.0: the storage group's posts, genres, actors, the phone
        "home_groups_tab", "custom_categories", "genre_combo", "actor_pages", "phone_catalog", "phone_direct_images",
        "phone_direct_lyrics", "vault_posts", "separator_stickers", "vault_collections", "vault_bg_copy", "vault_songs",
        "restricted_vault", "asia_sections", "genre_mirror",
        # 2.35.0: identifying a movie, the full player in the Android app
        "identify_media", "apk_native_player",
        # 2.39.0: every TMDB genre, the adult module, smart posts, sending the whole catalog, genre channels, scans
        "tmdb_genres_live", "adult_module", "smart_posts", "quality_order_dir", "vault_posts_channel", "send_all_catalog", "genre_channel", "scan_select", "image_pool",
        # 2.40.0: smart duplicates, captions without links, speed, parallel sending, full scans, adult tags
        "vault_speed", "vault_smart_dedupe", "caption_links_clean", "vault_parallel", "vault_batch_copy", "vault_bulk_forward", "quality_real", "scan_unified", "scan_takeout", "scan_auto_method", "scan_range_split", "adult_tags_tolerant",
        "posts_flat", "episode_short_he",
        # 2.40.4: lighter server, one requests banner, samples by length, helper bots, where to watch
        "db_upkeep", "requests_banner", "samples_by_length", "account_sensitive", "scan_account_live", "scan_live_banner", "helper_bots", "watch_choice",
        # 2.40.5: a light server
        "chat_text_cleanup",
        # 2.41.0: records of placed files, exact twins, adult titles only in the adult vault
        "placed_records_cleanup", "adult_move_purge",
        # 2.42.0: huge titles split into the real movies
        "huge_split",
        # 2.42.1: the table of contents inside a post (off: the counts instead)
        "posts_toc",
        # 2.43.0: whole series only, what was added
        "series_complete", "added_digest",
        # 2.44.0: straight into the storage, the catalog on the phone
        "scan_direct_fast", "bot_join_groups", "catalog_live", "scan_follow", "personal_forward", "group_links", "orig_captions", "storage_crew", "fwd_all_places", "adult_hunt", "title_conflict_he", "adult_slow_forward", "scan_own_groups", "adult_strict", "fullscan_both", "parallel_jobs", "no_general_topic", "trusted_groups"}
# bugs that were fixed in the code itself (no switch needed)
FIXED = {"bug_unused_imports", "bug_fstring_noplace",
         # 2.23.0 - wave 8 (part D): fixed in the code itself, tests, CI and developer files
         "code_style_check", "type_hints_cover", "tests_parse_names", "tests_api_smoke", "seed_demo_data", "dev_env_script",
         "bug_unused_job_var", "bug_fts_special", "bug_backup_noadmin", "bug_default_secret", "bug_dirty_meta", "bug_catalog_loop_overlap",
         "bug_job_cancel_cleanup", "bug_big_message_split", "bug_callback_expired", "bug_he_digits", "bug_year_title",
         "bug_series_nospace", "bug_tmdb_ratelimit", "bug_poster_http", "bug_stale_stats", "bug_empty_catalog_home", "bug_double_send",
         "bug_timezone", "bug_music_quota_reset", "bug_zip_slip",
         # 2.31.0
         "bug_english_errors", "bug_guards_heavy"}
# switched on out of the box: safe fixes only. Everything that changes what users can do starts off.
DEFAULT_ON = {"feature_flags_core", "title_clean_extra", "title_split_dual", "search_typo_tolerance", "home_cache",
              "db_weekly_vacuum", "credits_footer", "panel_prev_next", "content_sources"}
# ideas that were already working in the music player before the switches existed: they start on (once), so an update
# takes nothing away; the manager can turn them off from then on.
EXISTING_ON = {"repeat_shuffle", "liked_songs", "recently_played", "artist_pages", "album_pages", "gapless_prefetch",
               "lock_screen_controls", "synced_lyrics", "mini_player",
               # wave 7: the scan already went on from where it stopped and waited out Telegram's limits
               "scan_resume", "scan_speed_adapt",
               # the presets (basic / full / kids) were already in the switches screen
               "feature_presets"}
DEFAULT_ON |= EXISTING_ON
from ..newdefaults import NEW_ON as _NEW_ON, ALL_ON as _ALL_ON  # noqa: E402 - 2.30.0+: what works out of the box
DEFAULT_ON |= set(_NEW_ON) | set(_ALL_ON)
# settings of the built features (the type of the default decides how a value is read)
CFG_DEFAULTS = {
    "adv_ops_auto_backup_on_change": {"threshold": 10},
    "adv_state_schedule": {"notify": 0},
    "adv_adapt_usage_rank": {"max_move": 3},
    "adv_ops_perf_budget": {"auto_off": 0},
    "adv_state_rollout": {"hours": 24, "max_errors": 3},
    "apk_server_fallback": {"urls": ""},
    "apk_force_update": {"min_builds": "{}"},
    "adv_dev_git_sync": {"remote": ""},
    "adv_adapt_smart_defaults": {"days_simple": 3, "days_full": 14, "uses_full": 30},
    "daily_dl_limit": {"limit": 5},
    "ai_rate_limit_user": {"per_day": 30},
    "memory_guard": {"min_mb": 200},
    "session_expiry": {"days": 30},
    "ip_throttle_login": {"tries": 5},
    "anti_scrape": {"per_min": 300},
    "rate_limit_api": {"per_min": 60},
    "concurrency_limit": {"downloads": 2, "scans": 1},
    "maintenance_mode": {"text": "הבוט בתחזוקה קצרה. נחזור בקרוב 🙏"},
    "custom_welcome": {"text": ""},
    "home_cache": {"ttl": 60},
    # 2.31.0
    "scan_parallel": {"n": 4},                      # 2.39.0: 4 groups at once by default (was 3), and it adapts
    "vault_refresh": {"check": 60},
    "yt_gentle": {"cookies": "", "proxy": ""},
    # 2.32.0
    "movie_accuracy": {"accept": 80, "reject": 50, "tiny_mb": 20},
    "set_check_spotify": {"client_id": "", "client_secret": ""},
    "auto_join": {"per_day": 5},
    "auto_leave": {"dead_days": 120},
    # 2.33.0
    "stream_api": {"ttl_min": 360, "per_user": 2},
    "trusted_groups": {"words": ["קרטל"]},
    "subs_opensubtitles": {"api_key": "", "username": "", "password": ""},
    # 2.34.0
    "scan_follow": {"private_per_day": 10, "per_day": 25},
    "personal_forward": {"per_day": 3000, "batch": 20, "pause": 45},
    "vault_bg_copy": {"per_day": 150, "per_round": 15, "per_refresh": 40, "every_min": 10, "gap": 6},
    "vault_speed": {"preset": "fast", "max_per_day": 20000},                  # 2.40.0
    "vault_smart_dedupe": {"similar": 60, "edit_gap": 1.2, "account_edit_gap": 2.5},
    # 2.39.0
    "quality_order_dir": {"dir": "asc"},
}


@dataclass(frozen=True)
class Feature:
    id: str
    cat: str
    name: str
    desc: str
    how: str

    @property
    def live(self) -> bool:
        return self.id in LIVE

    @property
    def fixed(self) -> bool:
        return self.id in FIXED

    @property
    def default(self) -> str:
        return "on" if self.id in DEFAULT_ON else "off"


def _load() -> tuple[dict[str, tuple[str, str]], dict[str, Feature]]:
    cats: dict[str, tuple[str, str]] = {}
    feats: dict[str, Feature] = {}
    cur = ""
    for fname in ("ideas_a.txt", "ideas_b.txt", "ideas_c.txt"):
        for raw in (Path(__file__).parent / fname).read_text(encoding="utf-8").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            if raw.startswith("#"):
                cid, _, title = raw[1:].strip().partition("|")
                cur = cid.strip()
                cats[cur] = (title.strip(), title.strip().split(" ", 1)[0])
                continue
            fid, name, desc, how = (raw.split("|") + ["", "", ""])[:4]
            feats[fid.strip()] = Feature(fid.strip(), cur, name.strip(), desc.strip(), how.strip())
    return cats, feats


CATS, CATALOG = _load()


class Flags:
    META = "feat:{}"

    def __init__(self, db):
        self.db = db
        self._cache: dict[str, dict] = {}
        self.registry = None        # app.registry.Registry (2.7.0): the source of truth while registry_enabled

    def _reg(self):
        r = self.registry
        return r if r is not None and r.enabled else None

    def _raw(self, fid: str) -> dict:
        if fid not in self._cache:
            try:
                self._cache[fid] = json.loads(self.db.meta_get(self.META.format(fid), "") or "{}")
            except ValueError:
                self._cache[fid] = {}
        return self._cache[fid]

    def _save(self, fid: str, raw: dict) -> None:
        self._cache[fid] = raw
        # an ordinary write (not meta_set): the switches count as a change, so the next auto-backup includes them
        self.db.x("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                  (self.META.format(fid), json.dumps(raw, ensure_ascii=False)))

    @staticmethod
    def _check(fid: str) -> Feature:
        if fid not in CATALOG:
            raise KeyError(fid)
        return CATALOG[fid]

    def state(self, fid: str) -> str:
        f = self._check(fid)
        reg = self._reg()
        if reg is not None and reg.has(fid):
            return reg.state(fid)
        s = self._raw(fid).get("s")
        return s if s in STATES else f.default

    def on(self, fid: str) -> bool:
        reg = self._reg()
        if reg is not None and reg.has(fid):
            return reg.is_on(fid)              # also off when something it requires is off
        try:
            return self.state(fid) == "on"
        except KeyError:
            return False

    def set_state(self, fid: str, state: str, by: int = 0) -> str:
        self._check(fid)
        if state not in STATES:
            raise ValueError("מצב לא מוכר")
        reg = self._reg()
        if reg is not None and reg.has(fid):     # the old screens: switch dependencies on with it, never refuse
            reg.set_state(fid, state, by, with_deps=True, force=True)
            return state
        raw = dict(self._raw(fid))
        raw["s"] = state
        self._save(fid, raw)
        return state

    def reset(self, fid: str, by: int = 0) -> str:
        f = self._check(fid)
        reg = self._reg()
        if reg is not None and reg.has(fid):
            reg.set_state(fid, f.default, by, with_deps=True, force=True)
            raw = dict(self._raw(fid))
            raw.pop("cfg", None)
            raw["s"] = f.default
            self._save(fid, raw)
            return self.state(fid)
        self._save(fid, {})
        return self.state(fid)

    def cfg(self, fid: str, key: str, default=None):
        base = CFG_DEFAULTS.get(fid, {})
        val = (self._raw(fid).get("cfg") or {}).get(key, base.get(key, default))
        return val

    def set_cfg(self, fid: str, **changes) -> dict:
        self._check(fid)
        base = CFG_DEFAULTS.get(fid, {})
        raw = dict(self._raw(fid))
        cfg = dict(raw.get("cfg") or {})
        for k, v in changes.items():
            if k not in base:
                raise ValueError(f"אין הגדרה בשם {k} לתכונה הזו")
            kind = type(base[k])
            try:
                cfg[k] = kind(v) if kind is not str else str(v)[:500]
            except (TypeError, ValueError):
                raise ValueError("ערך לא תקין") from None
            if kind is int and cfg[k] < 0:
                raise ValueError("הערך חייב להיות 0 או יותר")
        raw["cfg"] = cfg
        self._save(fid, raw)
        return {k: self.cfg(fid, k) for k in base}

    def counts(self) -> dict:
        out = {"on": 0, "off": 0, "cancelled": 0}
        for fid in CATALOG:
            out[self.state(fid)] += 1
        return out

    def view(self, cat: str | None = None) -> list[dict]:
        items = []
        for f in CATALOG.values():
            if cat and f.cat != cat:
                continue
            base = CFG_DEFAULTS.get(f.id, {})
            it = {"id": f.id, "cat": f.cat, "name": f.name, "desc": f.desc, "how": f.how,
                  "live": f.live, "fixed": f.fixed, "state": self.state(f.id), "default": f.default,
                  "cfg": {k: self.cfg(f.id, k) for k in base}}
            reg = self.registry
            if reg is not None and reg.has(f.id):
                r = reg.get(f.id)
                it.update(build=r["build_status"], level=r["user_control"], uc_default=r["uc_default"],
                          surfaces=r["surfaces"], requires=r["requires"], effective=reg.is_on(f.id),
                          surface_states=r["surface_states"], fail_streak=r["fail_streak"],
                          native=r["native_app_only"], tier=r["tier"], origin=r["origin"])
            items.append(it)
        return items

    def public(self) -> dict:
        """What the apps get: only the built features, as on/off."""
        return {fid: self.state(fid) == "on" for fid in LIVE}


def today() -> str:
    """The date in Israel (a day that starts at midnight there, not at 02:00/03:00), as 2026-12-15."""
    from datetime import datetime, timezone
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("Asia/Jerusalem")).date().isoformat()
    except Exception:  # noqa: BLE001 - no tz database on some small hosts
        return datetime.now(timezone.utc).date().isoformat()


_current: Flags | None = None


def install(flags: Flags | None) -> None:
    global _current
    _current = flags


def on(fid: str) -> bool:
    """True when the feature is on. Before the hub exists (and in plain unit tests) the built-in default decides."""
    if _current is not None:
        return _current.on(fid)
    return fid in DEFAULT_ON


def cfg(fid: str, key: str, default=None):
    if _current is not None:
        return _current.cfg(fid, key, default)
    return CFG_DEFAULTS.get(fid, {}).get(key, default)
