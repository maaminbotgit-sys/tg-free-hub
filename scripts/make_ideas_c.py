"""Builds app/features/ideas_c.txt (the ideas that are not yet in ideas_a/ideas_b) from ideas_by_wave/WAVE_*.md.
Run again after the wave files change:  python3 scripts/make_ideas_c.py"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FEAT = ROOT / "app" / "features"
SLUGS = {  # new categories -> short ids (existing ones keep the ids from ideas_a/ideas_b)
    "🛰 מדיניות שליטת משתמש (הרחבות)": "x_uc", "🛰 הרחבות לבאנר החכם": "x_banner",
    "🛰 הרחבות לעורך הפריסה": "x_layout", "🛰 הרחבות למנוע המצבים": "x_state",
    "🛰 התאמה אוטומטית חכמה": "x_adapt", "🛰 התאמה אישית וניסויים": "x_exp",
    "🛰 בטיחות, תפעול וחזרה בזמן": "x_ops", "🛰 סביבת פיתוח ואקוסיסטם": "x_dev",
    "♿ נוחות ונגישות": "a11y", "🧩 פיצ'רים קטנים וחשובים": "small", "🎬 סרטים וסדרות": "movies2",
    "🎨 מראה ועיצוב": "look", "🔍 חיפוש וגילוי": "search", "👤 משתמשים ופרופילים": "users",
    "🔔 התראות ותקשורת": "notify2", "🖥 ניהול": "admin2", "📊 סטטיסטיקות וניתוח": "stats",
    "🧠 AI": "ai2", "🧪 בדיקות ופיתוח": "tests", "📱 אפליקציית APK (עטיפת Capacitor)": "apk",
}


def known() -> tuple[set[str], dict[str, str]]:
    ids, cats = set(), {}
    for fn in ("ideas_a.txt", "ideas_b.txt"):
        for line in (FEAT / fn).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("#"):
                cid, _, title = line[1:].strip().partition("|")
                cats[title.strip()] = cid.strip()
            elif line:
                ids.add(line.split("|")[0])
    return ids, cats


def clean(t: str) -> str:
    return re.sub(r"\s+", " ", t.replace("|", "/")).strip()


def main() -> None:
    have, cats = known()
    out: dict[str, list[str]] = {}
    for wave in sorted((ROOT / "ideas_by_wave").glob("WAVE_*.md")):
        cat = ""
        for block in re.split(r"\n(?=##+ )", wave.read_text(encoding="utf-8")):
            m = re.match(r"## \d+\. (.+?) \(\d+[^)]*\)", block)
            if m:
                cat = m.group(1).strip()
                continue
            m = re.match(r"### [\d.]+ (.+?) · `([a-z0-9_]+)`", block)
            if not m or m.group(2) in have or m.group(2).startswith("core_"):
                continue
            name, key = m.group(1).strip(), m.group(2)
            body = [ln for ln in block.splitlines()[1:] if ln.strip() and not ln.startswith(("**", "<", ">", "---"))]
            desc = clean(" ".join(body))
            cmd = re.search(r"\*\*פקודה:\*\*(.+)", block)
            how = clean(cmd.group(1)) if cmd else ""
            hm = re.search(r"איך: (.+?)(?: משטחים:|$)", how)
            how = hm.group(1).strip() if hm else how
            cid = cats.get(cat) or SLUGS[cat]
            out.setdefault(f"# {cid}|{cat}", []).append("|".join((key, clean(name), desc, how)))
    lines: list[str] = []      # (no header line: a "#" line is a category for the loader)
    for head, rows in out.items():
        lines += [head, *rows, ""]
    (FEAT / "ideas_c.txt").write_text("\n".join(lines), encoding="utf-8")
    print(sum(len(r) for r in out.values()), "ideas,", len(out), "categories")


if __name__ == "__main__":
    main()
