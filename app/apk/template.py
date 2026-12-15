"""The files the factory puts in every app repo.

url / web / ai apps are wrapped with Capacitor 7 (the Android project is generated fresh on every build, so the repo
holds only the web files + a few small config files). native apps are the user's own Android Studio project.
The workflow and tools/apply_assets.py run on GitHub's machines, never on the bot's server.
"""
import hashlib
import html
import io
import json
import os
from urllib.parse import urlparse

from PIL import Image, ImageDraw, ImageFont, ImageOps

WORKFLOW_PATH = ".github/workflows/build.yml"
WORKFLOW_FILE = "build.yml"
CAPACITOR = "^7.0.0"        # every package takes its own newest 7.x (the plugins are numbered apart from the core:
                             # @capacitor/app 7.x is 7.0.x/7.1.x while the core is 7.4.x, so one shared "^7.4.0" fails)
PALETTE = ["#0F766E", "#1D4ED8", "#B45309", "#BE123C", "#4D7C0F", "#0E7490", "#9A3412", "#334155"]
FONT_PATHS = ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf")

WORKFLOW = r"""# Made by the APK factory of the Telegram bot. Runs only when the bot starts a build.
name: Build APK
run-name: ${{ inputs.request_id }}
on:
  workflow_dispatch:
    inputs:
      request_id:
        description: Build id (set by the bot)
        required: true
        type: string
permissions:
  contents: write
concurrency:
  group: apk-build
  cancel-in-progress: false
jobs:
  build:
    runs-on: ubuntu-latest
    timeout-minutes: 45
    env:
      KS_B64: ${{ secrets.ANDROID_KEYSTORE }}
      KS_PASS: ${{ secrets.ANDROID_KEYSTORE_PASSWORD }}
      KS_ALIAS: ${{ secrets.ANDROID_KEY_ALIAS }}
    steps:
      - uses: actions/checkout@v4

      - name: Read app.json
        id: meta
        run: |
          for k in mode version build asset java; do
            echo "$k=$(jq -r --arg k "$k" '.[$k] // empty' app.json)" >> "$GITHUB_OUTPUT"
          done

      - uses: actions/setup-java@v4
        with:
          distribution: temurin
          java-version: ${{ steps.meta.outputs.java || '21' }}

      - name: Signing key
        run: |
          if [ -z "$KS_B64" ]; then
            echo "::error title=Signing key missing::The ANDROID_KEYSTORE secret is missing in this repo"
            exit 1
          fi
          echo "$KS_B64" | base64 -d > "$RUNNER_TEMP/release.p12"
          keytool -list -storetype PKCS12 -keystore "$RUNNER_TEMP/release.p12" -storepass "$KS_PASS" > /dev/null

      - uses: actions/setup-node@v4
        if: steps.meta.outputs.mode != 'native'
        with:
          node-version: 22

      - uses: actions/setup-python@v5
        if: steps.meta.outputs.mode != 'native'
        with:
          python-version: '3.12'

      - name: Capacitor project
        if: steps.meta.outputs.mode != 'native'
        run: |
          npm install --no-audit --no-fund
          npx cap add android
          npx cap sync android
          python -m pip install --quiet pillow
          python tools/apply_assets.py
          if [ -f tools/apply_native.py ]; then python tools/apply_native.py; fi

      - name: Gradle (project without wrapper)
        if: steps.meta.outputs.mode == 'native' && hashFiles('gradlew') == ''
        uses: gradle/actions/setup-gradle@v4
        with:
          gradle-version: '8.11.1'

      - name: Build
        run: |
          set -e
          if [ "${{ steps.meta.outputs.mode }}" = "native" ]; then cd .; else cd android; fi
          if [ -f gradlew ]; then chmod +x gradlew; G=./gradlew; else G=gradle; fi
          EXTRA=""
          if [ "${{ steps.meta.outputs.mode }}" = "native" ]; then
            EXTRA="-Pandroid.injected.version.code=${{ steps.meta.outputs.build }} -Pandroid.injected.version.name=${{ steps.meta.outputs.version }}"
          fi
          $G assembleRelease --no-daemon --stacktrace \
            -Pandroid.injected.signing.store.file="$RUNNER_TEMP/release.p12" \
            -Pandroid.injected.signing.store.password="$KS_PASS" \
            -Pandroid.injected.signing.key.alias="$KS_ALIAS" \
            -Pandroid.injected.signing.key.password="$KS_PASS" $EXTRA

      - name: Sign check
        run: |
          APK=$(find . -path '*/build/outputs/apk/release/*.apk' -not -path './node_modules/*' | sort | head -n 1)
          if [ -z "$APK" ]; then
            echo "::error title=No APK::The build finished without an APK file"
            exit 1
          fi
          BT=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -n 1)
          if ! "$BT/apksigner" verify "$APK" > /dev/null 2>&1; then
            "$BT/zipalign" -f -p 4 "$APK" "$RUNNER_TEMP/aligned.apk"
            "$BT/apksigner" sign --ks "$RUNNER_TEMP/release.p12" --ks-pass env:KS_PASS --ks-key-alias "$KS_ALIAS" \
              --out "$RUNNER_TEMP/signed.apk" "$RUNNER_TEMP/aligned.apk"
            APK="$RUNNER_TEMP/signed.apk"
          fi
          "$BT/apksigner" verify "$APK"
          cp "$APK" "$RUNNER_TEMP/${{ steps.meta.outputs.asset }}"
          echo "APK_PATH=$RUNNER_TEMP/${{ steps.meta.outputs.asset }}" >> "$GITHUB_ENV"

      - name: Release
        env:
          GH_TOKEN: ${{ github.token }}
        run: |
          TAG="v${{ steps.meta.outputs.version }}"
          gh release delete "$TAG" --yes --cleanup-tag > /dev/null 2>&1 || true
          gh release create "$TAG" "$APK_PATH" --target "$GITHUB_SHA" \
            --title "$(jq -r .name app.json) $TAG" --notes-file .apk/notes.md
"""

APPLY_ASSETS = r'''#!/usr/bin/env python3
"""Runs on GitHub's build machine after `npx cap add android`: icon, splash screen, app name and version."""
import glob
import json
import os
import re

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES = os.path.join(ROOT, "android", "app", "src", "main", "res")
DENSITY = {"mdpi": 1, "hdpi": 1.5, "xhdpi": 2, "xxhdpi": 3, "xxxhdpi": 4}
ADAPTIVE = ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
            '    <background android:drawable="@color/ic_launcher_background"/>\n'
            '    <foreground android:drawable="@mipmap/ic_launcher_foreground"/>\n'
            '</adaptive-icon>\n')


def rgb(hex_color):
    h = (hex_color or "#334155").lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def masked(img, size, shape):
    img = img.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    if shape == "circle":
        d.ellipse((0, 0, size - 1, size - 1), fill=255)
    else:
        d.rounded_rectangle((0, 0, size - 1, size - 1), radius=int(size * 0.2), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def android_text(s):
    s = s.replace("\\", "\\\\").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    s = s.replace("'", "\\'").replace('"', '\\"')
    return ("\\" + s) if s[:1] in ("@", "?") else s


def main():
    app = json.load(open(os.path.join(ROOT, "app.json"), encoding="utf-8"))
    icon = Image.open(os.path.join(ROOT, "icons", "icon.png")).convert("RGBA")
    fg = Image.open(os.path.join(ROOT, "icons", "foreground.png")).convert("RGBA")
    color = app.get("color") or "#334155"
    for dens, f in DENSITY.items():
        folder = os.path.join(RES, "mipmap-" + dens)
        os.makedirs(folder, exist_ok=True)
        s = round(48 * f)
        masked(icon, s, "rounded").save(os.path.join(folder, "ic_launcher.png"))
        masked(icon, s, "circle").save(os.path.join(folder, "ic_launcher_round.png"))
        fs = round(108 * f)
        fg.resize((fs, fs), Image.LANCZOS).save(os.path.join(folder, "ic_launcher_foreground.png"))
    anydpi = os.path.join(RES, "mipmap-anydpi-v26")
    os.makedirs(anydpi, exist_ok=True)
    for name in ("ic_launcher.xml", "ic_launcher_round.xml"):
        with open(os.path.join(anydpi, name), "w", encoding="utf-8") as f:
            f.write(ADAPTIVE)

    # background colour of the adaptive icon: change it where the template defines it, or add it
    values = os.path.join(RES, "values")
    os.makedirs(values, exist_ok=True)
    found = False
    for path in glob.glob(os.path.join(values, "*.xml")):
        text = open(path, encoding="utf-8").read()
        new = re.sub(r'(<color name="ic_launcher_background">)[^<]*(</color>)', r"\g<1>" + color + r"\g<2>", text)
        if new != text or 'name="ic_launcher_background"' in text:
            found = True
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
    if not found:
        with open(os.path.join(values, "ic_launcher_background.xml"), "w", encoding="utf-8") as f:
            f.write('<?xml version="1.0" encoding="utf-8"?>\n<resources>\n'
                    '    <color name="ic_launcher_background">' + color + '</color>\n</resources>\n')

    # splash screens: the app colour with the icon in the middle
    for path in glob.glob(os.path.join(RES, "drawable*", "splash.png")):
        w, h = Image.open(path).size
        canvas = Image.new("RGBA", (w, h), rgb(color) + (255,))
        s = max(16, int(min(w, h) * 0.3))
        ic = masked(icon, s, "rounded")
        canvas.paste(ic, ((w - s) // 2, (h - s) // 2), ic)
        canvas.convert("RGB").save(path)

    # the name under the icon (Hebrew, apostrophes and quotes are escaped the Android way)
    strings = os.path.join(values, "strings.xml")
    if os.path.exists(strings):
        text = open(strings, encoding="utf-8").read()
        for key in ("app_name", "title_activity_main"):
            text = re.sub(r'(<string name="' + key + r'">)(.*?)(</string>)',
                          lambda m: m.group(1) + android_text(app["name"]) + m.group(3), text, flags=re.S)
        with open(strings, "w", encoding="utf-8") as f:
            f.write(text)

    # version shown in Android settings; the build number must grow so the update installs over the old one
    gradle = os.path.join(ROOT, "android", "app", "build.gradle")
    if os.path.exists(gradle):
        text = open(gradle, encoding="utf-8").read()
        text = re.sub(r"versionCode\s+\d+", "versionCode " + str(int(app["build"])), text)
        text = re.sub(r'versionName\s+"[^"]*"', 'versionName "' + app["version"] + '"', text)
        with open(gradle, "w", encoding="utf-8") as f:
            f.write(text)
    print("assets ok:", app["name"], app["version"], "build", app["build"])


if __name__ == "__main__":
    main()
'''

OFFLINE = """<!doctype html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>__NAME__</title>
<style>
:root{--bg:#F6F5F2;--text:#16181D;--muted:#5D6470;--primary:__COLOR__}
@media (prefers-color-scheme:dark){:root{--bg:#121418;--text:#EEF0F3;--muted:#A3AAB6}}
*{box-sizing:border-box}html,body{height:100%;margin:0}
body{display:grid;place-items:center;background:var(--bg);color:var(--text);font:16px/1.6 system-ui,sans-serif;
padding:env(safe-area-inset-top) 24px env(safe-area-inset-bottom)}
main{max-width:320px;text-align:center}h1{font-size:22px;margin:16px 0 4px}p{color:var(--muted);margin:0 0 24px}
button{min-height:48px;padding:0 28px;border:0;border-radius:14px;background:var(--primary);color:#fff;font:inherit;
font-weight:600}button:active{transform:scale(.97)}
svg{width:56px;height:56px;color:var(--primary)}
</style></head><body><main>
<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"
aria-hidden="true"><path d="M12 20h.01"/><path d="M8.5 16.43a5 5 0 0 1 7 0"/><path d="M5 12.86a10 10 0 0 1 5.17-2.69"/>
<path d="M19 12.86a10 10 0 0 0-2-1.43"/><path d="M2 8.82a15 15 0 0 1 4.17-2.65"/><path d="M10.66 5c4.01-.36 8.14.9 11.34 3.76"/>
<path d="m2 2 20 20"/></svg>
<h1>אין חיבור לאינטרנט</h1><p>בדוק את החיבור ונסה שוב.</p>
<button onclick="location.replace(__URL_JS_ATTR__)">נסה שוב</button>
</main></body></html>
"""

REDIRECT = """<!doctype html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta http-equiv="refresh" content="0;url=__URL_ATTR__"><title>__NAME__</title></head>
<body><script>location.replace(__URL_JS__)</script></body></html>
"""

GITIGNORE = "node_modules/\nandroid/\n*.apk\n*.aab\n*.p12\n*.jks\n*.keystore\n"


def color_for(slug: str) -> str:
    return PALETTE[int(hashlib.sha1(slug.encode()).hexdigest(), 16) % len(PALETTE)]


def _font(size: int):
    for p in FONT_PATHS:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:                      # very old Pillow
        return ImageFont.load_default()


def _png(img: Image.Image) -> bytes:
    b = io.BytesIO()
    img.save(b, "PNG")
    return b.getvalue()


def _letter(name: str) -> str:
    for ch in name or "":
        if ch.isalnum():
            return ch.upper()
    return "A"


def _draw_letter(canvas: Image.Image, letter: str, size: int, fill) -> None:
    """size = the height/width the glyph should fill (Hebrew letters are drawn smaller than Latin ones by fonts)."""
    d = ImageDraw.Draw(canvas)
    x0, y0, x1, y1 = d.textbbox((0, 0), letter, font=_font(size))
    font = _font(max(8, int(size * size / max(1, x1 - x0, y1 - y0))))
    x0, y0, x1, y1 = d.textbbox((0, 0), letter, font=font)
    w, h = canvas.size
    d.text(((w - (x1 - x0)) / 2 - x0, (h - (y1 - y0)) / 2 - y0), letter, font=font, fill=fill)


def make_icons(name: str, color: str) -> tuple[bytes, bytes]:
    """An icon from the first letter of the name -> (icon.png 1024, foreground.png 1024 for adaptive icons)."""
    c = tuple(int(color.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))
    letter = _letter(name)
    icon = Image.new("RGBA", (1024, 1024), c + (255,))
    _draw_letter(icon, letter, 440, (255, 255, 255, 245))
    fg = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
    _draw_letter(fg, letter, 330, (255, 255, 255, 245))
    return _png(icon), _png(fg)


def icons_from_photo(data: bytes) -> tuple[bytes, bytes, str]:
    """A picture you sent -> (icon.png, foreground.png, background colour taken from its edges)."""
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img).convert("RGBA")
    except Exception as e:  # noqa: BLE001 - any unreadable image
        raise ValueError("לא הצלחתי לקרוא את התמונה. שלח JPG או PNG.") from e
    img = ImageOps.fit(img, (1024, 1024), Image.LANCZOS)
    edge = img.convert("RGB").resize((16, 16))
    px = [edge.getpixel((x, y)) for x in range(16) for y in range(16) if x in (0, 15) or y in (0, 15)]
    avg = tuple(sum(p[i] for p in px) // len(px) for i in range(3))
    return _png(img), _png(img), "#%02X%02X%02X" % avg


def thumb(icon_png: bytes, size: int = 96) -> str:
    """A small rounded copy of the icon for the app list (base64 PNG)."""
    import base64
    img = Image.open(io.BytesIO(icon_png)).convert("RGBA").resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=int(size * 0.22), fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return base64.b64encode(_png(out)).decode()


def app_json(app: dict, version: str, build: int) -> dict:
    out = {"name": app["name"], "package": app["package"], "mode": app["mode"], "version": version,
           "build": int(build), "asset": app["asset"], "color": app["color"], "url": app.get("url", ""),
           "java": (app.get("java") or "17") if app["mode"] == "native" else "21", "factory": 1}
    if app.get("native"):                          # wave 10: the bot's own apps (read by tools/apply_native.py)
        out["native"] = list(app["native"])
        for k in ("public_host", "google_services_b64"):
            if app.get(k):
                out[k] = app[k]
    return out


def package_json(slug: str, native: list[str] | None = None) -> dict:
    from .native import plugins
    deps = {"@capacitor/android": CAPACITOR, "@capacitor/app": CAPACITOR, "@capacitor/core": CAPACITOR, **plugins(native or [])}
    return {"name": slug, "private": True, "version": "1.0.0",
            "description": "Android app built by the Telegram bot APK factory",
            "dependencies": deps, "devDependencies": {"@capacitor/cli": CAPACITOR}}


def capacitor_config(app: dict) -> dict:
    cfg = {"appId": app["package"], "appName": app["name"], "webDir": "www",
           "android": {"adjustMarginsForEdgeToEdge": "auto", "allowMixedContent": False}}
    if app["mode"] == "url" and app.get("url"):
        u = urlparse(app["url"])
        nav = [u.hostname, "*." + u.hostname]
        for f in app.get("fallbacks") or []:            # apk_server_fallback: the backup addresses may load too
            h = urlparse(f).hostname
            if h and h not in nav:
                nav.append(h)
        cfg["server"] = {"url": app["url"], "cleartext": u.scheme == "http", "errorPath": "offline.html", "allowNavigation": nav}
    if app.get("native"):
        from .native import capacitor_plugins
        p = capacitor_plugins(app)
        if p:
            cfg["plugins"] = p
        if "apk_native_splash" in app["native"]:
            cfg["backgroundColor"] = "#0D0F14"           # the web view itself, so there is no white flash before the page
    return cfg


def url_pages(app: dict) -> dict[str, bytes]:
    url = app["url"]
    js = json.dumps(url)
    fill = {"__NAME__": html.escape(app["name"]), "__COLOR__": app["color"],
            "__URL_JS_ATTR__": html.escape(js, quote=True), "__URL_JS__": js.replace("</", "<\\/"),
            "__URL_ATTR__": html.escape(url, quote=True)}
    out = {}
    for path, tpl in (("www/offline.html", OFFLINE), ("www/index.html", REDIRECT)):
        for k, v in fill.items():
            tpl = tpl.replace(k, v)
        if path == "www/offline.html" and app.get("native"):
            from .native import offline_page
            tpl = offline_page(app, tpl)
        out[path] = tpl.encode()
    return out


def readme(app: dict, owner: str) -> bytes:
    kind = {"url": "אתר עטוף כאפליקציה", "web": "אתר מקובץ zip", "ai": "נכתבה על ידי AI", "native": "פרויקט אנדרואיד"}
    return (f"# {app['name']}\n\n{kind.get(app['mode'], '')} · `{app['package']}`\n\n"
            "האפליקציה נבנית ונחתמת אוטומטית ב-GitHub Actions, וכל גרסה נשמרת ב-Releases עם קובץ ה-APK שלה.\n"
            "את הבנייה מפעיל הבוט בטלגרם. אל תמחק את הסודות ANDROID_KEYSTORE של הריפו: "
            "בלעדיהם אי אפשר לעדכן את האפליקציה בטלפונים שכבר התקינו אותה.\n").encode()


def managed_files(app: dict, version: str, build: int, notes: str) -> dict[str, bytes]:
    """Re-written on every build: a newer bot version fixes the build of every existing app by itself."""
    out = {
        WORKFLOW_PATH: WORKFLOW.encode(),
        "app.json": (json.dumps(app_json(app, version, build), ensure_ascii=False, indent=2) + "\n").encode(),
        ".apk/notes.md": (notes.strip() or "עדכון").encode() + b"\n",
    }
    if app["mode"] != "native":
        out["tools/apply_assets.py"] = APPLY_ASSETS.encode()
        out["package.json"] = (json.dumps(package_json(app["slug"], app.get("native")), indent=2) + "\n").encode()
        if app.get("native"):
            from .native import APPLY_NATIVE
            out["tools/apply_native.py"] = APPLY_NATIVE.encode()
            if app["mode"] == "url" and app.get("url"):
                out.update(url_pages(app))                 # offline.html with the retry / backup addresses
        out["capacitor.config.json"] = (json.dumps(capacitor_config(app), ensure_ascii=False, indent=2) + "\n").encode()
        out[".gitignore"] = GITIGNORE.encode()
    return out
