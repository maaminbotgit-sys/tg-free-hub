/* 2.33.0: the movies player (section 11). Watching without downloading: the file is read from Telegram in parts.
     Player.open({ api, toast, sid, fon })   -> a full-screen player for one file (movie or episode)
     Player.renameButton({ api, toast, it, admin }) -> "✏️ שינוי שם" (admins, at once) / "🚩 לא תואם" (users, to review)
   Inside: top bar (back, title, audio, subtitles, ⋮), a row of shortcuts the viewer picks, the bottom bar (lock, -10,
   play, +10 / next episode, aspect, picture in picture) and the ⋮ grid (speed, rotate, loop, A-B, sleep timer, mute,
   screenshot, mirror, flip, night, bookmarks, subtitles: open file / search / style / delay, open in MX / VLC).
   Gestures: double tap on a side = 10 seconds, swipe up/down on the right = volume, on the left = brightness, sideways
   = seek. Subtitles are drawn over the picture (never burned in) and can be moved in time and restyled.
   What the browser can't play (AC3 / DTS sound, HEVC) is known ahead from the server's format check, and MX Player is
   offered instead of a silent or black movie. */
(function () {
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "class") el.className = v;
      else if (k === "style") el.style.cssText = v;
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const c of kids.flat(Infinity)) if (c != null && c !== false) el.append(c.nodeType ? c : String(c));
    return el;
  }
  const P = {
    back: '<path d="m9 18 6-6-6-6"/>', play: '<path d="M7 4v16l13-8Z" fill="currentColor"/>',
    pause: '<path d="M7 4h3v16H7zM14 4h3v16h-3z" fill="currentColor"/>', more: '<circle cx="12" cy="5" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="12" cy="19" r="1.6"/>',
    cc: '<rect x="3" y="5" width="18" height="14" rx="3"/><path d="M10 10.5a2 2 0 1 0 0 3M17 10.5a2 2 0 1 0 0 3"/>',
    audio: '<path d="M11 5 6 9H3v6h3l5 4V5Z"/><path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13"/>',
    lock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    unlock: '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 7.5-2"/>',
    rw: '<path d="M11 17 6 12l5-5M18 17l-5-5 5-5"/>', ff: '<path d="m13 17 5-5-5-5M6 17l5-5-5-5"/>',
    next: '<path d="M5 4v16l11-8Z" fill="currentColor"/><path d="M19 4v16"/>', aspect: '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 10v-1h2M17 14v1h-2"/>',
    pip: '<rect x="3" y="5" width="18" height="14" rx="2"/><rect x="12" y="12" width="7" height="5" rx="1" fill="currentColor"/>',
    speed: '<path d="M12 14 16 9"/><path d="M4 18a9 9 0 1 1 16 0"/>', rotate: '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
    loop: '<path d="M17 2l4 4-4 4"/><path d="M3 11V9a3 3 0 0 1 3-3h15M7 22l-4-4 4-4"/><path d="M21 13v2a3 3 0 0 1-3 3H3"/>',
    ab: '<path d="M4 18 8 6l4 12M5.5 14h5M15 6h3.5a3 3 0 0 1 0 6H15zm0 6h4a3 3 0 0 1 0 6h-4z"/>',
    moon: '<path d="M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10Z"/>', mute: '<path d="M11 5 6 9H3v6h3l5 4V5Z"/><path d="m22 9-6 6M16 9l6 6"/>',
    cam: '<path d="M4 7h3l2-3h6l2 3h3v13H4z"/><circle cx="12" cy="13" r="4"/>', mirror: '<path d="M12 3v18M8 7 3 12l5 5V7ZM16 7l5 5-5 5V7Z"/>',
    flip: '<path d="M3 12h18M7 8l5-5 5 5H7ZM7 16l5 5 5-5H7Z"/>', night: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2"/>',
    mark: '<path d="M6 3h12v18l-6-4-6 4Z"/>', timer: '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2M9 2h6"/>',
    ext: '<path d="M14 3h7v7M21 3l-9 9M19 14v6H4V5h6"/>', star: '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9Z"/>',
    plus: '<path d="M12 5v14M5 12h14"/>', x: '<path d="M18 6 6 18M6 6l12 12"/>', file: '<path d="M14 3H6v18h12V7Z"/><path d="M14 3v4h4"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>', edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    flag: '<path d="M5 21V4h11l-1.5 4L16 12H5"/>', grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  };
  const icon = (n) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true"); s.setAttribute("class", "plx-i");
    s.innerHTML = P[n] || ""; return s; };
  const store = { get(k, d) { try { const v = localStorage.getItem("plx:" + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem("plx:" + k, JSON.stringify(v)); } catch { /* storage off: in memory only */ } } };
  const tc = (s) => { s = Math.max(0, Math.floor(s || 0)); const hh = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
    return (hh ? hh + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); };
  const ANDROID = /Android/i.test(navigator.userAgent);
  /* 2.35.0 apk_native_player: in the bot's Android app, the full player (ExoPlayer + FFmpeg) is one tap away */
  const CAPX = window.Capacitor;
  const NATIVE = () => !!(CAPX && CAPX.isNativePlatform && CAPX.isNativePlatform() && CAPX.Plugins && CAPX.Plugins.HubPlayer
    && window.Features && Features.on && Features.on("apk_native_player"));
  const REDUCE = matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ---------------------------------------------------------------- subtitles: parse, draw, shift */
  function parseCues(text) {
    const t = String(text || "").replace(/\r\n?/g, "\n").replace(/^WEBVTT[^\n]*\n/, "");
    const out = [], rx = /(\d{1,2}:)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d{1,2}:)?(\d{1,2}):(\d{2})[.,](\d{1,3})[^\n]*\n([\s\S]*?)(?=\n\s*\n|$)/g;
    const sec = (a, b, c, d) => (a ? parseInt(a) : 0) * 3600 + parseInt(b) * 60 + parseInt(c) + parseInt(d.padEnd(3, "0")) / 1000;
    let m;
    while ((m = rx.exec(t))) out.push({ a: sec(m[1], m[2], m[3], m[4]), b: sec(m[5], m[6], m[7], m[8]),
      text: m[9].replace(/<[^>]+>/g, "").replace(/\{[^}]*\}/g, "").trim() });
    return out;
  }

  let styled = false;
  function css() {
    if (styled) return; styled = true;
    const st = document.createElement("style");
    st.textContent = `
.plx{position:fixed;inset:0;z-index:1000;background:#000;color:#fff;display:flex;flex-direction:column;user-select:none;-webkit-user-select:none;touch-action:none;font:inherit}
.plx-i{width:24px;height:24px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.plx video{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:#000;transition:filter .2s}
.plx.fit-cover video{object-fit:cover}.plx.fit-fill video{object-fit:fill}
.plx.mirror video{transform:scaleX(-1)}.plx.flipv video{transform:scaleY(-1)}.plx.mirror.flipv video{transform:scale(-1,-1)}
.plx-ui{position:absolute;inset:0;display:flex;flex-direction:column;justify-content:space-between;transition:opacity .2s;background:linear-gradient(rgba(0,0,0,.55),transparent 22%,transparent 70%,rgba(0,0,0,.7))}
.plx.hide-ui .plx-ui{opacity:0;pointer-events:none}
.plx-bar{display:flex;align-items:center;gap:4px;padding:calc(6px + env(safe-area-inset-top,0px)) 8px 6px}
.plx-bar h2{flex:1;min-width:0;margin:0 4px;font-size:16px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.plx-b{width:44px;height:44px;flex:none;display:grid;place-items:center;border:0;border-radius:50%;background:transparent;color:#fff;cursor:pointer}
.plx-b:active{background:rgba(255,255,255,.16)}.plx-b:focus-visible,.plx-chip:focus-visible,.plx-tile:focus-visible{outline:2px solid var(--primary,#F2B54A);outline-offset:2px}
.plx-b[aria-pressed=true]{color:var(--primary,#F2B54A)}
.plx-b.big{width:64px;height:64px;background:rgba(255,255,255,.14)}.plx-b.big .plx-i{width:32px;height:32px}
.plx-short{display:flex;gap:6px;padding:0 8px;overflow-x:auto;scrollbar-width:none}.plx-short::-webkit-scrollbar{display:none}
.plx-chip{flex:none;display:inline-flex;align-items:center;gap:6px;min-height:36px;padding:0 12px;border-radius:999px;border:1px solid rgba(255,255,255,.22);background:rgba(0,0,0,.35);color:#fff;font:inherit;font-size:14px;cursor:pointer}
.plx-chip .plx-i{width:18px;height:18px}
.plx-bottom{padding:0 8px calc(8px + env(safe-area-inset-bottom,0px))}
.plx-time{display:flex;align-items:center;gap:10px;direction:ltr;font-size:13px;font-variant-numeric:tabular-nums}
.plx-time input{flex:1;accent-color:var(--primary,#F2B54A);height:28px}
.plx-ctl{display:flex;align-items:center;justify-content:space-between;gap:4px;direction:ltr}
.plx-ctl .mid{display:flex;align-items:center;gap:10px}
.plx-subs{position:absolute;inset-inline:5%;bottom:14%;text-align:center;pointer-events:none;transition:bottom .2s}
.plx:not(.hide-ui) .plx-subs{bottom:26%}
.plx-subs span{display:inline;padding:2px 8px;border-radius:6px;line-height:1.5;white-space:pre-line;box-decoration-break:clone;-webkit-box-decoration-break:clone}
.plx-toast{position:absolute;top:40%;left:50%;transform:translate(-50%,-50%);padding:10px 16px;border-radius:12px;background:rgba(0,0,0,.7);font-size:16px;font-weight:700;pointer-events:none;opacity:0;transition:opacity .2s;direction:ltr}
.plx-toast.on{opacity:1}
.plx-lockbtn{position:absolute;top:calc(12px + env(safe-area-inset-top,0px));inset-inline-start:12px;display:none}
.plx.locked .plx-ui{display:none}.plx.locked .plx-lockbtn{display:grid;background:rgba(0,0,0,.45)}
.plx-banner{position:absolute;inset-inline:12px;top:calc(112px + env(safe-area-inset-top,0px));display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:12px 14px;border-radius:14px;background:rgba(20,22,28,.92);border:1px solid rgba(255,255,255,.14);font-size:14px;line-height:1.5}
.plx-banner b{display:block;font-size:15px}.plx-banner .t{flex:1 1 220px;min-width:0}
.plx-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:44px;padding:0 14px;border-radius:12px;border:0;font:inherit;font-weight:700;background:var(--primary,#F2B54A);color:var(--primary-ink,#1B1306);cursor:pointer;text-decoration:none}
.plx-btn.ghost{background:rgba(255,255,255,.12);color:#fff}
.plx-sheet{position:absolute;inset-inline:0;bottom:0;max-height:78%;overflow:auto;padding:16px 16px calc(16px + env(safe-area-inset-bottom,0px));background:#15171D;border-radius:20px 20px 0 0;border-top:1px solid rgba(255,255,255,.12);overscroll-behavior:contain;animation:plx-up .28s cubic-bezier(.32,.72,0,1)}
@keyframes plx-up{from{transform:translateY(30px);opacity:0}}
@media (min-width:760px){.plx-sheet{inset-inline:auto;inset-inline-end:16px;bottom:16px;width:420px;border-radius:18px;border:1px solid rgba(255,255,255,.12)}}
.plx-sheet h3{margin:0 0 12px;font-size:17px;display:flex;align-items:center;gap:8px}.plx-sheet h3 span{flex:1}
.plx-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.plx-tile{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;min-height:72px;padding:8px 4px;border-radius:14px;border:1px solid rgba(255,255,255,.1);background:rgba(255,255,255,.05);color:#fff;font:inherit;font-size:12.5px;line-height:1.25;text-align:center;cursor:pointer}
.plx-tile[aria-pressed=true]{border-color:var(--primary,#F2B54A);color:var(--primary,#F2B54A);background:rgba(242,181,74,.1)}
.plx-tile .pin{font-size:11px;opacity:.7}
.plx-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:8px 0}
.plx-row label{flex:1 1 140px;color:#C9CED8;font-size:14px}
.plx-seg{display:flex;flex-wrap:wrap;gap:6px}
.plx-seg button{min-height:40px;min-width:48px;padding:0 10px;border-radius:10px;border:1px solid rgba(255,255,255,.16);background:transparent;color:#fff;font:inherit;font-size:14px;cursor:pointer;direction:ltr}
.plx-seg button[aria-pressed=true]{background:var(--primary,#F2B54A);color:var(--primary-ink,#1B1306);border-color:transparent;font-weight:700}
.plx-list{display:flex;flex-direction:column;gap:6px}
.plx-item{display:flex;align-items:center;gap:10px;min-height:52px;padding:8px 12px;border-radius:12px;background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.08);color:#fff;font:inherit;text-align:start;cursor:pointer;width:100%}
.plx-item .t{flex:1;min-width:0;font-size:14px;overflow-wrap:anywhere}.plx-item small{display:block;color:#9AA1AE;font-size:12px}
.plx-score{flex:none;font-size:12px;padding:2px 8px;border-radius:999px;background:rgba(65,196,143,.16);color:#6EE0AE;direction:ltr}
.plx-muted{color:#9AA1AE;font-size:14px;margin:6px 0}
.plx-sel{min-height:40px;padding:0 10px;border-radius:10px;border:1px solid rgba(255,255,255,.16);background:#1D2028;color:#fff;font:inherit}
.plx-spin{width:22px;height:22px;border-radius:50%;border:3px solid rgba(255,255,255,.25);border-top-color:#fff;animation:plx-r .8s linear infinite}
@keyframes plx-r{to{transform:rotate(360deg)}}
.plx-wait{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);pointer-events:none}
@media (prefers-reduced-motion:reduce){.plx-sheet{animation:none}.plx-ui,.plx video,.plx-toast{transition:none}}
.plx-ren{display:flex;flex-direction:column;gap:10px}
.plx-ren input{min-height:48px;padding:0 12px;border-radius:12px;border:1px solid var(--line-2,#444);background:var(--surface,#141922);color:var(--text,#fff);font:inherit}
dialog.plx-dlg{border:1px solid var(--line,#333);border-radius:18px;padding:18px;background:var(--surface,#141922);color:var(--text,#fff);width:min(440px,92vw)}
dialog.plx-dlg::backdrop{background:var(--scrim,rgba(0,0,0,.6))}
dialog.plx-dlg h3{margin:0 0 6px;font-size:18px}dialog.plx-dlg p{margin:0 0 10px;color:var(--muted,#aaa);font-size:14px}
.plx-dlg .acts{display:flex;gap:8px;justify-content:flex-end}
.plx-dlg .plx-btn.ghost{color:var(--text,#fff);background:transparent;border:1px solid var(--line-2,#444)}`;
    document.head.append(st);
  }

  /* ---------------------------------------------------------------- the shortcuts the viewer can pin */
  const ALL = {
    speed: ["speed", "מהירות"], aspect: ["aspect", "יחס תצוגה"], subs: ["cc", "כתוביות"], lock: ["lock", "נעילה"],
    rotate: ["rotate", "סיבוב"], pip: ["pip", "תמונה בתמונה"], loop: ["loop", "חזרה"], ab: ["ab", "A-B"],
    sleep: ["timer", "טיימר שינה"], mute: ["mute", "השתקה"], shot: ["cam", "צילום מסך"], mirror: ["mirror", "מראה"],
    flip: ["flip", "היפוך"], night: ["night", "מצב לילה"], marks: ["mark", "סימניות"], delay: ["cc", "השהיית כתוביות"],
    style: ["cc", "עיצוב כתוביות"], open: ["file", "קובץ כתוביות"], mx: ["ext", "פתח ב-MX"],
    hw: ["ext", "מקודד HW/SW"], sync: ["audio", "סנכרון שמע"], full: ["ext", "נגן מלא"],
  };
  const DEF_SHORT = ["speed", "subs", "aspect", "lock", "rotate"];

  async function open(o) {
    css();
    const { api, toast } = o;
    let w;
    try { w = await api("/api/movies/watch", { method: "POST", body: { source_id: o.sid } }); }
    catch (e) { (toast || alert)(e.message); return null; }
    const sid = o.sid;
    const st = { cues: [], delay: 0, fit: 0, speed: 1, ab: null, sleep: 0, sleepT: null, bright: 1, night: false,
      subStyle: store.get("subStyle", { size: 22, color: "#ffffff", bg: 0.55 }), short: store.get("short", DEF_SHORT) };
    const video = h("video", { playsinline: true, "webkit-playsinline": true, preload: "metadata" });
    video.src = w.url;
    const subsBox = h("div", { class: "plx-subs", "aria-live": "off" });
    const tst = h("div", { class: "plx-toast", role: "status" });
    const wait = h("div", { class: "plx-wait" }, h("div", { class: "plx-spin" }));
    const title = h("h2", { dir: "auto" }, w.title);
    const playBtn = h("button", { class: "plx-b big", "aria-label": "ניגון / השהיה" }, icon("pause"));
    const seek = h("input", { type: "range", min: "0", max: "1000", value: "0", "aria-label": "מיקום בסרט" });
    const tNow = h("span", {}, "0:00"), tAll = h("span", {}, "0:00");
    const shortRow = h("div", { class: "plx-short", role: "toolbar", "aria-label": "קיצורים" });
    const root = h("div", { class: "plx", role: "dialog", "aria-modal": "true", "aria-label": "נגן: " + w.title, tabindex: "-1" });
    let sheet = null, hideT = null;

    const flash = (t) => { tst.textContent = t; tst.classList.add("on"); clearTimeout(flash.t); flash.t = setTimeout(() => tst.classList.remove("on"), 900); };
    const showUi = () => { root.classList.remove("hide-ui"); clearTimeout(hideT); if (!video.paused && !sheet) hideT = setTimeout(() => root.classList.add("hide-ui"), 3200); };
    const toggleUi = () => { if (root.classList.contains("hide-ui")) showUi(); else { root.classList.add("hide-ui"); clearTimeout(hideT); } };
    const setFilter = () => { video.style.filter = `brightness(${st.bright})` + (st.night ? " sepia(.35) saturate(.8) brightness(.82)" : ""); };
    const by = (d) => { video.currentTime = Math.max(0, Math.min((video.duration || 1e9) - 0.5, video.currentTime + d)); flash((d > 0 ? "+" : "") + d + " שנ׳"); };

    /* ---------- the subtitles drawn over the picture */
    function drawSubs() {
      const t = video.currentTime - st.delay;
      const c = st.cues.find((x) => t >= x.a && t <= x.b);
      const s = st.subStyle;
      if (!c) { if (subsBox.firstChild) subsBox.replaceChildren(); return; }
      if (subsBox.dataset.k === String(c.a)) return;
      subsBox.dataset.k = String(c.a);
      subsBox.replaceChildren(h("span", { dir: "auto", style: `font-size:${s.size}px;color:${s.color};background:rgba(0,0,0,${s.bg});text-shadow:0 1px 3px #000` }, c.text));
    }
    function setCues(text, label) {
      st.cues = parseCues(text); subsBox.dataset.k = "";
      flash(st.cues.length ? "💬 " + (label || "כתוביות") : "הקובץ ריק");
    }

    /* ---------- the sheets */
    function closeSheet() { if (sheet) { sheet.remove(); sheet = null; } showUi(); }
    function openSheet(head, ...body) {
      closeSheet(); clearTimeout(hideT); root.classList.remove("hide-ui");
      sheet = h("div", { class: "plx-sheet", role: "dialog", "aria-label": head, onpointerdown: (e) => e.stopPropagation(), onclick: (e) => e.stopPropagation() },
        h("h3", {}, h("span", {}, head), h("button", { class: "plx-b", "aria-label": "סגירה", onclick: closeSheet }, icon("x"))), ...body);
      root.append(sheet);
      const f = sheet.querySelector("button:not(.plx-b), input, select"); f && f.focus({ preventScroll: true });
    }
    const seg = (vals, cur, fmt, pick) => h("div", { class: "plx-seg" }, vals.map((v) =>
      h("button", { "aria-pressed": String(v === cur), onclick: (e) => { [...e.currentTarget.parentNode.children].forEach((b) => b.setAttribute("aria-pressed", "false")); e.currentTarget.setAttribute("aria-pressed", "true"); pick(v); } }, fmt(v))));

    const act = {
      speed: () => openSheet("מהירות ניגון", seg([0.5, 0.75, 1, 1.25, 1.5, 1.75, 2, 2.5, 3], st.speed, (v) => v + "×", (v) => { st.speed = v; video.playbackRate = v; flash(v + "×"); })),
      aspect: () => { const F = [["", "התאמה"], ["fit-cover", "מילוי"], ["fit-fill", "מתיחה"]]; st.fit = (st.fit + 1) % F.length;
        root.classList.remove("fit-cover", "fit-fill"); if (F[st.fit][0]) root.classList.add(F[st.fit][0]); flash(F[st.fit][1]); },
      lock: () => { root.classList.add("locked"); closeSheet(); flash("🔒 נעול"); },
      rotate: async () => { try { const o2 = screen.orientation; const land = (o2.type || "").startsWith("landscape");
        if (!document.fullscreenElement) await root.requestFullscreen?.().catch(() => {}); await o2.lock(land ? "portrait" : "landscape"); }
        catch { flash("הסיבוב לא נתמך כאן"); } },
      pip: async () => { try { if (document.pictureInPictureElement) await document.exitPictureInPicture(); else await video.requestPictureInPicture(); }
        catch { flash("תמונה בתמונה לא נתמכת כאן"); } },
      loop: () => { video.loop = !video.loop; flash(video.loop ? "🔁 חזרה פועלת" : "חזרה כבויה"); paintShort(); },
      ab: () => { if (!st.ab) { st.ab = [video.currentTime, null]; flash("A נקבע"); }
        else if (st.ab[1] == null) { st.ab[1] = Math.max(st.ab[0] + 1, video.currentTime); flash("A-B פועל"); }
        else { st.ab = null; flash("A-B כבוי"); } paintShort(); },
      sleep: () => openSheet("טיימר שינה", seg([0, 15, 30, 45, 60, -1], st.sleep, (v) => v === 0 ? "כבוי" : v === -1 ? "סוף הפרק" : v + " דק׳", (v) => {
        st.sleep = v; clearTimeout(st.sleepT);
        if (v > 0) st.sleepT = setTimeout(() => { video.pause(); flash("😴 הטיימר עצר את הניגון"); }, v * 60000);
        flash(v ? "⏲ טיימר הופעל" : "טיימר כבוי"); paintShort(); })),
      mute: () => { video.muted = !video.muted; flash(video.muted ? "🔇 מושתק" : "🔊"); paintShort(); },
      shot: () => { try { const c = document.createElement("canvas"); c.width = video.videoWidth; c.height = video.videoHeight;
        c.getContext("2d").drawImage(video, 0, 0); c.toBlob((b) => { if (!b) return flash("לא הצלחתי לצלם");
          const a = h("a", { href: URL.createObjectURL(b), download: `${w.title}-${tc(video.currentTime).replace(/:/g, "-")}.png` }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 4000); flash("📸 נשמר"); }, "image/png"); }
        catch { flash("לא הצלחתי לצלם"); } },
      mirror: () => { root.classList.toggle("mirror"); paintShort(); }, flip: () => { root.classList.toggle("flipv"); paintShort(); },
      night: () => { st.night = !st.night; setFilter(); flash(st.night ? "🌙 מצב לילה" : "מצב לילה כבוי"); paintShort(); },
      marks: () => { const all = store.get("marks:" + sid, []);
        openSheet("סימניות", h("button", { class: "plx-btn", onclick: () => { all.push(Math.floor(video.currentTime)); store.set("marks:" + sid, all); flash("🔖 " + tc(video.currentTime)); closeSheet(); } }, icon("plus"), "סימנייה כאן (" + tc(video.currentTime) + ")"),
          h("div", { class: "plx-list", style: "margin-top:10px" }, all.length ? all.map((t, i) => h("div", { class: "plx-row" },
            h("button", { class: "plx-item", onclick: () => { video.currentTime = t; closeSheet(); } }, icon("mark"), h("span", { class: "t", dir: "ltr" }, tc(t))),
            h("button", { class: "plx-b", "aria-label": "מחיקה", onclick: () => { all.splice(i, 1); store.set("marks:" + sid, all); act.marks(); } }, icon("x"))))
            : h("p", { class: "plx-muted" }, "עוד אין סימניות לקובץ הזה."))); },
      delay: () => { const v = h("b", { dir: "ltr" }, st.delay.toFixed(1) + " שנ׳");
        const mv = (d) => { st.delay = Math.round((st.delay + d) * 10) / 10; v.textContent = st.delay.toFixed(1) + " שנ׳"; subsBox.dataset.k = ""; };
        openSheet("השהיית כתוביות", h("p", { class: "plx-muted" }, "הכתוביות מקדימות? הזיזו קדימה. מאחרות? אחורה."),
          h("div", { class: "plx-row", style: "justify-content:center;direction:ltr" }, h("button", { class: "plx-btn ghost", onclick: () => mv(-0.5) }, "−0.5"),
            h("button", { class: "plx-btn ghost", onclick: () => mv(-0.1) }, "−0.1"), v, h("button", { class: "plx-btn ghost", onclick: () => mv(0.1) }, "+0.1"),
            h("button", { class: "plx-btn ghost", onclick: () => mv(0.5) }, "+0.5"))); },
      style: () => { const s = st.subStyle; const save = () => { store.set("subStyle", s); subsBox.dataset.k = ""; drawSubs(); };
        openSheet("עיצוב כתוביות",
          h("div", { class: "plx-row" }, h("label", {}, "גודל"), seg([16, 20, 22, 26, 32, 40], s.size, (v) => String(v), (v) => { s.size = v; save(); })),
          h("div", { class: "plx-row" }, h("label", {}, "צבע"), seg(["#ffffff", "#ffe066", "#7ee8ff", "#a6ff9e"], s.color, (v) => h("span", { style: `display:inline-block;width:18px;height:18px;border-radius:50%;background:${v}`, "aria-label": v }), (v) => { s.color = v; save(); })),
          h("div", { class: "plx-row" }, h("label", {}, "רקע"), seg([0, 0.35, 0.55, 0.8], s.bg, (v) => v ? Math.round(v * 100) + "%" : "בלי", (v) => { s.bg = v; save(); }))); },
      open: () => { const inp = h("input", { type: "file", accept: ".srt,.vtt,.ass,.ssa,text/plain", style: "display:none" });
        inp.onchange = async () => { const f = inp.files[0]; if (!f) return; const buf = await f.arrayBuffer();
          let txt = new TextDecoder("utf-8").decode(buf); if (txt.includes("\uFFFD")) { try { txt = new TextDecoder("windows-1255").decode(buf); } catch { /* keep utf-8 */ } }
          if (/^\[Script Info\]/m.test(txt)) txt = txt.split("\n").filter((l) => l.startsWith("Dialogue:")).map((l, i) => { const p = l.split(","); const f2 = (x) => x.trim().replace(/^(\d):/, "0$1:").replace(/\.(\d\d)$/, ".$10");
            return `${i + 1}\n${f2(p[1])} --> ${f2(p[2])}\n${p.slice(9).join(",").replace(/\{[^}]*\}/g, "").replace(/\\N/g, "\n")}\n`; }).join("\n");
          setCues(txt, f.name); closeSheet(); };
        root.append(inp); inp.click(); setTimeout(() => inp.remove(), 60000); },
      subs: () => subsSheet(),
      mx: () => extSheet(),
      hw: () => NATIVE() ? openNative() : extSheet("בחירת מקודד חומרה (HW) או תוכנה (SW) אפשרית רק בנגן מלא. ב-MX Player: ⋮ ← מקודד."),
      sync: () => NATIVE() ? openNative() : extSheet("הזזת השמע ביחס לתמונה אפשרית רק בנגן מלא. ב-MX Player: ⋮ ← שמע ← סנכרון."),
      full: () => openNative(),
    };

    /* ---------- subtitles: search (Wizdom, groups, OpenSubtitles), open a file, style, delay */
    async function subsSheet(lang) {
      lang = lang || store.get("subsLang", "he");
      const list = h("div", { class: "plx-list" }, h("div", { class: "plx-row" }, h("div", { class: "plx-spin" }), h("span", { class: "plx-muted" }, "מחפש כתוביות…")));
      const langSel = h("select", { class: "plx-sel", "aria-label": "שפת הכתוביות", onchange: (e) => { store.set("subsLang", e.target.value);
        api("/api/me/subs-lang", { method: "PUT", body: { lang: e.target.value } }).catch(() => {}); subsSheet(e.target.value); } },
      [["he", "עברית"], ["en", "אנגלית"], ["ar", "ערבית"], ["ru", "רוסית"], ["fr", "צרפתית"], ["es", "ספרדית"]].map(([v, t]) => h("option", { value: v, selected: v === lang }, t)));
      openSheet("כתוביות", h("div", { class: "plx-row" }, langSel,
        h("button", { class: "plx-btn ghost", onclick: act.open }, icon("file"), "מקובץ"),
        st.cues.length ? h("button", { class: "plx-btn ghost", onclick: () => { st.cues = []; subsBox.replaceChildren(); closeSheet(); } }, "כיבוי") : null),
      h("div", { class: "plx-row" }, h("button", { class: "plx-btn ghost", onclick: act.style }, "עיצוב"), h("button", { class: "plx-btn ghost", onclick: act.delay }, "השהיה")), list);
      if (o.fon && !o.fon("subs_sources")) { list.replaceChildren(h("p", { class: "plx-muted" }, "חיפוש כתוביות כבוי כרגע. אפשר לפתוח קובץ כתוביות מהמכשיר.")); return; }
      let r;
      try { r = await api(`/api/subs/${sid}?lang=${encodeURIComponent(lang)}`); }
      catch (e) { list.replaceChildren(h("p", { class: "plx-muted" }, e.message)); return; }
      const SRC = { wizdom: "Wizdom", opensubtitles: "OpenSubtitles", groups: "קבוצות תרגום", cache: "שמור" };
      const rows = (r.items || []).map((x) => h("button", { class: "plx-item", onclick: async (e) => {
        const b = e.currentTarget; b.disabled = true; b.append(h("div", { class: "plx-spin" }));
        try { const g = await api(`/api/subs/${sid}/fetch`, { method: "POST", body: { id: x.id, lang } }); setCues(g.vtt, g.name); st.srtUrl = g.srt_url; closeSheet(); }
        catch (err) { b.disabled = false; b.lastChild.remove(); flash(err.message); } } },
      icon("cc"), h("span", { class: "t" }, h("bdi", { dir: "ltr" }, x.version || x.name || "—"), h("small", {}, (x.cached ? "💬 שמור · " : "") + (SRC[x.source] || x.source))),
      x.score > 0.25 ? h("span", { class: "plx-score", title: "התאמה לגרסה של הקובץ" }, Math.min(99, Math.round(x.score * 100)) + "%") : null));
      const waitNote = () => h("div", { class: "plx-row" }, h("div", { class: "plx-spin" }), h("span", { class: "plx-muted" }, "ביקשנו בקבוצות התרגום. תשובות מגיעות תוך דקה-שתיים, והרשימה תתעדכן כאן."));
      if (r.asking) rows.push(waitNote());
      else if (r.groups) rows.push(h("button", { class: "plx-btn ghost", style: "margin-top:6px", onclick: async (e) => {
        const b = e.currentTarget; b.disabled = true;
        try { const g = await api(`/api/subs/${sid}/groups`, { method: "POST" }); if (g.asking) { b.replaceWith(waitNote()); poll(); } else b.replaceChildren("כבר ביקשנו לפני כמה דקות. נסו שוב מאוחר יותר"); }
        catch (err) { b.replaceChildren(err.message); } } }, icon("search"), "לבקש בקבוצות התרגום"));
      list.replaceChildren(...(rows.length ? rows : [h("p", { class: "plx-muted" }, "לא נמצאו כתוביות. אפשר לפתוח קובץ מהמכשיר.")]));
      function poll() {             // while the sheet is open: look again every 20 seconds, for about 2.5 minutes
        const mine = sheet; let n = 0;
        const t = setInterval(async () => {
          if (sheet !== mine || ++n > 8) return clearInterval(t);
          try { const r2 = await api(`/api/subs/${sid}?lang=${encodeURIComponent(lang)}`); if ((r2.items || []).length > (r.items || []).length || !r2.asking) { clearInterval(t); if (sheet === mine) subsSheet(lang); } } catch { /* next round */ }
        }, 20000);
      }
      if (r.asking) poll();
    }

    /* ---------- MX Player / VLC */
    function extSheet(why) {
      const it = w.intents || {};
      const go = (u) => { try { const tg = window.Telegram && Telegram.WebApp; if (tg && tg.openLink && tg.initData) tg.openLink(u); else location.href = u; } catch { location.href = u; } };
      const vlc = st.srtUrl && it.vlc ? it.vlc.replace(/end$/, `S.subtitles_location=${encodeURIComponent(st.srtUrl)};end`) : it.vlc;
      openSheet("פתיחה בנגן אחר",
        why ? h("p", { class: "plx-muted" }, why) : null,
        NATIVE() ? h("button", { class: "plx-item", style: "margin-bottom:8px", onclick: () => { closeSheet(); openNative(); } }, icon("play"),
          h("span", { class: "t" }, "הנגן המלא של האפליקציה", h("small", {}, "AC3, DTS, MKV, ערוצי שמע, מקודד HW/SW, ברקע"))) : null,
        ANDROID && it.mx ? h("div", { class: "plx-list" },
          h("button", { class: "plx-item", onclick: () => { video.pause(); go(it.mx); } }, icon("ext"), h("span", { class: "t" }, "MX Player", h("small", {}, "מנגן כמעט כל קובץ: AC3, DTS, HEVC, MKV"))),
          h("button", { class: "plx-item", onclick: () => { video.pause(); go(it.mx_pro); } }, icon("ext"), h("span", { class: "t" }, "MX Player Pro")),
          h("button", { class: "plx-item", onclick: () => { video.pause(); go(vlc); } }, icon("ext"), h("span", { class: "t" }, "VLC", h("small", {}, st.srtUrl ? "כולל הכתוביות שבחרתם" : "נגן חינמי ופתוח"))))
          : h("p", { class: "plx-muted" }, "פתיחה בנגן חיצוני זמינה בטלפון אנדרואיד. במחשב אפשר להעתיק את הקישור לנגן כמו VLC."),
        h("button", { class: "plx-btn ghost", style: "margin-top:10px", onclick: async () => { try { await navigator.clipboard.writeText(w.url); flash("📋 הקישור הועתק"); } catch { flash("לא הצלחתי להעתיק"); } } }, "העתקת קישור הצפייה"));
    }

    async function openNative() {
      if (!NATIVE()) return;
      video.pause();
      try {
        const r = await CAPX.Plugins.HubPlayer.open({ url: w.url, title: w.title, key: String(sid), start: Math.floor(video.currentTime || 0),
          subs: st.srtUrl ? [{ url: st.srtUrl, lang: store.get("subsLang", "he"), label: "כתוביות" }] : [] });
        if (r && r.position) { video.currentTime = r.position; store.set("pos:" + sid, r.position); }
        if (r && r.ended && w.next) nextEp();
      } catch (e) { flash("הנגן המלא לא נפתח"); }
    }

    /* ---------- the ⋮ grid: every action, and pinning to the shortcuts row */
    function moreSheet() {
      const pinned = new Set(st.short);
      const on = { loop: video.loop, mute: video.muted, mirror: root.classList.contains("mirror"), flip: root.classList.contains("flipv"), night: st.night, ab: !!st.ab, sleep: !!st.sleep };
      openSheet("כל הפעולות", h("p", { class: "plx-muted" }, "לחיצה מפעילה. לחיצה ארוכה מוסיפה לשורת הקיצורים או מסירה ממנה."),
        h("div", { class: "plx-grid" }, Object.entries(ALL).filter(([k]) => k === "full" ? NATIVE() : (!["mx", "hw", "sync"].includes(k) || (w.intents && w.intents.mx) || NATIVE())).map(([k, [ic, label]]) => {
          let t0 = 0;
          const b = h("button", { class: "plx-tile", "aria-pressed": on[k] ? "true" : null,
            onpointerdown: () => { t0 = Date.now(); },
            onclick: () => { if (Date.now() - t0 > 550) { pinned.has(k) ? pinned.delete(k) : pinned.add(k); st.short = [...pinned]; store.set("short", st.short); paintShort(); moreSheet(); flash(pinned.has(k) ? "📌 נוסף לקיצורים" : "הוסר מהקיצורים"); return; }
              const keep = ["speed", "sleep", "marks", "delay", "style", "subs", "mx", "hw", "sync"].includes(k); if (!keep) closeSheet(); act[k](); },
            oncontextmenu: (e) => e.preventDefault() }, icon(ic), label, pinned.has(k) ? h("span", { class: "pin" }, "📌") : null);
          return b;
        })),
        w.next ? h("button", { class: "plx-btn", style: "margin-top:12px;width:100%", onclick: nextEp }, icon("next"), "לפרק הבא") : null);
    }

    function paintShort() {
      const on = { loop: video.loop, mute: video.muted, mirror: root.classList.contains("mirror"), flip: root.classList.contains("flipv"), night: st.night, ab: !!st.ab, sleep: !!st.sleep };
      const keys = st.short.filter((k) => ALL[k] && (k === "full" ? NATIVE() : (!["mx", "hw", "sync"].includes(k) || (w.intents && w.intents.mx))));
      const open2 = store.get("shortOpen", true);
      const arrow = h("button", { class: "plx-chip", "aria-label": open2 ? "כיווץ הקיצורים" : "הרחבת הקיצורים", "aria-expanded": String(open2),
        onclick: (e) => { e.stopPropagation(); store.set("shortOpen", !open2); paintShort(); } }, open2 ? "›" : "‹ קיצורים");
      if (!open2) return shortRow.replaceChildren(arrow);
      shortRow.replaceChildren(arrow, ...keys.map((k) => h("button", { class: "plx-chip", "aria-pressed": on[k] ? "true" : null, onclick: (e) => { e.stopPropagation(); act[k](); } }, icon(ALL[k][0]), ALL[k][1])),
        h("button", { class: "plx-chip", "aria-label": "כל הפעולות", onclick: (e) => { e.stopPropagation(); moreSheet(); } }, icon("grid"), "עוד"));
    }

    async function nextEp() { if (w.next) { close(true); open({ ...o, sid: w.next }); } }
    async function prevEp() { if (w.prev) { close(true); open({ ...o, sid: w.prev }); } }

    /* ---------- layout */
    const top = h("div", { class: "plx-bar" },
      h("button", { class: "plx-b", "aria-label": "חזרה", onclick: () => close() }, icon("back")), title,
      h("button", { class: "plx-b", "aria-label": "שמע", onclick: () => audioSheet() }, icon("audio")),
      h("button", { class: "plx-b", "aria-label": "כתוביות", onclick: () => subsSheet() }, icon("cc")),
      h("button", { class: "plx-b", "aria-label": "עוד", onclick: moreSheet }, icon("more")));
    const ctl = h("div", { class: "plx-ctl" },
      h("button", { class: "plx-b", "aria-label": "נעילת המסך", onclick: act.lock }, icon("lock")),
      h("div", { class: "mid" }, w.prev ? h("button", { class: "plx-b", "aria-label": "הפרק הקודם", onclick: prevEp }, h("span", { style: "display:grid;transform:scaleX(-1)" }, icon("next")))
        : h("button", { class: "plx-b", "aria-label": "10 שניות אחורה", onclick: () => by(-10) }, icon("rw")), playBtn,
        w.next ? h("button", { class: "plx-b", "aria-label": "הפרק הבא", onclick: nextEp }, icon("next"))
          : h("button", { class: "plx-b", "aria-label": "10 שניות קדימה", onclick: () => by(10) }, icon("ff"))),
      h("div", { class: "mid" }, h("button", { class: "plx-b", "aria-label": "יחס תצוגה", onclick: act.aspect }, icon("aspect")),
        document.pictureInPictureEnabled ? h("button", { class: "plx-b", "aria-label": "תמונה בתמונה", onclick: act.pip }, icon("pip")) : null));
    const ui = h("div", { class: "plx-ui" }, h("div", {}, top, shortRow),
      h("div", { class: "plx-bottom" }, h("div", { class: "plx-time" }, tNow, seek, tAll), ctl));
    const unlock = h("button", { class: "plx-b plx-lockbtn", "aria-label": "ביטול הנעילה", onclick: (e) => { e.stopPropagation(); root.classList.remove("locked"); flash("🔓"); showUi(); } }, icon("unlock"));
    root.append(video, subsBox, wait, ui, tst, unlock);
    document.body.append(root);
    document.body.style.overflow = "hidden";
    paintShort();

    /* ---------- audio: the tracks the file has (the browser plays one; the others: MX) */
    function audioSheet() {
      const tracks = video.audioTracks;
      const pr = st.probe;
      const rows = [];
      if (tracks && tracks.length > 1) for (let i = 0; i < tracks.length; i++) {
        const t = tracks[i];
        rows.push(h("button", { class: "plx-item", "aria-pressed": String(t.enabled), onclick: () => { for (let j = 0; j < tracks.length; j++) tracks[j].enabled = j === i; closeSheet(); flash("🔊 " + (t.label || t.language || i + 1)); } },
          icon("audio"), h("span", { class: "t" }, t.label || t.language || `ערוץ ${i + 1}`)));
      }
      openSheet("שמע", rows.length ? h("div", { class: "plx-list" }, rows)
        : h("p", { class: "plx-muted" }, pr && pr.audio && pr.audio.length > 1
          ? `בקובץ ${pr.audio.length} ערוצי שמע (${pr.audio.map((a) => (a.lang || "?") + " " + a.codec).join(", ")}). הדפדפן מנגן רק את הראשון; להחלפה פתחו ב-MX Player.`
          : "בקובץ ערוץ שמע אחד."),
      w.intents && w.intents.mx ? h("button", { class: "plx-btn ghost", style: "margin-top:8px", onclick: () => extSheet() }, icon("ext"), "פתיחה ב-MX Player") : null);
    }

    /* ---------- gestures: tap = controls, double tap = ±10, swipe = volume / brightness / seek */
    let g = null, lastTap = 0;
    root.addEventListener("pointerdown", (e) => {
      if (root.classList.contains("locked") || sheet || e.target.closest(".plx-bar,.plx-bottom,.plx-short,.plx-banner")) return;
      g = { x: e.clientX, y: e.clientY, t: Date.now(), vol: video.volume, br: st.bright, cur: video.currentTime, mode: null };
    });
    root.addEventListener("pointermove", (e) => {
      if (!g) return;
      const dx = e.clientX - g.x, dy = e.clientY - g.y, W = root.clientWidth, H = root.clientHeight;
      if (!g.mode && Math.hypot(dx, dy) > 18) g.mode = Math.abs(dx) > Math.abs(dy) ? "seek" : (g.x > W / 2 ? "vol" : "br");
      if (g.mode === "vol") { video.volume = Math.max(0, Math.min(1, g.vol - dy / (H * 0.7))); flash("🔊 " + Math.round(video.volume * 100) + "%"); }
      else if (g.mode === "br") { st.bright = Math.max(0.25, Math.min(1.6, g.br - dy / (H * 0.7))); setFilter(); flash("☀️ " + Math.round(st.bright * 100) + "%"); }
      else if (g.mode === "seek" && video.duration) { g.to = Math.max(0, Math.min(video.duration - 1, g.cur + dx / W * Math.min(600, video.duration))); flash(tc(g.to) + " / " + tc(video.duration)); }
    });
    root.addEventListener("pointerup", (e) => {
      if (!g) { if (sheet && !e.target.closest(".plx-sheet")) closeSheet(); return; }
      const done = g; g = null;
      if (done.mode === "seek" && done.to != null) { video.currentTime = done.to; return; }
      if (done.mode) return;
      const now = Date.now();
      if (now - lastTap < 300) { lastTap = 0; clearTimeout(toggleUi.t); by(e.clientX < root.clientWidth / 2 ? -10 : 10); return; }
      lastTap = now; toggleUi.t = setTimeout(toggleUi, 260);
    });
    root.addEventListener("pointercancel", () => { g = null; });

    /* ---------- the video */
    playBtn.onclick = (e) => { e.stopPropagation(); video.paused ? video.play().catch(() => {}) : video.pause(); };
    video.addEventListener("play", () => { playBtn.replaceChildren(icon("pause")); showUi(); });
    video.addEventListener("pause", () => { playBtn.replaceChildren(icon("play")); showUi(); });
    video.addEventListener("waiting", () => { wait.style.display = ""; });
    video.addEventListener("playing", () => { wait.style.display = "none"; });
    video.addEventListener("canplay", () => { wait.style.display = "none"; });
    video.addEventListener("loadedmetadata", () => {
      tAll.textContent = tc(video.duration);
      const at = store.get("pos:" + sid, 0);
      if (at > 30 && at < video.duration - 60) { video.currentTime = at; flash("ממשיך מ-" + tc(at)); }
      video.play().catch(() => { playBtn.replaceChildren(icon("play")); });
      if (video.videoWidth === 0 && video.duration) setTimeout(() => { if (!video.videoWidth) cantPlay("הדפדפן לא מציג את התמונה של הקובץ הזה."); }, 2500);
    });
    let lastSave = 0;
    video.addEventListener("timeupdate", () => {
      if (!seek.matches(":active")) seek.value = String(Math.round(video.currentTime / (video.duration || 1) * 1000));
      tNow.textContent = tc(video.currentTime);
      if (st.ab && st.ab[1] != null && video.currentTime >= st.ab[1]) video.currentTime = st.ab[0];
      if (Date.now() - lastSave > 5000) { lastSave = Date.now(); store.set("pos:" + sid, Math.floor(video.currentTime)); }
    });
    video.addEventListener("ended", () => { store.set("pos:" + sid, 0); if (st.sleep === -1) { flash("😴 סוף הפרק"); return; } if (w.next) nextEp(); });
    video.addEventListener("error", () => cantPlay("הצפייה נעצרה: הקובץ לא נטען."));
    seek.addEventListener("input", () => { if (video.duration) tNow.textContent = tc(seek.value / 1000 * video.duration); });
    seek.addEventListener("change", () => { if (video.duration) video.currentTime = seek.value / 1000 * video.duration; });
    const raf = () => { if (!root.isConnected) return; if (st.cues.length) drawSubs(); requestAnimationFrame(raf); };
    requestAnimationFrame(raf);

    function cantPlay(why) {
      if (root.querySelector(".plx-banner")) return;
      const it = w.intents || {};
      root.append(h("div", { class: "plx-banner", role: "alert", onpointerdown: (e) => e.stopPropagation() },
        h("div", { class: "t" }, h("b", {}, why), NATIVE() ? "בנגן המלא של האפליקציה הקובץ יתנגן עם תמונה וקול." : "בנגן כמו MX Player הקובץ יתנגן עם תמונה וקול."),
        NATIVE() ? h("button", { class: "plx-btn", onclick: openNative }, icon("play"), "נגן מלא")
          : ANDROID && it.mx ? h("button", { class: "plx-btn", onclick: () => extSheet() }, icon("ext"), "פתיחה ב-MX") : null,
        h("button", { class: "plx-b", "aria-label": "סגירת ההודעה", onclick: (e) => e.currentTarget.parentNode.remove() }, icon("x"))));
    }

    /* the server's format check: AC3 / DTS / HEVC are known before the viewer sees a silent or black movie */
    if (!o.fon || o.fon("format_check")) api("/api/movies/probe/" + sid).then((p) => {
      st.probe = p;
      if (p && p.known && !p.browser_ok) {
        const what = p.why.map((x) => ({ ac3: "שמע AC3", eac3: "שמע E-AC3", dts: "שמע DTS", truehd: "שמע TrueHD", hevc: "וידאו HEVC" }[x] || x)).join(", ");
        cantPlay(`הדפדפן לא תומך ב${what} שבקובץ הזה.`);
      }
    }).catch(() => {});

    /* keys (a computer) */
    const onKey = (e) => {
      if (/INPUT|SELECT|TEXTAREA/.test(e.target.tagName)) return;
      if (e.key === " " || e.key === "k") { e.preventDefault(); video.paused ? video.play() : video.pause(); }
      else if (e.key === "ArrowLeft") by(-10); else if (e.key === "ArrowRight") by(10);
      else if (e.key === "ArrowUp") { video.volume = Math.min(1, video.volume + 0.1); flash("🔊 " + Math.round(video.volume * 100) + "%"); }
      else if (e.key === "ArrowDown") { video.volume = Math.max(0, video.volume - 0.1); flash("🔊 " + Math.round(video.volume * 100) + "%"); }
      else if (e.key === "m") act.mute(); else if (e.key === "f") (document.fullscreenElement ? document.exitFullscreen() : root.requestFullscreen?.())?.catch?.(() => {});
      else if (e.key === "Escape") { if (sheet) closeSheet(); else close(); }
    };
    document.addEventListener("keydown", onKey, true);
    const tg = window.Telegram && Telegram.WebApp;
    const tgBack = () => close();
    try { if (tg && tg.BackButton) { tg.BackButton.show(); tg.BackButton.onClick(tgBack); } } catch { /* outside Telegram */ }
    root.focus({ preventScroll: true });
    if (REDUCE) root.style.transition = "none";

    function close(keepBack) {
      store.set("pos:" + sid, Math.floor(video.currentTime || 0));
      clearTimeout(st.sleepT); clearTimeout(hideT);
      video.pause(); video.removeAttribute("src"); video.load();
      document.removeEventListener("keydown", onKey, true);
      try { if (tg && tg.BackButton) { tg.BackButton.offClick(tgBack); if (!keepBack) tg.BackButton.hide(); } } catch { /* outside Telegram */ }
      if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
      root.remove(); document.body.style.overflow = "";
      if (o.onClose && !keepBack) o.onClose();
    }
    return { close, video, root };
  }

  /* ---------------------------------------------------------------- 🚩 / ✏️ */
  function renameButton({ api, toast, it, admin, onDone }) {
    css();
    return h("button", { class: "btn quiet", onclick: () => {
      const inp = h("input", { type: "text", value: admin ? it.title : "", placeholder: "השם הנכון", "aria-label": "השם הנכון", dir: "auto", maxlength: "200" });
      const ok = h("button", { class: "plx-btn", type: "submit" }, admin ? "שמירה" : "שליחה לבדיקה");
      const d = h("dialog", { class: "plx-dlg", "aria-labelledby": "plxRenT" },
        h("form", { class: "plx-ren", method: "dialog", onsubmit: async (e) => {
          e.preventDefault(); const t = inp.value.trim(); if (t.length < 2) { inp.focus(); return; }
          ok.disabled = true;
          try { const r = await api(`/api/movies/${it.id}/rename`, { method: "POST", body: { title: t } });
            d.close(); toast(r.applied ? "✅ השם שונה. השינוי נשמר גם כשהקטלוג נבנה מחדש" : "✅ תודה! ההצעה נשלחה למנהלים"); onDone && onDone(r); }
          catch (err) { toast(err.message); ok.disabled = false; } } },
        h("h3", { id: "plxRenT" }, admin ? "✏️ שינוי שם" : "🚩 הכותר לא תואם?"),
        h("p", {}, admin ? "השם החדש יחליף את הנוכחי מיד, ויישמר גם אחרי בנייה מחדש או עדכון מ-TMDB." : "כתבו את השם הנכון, וההצעה תעבור לבדיקה של המנהלים."),
        inp, h("div", { class: "acts" }, h("button", { class: "plx-btn ghost", type: "button", onclick: () => d.close() }, "ביטול"), ok)));
      d.addEventListener("close", () => d.remove());
      document.body.append(d); d.showModal(); inp.focus(); inp.select();
    } }, icon(admin ? "edit" : "flag"), admin ? "שינוי שם" : "לא תואם?");
  }

  window.Player = { open, renameButton, parseCues };
})();
