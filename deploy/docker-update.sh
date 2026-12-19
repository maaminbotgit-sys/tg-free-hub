#!/usr/bin/env bash
# עדכון הבוט כשהוא רץ ב-Docker: בונה את הקוד שבתיקייה, מחליף את הקונטיינר, בודק שעלה, וחוזר לבד אם לא.
# נוגע רק בקונטיינר ובתיקייה שכתובים כאן. הכתובת (https) נלקחת מההתקנה הקיימת (.env.docker).
#   bash /root/tg-free-hub/deploy/docker-update.sh [שם הקונטיינר] [תיקיית הבוט] [כתובת, רק בפעם הראשונה]
C="${1:-tg-free-hub}"; DIR="${2:-/root/$C}"; D="${3:-}"
set -e
say(){ printf '%s\n' "$*"; }
mask(){ sed -E 's/[0-9]{6,}:[A-Za-z0-9_-]{30,}/<TOKEN>/g; s/(ghp|github_pat)_[A-Za-z0-9_]{20,}/<GITHUB_TOKEN>/g'; }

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

# 1) checks: this container and this folder only, and they must belong to each other
docker inspect "$C" >/dev/null 2>&1 || { say "❌ אין קונטיינר בשם $C"; exit 1; }
for f in app/hub.py app/version.py app/tguser/manager.py web/movies.html Dockerfile; do
  [ -f "$DIR/$f" ] || { say "❌ בתיקייה $DIR חסר $f. חלץ לשם את הזיפ של הבוט והרץ שוב."; exit 1; }
done
SRC=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/srv/data"}}{{.Source}}{{end}}{{end}}' "$C")
[ "$SRC" = "$DIR/data" ] || { say "❌ הקונטיינר $C שומר נתונים ב-'$SRC', לא ב-$DIR/data. עצרתי בלי לשנות כלום."; exit 1; }
if [ -z "$D" ] && [ -f "$DIR/.env.docker" ]; then
  D=$(sed -n 's#^PUBLIC_URL=https\?://##p' "$DIR/.env.docker" | tail -1 | sed 's#/.*##')
fi
[ -n "$D" ] || { say "❌ לא מצאתי כתובת קיימת. בפעם הראשונה כתוב אותה כפרמטר שלישי."; exit 1; }
NEWV=$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$DIR/app/version.py")
OLDV=$(docker exec "$C" sh -c 'sed -n "s/^APP_VERSION = \"\(.*\)\"/\1/p" /srv/app/version.py 2>/dev/null' || true)
TOKEN=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$C" | sed -n 's/^BOT_TOKEN=//p' | head -1)
[ -n "$TOKEN" ] || { say "❌ לא מצאתי BOT_TOKEN בקונטיינר $C"; exit 1; }
BOT=$(curl -s -m 10 "https://api.telegram.org/bot$TOKEN/getMe" | grep -oE '"username":"[^"]+"' | cut -d'"' -f4)
PORT=$(docker inspect -f '{{range $p, $b := .HostConfig.PortBindings}}{{range $b}}{{.HostPort}}{{end}}{{end}}' "$C")
if [ -z "$PORT" ]; then PORT=8790; while (ss -ltn 2>/dev/null || netstat -ltn 2>/dev/null) | grep -q ":$PORT "; do PORT=$((PORT+1)); done; fi

say "📋 מה מצאתי:"
say "   בוט: @${BOT:-?}   קונטיינר: $C   תיקייה: $DIR"
say "   גרסה עכשיו: ${OLDV:-?}  →  גרסה חדשה: $NEWV"
say "   כתובת: https://$D  →  פורט פנימי $PORT"
say "   לא אגע בשום קונטיינר, תיקייה או אתר אחר."
read -r -p "להמשיך? כתוב כן: " ANS < /dev/tty
[ "$ANS" = "כן" ] || [ "$ANS" = "yes" ] || [ "$ANS" = "y" ] || { say "בוטל. לא שיניתי כלום."; exit 0; }

# 2) backup: to Telegram (nothing is kept on the server), and the current image for going back (only the last one)
STAMP=$(date +%Y%m%d-%H%M%S); BK="$(mktemp -d)"; trap 'rm -rf "$BK"' EXIT
if [ -f "$DIR/data/hub.db" ] && ! ask_backup "$DIR/data" "לפני העדכון"; then
  read -r -p "להמשיך בעדכון בלי גיבוי עכשיו? (אחרי העדכון הבוט החדש ישלח אחד) כתוב כן: " ANS < /dev/tty
  [ "$ANS" = "כן" ] || [ "$ANS" = "yes" ] || [ "$ANS" = "y" ] || { say "בוטל. לא שיניתי כלום."; exit 0; }
fi
docker tag "$(docker inspect -f '{{.Image}}' "$C")" "$C:before-$STAMP"
docker images "$C" --format '{{.Tag}}' | grep '^before-' | sort -r | tail -n +2 | while read -r t; do docker rmi "$C:$t" >/dev/null 2>&1 || true; done
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$C" \
  | grep -vE '^(PATH|LANG|GPG_KEY|HOME|HOSTNAME|PYTHON_[A-Z_]+|PYTHONUNBUFFERED|WORK_DIR|PORT|PUBLIC_URL)=|^$' > "$BK/env" || true
printf 'PUBLIC_URL=https://%s\nPORT=8000\n' "$D" >> "$BK/env"; chmod 600 "$BK/env"

# 3) build the new version (the running bot keeps working meanwhile)
say "🔨 בונה את הגרסה החדשה (כמה דקות)…"
docker build -q -t "$C" "$DIR" > "$BK/build.log" 2>&1 || { say "❌ הבנייה נכשלה. הבוט הישן ממשיך לרוץ. סוף הלוג:"; tail -20 "$BK/build.log" | mask; exit 1; }

# 4) Caddy: only if this address has no block yet (the first time)
CF=/etc/caddy/Caddyfile
if [ -f "$CF" ] && ! grep -qE "^[[:space:]]*$D[[:space:]]*\{" "$CF"; then
  cp -a "$CF" "$BK/Caddyfile"
  printf '\n%s {\n\treverse_proxy 127.0.0.1:%s\n}\n' "$D" "$PORT" >> "$CF"
  caddy validate --config "$CF" >/dev/null 2>&1 || { cp -a "$BK/Caddyfile" "$CF"; say "❌ Caddy דחה את ההגדרה. החזרתי אותה, והבוט הישן ממשיך לרוץ."; exit 1; }
  systemctl reload caddy
fi

# 5) swap the container: same name, same data, same settings
cp "$BK/env" "$DIR/.env.docker"; chmod 600 "$DIR/.env.docker"
docker stop "$C" >/dev/null; docker rename "$C" "$C-old-$STAMP"
docker run -d --init --name "$C" --restart unless-stopped --env-file "$DIR/.env.docker" \
  -p "127.0.0.1:$PORT:8000" -v "$DIR/data:/srv/data" "$C" >/dev/null
ok=""
for i in $(seq 1 30); do sleep 2; curl -fsS -m 3 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && { ok=1; break; }; done
if [ -z "$ok" ]; then
  say "❌ הגרסה החדשה לא עלתה. הלוג שלה:"; docker logs --tail 30 "$C" 2>&1 | mask
  docker rm -f "$C" >/dev/null; docker rename "$C-old-$STAMP" "$C"; docker start "$C" >/dev/null
  say "↩️ החזרתי את הגרסה הקודמת, והיא רצה כמו קודם. שלח לי את הלוג למעלה."; exit 1
fi
docker rm "$C-old-$STAMP" >/dev/null
say "✅ $(curl -s "http://127.0.0.1:$PORT/health")"
curl -fsS -m 10 "https://$D/health" >/dev/null 2>&1 && say "✅ https://$D עובד" || say "⏳ בדוק בעוד דקה: https://$D/health"
say "↩️ לחזרה לגרסה הקודמת: docker rm -f $C && docker run -d --init --name $C --restart unless-stopped --env-file $DIR/.env.docker -p 127.0.0.1:$PORT:8000 -v $DIR/data:/srv/data $C:before-$STAMP"

# 6) 2.38.0: no backup was sent before (an older version ran): the new version sends one now. Once one reached
# Telegram, the copies older versions kept on the server are deleted (the server keeps no backups any more).
[ -n "$BACKUP_OK" ] || ask_backup "$DIR/data" "מהגרסה החדשה" || say "⚠️ הגיבוי לא נשלח. אפשר לשלוח אחד מהפאנל: 💾 גיבוי עכשיו"
if [ -n "$BACKUP_OK" ]; then
  FREED=$(du -sch /root/"$C"-backups "$DIR/data/backups" 2>/dev/null | tail -1 | cut -f1)
  rm -rf /root/"$C"-backups "$DIR/data/backups"
  say "🧹 גיבויים ישנים שנשמרו בשרת נמחקו ($FREED). מעכשיו הגיבויים רק בטלגרם: כל יום ב-00:00, ומהפאנל מתי שרוצים."
fi
