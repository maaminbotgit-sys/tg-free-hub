#!/usr/bin/env bash
# עדכון הבוט כשהוא רץ ב-Docker: בונה את הקוד שבתיקייה, מחליף את הקונטיינר, בודק שעלה, וחוזר לבד אם לא.
# נוגע רק בקונטיינר ובתיקייה שכתובים כאן. הכתובת (https) נלקחת מההתקנה הקיימת (.env.docker).
#   bash /root/tg-free-hub/deploy/docker-update.sh [שם הקונטיינר] [תיקיית הבוט] [כתובת, רק בפעם הראשונה]
C="${1:-tg-free-hub}"; DIR="${2:-/root/$C}"; D="${3:-}"
set -e
say(){ printf '%s\n' "$*"; }
mask(){ sed -E 's/[0-9]{6,}:[A-Za-z0-9_-]{30,}/<TOKEN>/g; s/(ghp|github_pat)_[A-Za-z0-9_]{20,}/<GITHUB_TOKEN>/g'; }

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

# 2) backup: database + the current image (for going back)
STAMP=$(date +%Y%m%d-%H%M%S); BK="/root/$C-backups/$STAMP"; mkdir -p "$BK"
[ -f "$DIR/data/hub.db" ] && python3 -c "import sqlite3,sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d)" "$DIR/data/hub.db" "$BK/hub.db" && say "💾 גיבוי המסד: $BK/hub.db"
docker tag "$(docker inspect -f '{{.Image}}' "$C")" "$C:before-$STAMP"
docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$C" \
  | grep -vE '^(PATH|LANG|GPG_KEY|HOME|HOSTNAME|PYTHON_[A-Z_]+|PYTHONUNBUFFERED|WORK_DIR|PORT|PUBLIC_URL)=|^$' > "$BK/env" || true
printf 'PUBLIC_URL=https://%s\nPORT=8000\n' "$D" >> "$BK/env"; chmod 600 "$BK/env"
ls -1dt /root/"$C"-backups/* 2>/dev/null | tail -n +6 | xargs -r rm -rf          # keep the last 5 backups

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
say "↩️ לחזרה לגרסה הקודמת: docker rm -f $C && docker run -d --name $C --restart unless-stopped --env-file $BK/env -p 127.0.0.1:$PORT:8000 -v $DIR/data:/srv/data $C:before-$STAMP"
