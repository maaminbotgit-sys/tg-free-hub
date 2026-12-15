/* Features: the client side of the feature registry (core_surface_adapter + core_live_sync + core_native_gate).
   Every page asks the server what is on for it (GET /api/ui-manifest?surface=…) and builds its buttons from that.
   - ETag / If-None-Match: a check costs ~nothing when nothing changed (304)
   - checks every 30 seconds, when the page comes back to the front, and on every navigation (Features.check())
   - the last manifest is kept on the phone: the page opens with it even without a connection
   - in the Android app: sends the app version and what the device can do (X-App-Version, X-App-Caps)
   The server is the source of truth: hiding here is only a reflection of what it already decided.

   Features.on("key")            -> true when the idea is on for this user on this surface
   Features.entries("settings")  -> the entries of a slot (settings_row / home_row / tab …)
   Features.subscribe(fn)        -> fn(manifest) on every change (and once with the cached one)               */
(function () {
  "use strict";
  const POLL = 30000;
  const tg = window.Telegram && Telegram.WebApp;
  const QS = new URLSearchParams(location.search);
  const CAP = window.Capacitor;
  const SURFACE = (tg && tg.initData) ? "mini" : (QS.has("app") || (CAP && CAP.isNativePlatform && CAP.isNativePlatform())) ? "app" : "mini";
  const BASE = ((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "");

  /* view_as_user (wave 7): an admin opens a page with ?view_as=<id> and sees it as that user, read only, in this tab only */
  let VIEW = "";
  try {
    if (QS.has("view_as")) { VIEW = /^\d+$/.test(QS.get("view_as")) ? QS.get("view_as") : ""; if (VIEW) sessionStorage.setItem("hub_view_as", VIEW); else sessionStorage.removeItem("hub_view_as"); }
    else VIEW = sessionStorage.getItem("hub_view_as") || "";
  } catch {}
  /* wave 8: every /api call says it came from our pages (csrf_admin), and a sensitive action asks to confirm (admin_2step) */
  {
    const of0 = window.fetch.bind(window);
    window.fetch = async function (input, init) {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      if (!/\/api\//.test(url)) return of0(input, init);
      init = init || {};
      const hd = new Headers(init.headers || (typeof input !== "string" && input.headers) || {});
      if (!hd.has("X-Requested-With")) hd.set("X-Requested-With", "hub");
      init = { ...init, headers: hd };
      const res = await of0(input, init);
      if (res.status === 428 && !hd.has("X-Confirm")) {
        let d = {}; try { d = await res.clone().json(); } catch {}
        if (window.confirm("⚠️ " + (d.detail || "פעולה רגישה") + "\nלהמשיך?")) { hd.set("X-Confirm", "yes"); return of0(input, { ...init, headers: hd }); }
      }
      return res;
    };
  }
  if (VIEW) {
    const of = window.fetch.bind(window);
    window.fetch = function (input, init) {
      try {
        const url = typeof input === "string" ? input : (input && input.url) || "";
        if (/\/api\//.test(url)) { init = init || {}; const hd = new Headers(init.headers || {}); hd.set("X-View-As", VIEW); init = { ...init, headers: hd }; }
      } catch {}
      return of(input, init);
    };
    const bar = () => {
      if (document.getElementById("ft-viewas")) return;
      const d = document.createElement("div"); d.id = "ft-viewas"; d.setAttribute("role", "status");
      d.style.cssText = "position:fixed;inset-inline:0;bottom:0;z-index:300;display:flex;gap:8px;align-items:center;justify-content:center;padding:8px 12px calc(8px + env(safe-area-inset-bottom,0px));" +
        "background:#B45309;color:#fff;font:700 14px system-ui,sans-serif";
      const t = document.createElement("span"); t.textContent = `👁 צופה כמשתמש ${VIEW} (קריאה בלבד)`;
      const x = document.createElement("button"); x.type = "button"; x.textContent = "יציאה";
      x.style.cssText = "min-height:36px;padding:0 14px;border-radius:10px;border:0;background:#fff;color:#B45309;font:inherit;cursor:pointer";
      x.onclick = () => { try { sessionStorage.removeItem("hub_view_as"); } catch {} const u = new URL(location.href); u.searchParams.delete("view_as"); location.replace(u.toString()); };
      d.append(t, x); document.body.append(d);
    };
    if (document.body) bar(); else document.addEventListener("DOMContentLoaded", bar);
  }
  /* adv_dev_playground: ?preview=<token> shows a temporary manifest (admins only, nothing is saved) */
  let PREVIEW = "";
  try {
    if (window.top === window) PREVIEW = "";                    // only inside the playground's frames
    else if (QS.has("preview")) { PREVIEW = /^[\w-]{6,40}$/.test(QS.get("preview")) ? QS.get("preview") : ""; if (PREVIEW) sessionStorage.setItem("hub_preview", PREVIEW); else sessionStorage.removeItem("hub_preview"); }
    else PREVIEW = sessionStorage.getItem("hub_preview") || "";
  } catch {}
  const KEY = "ft_manifest_" + SURFACE + (VIEW ? "_v" + VIEW : "") + (PREVIEW ? "_p" : "");
  const subs = new Set();
  let man = null, etag = "", timer = null, inflight = null, appVersion = "", caps = "";

  function load() { try { const s = JSON.parse(localStorage.getItem(KEY) || "null"); if (s && s.m) { man = s.m; etag = s.e || ""; } } catch {} }
  function save() { try { localStorage.setItem(KEY, JSON.stringify({ m: man, e: etag })); } catch {} }
  function emit() { for (const fn of subs) { try { fn(man); } catch (e) { console.warn("features subscriber", e); } } }

  async function native() {               // the Android app: version and abilities (only what the device really has)
    if (!CAP) return;
    try {
      const App = CAP.Plugins && CAP.Plugins.App;
      if (App && App.getInfo) { const i = await App.getInfo(); appVersion = String(i.version || ""); }
    } catch {}
    try {
      const names = ["App", "Haptics", "Share", "LocalNotifications", "PushNotifications", "StatusBar", "SplashScreen",
        "Filesystem", "Browser", "Clipboard", "Network", "Keyboard", "Camera", "Device", "Preferences"];
      caps = names.filter((n) => CAP.isPluginAvailable && CAP.isPluginAvailable(n)).map((n) => n.toLowerCase()).join(",");
    } catch {}
  }

  function headers() {
    const h = {};
    if (tg && tg.initData) h["X-Init-Data"] = tg.initData;
    else { try { const t = localStorage.getItem("hub_token"); if (t) h["Authorization"] = "Bearer " + t; } catch {} }
    if (etag && man) h["If-None-Match"] = etag;
    if (appVersion) h["X-App-Version"] = appVersion;
    if (caps) h["X-App-Caps"] = caps;
    h["X-Device"] = innerWidth >= 1024 ? "wide" : innerWidth >= 600 ? "tablet" : "phone";      // wave 9: per-device layouts
    try { h["X-Lang"] = (JSON.parse(localStorage.getItem("ux_prefs") || "{}").lang) || "he"; } catch { h["X-Lang"] = "he"; }
    return h;
  }

  async function check() {
    if (inflight) return inflight;
    if (document.visibilityState === "hidden") return man;
    const ctl = new AbortController();
    const t = setTimeout(() => ctl.abort(), 12000);
    inflight = (async () => {
      try {
        const t0 = performance.now();
        const res = PREVIEW
          ? await fetch(BASE + "/api/admin/advc/playground/manifest?token=" + encodeURIComponent(PREVIEW) + "&surface=" + SURFACE, { headers: (() => { const x = headers(); delete x["If-None-Match"]; return x; })(), signal: ctl.signal, cache: "no-store" })
          : await fetch(BASE + "/api/ui-manifest?surface=" + SURFACE, { headers: headers(), signal: ctl.signal, cache: "no-store" });
        slowNet(performance.now() - t0);
        if (res.status === 304) return man;
        if (!res.ok) return man;                   // offline / signed out: keep what we have
        const m = await res.json();
        const changed = !man || man.rev !== m.rev || JSON.stringify(man) !== JSON.stringify(m);
        man = m; etag = res.headers.get("ETag") || ""; save();
        if (changed) emit();
        return man;
      } catch { return man; }
      finally { clearTimeout(t); inflight = null; }
    })();
    return inflight;
  }

  function start() {
    clearInterval(timer);
    timer = setInterval(check, POLL);
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") check(); });
    addEventListener("focus", check);
    addEventListener("online", check);
    addEventListener("popstate", check);
  }

  /* ------------------------------------------------------------------ wave 9: the surface adapter on the page */
  const post = (path, body) => { try { const hd = headers(); delete hd["If-None-Match"]; hd["Content-Type"] = "application/json";
    return fetch(BASE + path, { method: "POST", headers: hd, body: JSON.stringify(body), keepalive: true }).catch(() => {}); } catch { return Promise.resolve(); } };
  const on = (k) => !!(man && man.features && man.features.indexOf(k) >= 0);
  /* adv_adapt_low_bandwidth: a slow or "save data" connection switches the page to a light mode (no heavy pictures) */
  let slowHits = 0;
  function slowNet(ms) {
    if (!on("adv_adapt_low_bandwidth")) { document.documentElement.classList.remove("lite-net"); return; }
    const c = navigator.connection || {};
    const slow = c.saveData || /(^|-)2g$/.test(c.effectiveType || "") || (ms > 2500 && ++slowHits >= 2);
    if (ms < 900) slowHits = 0;
    const was = document.documentElement.classList.contains("lite-net");
    if (slow !== was) {
      document.documentElement.classList.toggle("lite-net", !!slow);
      if (slow && window.UX && UX.toast) UX.toast("📶 רשת איטית: עברתי למצב קל (בלי תמונות כבדות)");
    }
  }
  if (!document.getElementById("ft-lite")) {
    const st = document.createElement("style"); st.id = "ft-lite";
    st.textContent = ".lite-net [data-heavy],.lite-net .hero-bg,.lite-net .backdrop{background-image:none!important}.lite-net img[data-heavy]{display:none!important}" +
      ".lite-net *{animation-duration:.01ms!important;transition-duration:.01ms!important}" +
      ".ft-tiles{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin:6px 0}.ft-tile{grid-column:span 2;min-height:64px;border-radius:14px;border:1px solid var(--line);background:var(--surface);color:var(--text);font:inherit;font-weight:700;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;padding:8px;text-align:center}" +
      ".ft-tile.s1x1{grid-column:span 1}.ft-tile.s2x1{grid-column:span 2}.ft-tile.s2x2{grid-column:span 2;grid-row:span 2;min-height:136px}.ft-tile.s4x1{grid-column:span 4}" +
      ".ft-ic{width:20px;height:20px;flex:none;stroke:currentColor;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}";
    (document.head || document.documentElement).append(st);
  }
  /* adv_adapt_dark_aware: the owner's color, adjusted so it reads on the dark and on the light theme */
  function darkAware(m) {
    const d = m && m.extras && m.extras.dark_aware;
    let el = document.getElementById("ft-dark-aware");
    if (!d || !d.dark || !on("adv_adapt_dark_aware")) { if (el) el.remove(); return; }
    if (!el) { el = document.createElement("style"); el.id = "ft-dark-aware"; document.head.append(el); }
    el.textContent = `html:root{--primary:${d.dark};--primary-ink:${d.ink_dark};--accent:${d.dark}}html:root[data-theme=light]{--primary:${d.light};--primary-ink:${d.ink_light};--accent:${d.light}}`;
  }
  const ICONS = { sliders: "M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6", info: "M12 16v-4M12 8h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0",
    pulse: "M22 12h-4l-3 9L9 3l-3 9H2", down: "M12 3v14M5 10l7 7 7-7M5 21h14", user: "M20 21a8 8 0 1 0-16 0M12 13a4 4 0 1 0 0-8 4 4 0 0 0 0 8",
    star: "M12 2l3 7 7 .6-5.4 4.7L18 21l-6-3.6L6 21l1.4-6.7L2 9.6 9 9z", film: "M4 4h16v16H4zM8 4v16M16 4v16M4 9h4M16 9h4M4 15h4M16 15h4",
    music: "M9 18V5l12-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0M21 16a3 3 0 1 1-6 0 3 3 0 0 1 6 0", folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z" };
  function icon(name) {
    const d = ICONS[name];
    if (!d) return null;
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), p = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "ft-ic"); svg.setAttribute("aria-hidden", "true"); p.setAttribute("d", d); svg.append(p);
    return svg;
  }
  /* adv_layout_gesture_map: swipe / double / long press on a button, as the admin mapped it */
  function gestures(el, e, acts) {
    const g = (on("adv_layout_gesture_map") && e && e.gestures) || null;
    if (!g) return el;
    const run = (k) => { const a = g[k]; if (a && a !== "none" && acts[a]) { try { acts[a](e); } catch {} return true; } return false; };
    let x0 = 0, y0 = 0, t0 = 0, timer = null, longDone = false, lastTap = 0;
    el.addEventListener("pointerdown", (ev) => { x0 = ev.clientX; y0 = ev.clientY; t0 = Date.now(); longDone = false; if (g.long) timer = setTimeout(() => { longDone = run("long"); }, 600); });
    el.addEventListener("pointerup", (ev) => {
      clearTimeout(timer);
      const dx = ev.clientX - x0, dy = ev.clientY - y0;
      if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) { if (run(dx < 0 ? "swipe_left" : "swipe_right")) { ev.preventDefault(); el.dataset.gx = "1"; } }
      else if (dy > 60 && Math.abs(dy) > Math.abs(dx) * 1.5) { if (run("swipe_down")) el.dataset.gx = "1"; }
    });
    el.addEventListener("pointercancel", () => clearTimeout(timer));
    el.addEventListener("click", (ev) => {
      if (longDone || el.dataset.gx) { ev.preventDefault(); ev.stopImmediatePropagation(); el.dataset.gx = ""; longDone = false; return; }
      if (g.double) { const now = Date.now(); if (now - lastTap < 320) { ev.preventDefault(); ev.stopImmediatePropagation(); lastTap = 0; run("double"); return; } lastTap = now; }
    }, true);
    return el;
  }

  const Features = {
    surface: SURFACE,
    get manifest() { return man; },
    ready: null,
    on(key) { return !!(man && man.features && man.features.indexOf(key) >= 0); },
    entries(slot, kind) {
      if (!man) return [];
      return (man.entries || []).filter((e) => (!slot || e.slot === slot) && (!kind || e.kind === kind));
    },
    layout(name) { return man && man.layouts ? man.layouts[name] || null : null; },
    needsUpdate() { return (man && man.needs_update) || []; },
    personal() { return (man && man.personal) || { enabled: false, count: 0 }; },
    subscribe(fn) { subs.add(fn); if (man) { try { fn(man); } catch {} } return () => subs.delete(fn); },
    check,
    reset() { man = null; etag = ""; try { localStorage.removeItem(KEY); } catch {} },
    /* wave 9 */
    tap(e) {
      if (e && (on("adv_adapt_usage_rank") || on("adv_banner_tips") || on("adv_state_cost_aware") || on("adv_layout_ab") || on("adv_exp_ab_tests"))) post("/api/ui/tap", { key: e.key, id: e.id, surface: SURFACE });
      if (e && on("adv_exp_funnels")) { post("/api/ui/step", { key: e.key, step: "tap" }); try { sessionStorage.setItem("ft_tap", JSON.stringify({ k: e.key, a: e.action || "", t: Date.now() })); } catch {} }
    },
    /* adv_exp_funnels: an entry that was shown (once a day per idea) */
    seen(list) {
      if (!on("adv_exp_funnels") || !list) return;
      const day = new Date().toISOString().slice(0, 10);
      for (const e of list) { const k = "ft_seen_" + day + "_" + e.key; try { if (localStorage.getItem(k)) continue; localStorage.setItem(k, "1"); } catch {} post("/api/ui/step", { key: e.key, step: "seen" }); }
    },
    done(key) { if (on("adv_exp_funnels") && key) post("/api/ui/step", { key, step: "done" }); },
    /* adv_exp_feedback_inline: 👍 / 👎 on an idea that is new (7 days) */
    fresh(key) { return (on("adv_exp_feedback_inline") && man && (man.fresh || []).find((x) => x.key === key)) || null; },
    async vote(key, v) { await post("/api/me/vote", { key, vote: v }); const f = man && (man.fresh || []).find((x) => x.key === key); if (f) f.voted = v; },
    preview: PREVIEW,
    fail(e, err) { if (e && on("adv_adapt_self_heal")) post("/api/ui/fail", { key: e.key, id: e.id, error: String((err && err.message) || err || "").slice(0, 200), surface: SURFACE }); },
    icon(name) { return on("adv_adapt_dark_aware") ? icon(name) : null; },
    gestures,
    /* adv_layout_widgets_home: the entries of a slot as tiles (1×1 … 4×1, from the layout) */
    tiles(slot, make) {
      const lay = man && man.layouts ? (man.layouts[SURFACE + "_home"] || null) : null;
      if (!on("adv_layout_widgets_home") || !lay) return null;
      const s = lay.slots.find((x) => x.id === slot);
      if (!s || !s.items.length) return null;
      const grid = document.createElement("div"); grid.className = "ft-tiles";
      for (const it of s.items) { const el = make(it); el.classList.add("ft-tile", "s" + (/^\dx\d$/.test(it.size) ? it.size : "2x1")); grid.append(el); }
      return grid;
    },
    get stage() { return (man && man.stage) || 3; },
    trail: (k, v) => trail(k, v),
    /* a settings row: the user can stop the anonymous tap / screen collection */
    trackingRow(h) {
      if (!(on("adv_exp_heatmap_taps") || on("adv_exp_session_replay_lite"))) return null;
      const cb = h("input", { type: "checkbox", "aria-label": "לא לאסוף לחיצות ומסכים" }); cb.checked = noTrack();
      cb.onchange = () => { try { localStorage.setItem("ft_notrack", cb.checked ? "1" : "0"); } catch {} heatBuf = []; trailBuf = []; };
      return h("label", { class: "mitem", style: "display:flex;justify-content:space-between;align-items:center;gap:8px" }, h("b", {}, "לא לאסוף לחיצות ומסכים (אנונימי)"), cb);
    },
  };
  window.Features = Features;

  /* adv_uc_forced_notices: a notice nobody can hide. It stays on top until "קראתי". */
  let noticeOpen = 0;
  function showNotice(n) {
    if (noticeOpen === n.id || !document.body) return;
    noticeOpen = n.id;
    const wrap = document.createElement("div");
    wrap.setAttribute("role", "alertdialog"); wrap.setAttribute("aria-modal", "true"); wrap.setAttribute("aria-label", "הודעה חשובה");
    wrap.style.cssText = "position:fixed;inset:0;z-index:100;display:grid;place-items:center;padding:20px;background:var(--scrim,rgba(0,0,0,.6))";
    const card = document.createElement("div");
    card.style.cssText = "max-width:440px;width:100%;background:var(--surface,#151922);color:var(--text,#F1F2EE);border-radius:18px;padding:20px;" +
      "box-shadow:0 20px 50px rgba(0,0,0,.4);font:inherit;direction:rtl;text-align:start";
    const t = document.createElement("h2"); t.textContent = "📢 הודעה חשובה"; t.style.cssText = "margin:0 0 8px;font-size:18px";
    const p = document.createElement("p"); p.textContent = n.text; p.style.cssText = "margin:0 0 16px;white-space:pre-wrap;line-height:1.6";
    const b = document.createElement("button"); b.textContent = "✅ קראתי";
    b.style.cssText = "width:100%;min-height:48px;border:0;border-radius:12px;font:inherit;font-weight:800;background:var(--primary,#5CCBB8);color:var(--primary-ink,#06201B)";
    b.onclick = async () => {
      b.disabled = true;
      const hd = headers(); delete hd["If-None-Match"];
      try { await fetch(BASE + "/api/me/notices/" + n.id + "/ack", { method: "POST", headers: hd }); } catch {}
      wrap.remove(); noticeOpen = 0; etag = ""; check();
    };
    card.append(t, p, b); wrap.append(card); document.body.append(wrap); b.focus();
  }
  subs.add((m) => { const n = m && m.notices && m.notices[0]; if (n) showNotice(n); });
  subs.add(darkAware);

  /* wave 9 D: anonymous tap heatmap (adv_exp_heatmap_taps), screen trail (adv_exp_session_replay_lite), context hints */
  const noTrack = () => { try { return localStorage.getItem("ft_notrack") === "1"; } catch { return false; } };
  const PAGE = (location.pathname.split("/").pop() || "index.html") + (location.hash && location.hash.length < 20 ? location.hash : "");
  let heatBuf = [], trailBuf = [];
  let SID = ""; try { SID = sessionStorage.getItem("ft_sid") || ""; if (!SID) { SID = Math.random().toString(36).slice(2, 12) + Date.now().toString(36); sessionStorage.setItem("ft_sid", SID); } } catch {}
  const trail = (k, v) => { if (on("adv_exp_session_replay_lite") && !noTrack()) { trailBuf.push({ t: Date.now(), k, v: String(v || "").slice(0, 60) }); if (trailBuf.length > 60) trailBuf.shift(); } };
  addEventListener("pointerdown", (ev) => {
    if (noTrack()) return;
    if (on("adv_exp_heatmap_taps")) heatBuf.push([Math.min(49, Math.floor(ev.clientX / innerWidth * 50)), Math.min(49, Math.floor(ev.clientY / innerHeight * 50))]);
    if (on("adv_exp_session_replay_lite")) {
      const el = ev.target && ev.target.closest && ev.target.closest("button,a,[role=tab],[role=button]");
      if (el && !el.closest("input,textarea")) trail("click", el.getAttribute("aria-label") || el.dataset.tab || (el.textContent || "").trim().slice(0, 30));
    }
  }, { passive: true, capture: true });
  addEventListener("error", (e) => trail("error", (e.message || "").slice(0, 60)));
  addEventListener("hashchange", () => trail("nav", PAGE));
  function flushTrack() {
    if (heatBuf.length && on("adv_exp_heatmap_taps")) { post("/api/ui/heat", { page: PAGE, points: heatBuf.splice(0, 200) }); }
    if (trailBuf.length && on("adv_exp_session_replay_lite")) { post("/api/ui/trail", { sid: SID, events: trailBuf.splice(0, 100) }); }
  }
  setInterval(flushTrack, 20000);
  addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") flushTrack(); });
  /* adv_adapt_context: suggestions from the hour, the device and what was used here (everything stays on the device) */
  function ctxHint() {
    if (!on("adv_adapt_context") || !document.body || document.getElementById("ft-ctx")) return;
    let ok = null; try { ok = localStorage.getItem("ft_ctx_ok"); } catch {}
    const hist = (() => { try { return JSON.parse(localStorage.getItem("ft_ctx_hist") || "{}"); } catch { return {}; } })();
    try { const pg = PAGE.split("#")[0]; hist[pg] = (hist[pg] || 0) + 1; localStorage.setItem("ft_ctx_hist", JSON.stringify(hist)); } catch {}
    if (ok === "0" || !/index\.html$|^$/.test(PAGE.split("#")[0]) && PAGE.split("#")[0] !== "index.html") return;
    const bar = document.createElement("div"); bar.id = "ft-ctx"; bar.setAttribute("role", "status");
    bar.style.cssText = "position:fixed;inset-inline:12px;bottom:calc(84px + env(safe-area-inset-bottom,0px));z-index:7;display:flex;gap:8px;align-items:center;padding:10px 12px;border-radius:14px;background:var(--surface,#151922);border:1px solid var(--line,#2a2f3a);box-shadow:0 8px 24px rgba(0,0,0,.3);font:600 14px system-ui,sans-serif;color:var(--text,#eee);max-width:520px;margin-inline:auto";
    const btn = (t, f) => { const b = document.createElement("button"); b.type = "button"; b.textContent = t; b.style.cssText = "min-height:36px;padding:0 12px;border-radius:10px;border:0;background:var(--primary,#5CCBB8);color:var(--primary-ink,#06201B);font:inherit;font-weight:800"; b.onclick = f; return b; };
    const txt = document.createElement("span"); txt.style.flex = "1";
    const close = () => bar.remove();
    if (ok !== "1") {
      txt.textContent = "להציע דברים לפי השעה ומה שאתם משתמשים בו? הכל נשאר במכשיר.";
      bar.append(txt, btn("כן", () => { try { localStorage.setItem("ft_ctx_ok", "1"); } catch {} close(); ctxHint(); }), btn("לא", () => { try { localStorage.setItem("ft_ctx_ok", "0"); } catch {} close(); }));
    } else {
      let day = ""; try { day = sessionStorage.getItem("ft_ctx_day") || ""; } catch {}
      if (day) return;
      try { sessionStorage.setItem("ft_ctx_day", "1"); } catch {}
      const hr = new Date().getHours(), wide = innerWidth >= 900;
      const m = hist["music.html"] || 0, f = hist["movies.html"] || 0;
      let s;
      if (hr >= 5 && hr < 11) s = m >= f ? ["🌅 בוקר טוב! קצת מוזיקה?", "music.html"] : ["🌅 בוקר טוב! מה חדש בקטלוג?", "movies.html"];
      else if (hr >= 18 || hr < 2) s = wide || f >= m ? ["🌙 ערב טוב. סרט?", "movies.html"] : ["🌙 ערב טוב. פלייליסט רגוע?", "music.html"];
      else s = m > f ? ["🎵 להמשיך מאיפה שהפסקתם?", "music.html"] : ["🎬 להמשיך לצפות?", "movies.html"];
      txt.textContent = s[0];
      const q = new URLSearchParams(location.search).has("app") ? "?app=1" : "";
      bar.append(txt, btn("פתח", () => { location.href = s[1] + q; }), btn("✕", close));
      setTimeout(close, 12000);
    }
    document.body.append(bar);
  }

  load();
  Features.ready = native().then(check).then((m) => {
    try { darkAware(m); } catch {}
    trail("nav", PAGE);
    setTimeout(() => { try { ctxHint(); } catch {} }, 2500);
    try {                                                           // adv_exp_funnels: the page a tap led to = done
      const t = JSON.parse(sessionStorage.getItem("ft_tap") || "null");
      if (t && Date.now() - t.t < 120000 && t.a && location.pathname.endsWith(t.a.split("?")[0])) { sessionStorage.removeItem("ft_tap"); Features.done(t.k); }
    } catch {}
    if (PREVIEW && document.body && !document.getElementById("ft-prev")) {
      const d = document.createElement("div"); d.id = "ft-prev"; d.textContent = "🧪 תצוגה מקדימה: שום שינוי לא נשמר";
      d.style.cssText = "position:fixed;inset-inline:0;top:0;z-index:300;text-align:center;padding:4px;background:#6D28D9;color:#fff;font:700 12px system-ui,sans-serif";
      document.body.append(d);
    }
    const n = m && m.notices && m.notices[0];
    if (n) { if (document.body) showNotice(n); else addEventListener("DOMContentLoaded", () => showNotice(n)); }
    return m;
  });
  start();
})();
