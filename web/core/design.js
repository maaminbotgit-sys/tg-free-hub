/* Design (wave 6 B): the look of every page. Every piece is a switch (Features.on) and does nothing while it is off.
   Personal choices are kept on the phone (localStorage "ux_design") and apply to every page of the site.

   color_themes, auto_theme_schedule, amoled_black, card_radius_setting, motion_setting, page_transitions, branded_loader,
   icon_set_unify, hebrew_font, title_text_fit, tablet_layout, landscape_layout, bottom_nav_edit, tab_active_indicator,
   thumb_friendly, compact_mode, list_view_toggle, badge_color_system, role_ui_tint, theme_preview
   (blur_backdrop and poster_fallback_art live in movies.html; bot_message_style and bot_button_icons in the server)   */
(function () {
  "use strict";
  const on = (k) => !!(window.Features && Features.on(k));
  const root = document.documentElement;
  const KEY = "ux_design";
  const DEF = { accent: "default", autoTheme: false, amoled: false, radius: "normal", motion: "auto", compact: false, nav: {}, list: false };
  let D = load(), saved = null;
  function load() { try { return { ...DEF, ...JSON.parse(localStorage.getItem(KEY) || "{}") }; } catch { return { ...DEF }; } }
  function persist() { try { localStorage.setItem(KEY, JSON.stringify(D)); } catch {} }
  const PAGE = (location.pathname.split("/").pop() || "index.html").replace(/\.html$/, "") || "index";

  const ACCENTS = {   // [dark primary, dark ink, light primary]
    green: ["#3DDC84", "#04210F", "#167A43", "ירוק"], blue: ["#6AA8FF", "#04122B", "#1D5BC9", "כחול"],
    purple: ["#B794FF", "#1A0B33", "#6A3FCF", "סגול"], orange: ["#FFA45C", "#2A1300", "#A8510A", "כתום"],
    pink: ["#FF7AB6", "#2B0716", "#B02E69", "ורוד"], mono: ["#ECECEC", "#0B0B0B", "#1C1C1C", "שחור-לבן"],
  };
  const soft = (hex, a) => { const n = parseInt(hex.slice(1), 16); return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`; };

  const style = document.createElement("style"); style.id = "ux-design";
  function css() {
    const p = [];
    const A = on("color_themes") && ACCENTS[D.accent];
    if (A) p.push(`html:root{--primary:${A[0]};--primary-ink:${A[1]};--primary-soft:${soft(A[0], 0.14)};--accent:${A[0]}}`,
      `html:root[data-theme=light]{--primary:${A[2]};--primary-ink:#fff;--primary-soft:${soft(A[2], 0.1)};--accent:${A[2]}}`);
    if (on("card_radius_setting") && D.radius !== "normal") {
      const r = D.radius === "sharp" ? [3, 4, 6, 8] : [12, 18, 26, 30];
      p.push(`html:root{--r-sm:${r[0]}px;--r-md:${r[1]}px;--r-lg:${r[2]}px;--r-xl:${r[3]}px}`);
    }
    if (on("amoled_black") && D.amoled) p.push("html:root:not([data-theme=light]){--bg:#000;--surface:#0A0A0A;--raised:#121212;--bg-2:#000}" +
      "html:root:not([data-theme=light]) body{background:#000!important;background-image:none!important}");
    const reduce = on("motion_setting") && (D.motion === "reduce" || (D.motion === "auto" && matchMedia("(prefers-reduced-motion: reduce)").matches));
    if (reduce) p.push("*,*::before,*::after{animation-duration:.001ms!important;animation-iteration-count:1!important;transition-duration:.001ms!important;scroll-behavior:auto!important}");
    if (on("page_transitions") && !reduce) p.push("@view-transition{navigation:auto}::view-transition-old(root),::view-transition-new(root){animation-duration:.18s}" +
      "@keyframes uxPageIn{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}main,#view,#screen{animation:uxPageIn .22s cubic-bezier(.2,.8,.2,1)}");
    if (on("hebrew_font")) p.push('@font-face{font-family:"HebUI";src:url(fonts/opensans-he.woff) format("woff");font-weight:300 800;font-display:swap}' +
      'body,button,input,select,textarea{font-family:"HebUI",system-ui,-apple-system,"Segoe UI",Arial,sans-serif!important}');
    if (on("title_text_fit")) p.push(".card-title,.tr .tx b,.mini .tx b,.poster b,.item .name{white-space:normal!important;display:-webkit-box!important;" +
      "-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden!important;text-overflow:ellipsis;overflow-wrap:anywhere}");
    if (on("tablet_layout")) p.push("@media (min-width:1000px){" +
      "nav.tabs,#tabs{position:fixed!important;inset-block:0!important;inset-inline-start:0!important;inset-inline-end:auto!important;width:96px!important;height:auto!important;" +
      "display:grid!important;grid-template-columns:1fr!important;grid-auto-rows:76px;align-content:start;padding-top:calc(72px + env(safe-area-inset-top,0px))!important;" +
      "border-top:0!important;border-inline-end:1px solid var(--line)!important;bottom:0!important}" +
      "#app,body>main,body>header,main#view{padding-inline-start:96px!important}#app.has-mini{padding-bottom:calc(var(--mini-h,64px) + 24px)!important}" +
      ".mini{bottom:16px!important;inset-inline-start:112px!important}main#screen,main#view{max-width:1400px;margin-inline:auto}" +
      ".grid{grid-template-columns:repeat(auto-fill,minmax(150px,1fr))!important}.ux-ind{display:none!important}}");
    if (on("landscape_layout")) p.push("@media (orientation:landscape) and (max-height:520px){:root{--nav-h:48px!important}" +
      "nav.tabs,#tabs{height:48px!important}nav.tabs button,#tabs button{flex-direction:row!important;gap:6px!important;font-size:12px!important}" +
      "header.top,body>header{padding-block:4px!important}.player .art-wrap{max-height:42vh}.player .cover,.player .big{max-width:38vh!important}" +
      ".grid{grid-template-columns:repeat(auto-fill,minmax(120px,1fr))!important}.d-art{aspect-ratio:21/9!important}}");
    if (on("compact_mode") && D.compact) p.push("html:root{--s2:6px;--s3:9px;--s4:12px;--s5:18px;--s6:24px}.row{margin-bottom:16px!important}.card-title{margin-top:4px!important}");
    if (on("tab_active_indicator")) p.push(".ux-ind{position:absolute;top:0;height:3px;border-radius:0 0 3px 3px;background:var(--primary);pointer-events:none;" +
      "transition:transform .28s cubic-bezier(.2,.8,.2,1),width .28s cubic-bezier(.2,.8,.2,1);will-change:transform}");
    if (on("thumb_friendly")) p.push("body.ux-thumb header.top,body.ux-thumb>header{position:fixed!important;top:auto!important;inset-inline:0!important;" +
      "bottom:calc(var(--nav-h,62px) + env(safe-area-inset-bottom,0px))!important;z-index:29!important;border-top:1px solid var(--line);border-bottom:0!important;" +
      "background:var(--bg)!important;padding-top:6px!important}" +
      "body.ux-thumb #app,body.ux-thumb>main{padding-top:calc(8px + env(safe-area-inset-top,0px))!important;padding-bottom:calc(var(--nav-h,62px) + 76px + env(safe-area-inset-bottom,0px))!important}" +
      "body.ux-thumb .mini{bottom:calc(var(--nav-h,62px) + 70px + env(safe-area-inset-bottom,0px))!important}" +
      "body.ux-thumb.ux-nonav header.top,body.ux-thumb.ux-nonav>header{bottom:env(safe-area-inset-bottom,0px)!important}");
    if (on("list_view_toggle") && D.list) p.push("html.ux-list .grid{grid-template-columns:1fr!important;gap:8px!important}" +
      "html.ux-list .grid .card{display:grid!important;grid-template-columns:64px 1fr;grid-template-rows:auto auto;column-gap:12px;align-items:center;text-align:start}" +
      "html.ux-list .grid .card .poster{grid-row:1/3;width:64px}html.ux-list .grid .card .poster .tag,html.ux-list .grid .card .poster .ov{display:none}" +
      "html.ux-list .grid .card .card-title{margin:0!important;align-self:end;font-size:var(--t16)}html.ux-list .grid .card .card-meta{align-self:start}");
    if (on("list_view_toggle")) p.push(".ux-lv{display:flex;justify-content:flex-end;gap:4px;padding:0 var(--s4,16px) 8px}.ux-lv button{min-height:36px;min-width:44px;border-radius:10px;" +
      "border:1px solid var(--line-2);background:var(--surface);color:var(--muted);font:inherit;font-size:13px;font-weight:700}.ux-lv button[aria-pressed=true]{color:var(--primary);border-color:var(--primary)}");
    if (on("badge_color_system")) p.push(".tag[data-k=q]{background:#1F6FEB!important;color:#fff!important}.tag[data-k=uhd]{background:#8957E5!important;color:#fff!important}" +
      ".tag[data-k=new]{background:#E5484D!important;color:#fff!important}.tag[data-k=lang]{background:#D97706!important;color:#fff!important}" +
      ".tag[data-k=type]{background:rgba(8,10,14,.78)!important;color:#7DD3FC!important}");
    if (on("role_ui_tint") && window.Features && Features.manifest && (Features.manifest.extras || {}).role === "admin")
      p.push("body::before{content:'';position:fixed;inset-inline:0;top:0;height:3px;z-index:200;background:linear-gradient(90deg,#F59E0B,#EF4444);pointer-events:none}");
    if (on("icon_set_unify")) p.push("svg.ux-ic{width:1.05em;height:1.05em;vertical-align:-.15em;margin-inline-end:.3em;stroke:currentColor;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round;flex:none}");
    style.textContent = p.join("\n");
    if (!style.isConnected) (document.head || root).append(style);
  }

  /* auto_theme_schedule: dark from 19:00 to 07:00, light in the day (the user's own theme choice wins when this is off) */
  function themeNow() {
    if (!on("auto_theme_schedule") || !D.autoTheme) return;
    const hr = new Date().getHours();
    root.dataset.theme = hr >= 19 || hr < 7 ? "dark" : "light";
  }

  /* bottom_nav_edit: the user picks which tabs stay in the bar (at least two) */
  function tabsEl() { return document.querySelector("nav.tabs, #tabs"); }
  function tabList() { const t = tabsEl(); return t ? [...t.querySelectorAll("button[data-tab]")].filter((b) => !b.id || b.id !== "adminTab" || !b.classList.contains("hidden")) : []; }
  function navApply() {
    const t = tabsEl(); if (!t) return;
    const hide = on("bottom_nav_edit") ? (D.nav[PAGE] || []) : [];
    let vis = 0;
    for (const b of t.querySelectorAll("button[data-tab]")) { const off = hide.includes(b.dataset.tab); b.style.display = off ? "none" : ""; if (!off && !b.classList.contains("hidden")) vis++; }
    if (getComputedStyle(t).display === "grid") t.style.gridTemplateColumns = hide.length ? `repeat(${Math.max(vis, 1)},1fr)` : "";
    indicator();
  }

  /* tab_active_indicator: a small bar that slides to the active tab */
  let ind = null;
  function indicator() {
    const t = tabsEl();
    if (!on("tab_active_indicator") || !t) { if (ind) { ind.remove(); ind = null; } return; }
    if (getComputedStyle(t).position === "static") t.style.position = "relative";
    if (!ind || !ind.isConnected) { ind = document.createElement("span"); ind.className = "ux-ind"; ind.setAttribute("aria-hidden", "true"); t.append(ind); }
    const a = t.querySelector("button[aria-selected=true]");
    if (!a || a.offsetParent === null) { ind.style.width = "0"; return; }
    const w = Math.min(36, a.offsetWidth * 0.5);
    ind.style.width = w + "px";
    ind.style.left = "0";
    ind.style.transform = `translateX(${a.offsetLeft + (a.offsetWidth - w) / 2}px)`;
  }

  /* icon_set_unify: the emoji at the start of buttons become one consistent line-icon set */
  const P = {
    link: '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
    share: '<path d="M4 12v7a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7"/><path d="m16 6-4-4-4 4"/><path d="M12 2v13"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>', down: '<path d="M12 3v12"/><path d="m7 10 5 5 5-5"/><path d="M5 21h14"/>',
    film: '<rect x="2" y="3" width="20" height="18" rx="2"/><path d="M7 3v18M17 3v18M2 8h5M2 16h5M17 8h5M17 16h5"/>',
    music: '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    heart: '<path d="M19 14c1.5-1.5 3-3.3 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7Z"/>',
    bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.9 1.9 0 0 0 3.4 0"/>',
    trash: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/>', edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>', gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1A1.7 1.7 0 0 0 9 19.4a1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1A1.7 1.7 0 0 0 4.6 9a1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z"/>',
    list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>', chat: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
    chart: '<path d="M3 3v18h18"/><path d="M7 15v3M12 10v8M17 6v12"/>', send: '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
    check: '<path d="M20 6 9 17l-5-5"/>', x: '<path d="M18 6 6 18M6 6l12 12"/>', play: '<path d="m6 3 14 9-14 9z"/>', star: '<path d="m12 2 3.1 6.3 6.9 1-5 4.9 1.2 6.8L12 17.8 5.8 21l1.2-6.8-5-4.9 6.9-1z"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>', save: '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><path d="M17 21v-8H7v8M7 3v5h8"/>',
    folder: '<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.7-.9l-.8-1.2A2 2 0 0 0 7.9 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
    lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>', info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/>',
    home: '<path d="M3 10 12 3l9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z"/>', gift: '<path d="M20 12v9H4v-9M2 7h20v5H2zM12 22V7"/><path d="M12 7H7.5a2.5 2.5 0 0 1 0-5C11 2 12 7 12 7zM12 7h4.5a2.5 2.5 0 0 0 0-5C13 2 12 7 12 7z"/>',
  };
  const EMO = { "🔗": "link", "📤": "share", "↗️": "share", "🔄": "refresh", "🔁": "refresh", "⬇️": "down", "📥": "down", "🎬": "film", "🍿": "film", "🎵": "music", "🎧": "music",
    "❤️": "heart", "🤍": "heart", "🔔": "bell", "🗑": "trash", "🗑️": "trash", "✏️": "edit", "🔎": "search", "🔍": "search", "⚙️": "gear", "🛠": "gear", "📋": "list", "📜": "list",
    "💬": "chat", "📊": "chart", "📈": "chart", "✅": "check", "✓": "check", "❌": "x", "✕": "x", "▶️": "play", "⭐": "star", "👤": "user", "💾": "save", "📂": "folder",
    "🔒": "lock", "ℹ️": "info", "🏠": "home", "🎁": "gift" };
  const EMO_RX = new RegExp("^\\s*(" + Object.keys(EMO).map((e) => e.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")\\s*");
  function unifyIcons(node) {
    if (!on("icon_set_unify") || !node || !node.querySelectorAll) return;
    for (const b of node.querySelectorAll("button, a.btn, .chip, .mitem b, .act")) {
      if (b.dataset.uxi) continue;
      const tn = [...b.childNodes].find((n) => n.nodeType === 3 && n.nodeValue.trim());
      if (!tn || b.querySelector("svg")) continue;
      const m = tn.nodeValue.match(EMO_RX);
      if (!m) continue;
      b.dataset.uxi = "1";
      tn.nodeValue = tn.nodeValue.slice(m[0].length);
      const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", "ux-ic"); s.setAttribute("aria-hidden", "true"); s.innerHTML = P[EMO[m[1]]];
      b.insertBefore(s, tn);
    }
  }

  /* title_text_fit: the full name on a long press / hover when it is cut */
  function fitTitles(node) {
    if (!on("title_text_fit") || !node || !node.querySelectorAll) return;
    for (const el of node.querySelectorAll(".card-title, .tr .tx b, .mini .tx b, .poster b, .item .name")) if (!el.title) el.title = el.textContent.trim();
  }

  /* badge_color_system: one color per kind of tag (quality, 4K, new, language, type) */
  function badges(node) {
    if (!on("badge_color_system") || !node || !node.querySelectorAll) return;
    for (const t of node.querySelectorAll(".tag:not([data-k])")) {
      const s = t.textContent.trim();
      t.dataset.k = /4K|2160/i.test(s) ? "uhd" : /\d{3,4}p|HD/i.test(s) ? "q" : s === "חדש" ? "new" : /מדובב|מתורגם|כתוביות/.test(s) ? "lang" : s === "סדרה" ? "type" : "x";
    }
  }

  /* list_view_toggle (movies): grid or list with a small picture, remembered */
  function listToggle(node) {
    if (!on("list_view_toggle") || PAGE !== "movies" || !node || !node.querySelectorAll) return;
    root.classList.toggle("ux-list", !!D.list);
    for (const g of node.querySelectorAll(".grid")) {
      if (g.previousElementSibling && g.previousElementSibling.classList.contains("ux-lv")) continue;
      if (g.children.length < 2) continue;
      const mk = (val, label, aria) => { const b = document.createElement("button"); b.textContent = label; b.setAttribute("aria-label", aria); b.setAttribute("aria-pressed", String(!!D.list === val));
        b.onclick = () => { D.list = val; persist(); css(); root.classList.toggle("ux-list", val); document.querySelectorAll(".ux-lv button").forEach((x, i) => x.setAttribute("aria-pressed", String((i % 2 === 1) === val))); }; return b; };
      const bar = document.createElement("div"); bar.className = "ux-lv"; bar.setAttribute("role", "group"); bar.setAttribute("aria-label", "תצוגה");
      bar.append(mk(false, "▦", "תצוגת רשת"), mk(true, "☰", "תצוגת רשימה"));
      g.before(bar);
    }
  }

  /* branded_loader: the first open shows the logo until the page is ready */
  function loader() {
    if (!on("branded_loader") || sessionStorage.getItem("ux_loaded_" + PAGE)) return;
    try { sessionStorage.setItem("ux_loaded_" + PAGE, "1"); } catch {}
    const ov = document.createElement("div");
    ov.setAttribute("aria-hidden", "true");
    ov.style.cssText = "position:fixed;inset:0;z-index:300;display:grid;place-items:center;background:var(--bg,#0D0F14);transition:opacity .25s";
    ov.innerHTML = '<svg viewBox="0 0 64 64" width="72" height="72"><style>@keyframes uxb{0%,100%{transform:scale(1);opacity:.85}50%{transform:scale(1.08);opacity:1}}' +
      '.uxb{transform-origin:32px 32px;animation:uxb 1s ease-in-out infinite}</style><g class="uxb"><rect x="6" y="6" width="52" height="52" rx="16" fill="var(--primary,#5CCBB8)"/>' +
      '<path d="M26 20v24l18-12z" fill="var(--primary-ink,#06201B)"/></g></svg>';
    root.append(ov);
    const done = () => { ov.style.opacity = "0"; setTimeout(() => ov.remove(), 260); };
    addEventListener("load", () => setTimeout(done, 150), { once: true });
    setTimeout(done, 1600);
  }

  function apply() {
    css(); themeNow(); navApply();
    if (document.body) document.body.classList.toggle("ux-thumb", on("thumb_friendly") && !!D.thumb);
    if (document.body) document.body.classList.toggle("ux-nonav", !tabsEl() || tabsEl().classList.contains("hidden"));
    root.classList.toggle("ux-list", on("list_view_toggle") && !!D.list);
  }
  function scan(node) { unifyIcons(node); fitTitles(node); badges(node); listToggle(node); }

  /* ------------------------------------------------------------------ the rows in "תצוגה ונגישות" */
  function set(k, v) {
    if (on("theme_preview") && ["accent", "radius", "amoled", "compact"].includes(k)) {
      if (!saved) saved = { ...D };
      D[k] = v; apply(); previewBar(); return;
    }
    D[k] = v; persist(); apply();
  }
  let bar = null;
  function previewBar() {
    if (bar) return;
    bar = document.createElement("div");
    bar.setAttribute("role", "status");
    bar.style.cssText = "position:fixed;inset-inline:12px;top:calc(10px + env(safe-area-inset-top,0px));z-index:120;display:flex;gap:8px;align-items:center;" +
      "background:var(--surface);color:var(--text);border:1px solid var(--primary);border-radius:14px;padding:8px 10px;box-shadow:0 10px 30px rgba(0,0,0,.35);max-width:560px;margin-inline:auto";
    const t = document.createElement("b"); t.textContent = "👀 תצוגה מקדימה"; t.style.flex = "1";
    const mk = (label, primary, fn) => { const b = document.createElement("button"); b.textContent = label; b.onclick = fn;
      b.style.cssText = `min-height:40px;padding:0 14px;border-radius:10px;border:1px solid var(--line-2);font:inherit;font-weight:800;${primary ? "background:var(--primary);color:var(--primary-ink);border-color:var(--primary)" : "background:var(--raised);color:var(--text)"}`; return b; };
    bar.append(t, mk("ביטול", false, () => { D = saved || D; saved = null; apply(); close(); }), mk("שמירה", true, () => { saved = null; persist(); close(); }));
    const close = () => { bar.remove(); bar = null; document.dispatchEvent(new Event("ux-design-change")); };
    document.body.append(bar);
  }

  const Design = {
    prefs: () => ({ ...D }),
    rows(rowEl, seg, h, render) {
      const out = [];
      const s = (k, v) => { set(k, v); render && render(); };
      if (on("color_themes")) out.push(rowEl("accent", "צבע", seg([["default", "רגיל"], ...Object.entries(ACCENTS).map(([k, a]) => [k, a[3]])], D.accent, (v) => s("accent", v), "צבע")));
      if (on("auto_theme_schedule")) out.push(rowEl("autoTheme", "כהה בערב, בהיר ביום", seg([[false, "כבוי"], [true, "פעיל"]], !!D.autoTheme, (v) => { set("autoTheme", v); if (!v) location.reload(); render && render(); }, "מעבר אוטומטי")));
      if (on("amoled_black")) out.push(rowEl("amoled", "שחור אמיתי (חוסך סוללה)", seg([[false, "כבוי"], [true, "פעיל"]], !!D.amoled, (v) => s("amoled", v), "שחור אמיתי")));
      if (on("card_radius_setting")) out.push(rowEl("radius", "פינות", seg([["sharp", "חדות"], ["normal", "עגולות"], ["round", "עגולות מאוד"]], D.radius, (v) => s("radius", v), "פינות")));
      if (on("motion_setting")) out.push(rowEl("motion", "תנועה ואנימציות", seg([["auto", "לפי המכשיר"], ["full", "רגיל"], ["reduce", "מופחת"]], D.motion, (v) => s("motion", v), "תנועה")));
      if (on("compact_mode")) out.push(rowEl("compact", "מצב קומפקטי", seg([[false, "כבוי"], [true, "פעיל"]], !!D.compact, (v) => s("compact", v), "קומפקטי")));
      if (on("thumb_friendly")) out.push(rowEl("thumb", "פעולות בתחתית המסך", seg([[false, "כבוי"], [true, "פעיל"]], !!D.thumb, (v) => s("thumb", v), "פעולות בתחתית")));
      if (on("list_view_toggle") && PAGE === "movies") out.push(rowEl("list", "סרטים כרשימה", seg([[false, "רשת"], [true, "רשימה"]], !!D.list, (v) => s("list", v), "תצוגה")));
      const tabs = on("bottom_nav_edit") ? tabList() : [];
      if (tabs.length > 2) {
        const hide = D.nav[PAGE] || [];
        out.push(rowEl("nav", "לשוניות בסרגל", h("div", { class: "ux-seg", role: "group", "aria-label": "לשוניות" }, tabs.map((b) => {
          const id = b.dataset.tab, label = (b.textContent || id).trim() || id, shown = !hide.includes(id);
          return h("button", { "aria-pressed": String(shown), onclick: () => {
            const cur = new Set(D.nav[PAGE] || []);
            if (shown) { if (tabs.length - cur.size <= 2) { (window.UX && UX.toast ? UX.toast("צריך לפחות שתי לשוניות") : alert("צריך לפחות שתי לשוניות")); return; } cur.add(id); } else cur.delete(id);
            D.nav = { ...D.nav, [PAGE]: [...cur] }; persist(); apply(); render && render();
          } }, label);
        }))));
      }
      return out;
    },
    apply, scan,
  };
  window.Design = Design;

  apply();
  loader();
  const mo = new MutationObserver((ms) => { for (const m of ms) for (const n of m.addedNodes) if (n.nodeType === 1) scan(n); });
  function start() {
    apply(); scan(document.body);
    mo.observe(document.body, { childList: true, subtree: true });
    const t = tabsEl();
    if (t) new MutationObserver(() => indicator()).observe(t, { attributes: true, subtree: true, attributeFilter: ["aria-selected", "class"] });
    addEventListener("resize", indicator);
    setInterval(themeNow, 60000);
  }
  if (document.body) start(); else addEventListener("DOMContentLoaded", start);
  if (window.Features) Features.subscribe(() => { apply(); if (document.body) scan(document.body); });
})();
