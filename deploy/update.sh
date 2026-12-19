#!/usr/bin/env bash
# עדכון TG Free Hub בשרת, בלי לגעת ב-.env ובנתונים (data/).
#   bash deploy/update.sh "/root/tg-free-hub (2.0.0).zip"
# בלי נתיב: הזיפ החדש ביותר ב-/root שמתחיל ב-tg-free-hub.
# מה הוא עושה: מאתר את ההתקנה (שירות systemd שמריץ app.main / app.standalone, או /root/tg-free-hub),
# שומר גיבוי של הקוד ושל המסד, מחליף את הקוד, מתקין חבילות חסרות, מפעיל מחדש ובודק שהשרת עלה.
set -euo pipefail
say(){ printf '%s\n' "$*"; }

# 2.38.0: the backup goes to Telegram only. The running bot is asked for one (the file .backup-now next to the
# database); it sends it to the first admin and writes how it went into .backup-result. Nothing is kept on the server.
BACKUP_OK=""
ask_backup(){
  local D="$1" WHY="$2" R="$1/.backup-result" last="" i=0 l=""
  rm -f "$R"; : > "$D/.backup-now"
  say "💾 שולח גיבוי לטלגרם $WHY (המסד גדול: זה יכול לקחת כמה דקות)…"
  say "   מקום פנוי בשרת: $(df -h --output=avail "$D" 2>/dev/null | tail -1 | tr -d ' ') · המסד: $(du -sh "$D/hub.db" 2>/dev/null | cut -f1) (צריך פנוי בערך פי 1.3 מהמסד ועוד 1G)"
  while [ $i -lt 360 ]; do
    sleep 5; i=$((i+1))
    if [ ! -f "$R" ]; then
      if [ $i -eq 8 ] && [ -f "$D/.backup-now" ]; then say "⚠️ הבוט לא לקח את הבקשה (גרסה לפני 2.38.0, או שהוא לא רץ)."; break; fi
      continue
    fi
    l="$(cat "$R" 2>/dev/null || true)"
    case "$l" in
      ok*)      say "✅ הגיבוי נשלח לטלגרם: ${l#ok }"; rm -f "$R"; BACKUP_OK=1; return 0 ;;
      fail*)    say "❌ הגיבוי לא נשלח: ${l#fail }"; rm -f "$R"; break ;;
      running*) [ "$l" != "$last" ] && say "   ${l#running }"; last="$l" ;;
    esac
  done
  rm -f "$R" "$D/.backup-now"   # an old bot that never took it must not find it later
  return 1
}

ZIP="${1:-}"
[ -z "$ZIP" ] && ZIP="$(ls -1t /root/tg-free-hub*full*.zip 2>/dev/null | head -1 || true)"
[ -z "$ZIP" ] && ZIP="$(ls -1t /root/tg-free-hub*.zip 2>/dev/null | head -1 || true)"
[ -n "$ZIP" ] && [ -f "$ZIP" ] || { echo "❌ לא נמצא קובץ zip של tg-free-hub ב-/root"; exit 1; }

# ---- where is it installed? Only a folder that really is this bot (ARCHIX and other apps also run "app.main")
is_ours(){ [ -f "$1/app/hub.py" ] && [ -f "$1/app/tguser/manager.py" ] && [ -f "$1/app/selfdev/service.py" ]; }
if command -v docker >/dev/null 2>&1; then
  for c in $(docker ps -a --format '{{.Names}}' 2>/dev/null); do
    src="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/srv/data"}}{{.Source}}{{end}}{{end}}' "$c" 2>/dev/null || true)"
    if [ -n "$src" ] && is_ours "$(dirname "$src")"; then
      echo "🐳 הבוט רץ ב-Docker (קונטיינר $c, תיקייה $(dirname "$src")). את העדכון עושים כך:"
      echo "   cd /root && unzip -oq \"$(basename "$ZIP")\" && bash $(dirname "$src")/deploy/docker-update.sh $c $(dirname "$src")"
      exit 1
    fi
  done
fi
SVC=""; DIR=""; PY=""
for f in /etc/systemd/system/*.service /lib/systemd/system/*.service; do
  [ -f "$f" ] || continue
  if grep -qE "app\.(main|standalone)" "$f" 2>/dev/null; then
    WD="$(grep -E '^WorkingDirectory=' "$f" | head -1 | cut -d= -f2- || true)"
    is_ours "$WD" || continue
    SVC="$(basename "$f" .service)"
    DIR="$WD"
    PY="$(grep -E '^ExecStart=' "$f" | head -1 | cut -d= -f2- | awk '{print $1}' || true)"
    break
  fi
done
DIR="${DIR:-/root/tg-free-hub}"
if [ ! -d "$DIR/app" ] || ! is_ours "$DIR"; then
  echo "❌ לא מצאתי התקנה קיימת של הבוט (חיפשתי שירות systemd שמריץ אותו, ואת $DIR)."
  echo "   אם הבוט רץ ב-Railway דרך GitHub: מעלים את תוכן הזיפ ל-repo, ו-Railway מעדכן לבד."
  exit 1
fi
echo "📍 התקנה: $DIR ${SVC:+(שירות: $SVC)}"

# ---- unpack the new version
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
unzip -oq "$ZIP" -d "$TMP"
SRC="$TMP/tg-free-hub"; [ -d "$SRC/app" ] || SRC="$TMP"
[ -d "$SRC/app" ] || { echo "❌ הזיפ לא נראה כמו tg-free-hub"; exit 1; }
NEWV="$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$SRC/app/version.py" 2>/dev/null || true)"

# ---- backup: to Telegram only (2.38.0) — nothing is kept on the server
DBP="$(grep -E '^DATABASE_PATH=' "$DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
DBP="${DBP:-data/hub.db}"; case "$DBP" in /*) ;; *) DBP="$DIR/$DBP";; esac
if [ -f "$DBP" ] && ! ask_backup "$(dirname "$DBP")" "לפני העדכון"; then
  read -r -p "להמשיך בעדכון בלי גיבוי עכשיו? (אחרי העדכון הבוט החדש ישלח אחד) כתוב כן: " ANS < /dev/tty
  [ "$ANS" = "כן" ] || [ "$ANS" = "yes" ] || [ "$ANS" = "y" ] || { echo "בוטל. לא שיניתי כלום."; exit 0; }
fi

# ---- replace the code (keeps .env, data/, and a customized web/config.js)
KEEP_CFG=""; [ -f "$DIR/web/config.js" ] && KEEP_CFG="$(cat "$DIR/web/config.js")"
if [ -f "$SRC/app/main.py" ] && [ -f "$SRC/app/hub.py" ] && [ -f "$SRC/web/index.html" ]; then
  for d in app web scripts deploy tests mobile .github; do
    [ -d "$SRC/$d" ] || continue
    rm -rf "$DIR/$d"; cp -a "$SRC/$d" "$DIR/$d"
  done
else
  # an update zip (only the files that changed): copied over the installed code, nothing is deleted
  echo "🧩 זיפ עדכון חלקי: מחליף רק את הקבצים שבתוכו"
  for d in app web scripts deploy tests mobile .github; do
    [ -d "$SRC/$d" ] || continue
    mkdir -p "$DIR/$d"; cp -a "$SRC/$d/." "$DIR/$d/"
  done
fi
for f in requirements.txt Dockerfile railway.json render.yaml .env.example .gitignore README.md *_HE.md; do
  for g in $SRC/$f; do [ -f "$g" ] && cp -a "$g" "$DIR/"; done
done
[ -n "$KEEP_CFG" ] && printf '%s\n' "$KEEP_CFG" > "$DIR/web/config.js"
find "$DIR" -name "__pycache__" -type d -prune -exec rm -rf {} + 2>/dev/null || true

# ---- python packages (same interpreter the service uses)
if [ -z "$PY" ] || [ ! -x "$PY" ]; then
  for c in "$DIR/.venv/bin/python" "$DIR/venv/bin/python" "$(command -v python3)"; do [ -x "$c" ] && { PY="$c"; break; }; done
fi
case "$PY" in */uvicorn) PY="$(dirname "$PY")/python";; esac
echo "🐍 $PY"
"$PY" -m pip install -q -r "$DIR/requirements.txt" 2>/dev/null || "$PY" -m pip install -q --break-system-packages -r "$DIR/requirements.txt" || echo "⚠️ התקנת החבילות נכשלה, בדוק את הלוג"

# ---- restart and check
if [ -n "$SVC" ]; then
  systemctl restart "$SVC"
  sleep 4
  systemctl is-active --quiet "$SVC" && echo "✅ השירות $SVC רץ" || { echo "❌ השירות לא עלה. לוג:"; journalctl -u "$SVC" -n 40 --no-pager; exit 1; }
  PORT="$(grep -oE -- '--port[ =]+[0-9]+' /etc/systemd/system/$SVC.service 2>/dev/null | grep -oE '[0-9]+' | head -1 || true)"
  if [ -n "$PORT" ]; then
    curl -fsS "http://127.0.0.1:$PORT/health" && echo
  fi
else
  echo "ℹ️ אין שירות systemd: הפעל את הבוט מחדש בעצמך (או /restart בבוט)."
fi
if [ -n "$SVC" ] && [ -f "$DBP" ]; then
  [ -n "$BACKUP_OK" ] || ask_backup "$(dirname "$DBP")" "מהגרסה החדשה" || echo "⚠️ הגיבוי לא נשלח. אפשר לשלוח אחד מהפאנל: 💾 גיבוי עכשיו"
fi
if [ -n "$BACKUP_OK" ]; then
  rm -rf /root/tg-free-hub-backups "$(dirname "$DBP")/backups"
  echo "🧹 גיבויים ישנים שנשמרו בשרת נמחקו. מעכשיו הגיבויים רק בטלגרם: כל יום ב-00:00, ומהפאנל מתי שרוצים."
fi
echo "🎉 עודכן לגרסה ${NEWV:-חדשה}."
echo "   בבוט: /catalog כדי לבנות את קטלוג הסרטים, ו-/settmdb המפתח לפוסטרים."
