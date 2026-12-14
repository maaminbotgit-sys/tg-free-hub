# TG Free Hub

Telegram bot + Mini App + multi-provider AI (rotating keys, add any model at runtime), file library,
link downloader, AI video maker, and a self-upgrade system (plugins with version history and rollback).

Start with `START_HERE_HE.md` (Hebrew). Docs are in Hebrew: `README_HE.md` (full guide), `TERMUX_HE.md` (run on an Android phone),
`GITHUB_HE.md` (GitHub + Render), `SELFDEV_HE.md` (self-upgrade), `PHONE_HE.md` (Android control with human approval), `TGUSER_HE.md` (full group history from your own account).

Never commit `.env`. Run tests: `python -m unittest tests.test_core tests.test_media tests.test_selfdev tests.test_features tests.test_phone tests.test_remote tests.test_v2`.

Version 2.0.0: movie catalog + movies Mini App (`web/movies.html`), model picker (`/model`), automatic model updates. See `MOVIES_HE.md` and `CHANGELOG_HE.md`.

`REMOTE_HE.md`: חיבור החשבון, הגדרות, משתמשים, לוגים והפעלה מחדש, הכול מתוך הבוט.
