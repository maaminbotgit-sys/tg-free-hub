# BUILD_PROGRESS

## מצב נוכחי
- גל נוכחי: 10
- פריט אחרון שנבנה: 2.51.6 (🛡 קבוצות הקרטל בטוחות והתאומים שלהן, TMDB לפני מבוגרים, מטמון באפליקציית הניהול) / 2.51.5 (‎/roles: התפקיד של כל קבוצה, מבוגרים רק לפי מילות מפתח חזקות, תור הבדיקה, "איזה סרט זה?" לפי שם הקובץ) / 2.51.4 (באג לשונית הניהול, שום דבר ב-General, קבוצת מבוגרים רק למבוגרים, רשימת שמות החיפוש) / 2.51.3 (adult_strict, סריקה מלאה בשני החשבונות, כמה משימות ביחד, רק קבוצות שאין בחשבון האישי) / 2.51.2 (קבוצות חשבון הסריקה, שם הקובץ קודם, סידור לפי הכללים של עכשיו, קישורים בלי http) / 2.51.1 (מבוגרים גם ב-🐢, תור שלא נמחק, שם קובץ מול כיתוב, משימות ברקע) / 2.51.0 (בוטים משני החשבונות, 🔞 כל המבוגרים, 🔎 חיפוש מבוגרים מ-TMDB, ‎/botlinks, בלי עבודה כפולה) / 2.50.0 (🕶 אנונימיים במחסן, צוות בכל המקומות, החשבונות למבוגרים ולפרטית, מקלדת של שלושה כפתורים) / 2.49.0 (כיתוב מקורי בלי קישורים גם לקבצים הקודמים, ⏸ שליחה למחסן, צוות בוטים וסידור מחדש) / 2.48.1 (QR מטלפון אחד: QR חדש עכשיו, תקף עד) / 2.48.0 (חיבור חשבון סריקה עם QR, בלי קוד) / 2.47.4 (מספר ישראלי בהתחברות, המספר מוצג בהודעה) / 2.47.3 (הספירה הגדולה לא עוצרת את הבוט, כפתור שיחה או SMS) / 2.47.2 (הבדיקות רצות במקביל, בדיקת העדכון לא נכשלת על זמן) / 2.47.1 (קוד ההתחברות: לאן נשלח, שליחה בדרך אחרת, אימייל) / 2.47.0 (‎/grouplinks: קישורים לכל הקבוצות שנסרקות) / 2.46.0 (שני החשבונות מעבירים, חשבון הסריקה בכל המקורות, בקשות ואישורים) / 2.45.0 (ערוצי מקור, ‎/scanlogin, חשבון הסריקה נכנס לבד, הערכת זמן) / 2.44.0 (ישר למחסן: חשבון הסריקה ב-⚡, הבוט בקבוצות המקור; הקטלוג בטלפון כל דקה) / 2.43.0 (עונות: יש X מתוך Y, סדרות לא מלאות מוסתרות, סדרות משודרות מסודרות בסוף העונה, 🍿 נוספו ב-📣) / 2.42.1 (תוכן העניינים כמתג כבוי; במקומו כמה קבצים, פרקים ואיזו עונה) / 2.42.0 (פיצול כותרים ענקיים לסרטים האמיתיים לפי השם והאורך) / 2.41.1 (חיבור 2.40.6 עם 2.41.0) / 2.41.0 (סרטי מבוגרים רק בקבוצת המבוגרים, רשומות של קבצים שבמחסן, עותקים כפולים לפי משקל) / 2.40.6 (הבוט לא קופא בקטלוג גדול, גיבוי שנתקע נשלח שוב) / 2.40.5 (תמונות ישר מ-TMDB, ניקוי פטפוטים, דחיסה, ‎/slim) / 2.40.4 (פחות עומס על השרת, באנר אחד לבקשות, דוגמיות לפי האורך, חשבון הסריקה בזמן אמת, בוטים עוזרים, צפייה בטלגרם או בנגן) / 2.40.3 (פוסט לכל עונה, בלי תיוגים, תוכן עניינים בתוך הפוסט, פרקים "ע3 פ41" חוזרים לסדרות, בנייה מחדש של כל המחסנים) / 2.40.2 / 2.40.1 (בדיקות שעוברות גם בעדכון מתוך הבוט) / 2.40.0 – בלי כפולים במחסנים (ניקוי הקיימים במקביל לשליחה), כיתובים בלי קישורים, איכות לפי הרזולוציה, מהירות 🐢/⚡/🚀 עם בלם PEER_FLOOD, מריץ לכל מחסן וחבילות לנושאים, העברה בחבילות מחשבון הסריקה, סריקה מלאה במסך אחד (טווחים, takeout), תגיות מבוגרים גמישות
- פריט הבא: אין. כל הגלים הושלמו

## הושלם
| מפתח | גרסה | הערות | בדיקות |
|---|---|---|---|
| גל 0: הכנה | 2.6.1 | גיבוי (git), סריקת הפרויקט, 299 רעיונות קיימים ב-app/features, 385 חדשים | 313 בדיקות עוברות |
| תיקון: אפליקציית הניהול ריקה | 2.6.1 | `$` שימש לפני הגדרה ב-web/index.html | tests/test_web.py |
| תיקון: מסך סרטים ריק בפתיחה | 2.6.1 | מטמון מקומי + stale-while-revalidate בשרת | tests/test_web.py |
| core_migration | 2.7.0 | גיבוי pre-registry, טבלאות חדשות בלבד, schema_version, registry_enabled, מיפוי feat:<id> | test_registry MigrationTests |
| core_registry | 2.7.0 | טבלת features מ-features_manifest.json, is_on(key,surface), Features.on(key) | test_registry |
| core_state_engine | 2.7.0 | תלויות, תלויים, התנגשויות, אטומי, audit_log, undo 30 שנ׳, dry-run | StateEngineTests |
| core_surface_adapter | 2.7.0 | register_feature, /api/ui-manifest, setMyCommands מה-registry, guard ל-callback/פקודה | AdapterTests, test_core_bot |
| core_live_sync | 2.7.0 | features_rev, ETag/304, poll 30s+focus+ניווט, מטמון מקומי, רענון תפריט בבוט | test_core_api, test_core_bot |
| core_layout_store | 2.7.0 | layouts עם גרסאות, טיוטה/פרסום/חזרה, מקום נשמר בכיבוי, אזור "חדש" | LayoutTests |
| core_admin_toggle_ui | 2.7.0 | web/core/admin-core.js + /feat: סינונים, bulk, פריסטים, בטלים, יומן, ייצוא/ייבוא | בדיקת דפדפן (playwright) |
| core_smart_banner | 2.7.0 | ספירות, בריאות, שינויים ממתינים, חיפוש מהיר תלת-מצבי, טיפים | בדיקת דפדפן |
| core_layout_editor | 2.7.0 | גרירה (עכבר/מגע 300ms), תצוגת טלפון, undo/redo, JSON, ולידציה מול מגבלות טלגרם | LayoutTests + גרירה בדפדפן |
| core_user_control_policy | 2.7.0 | מתג ראשי+משטח, רמות, user_prefs, 403 בשרת, השעיה בלי מחיקה | PolicyTests, test_core_api |
| core_user_control_banner | 2.7.0 | לשונית 👤 שליטת משתמש + /feat ← 👤 | בדיקת דפדפן |
| core_user_personalization_ui | 2.7.0 | my.html + /my | test_core_bot, בדיקת דפדפן |
| core_deps_conflicts | 2.7.0 | requires/conflicts, מעגלים, self_test, כיבוי אוטומטי אחרי 3 קריסות, בריאות | StateEngineTests |
| גל 2: adv_uc_presets, adv_uc_per_group, adv_uc_request_access, adv_uc_user_reset, adv_uc_sync_devices, adv_uc_limits, adv_uc_preview_as_user, adv_uc_usage_report, adv_uc_forced_notices | 2.8.0 | app/registry/uc_ext.py, כולם כבויים כברירת מחדל (לפי הסימון בקובץ) | tests/test_wave2.py + דפדפן |
| גל 3: 66 רעיונות (נוחות, נגישות, פיצ'רים קטנים) | 2.9.0 | web/core/ux.js (צד לקוח, לכל הדפים), app/wave3.py (שרת ובוט), שינויים ב-index/movies/music/my | tests/test_wave3.py + דפדפן עם כל המתגים פעילים |
| גל 4 חלק א: 55 רעיונות (אישי, גילוי, TMDB, שיתוף) | 2.10.0 | app/movies/personal.py, web_extra.py, bot_extra.py, share_card.py, movies.html | tests/test_wave4.py + דפדפן |
| גל 4 חלק ב: 23 רעיונות (כלי קטלוג למנהל) | 2.11.0 | app/movies/admin_tools.py, שינויים ב-catalog.py/genres.py, index ו-movies | tests/test_wave4b.py + דפדפן |
| גל 5: 54 רעיונות (מוזיקה) | 2.12.0 | app/music/extras.py, app/music/web_extra.py, web/music.html, בוט: sg_/pl_/replace, לולאת מעקב אחרי אמנים | tests/test_wave5.py + דפדפן (כל המתגים פעילים, וגם כבויים) |
| גל 6 חלק א: 33 רעיונות (צמיחה, קהילה, חברתי, התראות למנהל) | 2.13.0 | app/community.py, community_bot.py, community_web.py, web/me.html, status.html, download.html, web/core/qr.js, לשונית 🤝 קהילה | tests/test_wave6a.py + דפדפן |
| גל 6 חלק ב: 24 רעיונות (מראה ועיצוב) | 2.14.0 | web/core/design.js (כל הדפים), app/botstyle.py (בוט), movies.html | tests/test_wave6b.py + דפדפן (טלפון, טאבלט, מסובב) |
| גל 6 חלק ג: 18 רעיונות (חיפוש וגילוי) | 2.15.0 | app/movies/search_x.py, search_web.py, catalog.browse, movies.html, music.html, בוט | tests/test_wave6c.py + דפדפן |
| גל 6 חלק ד: 32 רעיונות (משתמשים ופרופילים, התראות ותקשורת) | 2.16.0 | app/account.py, account_web.py, account_bot.py, notifs.py, web/core/profile.js, me.html (לשוניות), applogin.js, לשונית 🤝 קהילה | tests/test_wave6d.py + דפדפן |
| גל 7 חלק א: 15 רעיונות (קבוצות וסריקות) | 2.17.0 | app/groups_x.py, groups_web.py, הוקים ב-tguser/catalog/jobs, לשונית 👥 קבוצות | tests/test_wave7a.py + דפדפן |
| גל 7 חלק ב: 35 רעיונות (פאנל ניהול) | 2.18.0 | app/admin_x.py, admin_web.py, web/core/admin-x.js (לשונית 🛠 כלים), באנר ומיתוג ב-ux.js, הוקים ב-hub/policy/main/router/bot | tests/test_wave7b.py + דפדפן |
| גל 7 חלקים ג + ד: 38 רעיונות (עוד כלי ניהול, סטטיסטיקות) | 2.19.0 | app/admin_more.py, admin_more_web.py, admin_more_bot.py, web/core/admin-x.js, view-as ב-features.js, הוקים ב-community/catalog/jobs/main | tests/test_wave7c.py + דפדפן |
| גל 8 חלק א: 42 רעיונות (AI וחכמה) | 2.20.0 | app/ai_x.py, ai_x_web.py, ai_x_bot.py, router.stream + task_hook, hub.chat, web/core/ai-x.js (צ'אט, דף כותר, חיפוש, מוזיקה), לשונית AI בכלים | tests/test_wave8a.py + דפדפן |
| גל 8 חלק ב: 32 רעיונות (ביצועים ותשתית) | 2.21.0 | app/perf.py, perf_web.py (PerfASGI, FeatureGZip, /api/img), הוקים ב-db/telegram/bot/jobs/catalog/main/media, לשונית ביצועים | tests/test_wave8b.py + דפדפן |
| גל 8 חלק ג: 33 רעיונות (אבטחה ופרטיות) | 2.22.0 | app/sec.py, sec_web.py (SecurityASGI, FeatureCORS), web/core/sec-x.js, terms/privacy/takedown.html, הוקים ב-main/jobs/files/community/updater/bot | tests/test_wave8c.py + דפדפן |
| גל 8 חלק ד: 43 רעיונות (פיתוח, באגים, בדיקות) | 2.23.0 | app/devtools.py, dev_web.py, updater.dry_run, plugins/examples, scripts/, Makefile, CI; תיקוני באגים ב-parse/catalog/tmdb/telegram/db/files | tests/test_wave8d.py, test_parse_names.py, test_api_smoke.py + דפדפן |
| גל 9 חלק א: 18 רעיונות ⭐ (באנר, פריסות, מצבים, תפעול) | 2.24.0 | app/adv.py, adv_web.py, adv_bot.py, adv_schema.py, web/core/adv-x.js, הוקים ב-registry/store, layout, Core, updater | tests/test_wave9a.py + דפדפן |
| גל 9 חלק ב: 26 רעיונות (באנר, פריסות, מצבים, התאמה אוטומטית) | 2.25.0 | app/adv_more.py, adv_more_web.py, הוקים ב-registry (layout_pick, gates), hub._override, bot, features.js, ux.js, index.html, adv-x.js, admin-core.js | tests/test_wave9b.py + דפדפן |
| גל 9 חלק ג: 16 רעיונות (משתמש, ניסויים, תפעול, פיתוח) | 2.26.0 | app/adv_c.py, adv_c_web.py (FeatureLimitASGI, /api/ext), web/features.html, playground.html, my.html, scripts/feat.py | tests/test_wave9c.py + דפדפן |
| גל 9 חלק ד: 16 רעיונות 🚀 (עוזר, קול, A/B, תנאים, חשיפה הדרגתית, סביבת בדיקה, קנרי, SDK, מחולל) | 2.27.0 | app/adv_d.py, adv_d_web.py, adv_expr.py, הוקים ב-Layouts.save_guards, PluginManager.extra_files, hub._override, features.js, adv-x.js, admin-core.js | tests/test_wave9d.py + דפדפן |
| גל 10: 30 רעיונות APK + 3 מגל 3 (קיצורים, שיתוף אל האפליקציה, מסך פתיחה) | 2.28.0 | app/apk_x.py, apk_x_web.py, app/apk/native.py, template.py, factory._tpl, web/core/apk-x.js, web/sw.js, music/movies/index, adv-x.js (📱) | tests/test_wave10.py + דפדפן + javac |
| panel_prev_next + MANUAL_HE.txt + תיקון updater | 2.29.0 | app/panelnav.py (ב-TG.call), bot._panel_nav, prevNext() ב-index.html, admin-x.js, admin-core.js, updater.allowed, tests/_tree.py | tests/test_panelnav.py + דפדפן + הרצה בתיקיית עדכון מדומה |
| content_sources + newdefaults + ✨ quick | 2.30.0 | app/sources.py, sources_web.py, newdefaults.py, catalog._build (movies_off, hidden=2), admin_ui a_src*/a_new*, web/core/sources.js, web/core/quick.js, apk_x (push guard), store.health | tests/test_sources.py + דפדפן (w30) + הרצה בתיקיית עדכון מדומה |
| 2.39.0: ז'אנרים מ-TMDB, מודול מבוגרים, קטלוג מהיר, פוסטים חכמים, שליחת קטלוג, ערוץ ז'אנרים, באנר סריקה | 2.39.0 | movies/tmdb_genres.py, movies/adult.py + adult_seed.py, adult_ui.py, movies/fastpool.py, vp_format.py, vp_stream.py, catalog_send.py, genre_channel.py, scan_select.py, images.py, movies/hesearch.py, v239.py, tools/bench_catalog.py · החלטות: DECISIONS.md | tests/test_v239.py (54) + tools/bench_catalog.py |
| 2.40.4: פחות עומס, באנר בקשות, דוגמיות, חשבון סריקה חי, בוטים עוזרים, איפה לצפות | 2.40.4 | vault_copy.py (waiting, wake), db.py, perf.py (db_upkeep), requests_banner.py, vault_dedupe.py (samples), tguser/manager.py (ensure_sensitive), scan_select.py (news), helper_bots.py, vault_posts.py (_pick), movies/watch_mode.py, web/movies.html | tests/test_v2404.py (34) |
| 2.40.5: שרת קל – תמונות ישר מ-TMDB, ניקוי פטפוטים, דחיסה | 2.40.5 | slim.py, images.py, v239.py, perf.py | tests/test_v2405.py |
| 2.40.6: בלי קפיאות בקטלוג גדול, גיבוי שנתקע נשלח שוב | 2.40.6 | dup_ident.py (Pool), vault_posts.py, vault_dedupe.py, vault_copy.py, mtproto.py, tgbackup.py | tests/test_v2406.py |
| 2.41.0: מבוגרים רק בקבוצת המבוגרים, רשומות של קבצים שבמחסן, כפולים לפי משקל | 2.41.0 | adult_move.py, placed_cleanup.py, db.py (src_keep, adult_moved), restrict.py (rsticky, freeze), movies/adult.py, slim.py, ו-src_keep בקוראים: catalog, cats, identify, dups, vault_dedupe, vp_format, groups_x | tests/test_v2410.py (14) |
| 2.41.1: חיבור 2.40.6 עם 2.41.0 | 2.41.1 | מיזוג תלת-כיווני מול 2.40.5; catalog.py, cats.py, vault_dedupe.py | כל הבדיקות |
| 2.42.0: פיצול כותרים ענקיים | 2.42.0 | huge_split.py, vault_posts.py (huge: hs_titles), slim.py (טקסט אחרי קובץ), bot.py (hs:) | tests/test_v2420.py (13) |
| 2.42.1: תוכן העניינים כמתג כבוי, ספירת קבצים ופרקים | 2.42.1 | vp_layout.py (counts_line), vault_relayout.py (recaption), newdefaults.py (KEEP_OFF) | tests/test_v2421.py (5) |
| 2.43.0: עונות, סדרות לא מלאות, 🍿 נוספו | 2.43.0 | seasons.py, added_digest.py, restrict.py (blocked), movies/personal.py (last_aired), bot.py (sx:, ag:, /series, /added), vault_relayout.py, web/movies.html, movies/web_extra.py | tests/test_v2430.py (14) |
| 2.44.0: ישר למחסן, הקטלוג בטלפון | 2.44.0 | bot_join.py, vault_posts.py (העתקה ישירה), vault_copy.py, speed.py (⚡), restrict.py (soft_changed), seasons.py, web/core/mindex.js (browse, live), web/movies.html | tests/test_v2440.py (15) |
| 2.45.0: ערוצים, חשבון סריקה, הערכת זמן | 2.45.0 | bot_join.py (ערוצים, my_chat_member), scan_setup.py (חדש), remote.py (‎/scanlogin), groups_v232.py (‎/scanaccount), vault_copy.py (⏱), vault_posts.py | tests/test_v2450.py (28) |
| 2.46.0: שני חשבונות, כל המקורות, בקשות | 2.46.0 | vault_copy.py (personal_forward), vault_posts.py, vault_dedupe.py (כיתובים), scan_setup.py (כל המקורות, בקשות, ‎/scanlink, מעקב 2 דקות), groups_v232.py | tests/test_v2460.py (17) |
| 2.47.0: קישורים לכל הקבוצות | 2.47.0 | group_links.py (חדש), bot.py (‎/grouplinks), admin_ui.py, groups_v232.py, polling.py (תפריט) | tests/test_v2470.py (10) |
| 2.47.1: קוד ההתחברות | 2.47.1 | remote.py (_where, _resend, _email_sign_in) | tests/test_v2471.py (10) |
| 2.47.2: בדיקות במקביל | 2.47.2 | tests/__init__.py (load_tests במקביל), updater.py (900) | tests/test_v2472.py (4) |
| 2.47.3: בלי תקיעות, שיחה | 2.47.3 | scan_setup.py (waiting_by_chat), bot_join.py, group_links.py, vault_copy.py, groups_v232.py, remote.py | tests/test_v2473.py (2), test_v2471 (+2) |
| 2.47.4: מספר טלפון | 2.47.4 | remote.py (clean_phone, show_phone) | tests/test_v2474.py (3) |
| 2.48.0: חיבור עם QR | 2.48.0 | qrimg.py (חדש), remote.py (qr_start, _qr_wait, _qr_done), groups_v232.py (‎/scanqr, g2:sqr), polling.py | tests/test_v2480.py (11) |
| 2.48.1: QR מטלפון אחד | 2.48.1 | remote.py (qr_renew, _qr_caption, _qr_remaining) | tests/test_v2480.py (+3) |
| 2.49.0: כיתוב מקורי, ⏸, צוות המחסן | 2.49.0 | vault_posts.py (orig_caption), vault_copy.py (⏸, כיתוב בהעברה), orig_recap.py (חדש), storage_crew.py (חדש), vault.py, vault_relayout.py, vp_layout.py, bot.py, polling.py | tests/test_v2490.py (21) |
| 2.50.0: אנונימיים, צוות בכל המקומות, fwd_all_places, מקלדת | 2.50.0 | storage_anon.py (חדש), vault_posts.py (_note_sent, by_account), vault_copy.py (run_places), scan_setup.py (in_places), vault_dedupe.py (_edit_anonymous), storage_crew.py (places, join_all), home_ui.py, bot.py | tests/test_v2500.py (31) |
| 2.51.0: בוטים משני החשבונות, מבוגרים, botlinks, vp_done | 2.51.0 | storage_crew.py (accounts, make, start_max, loop, push_adults), adult_hunt.py (חדש), bot_links.py (חדש), vault_posts.py (vp_done), vault_relayout.py, orig_recap.py | tests/test_v2510.py (36) |
| 2.51.1: מבוגרים גם ב-🐢, תור, title_conflict_he, משימות | 2.51.1 | vault_copy.py (_slow_adult, _scan_cannot_post), vault_posts.py (run_queue, _still_missing), movies/parse.py, title_fix.py (חדש), adult_hunt.py (deep_round), movies/adult.py (discover_page), jobs.py (start_task), storage_crew.py, update_ui.py | tests/test_v2511.py (15) |
| 2.51.2: scan_own_groups, שם הקובץ קודם | 2.51.2 | scan_groups.py (חדש), jobs.py (start_sync via), movies/parse.py (file_he_words, caption_conflict, same_words), movies/catalog.py (_group_tags, _upsert), title_fix.py (group_tags), vault_posts.py (DONE_RULES), caption_clean.py (BARE) | tests/test_v2512.py (9) |
| 2.51.3: adult_strict, fullscan_both, parallel_jobs | 2.51.3 | movies/adult.py, adult_move.py (send_back, back_round), groups_v232.py (_readers, _do_fullscan_split), jobs.py (lanes, sem), scan_groups.py (personal_ids), storage_crew.py (load_line), vault_posts.py, movies/parse.py | tests/test_v2513.py (7) |
| 2.51.4: באג לשונית הניהול, no_general_topic, רשימת השמות | 2.51.4 | main.py, web/index.html, vault_posts.py (no_topic, targets), vp_layout.py, place_fix.py (חדש), adult_hunt.py (report), storage_crew.py | tests/test_v2514.py (7) |
| core_native_gate | 2.7.0 | X-App-Version/X-App-Caps, needs_update | AdapterTests |

## נתקע / דורש אישור
- shortcuts_home_screen, splash_branding, share_target (גל 3): נבנו בגל 10 (2.28.0).
- language_switch: מתרגם את המעטפת (לשוניות, כותרות, כפתורים נפוצים). תרגום מלא של כל הטקסטים הוא עבודה נפרדת.
- quick_forward: שיתוף קישור לכותר (t.me/share או שיתוף המכשיר), לא העברת הקובץ עצמו (דורש מצב inline בבוט).
- hebrew_date: באפליקציות בלבד (לפייתון אין לוח עברי מובנה).
- גל 4, חסומים עד שיהיה נגן וידאו בסטרימינג (קבצי וידאו גדולים מ-20MB לא נגישים דרך Bot API, צריך MTProto): netflix_player, resume_point, skip_intro, playback_speed, subtitle_picker, subtitle_sync, subtitle_style, audio_track_picker, hover_preview, device_download, subtitle_search.
- native_android_app (גל 6): אפליקציה נטיבית ב-Kotlin היא פרויקט נפרד שלם, לא שינוי בפרויקט הזה. הועבר לגל 10 (APK).
- רעיונות של גל 6 שהמשטחים שלהם בקובץ הם 🤖 בוט · 📱 אפליקציה בלבד (למשל community_requests_vote, feedback_form) לא מופיעים במיני-אפליקציה של טלגרם, לפי הקובץ. בבוט יש להם פקודות (`/votes`, `/feedback`).
- multi_ratings (צריך מפתח API חיצוני, למשל OMDb), voice_search (תמלול דרך ה-AI), download_zip (מגבלת 50MB להעלאה מבוט), qr_for_title (אין ספריית QR בסביבה): לא נבנו.

- edit_all_texts: עורך את ההודעות הראשיות של הבוט (ברכה, חסום, אין הרשאה, לא נמצא, תודה על משוב, מגבלת הורדות). שאר הטקסטים נשארו בקוד.

- time_based_access: חלון השעות נאכף דרך policy (התפריטים בבוט ובאפליקציות, ה-manifest ו-effective). נקודות קצה שבודקות רק את המתג הכללי (features.on) לא יודעות על החלון.
- link_health_scan בודק קישורי http בלבד (פוסטרים, רקעים, עטיפות, APK). קבצים בטלגרם נבדקים ב-store_health_check / dead_file_check.

- ai_streaming_reply: זרימה אמיתית רק בספקים מסוג OpenAI-compatible (לא מודלי "חשיבה"). בספק אחר התשובה מגיעה כרגיל.
- voice_command: התמלול דרך Whisper של Groq או OpenAI. בלי מפתח של אחד מהם הבוט מסביר שאין תמלול.
- ai_playlist_cover: העטיפות נשמרות בדיסק (data/cover_cache) בפעם הראשונה; בלי עטיפות זמינות נוצרת עטיפה צבעונית.

- worker_split (חלקי): תהליכי ffmpeg / yt-dlp רצים בעדיפות CPU נמוכה. הפרדה מלאה לתהליך worker דורשת חיבור מסד נפרד ותור בין תהליכים; לא נעשה.
- smart_prefetch: מוזיקה בלבד (השרת מכין את השירים הבאים). פרק הבא של סדרה לא נטען מראש כי הקבצים נשלחים דרך טלגרם ולא מוזרמים.
- fts_incremental: הטריגרים כבר היו חלקיים במסדים חדשים; המתג מתקן מסדים ישנים ומוסיף בדיקה שהשם באמת השתנה.

- suspicious_login: מדינה מגיעה מכותרת של ה-CDN (CF-IPCountry ודומות). בלי CDN ההשוואה היא לפי רשת (קוד מגובב של שני החלקים הראשונים של הכתובת), בלי מאגר GeoIP.
- encrypt_secrets_db: כל הסודות כבר היו מוצפנים (Fernet עם SECRET_KEY); המתג מוסיף בדיקה שמאמתת את זה בפאנל.
- csrf_admin: הכניסה היא בכותרת Authorization ולא בעוגייה, כך ש-CSRF קלאסי לא אפשרי; המתג מוסיף דרישת כותרת X-Requested-With שהדפים שולחים.
- two_admin_approval: עובד רק כשיש 2 מנהלים או יותר ב-ADMIN_IDS. האישור תקף ל-15 דקות ולשימוש אחד.

- 24 רעיונות הבאגים של גל 8 (ועוד 6 של כלי פיתוח) תוקנו ישירות בקוד ולכן אין להם מתג (features.FIXED). שני באגים נשארו מתגים: bug_thread_lock (חיבור קריאה נפרד לכל תהליכון) ו-bug_cors_wildcard (סגירת CORS), כי הם משנים התנהגות.
- run_tests_panel / auto_tests_on_update: הבדיקות רצות על השרת (pytest, ואם אינו מותקן unittest). בשרת בלי תיקיית tests הבדיקה מדולגת.

- גל 9 נבנה לפי סדר הקובץ: ⭐ קודם (2.24.0), אחר כך הרגילים, ו-🚀 בסוף.
- adv_layout_folders: התיקייה היא אזור "folder:" בפריסה. ב-manifest כל כפתור שבתיקייה מקבל שדה folder, כדי שהמסכים יקבצו אותו.
- adv_adapt_empty_hide: עובד על כפתורים שרשמו מונה (`app.adv.counter`). כרגע: דף ההורדה ו"ההתאמה שלי". למנהלים ה-manifest מחזיר hidden עם הסיבה.
- adv_banner_health_lights: TMDB נבדק לפי הבקשות האחרונות (בלי בקשה נוספת כל 30 שניות).

- adv_state_approval: עובד רק כשיש 2 מנהלים או יותר. שינוי של המערכת עצמה (תזמונים, מתג חירום, שחזור) לא מחכה לאישור.
- adv_layout_per_role / per_device: הירושה היא ברמת אזור (slot): אזור שלא שונה בשכבה נלקח מהבסיס. סדר: מכשיר ← תפקיד ← תגיות (לפי עדיפות הקבוצה), האחרון גובר.
- adv_adapt_smart_defaults: לפי שדה tier במניפסט (1 = בסיסי). משתמש חדש רואה רק tier 1, אחרי 3 ימים גם 2, אחרי 14 יום או 30 שימושים הכל. מנהלים תמיד רואים הכל.
- adv_adapt_self_heal: נספר בבוט (פקודה או כפתור שקרסו) ובדפים (Features.fail).
- adv_adapt_text_i18n: שמות הכפתורים בלבד. שאר הטקסטים במסכים עוברים דרך language_switch.

- adv_user_own_toggles ו-adv_user_own_layout עובדים רק כשההתאמה האישית פתוחה במשטח (המתג הראשי של שליטת המשתמש).
- adv_dev_git_sync: אם כתובת ה-remote כוללת סיסמה או טוקן, היא נשמרת בהגדרות התכונה. עדיף מפתח SSH (deploy key) לריפו פרטי.
- adv_ops_rate_by_feature באתר: חל רק על נתיבים שהמנהל קשר לתכונה (למשל /api/ai/). בבוט הוא חל על כל הפקודות והכפתורים של התכונה.
- adv_dev_playground: התצוגה נשמרת בזיכרון 15 דקות ופועלת רק בתוך המסגרות של המגרש (לא משנה את מה שהמנהל רואה בשאר הדפים).

- adv_layout_live_collab: הנוכחות והנעילות עוברות בבקשות HTTP כל שנייה וחצי ולא ב-WebSocket (עובד בכל דפדפן ובמיני-אפליקציה בלי שינוי בשרת). נעילה של אזור פגה אחרי 15 שניות בלי פעילות, והשרת מסרב לשמור שינוי באזור שנעול אצל מנהל אחר.
- adv_ops_canary_bot: הבוט השני משתמש באותו קוד ובאותו מסד נתונים, עם המתגים של סביבת הבדיקה (לתפריטים ולהרשאות). שליחת קבצים מהקטלוג עוברת דרך הבוט הראשי. אי אפשר לשנות ממנו מתגים.
- adv_dev_plugin_sdk: קוד של תוסף רץ בתוך הבוט עם כל ההרשאות. החתימה (HMAC עם SECRET_KEY) מבטיחה רק שהקובץ לא השתנה אחרי שהמנהל אישר אותו.
- adv_dev_generator: הרעיונות החדשים נכתבים ל-data/ideas_generated (לא לקובץ המניפסט של הקוד, כי עדכון היה מוחק אותם).
- adv_banner_ai_assistant / adv_dev_generator: עם ספק AI התשובה מה-AI (רק מפתחות קיימים, עד 40 שינויים). בלי AI: כללים קבועים.

- גל 10: אין נגן סרטים בתוך האפליקציה (חסום מגל 4), לכן מצב וידאו (מסך דולק, מסך מלא, תמונה בתוך תמונה, סיבוב) פועל על נגן הטריילר של יוטיוב. Cast פותח את יוטיוב / Chrome, שבהם Cast מובנה.
- גל 10: apk_keep_awake = Wake Lock בדפדפן + דגל של אנדרואיד. פסי המערכת דרך תוסף קטן שלנו (HubNative), לא @capacitor/status-bar. apk_offline_songs שומר ב-IndexedDB, לא בתוסף קבצים. apk_media_session = מטא-דאטה של MediaSession במסך הנעילה + שירות רקע מסוג mediaPlayback, לא מימוש MediaSession נייטיב מלא.
- גל 10: הקוד הנייטיב (tools/apply_native.py, ג'אווה, מניפסט, gradle) רץ רק במכונת הבנייה של GitHub. כאן נבדק מול עץ אנדרואיד מדומה וקומפילציה מול ממשקים מדומים, לא בנייה אמיתית. אחרי הדלקה של תכונה מובנית צריך לבנות מחדש את האפליקציות (🛰 מתקדם ← 🔨 בנייה מחדש).
- גל 10: push צריך פרויקט Firebase: google-services.json (נכנס לאפליקציה בבנייה) ומפתח service account (לשליחה, מוצפן בשרת).
- גל 3 (shortcuts_home_screen, share_target, splash_branding) נבנו בגל 10. במיני-אפליקציה של טלגרם: קיצור = addToHomeScreen של טלגרם. share_target ו-splash_branding פועלים רק באפליקציה (בטלגרם אין יעד שיתוף, ומסך הטעינה נקבע ב-BotFather).

- panel_prev_next: היסטוריית מסכים לכל הודעה, בזיכרון (3000 הודעות, 20 מסכים). חזרה מציגה צילום של המסך ולא מריצה שוב את הכפתור, כדי שפעולה (מחיקה, הורדה) לא תחזור. תפריט = 2 כפתורי callback ומעלה.

## החלטות ארכיטקטורה
- המתגים הקיימים (`app/features`, טבלת meta `feat:<id>`) נשארים מקור תואם-לאחור; ה-registry החדש נבנה מעליהם עם דגל `registry_enabled`.
- אין FastAPI בסביבת הבדיקות: הלוגיקה נבנית במודולים טהורים (registry/policy/layout) עם בדיקות יחידה, ונקודות הקצה דקות. tests/_fastapi_stub.py מריץ את ה-handlers האמיתיים בבדיקות.
- רעיון "בנוי" = נמצא ב-features.LIVE (מסונכרן ל-build_status בהפעלה).
- תלויות על core_* (לא מתגים) נחשבות תמיד מתקיימות.
- 9 רעיונות של גל 5 כבר עבדו בנגן לפני המתגים (repeat_shuffle, liked_songs, recently_played, artist_pages, album_pages, gapless_prefetch, lock_screen_controls, synced_lyrics, mini_player): `features.EXISTING_ON`. בהפעלה הראשונה של 2.12 הם מודלקים פעם אחת (meta `seed:existing_on:2.12`), כדי שהעדכון לא ייקח כלום. אחר כך בחירת המנהל נשמרת.
- waveform_seek דורש ffmpeg בשרת (כבר קיים בשביל יוטיוב). בלעדיו הגל פשוט לא מוצג.
- hebrew_font משתמש בגופן העברי שכבר בפרויקט (web/fonts/opensans-he.woff), כי אין גישה להורדת Heebo/Assistant מכאן.
- ב-web/core/ux.js: append/replaceChildren מדלגים על null/false (באג חוזר שהציג "null" בכמה מסכים).
- חיפוש סלחני / חלקי / תעתיק: אינדקס בזיכרון (search_x.SearchX) שנבנה מחדש כשהקטלוג משתנה, ומוסיף תוצאות אחרי ה-FTS בעמוד הראשון בלבד.
- by_plot ללא embeddings: התאמת מילות התוכן לתקציר של TMDB (60% מהמילים).
- טוקן כניסה חדש: uid.exp.iat.sig (iat בשביל logout_all). טוקנים ישנים (uid.exp.sig) עדיין נקראים, ונחשבים iat=0.
- הפרופיל (multi_profiles) עובר בכותרת X-Profile (id.sig) שמוסיף web/core/profile.js לכל קריאת /api; השרת מאמת ושם אותו ב-contextvar לבקשה.
- כל ההודעות היזומות למשתמשים עוברות דרך notifs.send: מרכז ההתראות, הסוגים, השתקה ושעות שקט, כפתורים מהירים.
- EXISTING_ON נזרע עכשיו לפי מפתח (meta seed:on:<key>), כך שרעיונות "קיימים" שמתווספים בגלים הבאים נדלקים פעם אחת גם בהתקנה קיימת.
- ‎/about נשאר פקודת ליבה (לא נקשר ל-credits_footer) כדי לא לשנות התנהגות קיימת.
- גל 7 ב: "בעלים" = המנהל הראשון ב-ADMIN_IDS. רק הוא קובע תפקידים, משחזר, חוזר לגרסה, מייבא הגדרות, רואה את המסד ומפעיל מחדש. מנהל משנה (role=sub_admin) הוא מנהל לכל השאר; עורך תוכן (editor) מקבל רק את כלי הקטלוג.
- per_feature_permission נכנס ל-policy דרך override_hook: הרשאה אישית גוברת על מצב המנהל רק לאותו משתמש.
- feature_presets נוסף ל-EXISTING_ON (עבד לפני המתג).
- view_as_user: כותרת X-View-As (מ-?view_as= בדף, נשמר ב-sessionStorage של הלשונית). השרת מחליף את המשתמש רק למנהל ורק בבקשות קריאה; כל POST נחסם (403).
- join_source נשמר בעמודה users.source: invite / start:<פרמטר> / direct / app.
- /jobs של המשתמש נשאר כמו שהוא; לוח המשימות של המנהל בבוט הוא /alljobs.


### הערות 2.30.0
- newdefaults.apply רץ פעם אחת (meta `defaults:2.30.0`): מדליק רק מתגים כבויים שאין להם שינוי ידני ביומן (by_uid != 0) ו-updated_by == 0. adv_adapt_whatsnew_gen נדלק אחרון.
- KEEP_OFF (13) עם סיבות בעברית, מוצגות בכרטיס ✨ ובבוט.
- hidden=2 = סרט שהוסתר כי הקבוצה היחידה שלו כובתה; _refresh מחזיר אותו ל-0 כשיש לו שוב מקור.
- native_config מסיר את apk_push_fcm כשאין google-services, כדי שהאפליקציה לא תקרוס.
