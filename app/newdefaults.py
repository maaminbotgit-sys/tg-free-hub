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

GROUPS = [
    ("recent", "🆕 נוסף לאחרונה", "בחירת קבוצות, כפתורי הקודם / הבא", RECENT),
    ("w10", "📱 האפליקציות לאנדרואיד", "החלקים המובנים נכנסים באפליקציה רק אחרי בנייה מחדש", W10),
    ("w9", "🛰 כלים מתקדמים לניהול", "צילומי מצב, סצנות, תזמון, ניסויים, פריסות ועוד", W9),
]


def apply(hub) -> dict:
    """Once per install: switch on the new defaults that no admin switched by hand. -> {on: [...]} ."""
    db = hub.db
    if db.meta_get(MARK, ""):
        return {"on": []}
    reg = hub.core.reg
    touched = {r["key"] for r in db.q("SELECT DISTINCT key FROM audit_log WHERE by_uid!=0 AND kind LIKE 'state%'")}
    want = [k for k in NEW_ON if reg.has(k) and reg.get(k)["state"] == "off" and k not in touched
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
    db.meta_set(MARK, "1")
    if done:
        log.info("2.30.0 defaults: %d ideas switched on", len(done))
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
