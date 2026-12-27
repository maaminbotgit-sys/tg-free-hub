"""2.30.0: the ideas of waves 9 and 10 (and the recent ones) work out of the box, and are easy to switch.

* NEW_ON: on by default. New installs get them from the manifest; an existing install gets them once (meta
  `defaults:2.30.0`), but only for an idea no admin ever switched by hand (an admin's choice always stays).
* KEEP_OFF: ideas that stay off until an admin decides, each with the reason (they need setup, change what users
  see on their own, or open something to the outside).
* quick(): the groups for the "✨ החדשים" quick-switch card (one tap = applied, with undo), in the admin app and as
  /new in the bot.
"""
from __future__ import annotations

import logging

log = logging.getLogger("newdefaults")
MARK = "defaults:2.30.0"



W9 = ("adv_banner_command_palette adv_banner_health_lights adv_banner_pending_changes adv_banner_scenes adv_layout_time_travel "
      "adv_layout_templates adv_layout_folders adv_state_schedule adv_state_per_surface adv_state_kill_switch adv_state_dry_run "
      "adv_state_snapshots adv_adapt_empty_hide adv_adapt_migrate_layout adv_ops_audit_diff adv_ops_one_click_rollback "
      "adv_ops_auto_backup_on_change adv_dev_schema_validate "
      "adv_banner_live_viewers adv_banner_tips adv_banner_widgets adv_banner_per_admin adv_layout_schedule adv_layout_per_role "
      "adv_layout_per_device adv_layout_snap_grid adv_layout_widgets_home adv_layout_gesture_map adv_layout_copy_between "
      "adv_state_per_user adv_state_expire adv_state_graph adv_state_cost_aware adv_state_approval adv_state_webhooks "
      "adv_adapt_usage_rank adv_adapt_smart_defaults adv_adapt_low_bandwidth adv_adapt_conflict_resolve adv_adapt_self_heal "
      "adv_adapt_text_i18n adv_adapt_dark_aware adv_adapt_onboarding_gen adv_adapt_whatsnew_gen "
      "adv_user_own_toggles adv_user_own_layout adv_exp_funnels adv_exp_feedback_inline adv_exp_beta_group "
      "adv_exp_early_access_codes adv_exp_auto_sunset adv_ops_change_windows adv_ops_status_page_features adv_ops_rate_by_feature "
      "adv_ops_perf_budget adv_dev_cli adv_dev_api_public adv_dev_git_sync adv_dev_playground adv_dev_telemetry_export "
      "adv_banner_ai_assistant adv_banner_voice adv_layout_ab adv_layout_conditional adv_layout_ai_arrange adv_layout_live_collab "
      "adv_state_rollout adv_adapt_context adv_exp_ab_tests adv_exp_heatmap_taps adv_exp_session_replay_lite adv_ops_staging "
      "adv_ops_canary_bot adv_ops_chaos_test adv_dev_plugin_sdk adv_dev_generator").split()
W10 = ("apk_smart_back apk_double_back_exit apk_deep_links apk_push_fcm apk_local_notifs apk_bg_audio apk_media_session "
       "apk_pip_video apk_cast apk_service_worker apk_offline_songs apk_native_splash apk_statusbar_theme apk_keep_awake "
       "apk_rotate_fullscreen apk_immersive apk_adaptive_icon apk_update_check apk_force_update apk_biometric apk_native_share "
       "apk_clipboard_hint apk_network_aware apk_data_saver apk_crash_report apk_shrink apk_server_fallback "
       "apk_offline_autoretry apk_per_app_locale apk_edge_polish shortcuts_home_screen share_target splash_branding").split()
RECENT = ["panel_prev_next", "content_sources"]

KEEP_OFF = {
    "posts_toc": "כבוי לבקשתך: בפוסט כתוב כמה קבצים, פרקים ואיזו עונה, בלי קישור לכל קובץ",
    "adv_state_approval": "כל שינוי יחכה לאישור של מנהל שני",
    "adv_ops_change_windows": "חוסם שינויים מחוץ לשעות שנקבעו",
    "adv_ops_canary_bot": "צריך טוקן של בוט ניסוי נוסף",
    "adv_ops_chaos_test": "מכניס תקלות מכוונות כדי לבדוק עמידות",
    "adv_dev_api_public": "פותח API לשליטה מבחוץ",
    "adv_dev_git_sync": "צריך מאגר git",
    "adv_dev_plugin_sdk": "טוען קוד מקבצי תוספים",
    "adv_exp_session_replay_lite": "שומר את מסלולי הלחיצות של המשתמשים",
    "adv_ops_status_page_features": "מפרסם את רשימת התכונות בעמוד ציבורי",
    "adv_adapt_usage_rank": "משנה לבד את סדר הכפתורים לכל משתמש",
    "adv_adapt_smart_defaults": "מציג למשתמשים חדשים פריסה אחרת",
    "apk_clipboard_hint": "אנדרואיד מציג הודעה בכל פעם שהאפליקציה קוראת מהלוח",
    "apk_shrink": "הקטנת הקוד עלולה לשבור את הבנייה; כדאי להפעיל ולבדוק בנפרד",
}
NEW_ON = [k for k in W9 + W10 + RECENT if k not in KEEP_OFF]

# ---------------------------------------------------------------------------------------------- 2.31.0 and on
# Each version: the ideas that are switched on ONCE in an existing install (never over an admin's own choice).
V231_SWITCHES = ("real_seasons genre_tmdb_only directors_page sample_filter min_file_size exclude_podcasts year_filter "
                 "rating_filter group_ranking scan_report group_pause group_blacklist group_last_info store_health_check "
                 "disk_guard memory_guard tmp_cleanup_often daily_auto_backup backup_compress dead_file_check "
                 "auto_source_fallback security_headers csrf_admin rate_limit_api secret_scan_logs encrypt_secrets_db "
                 "block_executables hide_stack_traces my_list continue_watching next_episode_btn report_broken_file "
                 "notify_disk_low notify_scan_done notify_error_burst").split()
V231_NEW = ("fast_replies music_links_youtube failed_links_grouped media_scan_default scan_parallel home_rows_fix "
            "mtproto_telethon link_ask link_probe vault_group vault_link_cache vault_refresh running_card restricted_content "
            "genre_visibility tg_governor yt_gentle").split()
V232_NEW = ("live_all_sources doc_dedupe search_counters ondemand_search movie_accuracy filter_rules movie_ai_middle "
            "group_templates music_accuracy set_check_spotify auto_join scan_account quality_order vault_duplicates "
            "full_scan_groups").split()
V232_OFF = {"auto_leave": "יוצא מקבוצות לבד; כדאי להפעיל אחרי שמוודאים שהמחסן שומר את הקבצים"}
KEEP_OFF.update(V232_OFF)
V233_NEW = ("stream_api watch_button mx_intent format_check rename_report subs_sources subs_wizdom subs_opensubtitles "
            "subs_groups subs_store lyrics_embed music_link_tags video_subs_dl").split()
V233_OFF = {"lrc_file": "קובץ נוסף ליד כל שיר; המילים כבר בתוך הקובץ"}
KEEP_OFF.update(V233_OFF)
V234_NEW = ("home_groups_tab custom_categories genre_combo actor_pages phone_catalog phone_direct_images phone_direct_lyrics "
            "vault_posts separator_stickers vault_collections vault_bg_copy vault_songs restricted_vault asia_sections "
            "genre_mirror").split()
V235_NEW = ["identify_media", "apk_native_player"]
V239_NEW = ["tmdb_genres_live", "adult_module", "smart_posts", "quality_order_dir", "vault_posts_channel", "send_all_catalog", "genre_channel", "scan_select", "image_pool"]
V240_NEW = ["vault_speed", "vault_smart_dedupe", "caption_links_clean", "vault_parallel", "vault_batch_copy", "vault_bulk_forward", "quality_real", "scan_unified", "scan_takeout", "scan_auto_method", "scan_range_split", "adult_tags_tolerant"]
V2403_NEW = ["posts_flat", "episode_short_he"]
V2404_NEW = ["db_upkeep", "requests_banner", "samples_by_length", "account_sensitive", "scan_account_live", "scan_live_banner", "helper_bots", "watch_choice"]
V2405_NEW = ["chat_text_cleanup"]
V2410_NEW = ["placed_records_cleanup", "adult_move_purge"]
V2420_NEW = ["huge_split"]
V2430_NEW = ["series_complete", "added_digest"]
V2440_NEW = ["scan_direct_fast", "bot_join_groups", "catalog_live"]
V2450_NEW = ["scan_follow"]
V2460_NEW = ["personal_forward"]
V2470_NEW = ["group_links"]
V2490_NEW = ["orig_captions", "storage_crew"]
V2500_NEW = ["fwd_all_places"]
V2510_NEW = ["adult_hunt"]
V2511_NEW = ["title_conflict_he", "adult_slow_forward"]
V2512_NEW = ["scan_own_groups"]
V2513_NEW = ["adult_strict", "fullscan_both", "parallel_jobs"]
V2514_NEW = ["no_general_topic"]
V2516_NEW = ["trusted_groups"]
STEPS: list[tuple[str, list[str]]] = [("defaults:2.31.0", V231_SWITCHES + V231_NEW), ("defaults:2.32.0", V232_NEW),
                                      ("defaults:2.33.0", V233_NEW), ("defaults:2.34.0", V234_NEW), ("defaults:2.35.0", V235_NEW),
                                      ("defaults:2.39.0", V239_NEW), ("defaults:2.40.0", V240_NEW), ("defaults:2.40.3", V2403_NEW), ("defaults:2.40.4", V2404_NEW),
                                      ("defaults:2.40.5", V2405_NEW), ("defaults:2.41.0", V2410_NEW), ("defaults:2.42.0", V2420_NEW), ("defaults:2.43.0", V2430_NEW), ("defaults:2.44.0", V2440_NEW), ("defaults:2.45.0", V2450_NEW), ("defaults:2.46.0", V2460_NEW), ("defaults:2.47.0", V2470_NEW), ("defaults:2.49.0", V2490_NEW), ("defaults:2.50.0", V2500_NEW), ("defaults:2.51.0", V2510_NEW), ("defaults:2.51.1", V2511_NEW), ("defaults:2.51.2", V2512_NEW), ("defaults:2.51.3", V2513_NEW), ("defaults:2.51.4", V2514_NEW), ("defaults:2.51.6", V2516_NEW)]
ALL_ON = [k for _m, keys in STEPS for k in keys]

GROUPS = [
    ("v240", "🆕 2.40.0: כפולים, מהירות ומחסנים", "בלי כפולים, כיתובים בלי קישורים, 🐢/⚡/🚀, שליחה במקביל, סריקה מלאה במסך אחד, תגיות מבוגרים, פוסט לכל עונה", V240_NEW + V2403_NEW + V2404_NEW + V2405_NEW + V2410_NEW + V2420_NEW + ["posts_toc"] + V2430_NEW + V2440_NEW + V2450_NEW + V2460_NEW + V2470_NEW + V2490_NEW + V2500_NEW + V2510_NEW + V2511_NEW + V2512_NEW + V2513_NEW + V2514_NEW + V2516_NEW),
    ("v239", "🆕 2.39.0: ז'אנרים, מבוגרים, פוסטים חכמים", "כל ז'אנרי TMDB, פוסטים עם לוגו, שליחת הקטלוג, ערוץ ז'אנרים, סריקה מהירה", V239_NEW),
    ("v235", "🆕 2.35.0: זיהוי ונגן מלא", "איזה סרט זה (תמונה או סרטון), הנגן המלא באפליקציית האנדרואיד", V235_NEW),
    ("v234", "🆕 2.34.0: מחסן, ז'אנרים, שחקנים", "פוסטים במחסן, מדבקות, העתקה ברקע, קטגוריות, שילוב ז'אנרים, עמוד שחקן, עותק בטלפון", V234_NEW),
    ("v233", "🆕 2.33.0: צפייה וכתוביות", "צפייה בלי להוריד, נגן, MX, כתוביות, מילים בשירים, שינוי שם", V233_NEW + list(V233_OFF)),
    ("v232", "🆕 2.32.0: סריקה ודיוק", "ציון ביטחון, תור בדיקה, כללי סינון, שירים מול דיזר, סריקה מלאה, הצטרפות", V232_NEW + list(V232_OFF)),
    ("v231", "🆕 2.31.0: תיקונים ותשתית", "קישורים, מחסן, 2GB, ווסת קצב, תוכן מוגבל, ז'אנרים גלויים", V231_NEW),
    ("v231s", "✅ הודלקו ב-2.31.0", "מתגים קיימים שעובדים עכשיו כברירת מחדל", V231_SWITCHES),
    ("recent", "🆕 נוסף לאחרונה", "בחירת קבוצות, כפתורי הקודם / הבא", RECENT),
    ("w10", "📱 האפליקציות לאנדרואיד", "החלקים המובנים נכנסים באפליקציה רק אחרי בנייה מחדש", W10),
    ("w9", "🛰 כלים מתקדמים לניהול", "צילומי מצב, סצנות, תזמון, ניסויים, פריסות ועוד", W9),
]


def apply(hub) -> dict:
    """Once per install and per version: switch on the new defaults that no admin switched by hand. -> {on: [...]}"""
    out = _apply_one(hub, MARK, NEW_ON)
    for mark, keys in STEPS:
        out["on"] += _apply_one(hub, mark, keys)["on"]
    return out


def _apply_one(hub, mark: str, keys: list[str]) -> dict:
    db = hub.db
    if db.meta_get(mark, ""):
        return {"on": []}
    reg = hub.core.reg
    touched = {r["key"] for r in db.q("SELECT DISTINCT key FROM audit_log WHERE by_uid!=0 AND kind LIKE 'state%'")}
    want = [k for k in keys if reg.has(k) and reg.get(k)["state"] == "off" and k not in touched
            and not (reg.get(k).get("updated_by") or 0)]
    done: list[str] = []
    late = [k for k in want if k == "adv_adapt_whatsnew_gen"]           # last: so it drafts nothing for the rest
    for batch in ([k for k in want if k not in late], late):
        if not batch:
            continue
        try:
            r = reg.set_many(batch, "on", 0, with_deps=True, force=True)
            done += [c[0] for c in r.get("changes", [])]
        except Exception as e:  # noqa: BLE001 - one refusal must not stop the bot from starting
            log.warning("new defaults: %s", e)
            for k in batch:
                try:
                    reg.set_many([k], "on", 0, with_deps=True, force=True)
                    done.append(k)
                except Exception:  # noqa: BLE001
                    pass
    db.meta_set(mark, "1")
    if done:
        log.info("%s: %d ideas switched on", mark, len(done))
    return {"on": done}


def quick(hub) -> dict:
    from . import features
    from .apk_x import NATIVE
    reg = hub.core.reg
    out = []
    for gid, title, sub, keys in GROUPS:
        items = []
        for k in keys:
            if not reg.has(k):
                continue
            f = reg.get(k)
            cat = features.CATALOG.get(k)
            items.append({"key": k, "name": f.get("name") or (cat.name if cat else k), "desc": cat.desc if cat else "",
                          "state": f["state"], "off_reason": KEEP_OFF.get(k, ""),
                          "native": k in NATIVE})
        out.append({"id": gid, "title": title, "sub": sub, "items": items, "on": sum(1 for i in items if i["state"] == "on")})
    nat = False
    try:
        nat = hub.apkx.native_changed()
    except Exception:  # noqa: BLE001
        pass
    return {"groups": out, "native_changed": nat}
