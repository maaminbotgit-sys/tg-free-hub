/* UX: the small things that make every screen nicer (wave 3). Every piece is a switch in the registry and does nothing
   while it is off (Features.on(key)). Personal choices (theme, text size, contrast, density, one hand, haptics,
   language) are kept on the phone and apply to every page of the same site.

   UX.settings(container)        the "תצוגה ונגישות" section (index settings sheet, my.html)
   UX.toast(msg, {action, ms})   toast with "בטל" and a duration by the length of the text
   UX.confirmDanger(text, label) hold-to-confirm for destructive actions -> Promise<boolean>
   UX.friendly(err)              what happened and what to do, instead of a code
   UX.mark(text, q)              the searched words highlighted (<mark>)
   UX.ago(ts) UX.hebDate(d) UX.size(n) UX.num(n)
   UX.busy(button, promise)      a spinner, and no double taps                                                    */
(function () {
  "use strict";
  /* a missing optional block (null / undefined / false) is skipped instead of being written as the text "null" */
  for (const m of ["replaceChildren", "append", "prepend", "before", "after"]) {
    const o = Element.prototype[m];
    if (!o || o.__ux) continue;
    const f = function (...a) { return o.apply(this, a.filter((x) => x != null && x !== false)); };
    f.__ux = true; Element.prototype[m] = f;
  }
  const tg = window.Telegram && Telegram.WebApp;
  const on = (k) => !!(window.Features && Features.on(k));
  const KEY = "ux_prefs";
  const DEF = { theme: "auto", scale: 1, contrast: false, density: "normal", onehand: false, haptics: true, lang: "he" };
  let P = load();
  function load() { try { return { ...DEF, ...JSON.parse(localStorage.getItem(KEY) || "{}") }; } catch { return { ...DEF }; } }
  function save() { try { localStorage.setItem(KEY, JSON.stringify(P)); } catch {} apply(); }
  const root = document.documentElement;
  const initialTheme = root.dataset.theme || "dark";

  /* ------------------------------------------------------------------ CSS of the switches that only need CSS */
  const CSS = {
    focus_visible: ":focus-visible{outline:3px solid var(--primary)!important;outline-offset:3px!important;border-radius:8px}",
    tap_target_min: "button,a.btn,.btn,[role=button],[role=tab],input[type=checkbox],input[type=radio],select{min-height:44px}" +
      "button.icon-btn,.icon-btn,nav button{min-width:44px}",
    reduce_flash: "*,*::before,*::after{animation-iteration-count:1!important}.sk,.skel,.spin,.ptr.spin svg{animation:none!important}",
    bidi_fix: "input,textarea{unicode-bidi:plaintext}.name,.title,.card-title,.nm,.lb,h1,h2,h3,b{unicode-bidi:plaintext}",
    rtl_polish: "bdi{unicode-bidi:isolate}.num,.size,[data-num]{direction:ltr;unicode-bidi:isolate;font-variant-numeric:tabular-nums}",
    print_view: "@media print{header,nav,#tabs,.tabs,.composer,#toast,.ux-fab,.ux-top,.ux-off,.ab,.ptr{display:none!important}" +
      "body,main{overflow:visible!important;height:auto!important;background:#fff!important;color:#000!important}" +
      ".card,.file,.item{break-inside:avoid;border:1px solid #999!important;background:#fff!important;color:#000!important}}",
    high_contrast: ":root[data-contrast=high]{--text:#FFFFFF;--muted:#E6E6E6;--faint:#D0D0D0;--line:rgba(255,255,255,.45);--line-2:rgba(255,255,255,.7)}" +
      ":root[data-contrast=high][data-theme=light]{--text:#000;--muted:#1A1A1A;--faint:#262626;--line:rgba(0,0,0,.5);--line-2:rgba(0,0,0,.75);--bg:#fff;--surface:#fff;--raised:#f2f2f2}" +
      ":root[data-contrast=high] :focus-visible{outline:3px solid currentColor!important}" +
      ":root[data-contrast=high] .btn,:root[data-contrast=high] button{border-width:2px}",
    one_hand_mode: "body.ux-onehand main,body.ux-onehand #view,body.ux-onehand #app,body.ux-onehand .wrap{padding-top:32vh!important}",
    grid_density: ":root[data-density=compact]{--poster-w:88px;--card-w:110px}:root[data-density=large]{--poster-w:140px;--card-w:168px}" +
      ":root[data-density=compact] .grid{grid-template-columns:repeat(4,minmax(0,1fr))!important}",
    base: ".ux-off{position:fixed;inset-inline:0;top:0;z-index:90;background:#E8B04B;color:#1b1300;text-align:center;font-weight:700;font-size:14px;" +
      "padding:calc(4px + env(safe-area-inset-top,0px)) 8px 4px}" +
      ".ux-top{position:fixed;inset-inline-end:16px;bottom:calc(84px + env(safe-area-inset-bottom,0px));z-index:30;width:48px;height:48px;border-radius:50%;" +
      "border:1px solid var(--line-2);background:var(--surface);color:var(--text);box-shadow:0 6px 18px rgba(0,0,0,.25);display:grid;place-items:center;font-size:20px}" +
      ".ux-busy{position:relative;pointer-events:none;opacity:.7}.ux-busy::after{content:'';width:14px;height:14px;margin-inline-start:8px;border-radius:50%;" +
      "border:2px solid currentColor;border-inline-end-color:transparent;display:inline-block;animation:uxr .7s linear infinite;vertical-align:middle}" +
      "@keyframes uxr{to{transform:rotate(360deg)}}mark.ux-m{background:var(--primary-soft);color:inherit;border-radius:3px;padding:0 1px;box-shadow:inset 0 -2px 0 var(--primary)}" +
      ".ux-sheet{position:fixed;inset:auto 0 0 0;z-index:95;background:var(--surface);color:var(--text);border-radius:18px 18px 0 0;padding:16px 16px calc(16px + env(safe-area-inset-bottom,0px));" +
      "box-shadow:0 -10px 30px rgba(0,0,0,.35);max-width:560px;margin-inline:auto;display:grid;gap:10px;direction:rtl}" +
      ".ux-scrim{position:fixed;inset:0;z-index:94;background:var(--scrim,rgba(0,0,0,.55))}" +
      ".ux-hold{position:relative;overflow:hidden;min-height:48px;border:0;border-radius:12px;font:inherit;font-weight:800;background:var(--danger,var(--bad,#F27C84));color:#1b0507}" +
      ".ux-hold i{position:absolute;inset-block:0;inset-inline-start:0;width:0;background:rgba(0,0,0,.22)}" +
      ".ux-row{display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:48px;border-top:1px solid var(--line)}" +
      ".ux-row:first-of-type{border-top:0}.ux-seg{display:flex;gap:4px;flex-wrap:wrap}.ux-seg button{min-height:40px;padding:0 10px;border-radius:10px;" +
      "border:1px solid var(--line-2);background:var(--raised);color:var(--text);font:inherit;font-size:13px;font-weight:700}" +
      ".ux-seg button[aria-pressed=true]{background:var(--primary);color:var(--primary-ink);border-color:var(--primary)}" +
      ".ux-help{min-width:32px;min-height:32px;border-radius:50%;border:1px solid var(--line-2);background:none;color:var(--muted);font:inherit;font-weight:800}" +
      ".ux-ht{font-size:13px;color:var(--muted);margin:-4px 0 6px}.ux-tour{position:fixed;inset:0;z-index:99;display:grid;place-items:center;padding:20px;background:var(--scrim,rgba(0,0,0,.6))}" +
      ".ux-tour>div{max-width:420px;width:100%;background:var(--surface);color:var(--text);border-radius:20px;padding:22px;direction:rtl;text-align:center}" +
      ".ux-dots{display:flex;gap:6px;justify-content:center;margin:12px 0}.ux-dots i{width:8px;height:8px;border-radius:50%;background:var(--line-2)}.ux-dots i.on{background:var(--primary)}",
  };
  const style = document.createElement("style");
  style.id = "ux-css";
  function applyCSS() {
    const parts = [CSS.base];
    for (const k of ["focus_visible", "tap_target_min", "reduce_flash", "bidi_fix", "rtl_polish", "print_view", "high_contrast", "one_hand_mode", "grid_density"])
      if (on(k)) parts.push(CSS[k]);
    style.textContent = parts.join("\n");
    if (!style.isConnected) (document.head || root).append(style);
  }

  /* ------------------------------------------------------------------ personal display choices */
  const TYPE = ["12", "14", "16", "18", "20", "24", "30", "36"];
  function apply() {
    applyCSS();
    if (on("dark_light_theme") && P.theme !== "auto") root.dataset.theme = P.theme === "amoled" ? "dark" : P.theme;
    else root.dataset.theme = initialTheme;
    if (on("dark_light_theme") && P.theme === "amoled") { root.style.setProperty("--bg", "#000"); root.style.setProperty("--surface", "#0A0C10"); }
    else { root.style.removeProperty("--bg"); root.style.removeProperty("--surface"); }
    const max = on("xl_text") ? 2 : on("font_size_setting") ? 1.4 : 1;
    const sc = Math.min(Math.max(Number(P.scale) || 1, 0.85), max);
    for (const t of TYPE) { if (sc !== 1) root.style.setProperty("--t" + t, Math.round(t * sc) + "px"); else root.style.removeProperty("--t" + t); }
    root.style.fontSize = sc !== 1 ? Math.round(16 * sc) + "px" : "";
    if (on("high_contrast") && P.contrast) root.dataset.contrast = "high"; else delete root.dataset.contrast;
    if (on("grid_density") && P.density !== "normal") root.dataset.density = P.density; else delete root.dataset.density;
    if (document.body) document.body.classList.toggle("ux-onehand", on("one_hand_mode") && !!P.onehand);
    if (on("language_switch") && P.lang === "en") { root.lang = "en"; translate(document.body); } else if (root.lang !== "he") { root.lang = "he"; }
  }

  /* ------------------------------------------------------------------ language (the shell: tabs, titles, common buttons) */
  const EN = { "חיפוש": "Search", "עוזר": "Assistant", "הורדות": "Downloads", "ניהול": "Admin", "סרטים": "Movies", "מוזיקה": "Music",
    "בית": "Home", "ז'אנרים": "Genres", "קבוצות": "Groups", "הספרייה": "Library", "הגדרות": "Settings", "סגור": "Close", "שמור": "Save",
    "בטל": "Cancel", "נסה שוב": "Try again", "שלח": "Send", "הכול": "All", "ההתאמה שלי": "My settings", "קרדיטים": "Credits",
    "תצוגה ונגישות": "Display & accessibility", "ערכת נושא": "Theme", "גודל טקסט": "Text size", "ניגודיות גבוהה": "High contrast",
    "צפיפות כרטיסים": "Card density", "מצב יד אחת": "One-hand mode", "רטט בלחיצות": "Haptics", "שפה": "Language",
    "ניקוי מטמון": "Clear cache", "משוב": "Feedback", "גרסה": "Version", "אין חיבור לאינטרנט": "No internet connection" };
  function translate(node) {
    if (!node || P.lang !== "en" || !on("language_switch")) return;
    const w = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      const t = n.nodeValue.trim();
      if (t && EN[t]) n.nodeValue = n.nodeValue.replace(t, EN[t]);
    }
  }

  /* ------------------------------------------------------------------ helpers other pages call */
  const UX = {
    prefs: () => ({ ...P }),
    set(k, v) { P[k] = v; save(); },
    on,
    ms(text) { return on("toast_duration") ? Math.min(9000, Math.max(2200, 1400 + String(text || "").split(/\s+/).length * 320)) : 2600; },
    num(n) { return Number(n || 0).toLocaleString("he-IL"); },
    size(n) {
      n = Number(n || 0); const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
      while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
      return (i ? n.toFixed(n < 10 ? 1 : 0) : n) + " " + u[i];
    },
    ago(ts) {
      const s = Math.round(Date.now() / 1000 - (ts > 1e12 ? ts / 1000 : ts));
      if (!on("relative_time")) return new Date((ts > 1e12 ? ts : ts * 1000)).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" });
      try {
        const rtf = new Intl.RelativeTimeFormat("he", { numeric: "auto" });
        if (s < 45) return "עכשיו";
        if (s < 3600) return rtf.format(-Math.round(s / 60), "minute");
        if (s < 86400) return rtf.format(-Math.round(s / 3600), "hour");
        if (s < 86400 * 30) return rtf.format(-Math.round(s / 86400), "day");
        return rtf.format(-Math.round(s / (86400 * 30)), "month");
      } catch { return new Date(ts * 1000).toLocaleDateString("he-IL"); }
    },
    hebDate(d) { try { return new Intl.DateTimeFormat("he-IL-u-ca-hebrew", { day: "numeric", month: "long", year: "numeric" }).format(d || new Date()); } catch { return ""; } },
    friendly(e) {
      if (!on("friendly_errors")) return (e && e.message) || "שגיאה";
      const st = e && (e.status || 0), m = (e && e.message) || "";
      if (e && e.offline || /Failed to fetch|NetworkError|אין חיבור/.test(m)) return "אין חיבור לשרת. בדקו את האינטרנט ונסו שוב.";
      if (st === 401) return "צריך להיכנס מחדש. פתחו את המסך מתוך הבוט.";
      if (st === 403) return m && !/^שגיאה \d+$/.test(m) ? m : "אין לך הרשאה לפעולה הזו.";
      if (st === 404) return "לא מצאתי את מה שביקשת. אולי הוא הוסר.";
      if (st === 429) return "יותר מדי בקשות בבת אחת. חכו רגע ונסו שוב.";
      if (st === 503) return m || "השרת עסוק או בתחזוקה. נסו שוב בעוד דקה.";
      if (st >= 500) return "משהו השתבש בשרת. נסו שוב, ואם זה חוזר, ספרו למנהל.";
      return /^שגיאה \d+$/.test(m) ? "משהו השתבש. נסו שוב." : m;
    },
    mark(text, q) {
      const frag = document.createDocumentFragment();
      const words = String(q || "").trim().split(/\s+/).filter((w) => w.length > 1).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
      if (!on("search_highlight") || !words.length) { frag.append(String(text)); return frag; }
      const rx = new RegExp("(" + words.join("|") + ")", "gi");
      String(text).split(rx).forEach((part, i) => frag.append(i % 2 ? Object.assign(document.createElement("mark"), { className: "ux-m", textContent: part }) : part));
      return frag;
    },
    haptic(kind) {
      if (!on("haptics") || !P.haptics) return;
      try {
        if (tg && tg.HapticFeedback) kind === "error" ? tg.HapticFeedback.notificationOccurred("error") : kind === "success" ? tg.HapticFeedback.notificationOccurred("success") : tg.HapticFeedback.selectionChanged();
        else if (navigator.vibrate) navigator.vibrate(kind === "error" ? [20, 40, 20] : 8);
      } catch {}
    },
    async busy(btn, promise) {
      if (!btn || !on("button_loading")) return promise;
      btn.classList.add("ux-busy"); btn.setAttribute("aria-busy", "true"); const was = btn.disabled; btn.disabled = true;
      try { return await promise; } finally { btn.classList.remove("ux-busy"); btn.removeAttribute("aria-busy"); btn.disabled = was; }
    },
    confirmDanger(text, label) {
      if (!on("confirm_destructive")) return Promise.resolve(confirm(text));
      return new Promise((done) => {
        const scrim = Object.assign(document.createElement("div"), { className: "ux-scrim" });
        const sh = document.createElement("div"); sh.className = "ux-sheet"; sh.setAttribute("role", "alertdialog"); sh.setAttribute("aria-modal", "true");
        const p = document.createElement("p"); p.textContent = text; p.style.margin = "0";
        const hold = document.createElement("button"); hold.className = "ux-hold"; hold.innerHTML = "<i></i><span></span>";
        hold.querySelector("span").textContent = (label || "מחיקה") + " · החזיקו לחוץ";
        hold.setAttribute("aria-label", (label || "מחיקה") + ". החזיקו לחוץ שנייה, או לחצו Enter פעמיים");
        const cancel = document.createElement("button"); cancel.className = "btn ghost"; cancel.textContent = "ביטול";
        cancel.style.cssText = "min-height:48px;border-radius:12px;font:inherit;font-weight:700;border:1px solid var(--line-2);background:var(--raised);color:var(--text)";
        const close = (v) => { scrim.remove(); sh.remove(); done(v); };
        let t0 = 0, raf = 0, enter = 0;
        const bar = hold.querySelector("i");
        const tick = () => { const p2 = Math.min(1, (performance.now() - t0) / 900); bar.style.width = p2 * 100 + "%"; if (p2 >= 1) { UX.haptic("success"); close(true); } else raf = requestAnimationFrame(tick); };
        const start = (e) => { e.preventDefault(); t0 = performance.now(); raf = requestAnimationFrame(tick); };
        const stop = () => { cancelAnimationFrame(raf); bar.style.width = "0"; };
        hold.addEventListener("pointerdown", start); hold.addEventListener("pointerup", stop); hold.addEventListener("pointerleave", stop);
        hold.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); if (++enter >= 2) close(true); } });
        cancel.onclick = () => close(false); scrim.onclick = () => close(false);
        sh.append(p, hold, cancel); document.body.append(scrim, sh); cancel.focus();
      });
    },
  };
  window.UX = UX;

  /* ------------------------------------------------------------------ the settings section */
  const HELP = {
    theme: "כהה, בהיר, שחור מלא (חוסך סוללה במסכי OLED) או לפי הגדרות המכשיר.",
    scale: "מגדיל או מקטין את כל הטקסט באפליקציה.",
    contrast: "צבעים חזקים יותר וקווים עבים, לקריאה קלה.",
    density: "כמה כרטיסים נכנסים במסך ברשימות הסרטים והשירים.",
    onehand: "מוריד את התוכן לחלק התחתון של המסך, קרוב לאגודל.",
    haptics: "רטט קצר בלחיצות חשובות.",
    lang: "שפת התפריטים והכפתורים הקבועים.",
    cache: "מוחק את מה שנשמר בטלפון וטוען הכל מחדש. פותר בעיות תצוגה.",
  };
  UX.settings = function (box, extra, countOnly) {
    const h = (tag, attrs, ...kids) => { const el = document.createElement(tag); for (const [k, v] of Object.entries(attrs || {})) { if (k.startsWith("on")) el.addEventListener(k.slice(2), v); else if (v === true) el.setAttribute(k, ""); else if (v != null && v !== false) el.setAttribute(k, v); } kids.flat().forEach((c) => c != null && c !== false && el.append(c.nodeType ? c : document.createTextNode(c))); return el; };
    const rowEl = (key, label, control) => {
      const help = on("contextual_help") && HELP[key] ? h("button", { class: "ux-help", "aria-label": "הסבר: " + label, "aria-expanded": "false",
        onclick: (e) => { const t = e.currentTarget.closest(".ux-wrap").querySelector(".ux-ht"); const o = t.hidden; t.hidden = !o; e.currentTarget.setAttribute("aria-expanded", String(o)); } }, "?") : null;
      return h("div", { class: "ux-wrap" }, h("div", { class: "ux-row" }, h("span", {}, label, " ", help), control), help ? h("p", { class: "ux-ht", hidden: true }, HELP[key]) : null);
    };
    const seg = (opts, cur, fn, label) => h("div", { class: "ux-seg", role: "group", "aria-label": label },
      opts.map(([v, l]) => h("button", { "aria-pressed": String(cur === v), onclick: () => { fn(v); UX.haptic(); render(); } }, l)));
    const render = () => {
      const rows = [];
      if (on("dark_light_theme")) rows.push(rowEl("theme", "ערכת נושא", seg([["auto", "אוטומטי"], ["dark", "כהה"], ["light", "בהיר"], ["amoled", "שחור"]], P.theme, (v) => UX.set("theme", v), "ערכת נושא")));
      if (on("font_size_setting") || on("xl_text")) {
        const steps = on("xl_text") ? [[0.9, "א-"], [1, "רגיל"], [1.25, "א+"], [1.5, "א++"], [2, "200%"]] : [[0.9, "א-"], [1, "רגיל"], [1.2, "א+"], [1.4, "א++"]];
        rows.push(rowEl("scale", "גודל טקסט", seg(steps, Number(P.scale) || 1, (v) => UX.set("scale", v), "גודל טקסט")));
      }
      if (on("high_contrast")) rows.push(rowEl("contrast", "ניגודיות גבוהה", seg([[false, "כבוי"], [true, "פעיל"]], !!P.contrast, (v) => UX.set("contrast", v), "ניגודיות גבוהה")));
      if (on("grid_density")) rows.push(rowEl("density", "צפיפות כרטיסים", seg([["compact", "צפוף"], ["normal", "רגיל"], ["large", "גדול"]], P.density, (v) => UX.set("density", v), "צפיפות")));
      if (on("one_hand_mode")) rows.push(rowEl("onehand", "מצב יד אחת", seg([[false, "כבוי"], [true, "פעיל"]], !!P.onehand, (v) => UX.set("onehand", v), "מצב יד אחת")));
      if (on("haptics")) rows.push(rowEl("haptics", "רטט בלחיצות", seg([[false, "כבוי"], [true, "פעיל"]], !!P.haptics, (v) => UX.set("haptics", v), "רטט")));
      if (on("language_switch")) rows.push(rowEl("lang", "שפה", seg([["he", "עברית"], ["en", "English"]], P.lang, (v) => { UX.set("lang", v); location.reload(); }, "שפה")));
      if (window.Design) rows.push(...Design.rows(rowEl, seg, h, render));          // wave 6: colors, corners, motion, tabs…
      if (on("clear_cache_btn")) rows.push(rowEl("cache", "ניקוי מטמון", h("button", { class: "btn small ghost", onclick: clearCache }, "🧹 נקה")));
      const foot = [];
      if (on("settings_version")) foot.push(h("span", { id: "uxVer" }, "גרסה …"));
      if (on("hebrew_date")) foot.push(h("span", {}, UX.hebDate() + " · " + new Date().toLocaleDateString("he-IL")));
      box.replaceChildren(...rows, ...(extra || []), foot.length ? h("p", { class: "hint", style: "margin:4px 0 0;font-size:12px;color:var(--muted);display:flex;gap:8px;flex-wrap:wrap" }, foot) : null);
      if (on("settings_version") && !countOnly) fetch(((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "") + "/api/app/info").then((r) => r.json()).then((d) => { const v = box.querySelector("#uxVer"); if (v) v.textContent = "גרסה " + d.version; }).catch(() => {});
      return rows.length;
    };
    return render();
  };
  async function clearCache() {
    if (!(await UX.confirmDanger("למחוק את מה שנשמר בטלפון ולטעון מחדש? ההעדפות האישיות נשמרות.", "ניקוי"))) return;
    try { for (const k of Object.keys(localStorage)) if (/^(ft_manifest_|mv_home|sr:|fa:)/.test(k)) localStorage.removeItem(k); } catch {}
    try { if (window.caches) for (const k of await caches.keys()) await caches.delete(k); } catch {}
    try { if (navigator.serviceWorker) for (const r of await navigator.serviceWorker.getRegistrations()) await r.unregister(); } catch {}
    location.reload();
  }

  /* ------------------------------------------------------------------ things that watch the page */
  function scroller() { return document.querySelector("main#view") || document.querySelector("#app main") || null; }
  function scrollTopOf() { const s = scroller(); return s && s.scrollHeight > s.clientHeight + 5 ? s.scrollTop : (document.scrollingElement || root).scrollTop; }

  // offline banner
  let offEl = null;
  function net() {
    const show = on("offline_banner") && !navigator.onLine;
    if (show && !offEl) { offEl = document.createElement("div"); offEl.className = "ux-off"; offEl.setAttribute("role", "status"); offEl.textContent = "אין חיבור לאינטרנט. מוצג מה שנשמר בטלפון."; document.body.append(offEl); }
    else if (!show && offEl) { offEl.remove(); offEl = null; }
  }
  addEventListener("online", net); addEventListener("offline", net);

  // back to top
  let topBtn = null;
  function onScroll() {
    const y = scrollTopOf();
    if (on("back_to_top")) {
      if (!topBtn) {
        topBtn = document.createElement("button"); topBtn.className = "ux-top"; topBtn.setAttribute("aria-label", "חזרה למעלה"); topBtn.textContent = "↑"; topBtn.hidden = true;
        topBtn.onclick = () => { const s = scroller(); const smooth = matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"; (s && s.scrollTop ? s : window).scrollTo({ top: 0, behavior: smooth }); UX.haptic(); };
        document.body.append(topBtn);
      }
      topBtn.hidden = y < 800;
    } else if (topBtn) { topBtn.remove(); topBtn = null; }
    if (on("scroll_restore")) { clearTimeout(onScroll.t); onScroll.t = setTimeout(() => { try { sessionStorage.setItem("sr:" + routeKey(), String(y)); } catch {} }, 200); }
  }
  function routeKey() { return location.pathname + location.search + "#" + (document.querySelector("[role=tab][aria-selected=true]")?.textContent || "").trim(); }
  addEventListener("scroll", onScroll, { passive: true, capture: true });
  function restoreScroll() {
    if (!on("scroll_restore")) return;
    let y = 0; try { y = Number(sessionStorage.getItem("sr:" + routeKey()) || 0); } catch {}
    if (!y) return;
    let n = 0;
    const tryIt = () => { const s = scroller(); const el = s && s.scrollHeight > s.clientHeight + 5 ? s : (document.scrollingElement || root);
      if (el.scrollHeight - el.clientHeight >= y || ++n > 20) el.scrollTop = y; else setTimeout(tryIt, 150); };
    setTimeout(tryIt, 300);
  }

  // haptics on taps
  document.addEventListener("click", (e) => { if (e.target.closest && e.target.closest("button,.btn,[role=button],[role=tab]")) UX.haptic(); }, true);

  // keyboard shortcuts: "/" search, Esc close, "?" help
  document.addEventListener("keydown", (e) => {
    if (!on("keyboard_shortcuts") || e.ctrlKey || e.metaKey || e.altKey) return;
    const typing = /INPUT|TEXTAREA|SELECT/.test((e.target && e.target.tagName) || "") || (e.target && e.target.isContentEditable);
    if (e.key === "/" && !typing) { const s = document.querySelector("input[type=search],input.field"); if (s) { e.preventDefault(); s.focus(); } }
    else if (e.key === "Escape") { const sc = document.querySelector(".ux-scrim,.scrim2"); if (sc) sc.click(); }
    else if (e.key === "?" && !typing) UX.toast("קיצורים: / חיפוש · Esc סגירה · ? עזרה" + (location.pathname.includes("music") && on("player_keyboard") ? " · רווח נגן/עצור · חצים קדימה/אחורה" : ""));
  });

  // the DOM watcher: labels, alt texts, lazy images, autosave, auto-load, translations
  const io = "IntersectionObserver" in window ? new IntersectionObserver((ents) => {
    for (const en of ents) if (en.isIntersecting && on("infinite_scroll") && !en.target.disabled) en.target.click();
  }, { rootMargin: "400px" }) : null;
  function enhance(node) {
    if (!node || node.nodeType !== 1) return;
    if (on("accessibility_labels") || on("screen_reader_mode")) {
      node.querySelectorAll("button:not([aria-label]),a:not([aria-label])").forEach((b) => {
        if (!b.textContent.trim()) { const t = b.getAttribute("title") || (b.querySelector("svg title") || {}).textContent; if (t) b.setAttribute("aria-label", t); }
      });
    }
    if (on("screen_reader_mode")) node.querySelectorAll("#count,.count,[data-live]").forEach((el) => el.setAttribute("aria-live", "polite"));
    if (on("image_alt_text")) node.querySelectorAll("img:not([alt]),img[alt='']").forEach((img) => {
      const host = img.closest("[aria-label]"); img.setAttribute("alt", host ? "תמונה: " + host.getAttribute("aria-label") : "תמונה");
    });
    if (on("lazy_images")) node.querySelectorAll("img:not([loading])").forEach((img) => { img.loading = "lazy"; img.decoding = "async"; });
    if (on("bidi_fix")) node.querySelectorAll("input[type=text],input[type=search],textarea,input:not([type])").forEach((i) => { if (!i.dir) i.dir = "auto"; });
    if (on("form_autosave")) node.querySelectorAll("textarea,input[data-autosave]").forEach(autosave);
    if (io && on("infinite_scroll")) node.querySelectorAll("[data-autoload]").forEach((b) => io.observe(b));
    if (on("language_switch") && P.lang === "en") translate(node);
  }
  function autosave(el) {
    if (el.dataset.faOn || el.type === "password") return;
    el.dataset.faOn = "1";
    const id = "fa:" + location.pathname + ":" + (el.id || el.name || el.getAttribute("aria-label") || el.placeholder || "");
    try { const v = localStorage.getItem(id); if (v && !el.value) { el.value = v; el.dispatchEvent(new Event("input", { bubbles: true })); } } catch {}
    el.addEventListener("input", () => { try { el.value ? localStorage.setItem(id, el.value) : localStorage.removeItem(id); } catch {} UX.dirty = !!el.value; });
  }
  const mo = new MutationObserver((muts) => { for (const m of muts) m.addedNodes.forEach(enhance); });

  // unsaved changes
  addEventListener("beforeunload", (e) => { if (on("unsaved_warn") && (UX.dirty || window.__unsaved)) { e.preventDefault(); e.returnValue = ""; } });

  // a toast for pages that have none of their own
  UX.toast = function (msg, opt = {}) {
    let t = document.getElementById("toast");
    if (!t) { t = document.createElement("div"); t.id = "toast"; t.setAttribute("role", "status"); t.setAttribute("aria-live", "polite"); document.body.append(t); }
    t.replaceChildren(document.createTextNode(msg));
    if (opt.action && on("toast_undo")) {
      const b = document.createElement("button"); b.textContent = opt.action.label || "בטל";
      b.style.cssText = "margin-inline-start:12px;background:none;border:0;color:inherit;font:inherit;font-weight:800;text-decoration:underline;min-height:40px";
      b.onclick = () => { t.classList.remove("show"); opt.action.run(); }; t.append(b);
    }
    t.classList.add("show"); clearTimeout(UX._tt); UX._tt = setTimeout(() => t.classList.remove("show"), opt.ms || UX.ms(msg) + (opt.action ? 2500 : 0));
  };

  // onboarding: three short screens, once
  async function tour() {
    if (!on("onboarding_tour")) return;
    try { if (localStorage.getItem("seen_tour")) return; } catch { return; }
    if (location.pathname.includes("my.html")) return;
    let steps = [["👋 ברוכים הבאים", "כאן מוצאים סרטים, מוזיקה וקבצים, ומבקשים מה-AI עזרה."],
      ["🎬 סרטים ושירים", "לוחצים על כותר או שיר, והוא נשלח אליכם לצ'אט עם הבוט."],
      ["⚙️ הכל מתאים לכם", "בכפתור ההגדרות למעלה: גודל טקסט, ערכת נושא ומה מופיע במסך."]];
    if (on("adv_adapt_onboarding_gen")) {                 // wave 9: the steps come from what is really on
      try {
        const hd = {}; if (tg && tg.initData) hd["X-Init-Data"] = tg.initData; else { const t = localStorage.getItem("hub_token"); if (t) hd.Authorization = "Bearer " + t; }
        const base = ((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "");
        const r = await fetch(base + "/api/ui/onboarding?surface=" + ((window.Features && Features.surface) || "mini"), { headers: hd });
        if (r.ok) { const d = await r.json(); if (d.steps && d.steps.length) steps = d.steps.map((x) => [x.title, x.text || ""]); }
      } catch {}
    }
    let i = 0;
    const wrap = document.createElement("div"); wrap.className = "ux-tour"; wrap.setAttribute("role", "dialog"); wrap.setAttribute("aria-modal", "true"); wrap.setAttribute("aria-label", "סיור קצר");
    const card = document.createElement("div"); wrap.append(card);
    const done = () => { try { localStorage.setItem("seen_tour", "1"); } catch {} wrap.remove(); };
    const draw = () => {
      card.innerHTML = "";
      const h2 = document.createElement("h2"); h2.textContent = steps[i][0]; h2.style.margin = "0 0 8px";
      const p = document.createElement("p"); p.textContent = steps[i][1]; p.style.margin = "0";
      const dots = document.createElement("div"); dots.className = "ux-dots"; steps.forEach((_, j) => { const d = document.createElement("i"); if (j === i) d.className = "on"; dots.append(d); });
      const next = document.createElement("button"); next.textContent = i < steps.length - 1 ? "הבא" : "בואו נתחיל";
      next.style.cssText = "width:100%;min-height:48px;border:0;border-radius:12px;font:inherit;font-weight:800;background:var(--primary);color:var(--primary-ink)";
      next.onclick = () => { if (i < steps.length - 1) { i++; draw(); } else done(); };
      const skip = document.createElement("button"); skip.textContent = "דלג"; skip.style.cssText = "margin-top:6px;min-height:44px;background:none;border:0;color:var(--muted);font:inherit";
      skip.onclick = done;
      card.append(h2, p, dots, next, skip); next.focus();
    };
    draw(); document.body.append(wrap);
  }

  // errors nobody caught: a friendly line instead of silence
  addEventListener("unhandledrejection", (e) => { if (on("friendly_errors") && e.reason && e.reason.message) UX.toast(UX.friendly(e.reason)); });

  /* the tab bar hides while scrolling down (scroll_hide_tabbar) */
  let lastY = 0;
  addEventListener("scroll", () => {
    const bar = document.querySelector("nav#tabs, nav.tabs, .tabs[role=tablist]");
    if (!bar) return;
    if (!on("scroll_hide_tabbar")) { bar.style.transform = ""; return; }
    const y = scrollTopOf();
    bar.style.transition = "transform .2s";
    bar.style.transform = y > lastY + 8 && y > 120 ? "translateY(110%)" : y < lastY - 8 || y < 60 ? "" : bar.style.transform;
    lastY = y;
  }, { passive: true, capture: true });

  /* status chip (catalog updating) and the Shabbat line, from the manifest's extras */
  let chip = null, shab = false;
  function extras(m) {
    const ex = (m && m.extras) || {};
    const want = on("status_chip") && ex.catalog_updating;
    if (want && !chip) {
      chip = document.createElement("div"); chip.setAttribute("role", "status");
      chip.style.cssText = "position:fixed;top:calc(8px + env(safe-area-inset-top,0px));left:50%;transform:translateX(-50%);z-index:85;" +
        "background:var(--surface);color:var(--text);border:1px solid var(--line-2);border-radius:99px;padding:4px 12px;font-size:13px;font-weight:700;box-shadow:0 4px 14px rgba(0,0,0,.25)";
      chip.textContent = "🔄 הקטלוג מתעדכן עכשיו"; document.body.append(chip);
    } else if (!want && chip) { chip.remove(); chip = null; }
    if (on("shabbat_mode") && ex.shabbat && !shab) {
      shab = true;
      try { if (sessionStorage.getItem("shab_seen")) return; sessionStorage.setItem("shab_seen", "1"); } catch {}
      UX.toast("🕯️ שבת שלום. הכל עובד, אבל ייתכן שתשובות של המנהל יתעכבו עד מוצאי שבת.", { ms: 6000 });
    }
    banner(ex.announce);
    brand(ex.branding);
  }

  /* announcement_banner: a line at the top of every page, until the user closes it (per message) */
  let bannerEl = null;
  function banner(a) {
    let closed = "";
    try { closed = localStorage.getItem("ux_banner_closed") || ""; } catch {}
    const want = on("announcement_banner") && a && a.text && String(a.id) !== closed;
    if (!want) { if (bannerEl) { bannerEl.remove(); bannerEl = null; } return; }
    if (bannerEl && bannerEl.dataset.id === String(a.id)) return;
    if (bannerEl) bannerEl.remove();
    bannerEl = document.createElement("div"); bannerEl.dataset.id = String(a.id); bannerEl.setAttribute("role", "status");
    bannerEl.style.cssText = "position:relative;z-index:31;display:flex;gap:8px;align-items:center;margin:calc(6px + env(safe-area-inset-top,0px)) 12px 6px;" +
      "padding:10px 12px;border-radius:14px;background:var(--primary-soft,rgba(80,140,255,.15));border:1px solid var(--primary,#5b8cff);color:var(--text);font-size:14px;font-weight:600";
    const t = document.createElement("span"); t.style.cssText = "flex:1;white-space:pre-wrap;overflow-wrap:anywhere"; t.textContent = "📢 " + a.text;
    const x = document.createElement("button"); x.type = "button"; x.textContent = "✕"; x.setAttribute("aria-label", "סגירת ההודעה");
    x.style.cssText = "flex:none;min-width:40px;min-height:40px;border:0;border-radius:10px;background:transparent;color:var(--muted);font:inherit;font-size:16px;cursor:pointer";
    x.onclick = () => { try { localStorage.setItem("ux_banner_closed", String(a.id)); } catch {} bannerEl.remove(); bannerEl = null; };
    bannerEl.append(t, x);
    document.body.prepend(bannerEl);
  }

  /* branding: the owner's main color (the user's own accent from design.js still wins) */
  let brandEl = null;
  function brand(b) {
    const c = on("branding") && b && /^#[0-9a-fA-F]{6}$/.test(b.color || "") ? b.color : "";
    if (!c) { if (brandEl) { brandEl.remove(); brandEl = null; } return; }
    const soft = "rgba(" + [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)).join(",") + ",.15)";
    if (!brandEl) { brandEl = document.createElement("style"); brandEl.id = "ux-brand"; }
    brandEl.textContent = `:root{--primary:${c};--primary-soft:${soft};--accent:${c}}:root[data-theme=light]{--primary:${c};--primary-soft:${soft};--accent:${c}}`;
    if (!brandEl.isConnected) document.head.append(brandEl);
  }

  /* feedback: a long press on the page title (quick_feedback_btn) */
  function feedbackHook() {
    const t = document.querySelector("header h1, .brand h1, .top h1, #title");
    if (!t || t.dataset.fb) return;
    t.dataset.fb = "1";
    let timer = null;
    t.addEventListener("pointerdown", () => { if (on("quick_feedback_btn")) timer = setTimeout(feedback, 700); });
    ["pointerup", "pointerleave", "pointercancel"].forEach((e) => t.addEventListener(e, () => clearTimeout(timer)));
  }
  function feedback() {
    UX.haptic();
    const scrim = Object.assign(document.createElement("div"), { className: "ux-scrim" });
    const sh = document.createElement("div"); sh.className = "ux-sheet"; sh.setAttribute("role", "dialog"); sh.setAttribute("aria-label", "משוב");
    const ttl = document.createElement("b"); ttl.textContent = "💬 משוב למנהל";
    const ta = document.createElement("textarea"); ta.rows = 4; ta.maxLength = 1000; ta.placeholder = "מה עובד, מה לא, מה חסר?"; ta.setAttribute("aria-label", "המשוב שלך");
    ta.style.cssText = "width:100%;border-radius:12px;border:1px solid var(--line-2);background:var(--bg);color:var(--text);padding:10px;font:inherit";
    const send = document.createElement("button"); send.textContent = "שליחה";
    send.style.cssText = "min-height:48px;border:0;border-radius:12px;font:inherit;font-weight:800;background:var(--primary);color:var(--primary-ink)";
    const close = () => { scrim.remove(); sh.remove(); };
    scrim.onclick = close;
    send.onclick = async () => {
      if (ta.value.trim().length < 2) return ta.focus();
      const hd = { "Content-Type": "application/json" };
      if (tg && tg.initData) hd["X-Init-Data"] = tg.initData; else { try { const tk = localStorage.getItem("hub_token"); if (tk) hd.Authorization = "Bearer " + tk; } catch {} }
      try {
        const r = await fetch(((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "") + "/api/feedback", { method: "POST", headers: hd, body: JSON.stringify({ message: ta.value }) });
        if (!r.ok) throw Object.assign(new Error((await r.json().catch(() => ({}))).detail || ""), { status: r.status });
        close(); UX.toast("🙏 תודה! המשוב נשלח למנהל");
      } catch (e) { UX.toast(UX.friendly(e)); }
    };
    sh.append(ttl, ta, send); document.body.append(scrim, sh); ta.focus();
  }

  /* changelog_in_app: after an update, one sheet with "מה חדש" (the newest part of CHANGELOG_HE.md). A first visit only
     remembers the version (a new user has nothing to compare to). */
  let wnDone = false;
  async function whatsNew() {
    if (wnDone || !(on("changelog_in_app") || on("release_notes_admin"))) return;
    wnDone = true;
    let d;
    try { const r = await fetch(((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "") + "/api/public/changelog"); if (!r.ok) return; d = await r.json(); } catch { return; }
    let seen = ""; try { seen = localStorage.getItem("ux_seen_ver") || ""; localStorage.setItem("ux_seen_ver", d.version); } catch { return; }
    if (!seen || seen === d.version || !d.lines.length) return;
    const scrim = Object.assign(document.createElement("div"), { className: "ux-scrim" });
    const sh = document.createElement("div"); sh.className = "ux-sheet"; sh.setAttribute("role", "dialog"); sh.setAttribute("aria-label", "מה חדש");
    sh.style.maxHeight = "78vh"; sh.style.overflow = "auto";
    const ttl = document.createElement("b"); ttl.style.fontSize = "18px"; ttl.textContent = `✨ מה חדש בגרסה ${d.label || d.version}`;
    const body = document.createElement("div"); body.style.cssText = "display:grid;gap:6px;font-size:14px;line-height:1.55";
    for (const ln of d.lines) {
      const p = document.createElement(ln.startsWith("### ") ? "b" : "div");
      const txt = ln.replace(/^#+\s*/, "").replace(/^- /, "• ");
      txt.split(/(\*\*[^*]+\*\*)/).forEach((part) => { if (/^\*\*.*\*\*$/.test(part)) { const s = document.createElement("strong"); s.textContent = part.slice(2, -2); p.append(s); } else p.append(document.createTextNode(part.replace(/`/g, ""))); });
      body.append(p);
    }
    const ok = document.createElement("button"); ok.textContent = "מעולה";
    ok.style.cssText = "min-height:48px;border:0;border-radius:12px;font:inherit;font-weight:800;background:var(--primary);color:var(--primary-ink)";
    const close = () => { scrim.remove(); sh.remove(); };
    ok.onclick = close; scrim.onclick = close;
    sh.append(ttl, body, ok); document.body.append(scrim, sh);
  }

  function start() {
    apply(); net(); enhance(document.body); restoreScroll(); feedbackHook();
    mo.observe(document.body, { childList: true, subtree: true });
    setTimeout(tour, 1200);
  }
  apply();
  if (document.body) start(); else addEventListener("DOMContentLoaded", start);
  if (window.Features) Features.subscribe((m) => { apply(); net(); if (document.body) { enhance(document.body); extras(m); feedbackHook(); whatsNew(); } });
})();
