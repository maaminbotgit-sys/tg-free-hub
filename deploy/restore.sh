#!/usr/bin/env bash
# שחזור גיבוי שהגיע מהבוט בטלגרם (2.38.0).
#   bash /root/tg-free-hub/deploy/restore.sh /root/tg-free-hub-backup-20261220-0000.db.gz [קונטיינר] [תיקיית הבוט]
# גיבוי בכמה חלקים: מעלים את כל החלקים (.001, .002…) לאותה תיקייה ונותנים את אחד מהם, או את השם בלי המספר.
# מה הוא עושה: מאחד חלקים, פותח את הדחיסה, בודק שהמסד שלם, עוצר את הבוט, שם את המסד במקום (את הקודם שומר בשם
# hub.db.before-restore), ומפעיל את הבוט מחדש. נוגע רק בבוט הזה.
set -euo pipefail
say(){ printf '%s\n' "$*"; }
die(){ say "❌ $*"; exit 1; }

F="${1:-}"; C="${2:-tg-free-hub}"; DIR="${3:-/root/$C}"
[ -n "$F" ] || die "שימוש: bash deploy/restore.sh <קובץ הגיבוי> [קונטיינר] [תיקייה]"
[ -d "$DIR/app" ] || die "לא מצאתי את הבוט ב-$DIR"
DBP="$(grep -E '^DATABASE_PATH=' "$DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
DBP="${DBP:-data/hub.db}"; case "$DBP" in /*) ;; *) DBP="$DIR/$DBP";; esac
DATA="$(dirname "$DBP")"; mkdir -p "$DATA"

# parts -> one file
BASE="${F%.[0-9][0-9][0-9]}"
TMP="$(mktemp -d "$DATA/.restore-XXXXXX")"; trap 'rm -rf "$TMP"' EXIT
if ls "$BASE".[0-9][0-9][0-9] >/dev/null 2>&1; then
  N=$(ls "$BASE".[0-9][0-9][0-9] | wc -l)
  say "🧩 מאחד $N חלקים…"
  cat "$BASE".[0-9][0-9][0-9] > "$TMP/backup"
else
  [ -f "$BASE" ] || die "הקובץ $F לא נמצא"
  cp "$BASE" "$TMP/backup"
fi

# open it
if [ "$(head -c 2 "$TMP/backup" | od -An -tx1 | tr -d ' ')" = "1f8b" ]; then
  say "📦 פותח את הדחיסה…"
  gunzip -c "$TMP/backup" > "$TMP/hub.db"
else
  mv "$TMP/backup" "$TMP/hub.db"
fi
rm -f "$TMP/backup"
[ "$(head -c 15 "$TMP/hub.db")" = "SQLite format 3" ] || die "זה לא קובץ גיבוי של הבוט (לא מסד SQLite)"
CHK="$(python3 -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('PRAGMA quick_check').fetchone()[0]); print(c.execute(\"SELECT COUNT(*) FROM sqlite_master WHERE name IN ('users','movies','meta')\").fetchone()[0])" "$TMP/hub.db" 2>&1 || true)"
[ "$(printf '%s\n' "$CHK" | head -1)" = "ok" ] || die "המסד בגיבוי פגום: $(printf '%s' "$CHK" | head -2 | tr '\n' ' ')"
[ "$(printf '%s\n' "$CHK" | sed -n 2p)" = "3" ] || die "הקובץ לא נראה כמו מסד של TG Free Hub"
say "✅ הגיבוי שלם ($(du -h "$TMP/hub.db" | cut -f1))"

read -r -p "לשחזר? הבוט ייעצר לרגע, והמסד הנוכחי יישמר בשם hub.db.before-restore. כתוב כן: " ANS < /dev/tty
[ "$ANS" = "כן" ] || [ "$ANS" = "yes" ] || [ "$ANS" = "y" ] || { say "בוטל. לא שיניתי כלום."; exit 0; }

# stop the bot (Docker, or its systemd service)
SVC=""
if command -v docker >/dev/null 2>&1 && docker inspect "$C" >/dev/null 2>&1; then
  docker stop "$C" >/dev/null; WHERE=docker
else
  for f in /etc/systemd/system/*.service; do
    [ -f "$f" ] || continue
    grep -qE "app\.(main|standalone)" "$f" && grep -q "WorkingDirectory=$DIR\$" "$f" && { SVC="$(basename "$f" .service)"; break; }
  done
  [ -n "$SVC" ] && systemctl stop "$SVC"
  WHERE=systemd
fi
OWN="$(stat -c '%u:%g' "$DBP" 2>/dev/null || echo 0:0)"
if [ -f "$DBP" ]; then
  rm -f "$DBP.before-restore"*
  mv "$DBP" "$DBP.before-restore"
  for x in -wal -shm; do [ -f "$DBP$x" ] && mv "$DBP$x" "$DBP.before-restore$x"; done
fi
mv "$TMP/hub.db" "$DBP"; chown "$OWN" "$DBP" 2>/dev/null || true
if [ "$WHERE" = docker ]; then docker start "$C" >/dev/null; elif [ -n "$SVC" ]; then systemctl start "$SVC"; fi
say "✅ שוחזר. הבוט עולה מחדש."
say "   כשהכול עובד, מוחקים את המסד הקודם:  rm -f $DBP.before-restore*"
