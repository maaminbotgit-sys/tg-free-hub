"""Regenerates IDEAS_HE.md from app/features/ideas_*.txt.   python scripts/make_ideas_doc.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import features  # noqa: E402
from app.credits import credits_line  # noqa: E402
from app.version import APP_VERSION  # noqa: E402

out = ["<div dir=\"rtl\">", "", f"# מאגר הרעיונות והתיקונים (גרסה {APP_VERSION})", "",
       f"{len(features.CATALOG)} רעיונות בכל התחומים, כל אחד עם **מתג** בפאנל הניהול: ✅ פעיל, ⬜ כבוי, 🚫 בטל.",
       "", "- ⚡ **נבנה**: כבר עובד בקוד, והמתג משנה את ההתנהגות מיד.",
       "- 🛠 **תוקן בקוד**: תיקון באג שכבר נכנס, בלי מתג.",
       "- 🔧 **מתוכנן**: המתג רשום, ויעבוד ברגע שהרעיון ייבנה. ההוראות לבנייה בכל שורה.",
       "", "איך מפעילים: בבוט `/feat`, בפאנל לשונית 🧩 תכונות. פרטים ב-`FEATURES_HE.md`.", "", credits_line(), ""]
for cid, (title, _e) in features.CATS.items():
    items = [f for f in features.CATALOG.values() if f.cat == cid]
    out += [f"## {title} ({len(items)})", ""]
    for f in items:
        tag = "🛠 תוקן בקוד" if f.fixed else "⚡ נבנה" if f.live else "🔧 מתוכנן"
        out += [f"### {f.name} · `{f.id}`", f"{tag} · ברירת מחדל: {features.STATE_HE[f.default]}", "",
                f.desc, "", f"**איך בונים:** {f.how}", ""]
out.append("</div>")
open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "IDEAS_HE.md"), "w", encoding="utf-8").write("\n".join(out))
print(len(features.CATALOG), "ideas written")
