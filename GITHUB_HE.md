<div dir="rtl">

# מדריך GitHub: להעלות את הפרויקט, לפרוס אותו, ולעדכן אותו מהטלפון

המדריך מתאים למי שעובד **מ-Termux בטלפון**. כל הפקודות מוכנות להעתקה. מה שצריך להחליף בשם שלך מסומן באותיות גדולות, כמו `USERNAME`.

## למה בכלל GitHub

1. **גיבוי וגרסאות של הקוד**: כל שינוי נשמר, ואפשר לחזור אחורה.
2. **פריסה ל-Render בחינם**: Render לוקח את הקוד מ-GitHub ומריץ אותו כשרת עם כתובת ציבורית. זה מה שמפעיל את ה-Mini App והאפליקציה הגרפית.
3. **עדכון אוטומטי**: אחרי שתעלה שינוי, Render יפרוס אותו לבד.
4. **בדיקות אוטומטיות ובניית APK** בענן, בלי מחשב (שלב 9).

> **הכלל החשוב ביותר:** הקבצים `.env` (הטוקן והמפתחות) ו-`data/` **לא עולים** ל-GitHub. הפרויקט כבר מוגדר לזה (קובץ `.gitignore`), ובשלב 4 נוודא את זה בעצמנו לפני ההעלאה.

---

## שלב 1: חשבון GitHub

1. בדפדפן: **github.com** ← **Sign up**.
2. מלא אימייל, סיסמה ושם משתמש. **שם המשתמש** (למשל `dani123`) ייכנס בפקודות בהמשך במקום `USERNAME`.
3. אמת את האימייל (יגיע קוד).
4. מומלץ: **הגדרות ← Password and authentication ← הפעל אימות דו-שלבי.**

## שלב 2: ליצור מאגר (repository) ריק

1. למעלה בצד: לחץ **+** ← **New repository**.
2. **Repository name:** `tg-free-hub`
3. בחר **Private** (פרטי: רק אתה רואה אותו). לא משנה כמה "לא רגיש" הקוד, הוא פרטי.
4. **אל תסמן** שום דבר מהשלושה: Add a README, Add .gitignore, Choose a license. (הפרויקט כבר כולל אותם, ואם תסמן יהיה התנגשות.)
5. **Create repository.**

תקבל דף ריק עם כתובת כמו: `https://github.com/USERNAME/tg-free-hub.git`. זו הכתובת שנשתמש בה.

## שלב 3: ליצור "מפתח גישה" (Token), במקום סיסמה

GitHub **לא מקבל** את סיסמת החשבון בפקודות git. צריך Token:

1. תמונת הפרופיל (למעלה) ← **Settings**.
2. בתפריט השמאלי, כל הדרך למטה: **Developer settings**.
3. **Personal access tokens** ← **Fine-grained tokens** ← **Generate new token**.
4. מלא:
   - **Token name:** `termux`
   - **Expiration:** 90 days (אפשר יותר)
   - **Repository access:** בחר **Only select repositories** ← `tg-free-hub`
   - **Permissions ← Repository permissions:**
     - **Contents:** *Read and write*
     - **Workflows:** *Read and write* (חובה כי בפרויקט יש קבצי אוטומציה ב-`.github/workflows`, ובלי זה ההעלאה תידחה)
     - (Metadata מסומן אוטומטית)
5. **Generate token.**
6. ה-Token מוצג **פעם אחת בלבד** (מחרוזת ארוכה שמתחילה ב-`github_pat` ואחריה קו תחתון). **העתק אותה עכשיו** (לחיצה ארוכה) ושמור ב"הודעות שמורות" בטלגרם.

> אם אתה מעדיף **Classic token** (פשוט יותר, פחות מדויק): Tokens (classic) ← Generate new token (classic) ← סמן `repo` ו-`workflow`.
> **ה-Token הוא כמו סיסמה.** אל תשלח אותו לאף אחד ואל תכתוב אותו בקבצי הפרויקט. אם דלף: Settings ← Developer settings ← הטוקן ← **Delete**.

## שלב 4: להכין את הפרויקט ב-Termux ולוודא שאין בו סודות

```bash
pkg install -y git
cd ~/tg-free-hub
```

**הגדרת שם ואימייל** (מופיעים ליד כל שינוי; אפשר שם בדוי):

```bash
git config --global user.name "Dani"
git config --global user.email "dani@example.com"
git config --global init.defaultBranch main
```

**שמירת ה-Token כדי שלא תצטרך להקליד אותו כל פעם** (נשמר בקובץ בטלפון):

```bash
git config --global credential.helper store
```

**בדיקת בטיחות לפני ההעלאה.** ה-`.gitignore` אמור להסתיר את `.env`. בוא נוודא:

```bash
git init
git add .
git status
```

ב-`git status` תראה רשימה ירוקה של קבצים שייכנסו. **חפש בה** `.env` או קבצי `.db`. הם **לא** אמורים להופיע. (`.env.example` כן יופיע, וזה בסדר: זו רק תבנית ריקה.)

בדיקה נוספת אוטומטית:

```bash
git ls-files | grep -E '(^|/)\.env$|\.db$|\.session$' || echo "✅ נקי: אין סודות ברשימה"
grep -rIlE "[0-9]{8,10}:AA[A-Za-z0-9_-]{30,}|AIza[0-9A-Za-z_-]{30,}|gsk_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}" --exclude-dir=.git . || echo "✅ נקי: לא נמצאו מפתחות בטקסט"
```

אם אחת מהן מדפיסה שם של קובץ במקום "✅ נקי": **עצור**. ראה "מה עושים אם סוד כבר עלה" בסוף.

## שלב 5: ההעלאה הראשונה

```bash
git commit -m "Initial version"
git branch -M main
git remote add origin https://github.com/USERNAME/tg-free-hub.git
git push -u origin main
```

(החלף `USERNAME` בשם המשתמש שלך.)

הוא ישאל:
- **Username:** שם המשתמש שלך ב-GitHub.
- **Password:** **הדבק את ה-Token** (לא את סיסמת החשבון). **כשאתה מדביק לא יופיע כלום על המסך.** זה תקין, פשוט לחץ Enter.

אחרי כמה שניות תראה `Branch 'main' set up to track...`. **רענן את דף המאגר ב-github.com**: הקבצים אמורים להופיע.

> אם `git push` מבקש שם משתמש וסיסמה שוב בפעם הבאה, סימן שפקודת `credential.helper store` לא רצה לפני. הרץ אותה והזן שוב פעם אחת.

## שלב 6: העבודה היומיומית (3 פקודות)

אחרי שתשנה משהו בקבצים (או תחליף קובץ):

```bash
cd ~/tg-free-hub
git add -A
git commit -m "מה שינית, בקצרה"
git push
```

שימושי:

| מה | פקודה |
|---|---|
| מה השתנה מאז ההעלאה האחרונה | `git status` |
| ההיסטוריה | `git log --oneline` |
| לראות מה בדיוק שונה | `git diff` |
| להביא עדכונים (ממכשיר אחר) | `git pull` |
| לבטל שינויים לא שמורים בקובץ | `git checkout -- שם_הקובץ` |
| לחזור אחורה על שינוי שכבר הועלה | `git revert מזהה` (המזהה מ-`git log`), ואז `git push` |
| להחזיר קובץ בודד לגרסה ישנה | `git checkout מזהה -- שם_הקובץ` |

**עריכה בלי Termux:** אפשר גם לערוך קובץ ישר באתר github.com (לחץ על הקובץ ← עיפרון), והשינוי נשמר כשינוי רגיל. ב-Termux אחר כך `git pull`.

## שלב 7: לפרוס ב-Render (שרת חינמי + האפליקציה הגרפית)

> **אזהרה חשובה לפני שמתחילים: בוט אחד, מקום אחד.** אותו Token של בוט לא יכול לרוץ גם ב-Termux (Polling) וגם ב-Render (Webhook). הבוט ב-Termux **מוחק את ה-Webhook** של Render בכל הפעלה, והתוצאה היא שהבוט עובד פעם כן ופעם לא. **עצור את Termux** (`Ctrl+C`, או `tmux kill-session -t bot`) לפני שמפעילים ב-Render. אם אתה רוצה את שניהם: צור **בוט נוסף** ב-@BotFather עם Token אחר.

### להעביר את הנתונים מ-Termux ל-Render (מומלץ, חוסך להקליד שוב את המפתחות)

1. ב-Termux (עוד לפני העצירה): שלח לבוט `/backup`. תקבל קובץ.
2. ב-Render תשתמש **באותו `SECRET_KEY`** כמו ב-`.env` שלך (`grep SECRET_KEY ~/tg-free-hub/.env`).
3. אחרי שהשרת עולה: שלח לבוט את הקובץ עם הכיתוב `/restore`. כל המפתחות, הספרייה והגרסאות חוזרים.

### יצירת השירות

1. היכנס ל-**render.com** ← **Get Started** ← **Sign up with GitHub** (הכי פשוט).
2. בדשבורד: **New +** ← **Web Service**.
3. **Connect GitHub**. כשהוא מבקש הרשאות: בחר **Only select repositories** ← `tg-free-hub` ← Install.
4. בחר את המאגר `tg-free-hub` ← **Connect**.
5. הגדרות:
   - **Name:** `my-hub` (זה ייכנס לכתובת)
   - **Region:** Frankfurt (הכי קרוב לישראל)
   - **Branch:** `main`
   - **Runtime / Language:** **Docker** (הוא יזהה את ה-`Dockerfile` לבד)
   - **Instance Type:** **Free**
6. **Environment Variables** (לחיצה על Add):

| שם | ערך |
|---|---|
| `BOT_TOKEN` | הטוקן מ-BotFather |
| `ADMIN_IDS` | המזהה המספרי שלך |
| `SECRET_KEY` | **אותו ערך** כמו ב-`.env` (או חדש אם מתחילים מאפס) |
| `PUBLIC_URL` | בינתיים `https://temp.example.com` |
| `TG_API_ID`, `TG_API_HASH` | אם יש לך (להעלאת קבצים גדולים). לא חובה |
| `MAX_DOWNLOAD_MB` | `400` (בשרת חינמי הדיסק קטן. `0` = בלי הגבלה, מסוכן שם) |

7. תחת **Advanced** ← **Health Check Path:** `/health`
8. **Create Web Service.** הבנייה לוקחת 3 עד 8 דקות (תראה לוגים).
9. כשמופיע **Live** בראש הדף, העתק את הכתובת (למשל `https://my-hub-ab12.onrender.com`).
10. **Environment** ← שנה את `PUBLIC_URL` לכתובת האמיתית, **בלי `/` בסוף** ← Save. ה-Render יפעיל מחדש לבד.
11. **בדיקה:** בדפדפן `https://הכתובת-שלך/health` ← אמור להיות `{"ok":true,...}`. בטלגרם: `/start` ← מופיע כפתור **📂 פתח את האפליקציה**.

(אפשרות מקוצרת: **New + ← Blueprint** ← בחר את המאגר. Render קורא את `render.yaml` ושואל רק את הערכים הסודיים. גם אז צריך לעדכן `PUBLIC_URL` אחרי שיש כתובת.)

### שני דברים שחשוב לדעת על Render החינמי

- **השרת נרדם** אחרי כ-15 דקות בלי פעילות. פתרון: [UptimeRobot](https://uptimerobot.com) חינם ← Add Monitor ← HTTP(s) ← `https://הכתובת-שלך/health` ← כל 5 דקות.
- **הדיסק נמחק** בכל הפעלה מחדש. הבוט שולח לך גיבוי אוטומטי כל 30 דקות כשיש שינוי, ואחרי הפעלה מחדש משחזרים עם `/restore`. הגרסאות והתוספים של השדרוג העצמי נשמרים בגיבוי גם הם.

### עדכון אוטומטי

מעכשיו, כל `git push` ל-`main` גורם ל-Render לבנות ולפרוס מחדש לבד (**Auto-Deploy** פעיל כברירת מחדל). אפשר לראות את ההתקדמות בלשונית **Events**/**Logs**.

## שלב 8: להמשיך לעבוד גם מ-Termux וגם מ-Render (אופציונלי)

- **Render = ייצור** (תמיד דלוק, האפליקציה הגרפית).
- **Termux = ניסויים.** צור בוט שני ב-@BotFather (`mytest_bot`) ושים את הטוקן שלו ב-`.env` של Termux. כך אין התנגשות.
- שינויי קוד: ערוך ב-Termux ← בדוק על בוט הניסויים ← `git push` ← Render מעדכן את הבוט האמיתי.

## שלב 9: בדיקות ו-APK אוטומטיים בענן (אופציונלי)

הפרויקט כולל שני קבצי אוטומציה (GitHub Actions) תחת `.github/workflows/`. הם עובדים **רק אם הוספת Workflows בהרשאות ה-Token** (שלב 3).

**א. בדיקות אוטומטיות** (`tests.yml`): בכל `git push` GitHub מריץ את כל הבדיקות. בלשונית **Actions** במאגר תראה ✅ או ❌ ליד כל שינוי. (נבדק אצלי במקומי בלבד. הרצה ראשונה ב-GitHub עלולה לדרוש תיקון קטן בהגדרות. שלח לי את הלוג אם יש שגיאה.)

**ב. בניית אפליקציית אנדרואיד (APK) בלי מחשב** (`build-apk.yml`):

1. במאגר: **Actions** ← **Build Android APK** ← **Run workflow**.
2. בשדה `server_url` כתוב את כתובת ה-Render שלך (בלי `/` בסוף) ← **Run workflow**.
3. חכה 5 עד 10 דקות עד ✅.
4. לחץ על ההרצה ← למטה **Artifacts** ← `hub-debug-apk` (יורד כקובץ ZIP).
5. חלץ ב-Termux (`unzip`) או באפליקציית קבצים, והתקן את `app-debug.apk` (אשר "התקנה ממקור לא ידוע").
6. באפליקציה: הכנס את המזהה המספרי שלך ← הבוט שולח קוד בטלגרם ← הקלד אותו.

> את בניית ה-APK **לא הרצתי** אצלי. גרסאות של Android/Gradle משתנות, ואם הבנייה נכשלת שלח לי את הלוג ואתקן.

## מה עושים אם סוד כבר עלה ל-GitHub

מחיקת הקובץ במאגר **לא** מספיקה: הוא נשאר בהיסטוריה. הסדר הנכון:

1. **קודם כול בטל את הסוד** (זה מה שחשוב באמת):
   - `BOT_TOKEN`: ב-@BotFather שלח `/revoke` ובחר את הבוט. תקבל טוקן חדש.
   - מפתחות AI: מחק אותם בלוח של הספק (Google AI Studio, Groq וכו') ותפיק חדשים.
   - `TG_API_HASH`: ב-my.telegram.org אפשר ליצור אפליקציה חדשה.
   - `SECRET_KEY`: הוא רק מצפין את המפתחות, אבל אם עלה, החלף אותו והכנס את המפתחות מחדש.
   - Token של GitHub: Settings ← Developer settings ← Delete.
2. הסר את הקובץ מהמעקב: `git rm --cached .env` ← `git commit -m "remove env"` ← `git push`.
3. אם המאגר פרטי והסוד כבר בוטל, זה מספיק. אם המאגר היה **ציבורי**, הסוד נחשב דלוף לצמיתות. חשוב שבוטל.

## תקלות נפוצות

| הודעה / בעיה | פתרון |
|---|---|
| `fatal: not a git repository` | אתה לא בתיקיית הפרויקט. `cd ~/tg-free-hub`, ואם לא הרצת: `git init` |
| `src refspec main does not match any` | עוד לא עשית commit. הרץ `git add .` ו-`git commit -m "x"`, ואז `git branch -M main` |
| `Authentication failed` / `403` | הדבקת סיסמת חשבון במקום Token, או שהטוקן פג/בלי הרשאת Contents. צור חדש (שלב 3). נקה את הישן: `rm ~/.git-credentials` |
| `refusing to allow a Personal Access Token to create or update workflow` | חסרה הרשאת **Workflows** בטוקן (שלב 3) |
| `remote origin already exists` | `git remote set-url origin https://github.com/USERNAME/tg-free-hub.git` |
| `rejected ... non-fast-forward` | יש במאגר משהו שאין אצלך (למשל סימנת README ביצירה). `git pull --rebase origin main` ואז `git push` |
| `Repository not found` | שם משתמש/מאגר שגוי בכתובת, או שהטוקן לא נתן גישה למאגר הזה |
| קובץ גדול מ-100MB נדחה | GitHub חוסם. מחק אותו מהפרויקט (קבצי הורדה לא שייכים לשם) |
| Render: Build failed | פתח **Logs**. לרוב חסר `SECRET_KEY`/`BOT_TOKEN`, או שהמאגר לא כולל את `Dockerfile` ב-root |
| Render: הבוט לא עונה | `/health` עובד? `PUBLIC_URL` נכון בלי `/` בסוף? **Termux עדיין רץ עם אותו Token?** (עצור אותו) |
| `Conflict: terminated by other getUpdates` | שני מופעים עם אותו Token. עצור אחד מהם |

## דף עזר: כל הפקודות ברצף

```bash
# פעם אחת
pkg install -y git
git config --global user.name "Dani"
git config --global user.email "dani@example.com"
git config --global init.defaultBranch main
git config --global credential.helper store

# העלאה ראשונה
cd ~/tg-free-hub
git init && git add . && git status
git commit -m "Initial version"
git branch -M main
git remote add origin https://github.com/USERNAME/tg-free-hub.git
git push -u origin main        # שם משתמש + Token

# כל פעם שמשנים משהו
git add -A && git commit -m "תיאור" && git push
```

</div>
