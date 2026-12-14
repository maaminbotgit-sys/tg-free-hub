"""What the factory asks the AI: write an app, change an app, fix a failed build, explain a failure in Hebrew."""
import json
import re

from .source import parse_blocks

FORMAT = (
    "Output ONLY files, each one exactly in this format (full file content, never a diff, never '...'):\n"
    "=== FILE: path/to/file ===\n<the whole file>\n=== END FILE ===\n"
    "To delete a file write a line: === DELETE: path/to/file ===\n"
    "Finish with:\n=== NOTE ===\n<one short sentence in Hebrew: what changed>\n"
)

WRITE_SYSTEM = (
    "You are a senior mobile product designer and front-end engineer. You build complete, polished mobile apps as "
    "plain HTML/CSS/JavaScript that run inside an Android WebView (Capacitor). The result must look and feel like a "
    "real commercial app, not a template.\n"
    "Hard rules:\n"
    "- Files only under www/. The entry point is www/index.html. Plain JS (no build step, no npm, no frameworks).\n"
    "- Works fully offline: no CDN, no external fonts or scripts, no remote images. Inline SVG icons (Lucide style).\n"
    "- Unless the user asks for another language: Hebrew UI, <html lang=\"he\" dir=\"rtl\">, logical CSS properties.\n"
    "- Mobile first (360px+), viewport-fit=cover and env(safe-area-inset-*) paddings, 100dvh, touch targets >= 44px, "
    "inputs >= 16px, bottom navigation for 3-5 sections, bottom sheets instead of centered modals.\n"
    "- Design tokens as CSS variables, a light and a dark theme (prefers-color-scheme), one brand colour, clear "
    "hierarchy, real content (no lorem ipsum), loading/empty/error states, smooth 150-300ms transitions, "
    "prefers-reduced-motion respected.\n"
    "- Save the user's data in localStorage (wrapped in try/catch). No alert()/confirm(): use in-app dialogs.\n"
    "- The Android back button should close an open sheet/screen first (use history.pushState for screens).\n"
    + FORMAT
)

EDIT_SYSTEM = (
    "You are a senior engineer changing an existing app. Keep everything that works, keep its style and language, "
    "change only what the request needs, and keep the code complete and runnable.\n" + FORMAT
)

PICK_SYSTEM = ("You choose which files of a project must be read to do a task. Answer ONLY a JSON object: "
               "{\"files\": [\"path\", ...]} with at most 12 paths taken from the list.")

FIX_SYSTEM = (
    "You fix Android/Capacitor app builds that failed on GitHub Actions. Read the error log, find the real cause and "
    "change the project files so the next build passes. Do not touch the CI workflow, app.json or the signing setup "
    "(they are managed elsewhere). If the log shows the problem is not in the project files (for example a network "
    "outage on GitHub), output no files and explain it in the NOTE.\n" + FORMAT
)

EXPLAIN_SYSTEM = ("You explain a failed Android build to a non-programmer in simple Hebrew: 2-3 short sentences, what "
                  "failed and what to do. No code, no English jargon unless it is a file name.")


def _files_text(files: dict[str, bytes], limit: int = 90_000) -> str:
    parts, total = [], 0
    for path, body in files.items():
        text = body.decode("utf-8", "replace")
        if total + len(text) > limit:
            parts.append(f"=== FILE: {path} ===\n[file too long, not shown]\n=== END FILE ===")
            continue
        total += len(text)
        parts.append(f"=== FILE: {path} ===\n{text}\n=== END FILE ===")
    return "\n".join(parts)


async def write_app(router, name: str, description: str, prefer=None) -> tuple[dict[str, bytes], str]:
    prompt = (f"App name (shown under the icon): {name}\n\nWhat the app should do, in the user's words:\n"
              f"{description.strip()[:4000]}\n\nBuild the complete app now.")
    res = await router.chat([{"role": "user", "content": prompt}], system=WRITE_SYSTEM, max_tokens=16000,
                            task="complex", prefer=prefer, timeout=300)
    files, _deleted, note = parse_blocks(res.text, allowed=lambda p: p.startswith("www/"))
    return files, note


async def pick_files(router, tree: list[tuple[str, int]], task: str, prefer=None) -> list[str]:
    listing = "\n".join(f"{p} ({n} bytes)" for p, n in tree[:1500])
    res = await router.chat([{"role": "user", "content": f"Project files:\n{listing}\n\nTask:\n{task[:6000]}"}],
                            system=PICK_SYSTEM, max_tokens=800, task="complex", prefer=prefer, timeout=120)
    m = re.search(r"\{.*\}", res.text or "", re.S)
    try:
        wanted = json.loads(m.group(0)).get("files", []) if m else []
    except ValueError:
        wanted = []
    known = {p for p, _ in tree}
    return [p for p in wanted if isinstance(p, str) and p in known][:12]


async def edit_app(router, files: dict[str, bytes], request: str, web: bool, prefer=None,
                   tree: list[str] | None = None) -> tuple[dict[str, bytes], set[str], str]:
    where = ("Only files under www/ may be written (plain HTML/CSS/JS, offline, no CDN)." if web
             else "This is a native Android Studio project (Gradle). Write project files only.")
    other = ("\nOther files in the project (not shown): " + ", ".join(tree[:300])) if tree else ""
    prompt = (f"{where}{other}\n\nCurrent files:\n{_files_text(files)}\n\nRequested change (from the user):\n"
              f"{request.strip()[:4000]}")
    res = await router.chat([{"role": "user", "content": prompt}], system=EDIT_SYSTEM, max_tokens=16000,
                            task="complex", prefer=prefer, timeout=300)
    allowed = (lambda p: p.startswith("www/")) if web else None
    return parse_blocks(res.text, allowed=allowed)


async def fix_build(router, files: dict[str, bytes], log_excerpt: str, web: bool, prefer=None,
                    tree: list[str] | None = None) -> tuple[dict[str, bytes], set[str], str]:
    where = ("Only files under www/ may be written." if web else "Native Android Studio project (Gradle).")
    other = ("\nOther files in the project (not shown): " + ", ".join(tree[:300])) if tree else ""
    prompt = (f"{where}{other}\n\nBuild log (errors):\n{log_excerpt[-12000:]}\n\nProject files:\n{_files_text(files)}")
    res = await router.chat([{"role": "user", "content": prompt}], system=FIX_SYSTEM, max_tokens=16000,
                            task="complex", prefer=prefer, timeout=300)
    allowed = (lambda p: p.startswith("www/")) if web else None
    return parse_blocks(res.text, allowed=allowed)


async def explain_failure(router, step: str, log_excerpt: str) -> str:
    res = await router.chat([{"role": "user", "content": f"Failed step: {step}\n\nLog:\n{log_excerpt[-6000:]}"}],
                            system=EXPLAIN_SYSTEM, max_tokens=400, task="simple", timeout=60)
    return re.sub(r"\s+\n", "\n", (res.text or "").strip())[:700]
