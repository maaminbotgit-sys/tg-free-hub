/* Wave 10: the bot's own Android apps (Capacitor). Loaded by every page; it does nothing in a browser or in Telegram,
   and each part only runs while its switch is on (and its plugin is in the installed app).
   ApkX.native            true inside the Android app
   ApkX.videoMode(on, el)  the trailer player: keep awake, immersive, picture in picture, landscape = full screen
   ApkX.nowPlaying(t, on)  the music player: lock screen info and the background audio service
   ApkX.notify(t, body)    a local notification (asks for permission gently, once)
   ApkX.confirmDownload(n) a warning before a big download on cellular data
   ApkX.offline            songs saved on the device (IndexedDB), with a size limit
   ApkX.unlockAdmin()      fingerprint / face before the admin panel                                          */
(function () {
  "use strict";
  const CAP = window.Capacitor;
  const NATIVE = !!(CAP && CAP.isNativePlatform && CAP.isNativePlatform());
  const P = (n) => (NATIVE && CAP.Plugins && CAP.Plugins[n]) || null;
  const on = (k) => !!(window.Features && Features.on(k));
  const PAGE = location.pathname.split("/").pop() || "index.html";
  const KIND = PAGE === "music.html" ? "music" : PAGE === "movies.html" ? "movies" : "admin";
  const BASE = ((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "");
  const ls = { get: (k) => { try { return localStorage.getItem(k); } catch { return null; } }, set: (k, v) => { try { localStorage.setItem(k, v); } catch {} } };
  function hd(json) {
    const h = { "X-Requested-With": "hub" };
    if (json) h["Content-Type"] = "application/json";
    const tg = window.Telegram && Telegram.WebApp;
    if (tg && tg.initData) h["X-Init-Data"] = tg.initData; else { const t = ls.get("hub_token"); if (t) h.Authorization = "Bearer " + t; }
    return h;
  }
  const post = (path, body) => fetch(BASE + path, { method: "POST", headers: hd(true), body: JSON.stringify(body), keepalive: true }).catch(() => null);
  function toast(msg, act) {
    if (window.UX && UX.toast && !act) return UX.toast(msg);
    let el = document.getElementById("apkx-toast");
    if (!el) { el = document.createElement("div"); el.id = "apkx-toast"; el.setAttribute("role", "status"); document.body.append(el); }
    el.style.cssText = "position:fixed;inset-inline:12px;bottom:calc(84px + env(safe-area-inset-bottom,0px));z-index:400;display:flex;gap:8px;align-items:center;padding:10px 14px;" +
      "border-radius:14px;background:var(--surface,#151922);color:var(--text,#eee);border:1px solid var(--line,#2a2f3a);box-shadow:0 8px 24px rgba(0,0,0,.35);font:600 14px system-ui,sans-serif;max-width:520px;margin-inline:auto";
    el.replaceChildren();
    const s = document.createElement("span"); s.style.flex = "1"; s.textContent = msg; el.append(s);
    if (act) { const b = document.createElement("button"); b.type = "button"; b.textContent = act.label; b.style.cssText = "min-height:36px;padding:0 12px;border-radius:10px;border:0;background:var(--primary,#5CCBB8);color:var(--primary-ink,#06201B);font:inherit;font-weight:800"; b.onclick = () => { el.remove(); act.run(); }; el.append(b); }
    clearTimeout(el._t); el._t = setTimeout(() => el.remove(), act ? 7000 : 2600);
  }
  async function appInfo() { try { const A = P("App"); return A ? await A.getInfo() : null; } catch { return null; } }

  /* ------------------------------------------------------------------ apk_crash_report (also in the browser view of the app) */
  let sent = 0;
  function report(msg, stack) {
    if (!on("apk_crash_report") || sent >= 10 || !msg) return;
    sent++;
    appInfo().then((i) => post("/api/client-log", { msg: String(msg).slice(0, 400), stack: String(stack || "").slice(0, 2000), page: PAGE,
      version: i ? `${i.version} (${i.build})` : "web", model: (navigator.userAgent.match(/\(([^)]+)\)/) || ["", ""])[1].slice(0, 60) }));
  }
  addEventListener("error", (e) => report(e.message, e.error && e.error.stack));
  addEventListener("unhandledrejection", (e) => { const r = e.reason || {}; if (r && (r.auth || r.offline)) return; report(r.message || String(r), r.stack); });

  /* ------------------------------------------------------------------ the back button */
  let backAt = 0;
  function topDialog() {
    const d = [...document.querySelectorAll("[role=dialog],[role=alertdialog],.sheet2,.ux-sheet")].filter((x) => x.isConnected && x.offsetParent !== null);
    return d[d.length - 1] || null;
  }
  function closeTop() {
    const d = topDialog(); if (!d) return false;
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    setTimeout(() => {
      if (!d.isConnected) return;
      const scrims = [...document.querySelectorAll(".scrim,.scrim2,.ux-scrim,[class*=scrim]")].filter((x) => x.isConnected);
      const close = d.querySelector("[aria-label=סגירה],[aria-label=סגור],.d-close");
      if (close) close.click(); else if (scrims.length) scrims[scrims.length - 1].click(); else d.remove();
    }, 40);
    return true;
  }
  function backButton() {
    const A = P("App");
    if (!A || !(on("apk_smart_back") || on("apk_double_back_exit"))) return;
    A.addListener("backButton", () => {
      if (on("apk_smart_back") && closeTop()) return;
      const home = history.length <= 1;
      if (!home && on("apk_smart_back")) { history.back(); return; }
      if (on("apk_double_back_exit")) {
        if (Date.now() - backAt < 2000) { A.exitApp(); return; }
        backAt = Date.now(); toast("לחצו שוב כדי לצאת"); return;
      }
      if (on("apk_smart_back")) { if (confirm("לצאת מהאפליקציה?")) A.exitApp(); return; }
      if (!home) history.back(); else A.exitApp();
    });
  }

  /* ------------------------------------------------------------------ deep links, push */
  function openUrl(url) {
    try {
      const u = new URL(url);
      if (u.host !== location.host || u.pathname + u.search === location.pathname + location.search) return;
      location.href = u.pathname + u.search + u.hash;
    } catch {}
  }
  function deepLinks() {                     // apk_deep_links, and shortcuts_home_screen (a long press on the icon)
    const A = P("App");
    if (!A || !(on("apk_deep_links") || on("shortcuts_home_screen"))) return;
    A.addListener("appUrlOpen", (e) => openUrl(e.url));
    if (A.getLaunchUrl) A.getLaunchUrl().then((r) => r && r.url && openUrl(r.url)).catch(() => {});
  }
  /* shortcuts_home_screen inside Telegram: the mini app on the home screen (Bot API 8.0) */
  function homeScreen() {
    const tg = window.Telegram && Telegram.WebApp;
    if (!tg || !tg.initData || !on("shortcuts_home_screen") || !tg.addToHomeScreen || !tg.checkHomeScreenStatus || ls.get("apkx_home_asked")) return;
    try {
      tg.checkHomeScreenStatus((st) => {
        if (st !== "missing") return;
        ls.set("apkx_home_asked", "1");
        toast("להוסיף קיצור למסך הבית?", { label: "הוספה", run: () => tg.addToHomeScreen() });
      });
    } catch {}
  }
  /* share_target: a link or text shared to the app from another app */
  async function takeShare() {
    const H = P("HubNative");
    if (!H || !on("share_target")) return;
    let t = "";
    try { t = ((await H.takeShare()) || {}).text || ""; } catch { return; }
    t = String(t).trim(); if (!t) return;
    const link = (t.match(/https?:\/\/\S+/) || [""])[0];
    if (typeof window.onHubShare === "function") window.onHubShare(t, link);
    else toast("התקבל: " + (link || t).slice(0, 60));
  }
  async function pushSetup(explicit) {
    const N = P("PushNotifications");
    if (!N || !on("apk_push_fcm")) return false;
    try {
      let st = await N.checkPermissions();
      if (st.receive === "prompt" || st.receive === "prompt-with-rationale") {
        if (!explicit) {                                  // gently: ask in the page first, the system dialog only after "yes"
          if (ls.get("apkx_push_asked")) return false;
          ls.set("apkx_push_asked", "1");
          toast("לקבל התראות על סרטים ושירים חדשים?", { label: "כן", run: () => pushSetup(true) });
          return false;
        }
        st = await N.requestPermissions();
      }
      if (st.receive !== "granted") return false;
      N.addListener("registration", (t) => post("/api/app/push-token", { token: t.value, app: KIND }));
      N.addListener("pushNotificationActionPerformed", (a) => { const u = a && a.notification && a.notification.data && a.notification.data.url; if (u) location.href = u; });
      await N.register();
      return true;
    } catch { return false; }
  }

  /* ------------------------------------------------------------------ local notifications (apk_local_notifs) */
  let notifId = 1;
  async function notify(title, body) {
    const L = P("LocalNotifications");
    if (!L || !on("apk_local_notifs")) return false;
    try {
      let st = await L.checkPermissions();
      if (st.display !== "granted") {
        if (ls.get("apkx_ln_asked")) return false;
        ls.set("apkx_ln_asked", "1");
        return new Promise((ok) => toast("להציג התראה כשמשהו מסתיים?", { label: "כן", run: async () => { st = await L.requestPermissions(); ok(st.display === "granted" ? notify(title, body) : false); } }));
      }
      await L.schedule({ notifications: [{ id: (Date.now() % 100000) * 10 + (notifId++ % 10), title: String(title).slice(0, 60), body: String(body || "").slice(0, 200) }] });
      return true;
    } catch { return false; }
  }

  /* ------------------------------------------------------------------ splash, bars, edges */
  function splash() { const S = P("SplashScreen"); if (S && (on("apk_native_splash") || on("splash_branding"))) { try { S.hide(); } catch {} } }
  function bars() {
    const H = P("HubNative");
    if (!H || !on("apk_statusbar_theme")) return;
    const paint = () => {
      const light = document.documentElement.dataset.theme === "light";
      const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim() || (light ? "#F2F1EC" : "#0D0F14");
      H.bars({ color: /^#[0-9a-f]{6}$/i.test(bg) ? bg : (light ? "#F2F1EC" : "#0D0F14"), light }).catch(() => {});
    };
    paint();
    new MutationObserver(paint).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "class"] });
  }
  function edges() {
    if (!on("apk_edge_polish") || document.getElementById("apkx-edge")) return;
    const st = document.createElement("style"); st.id = "apkx-edge";
    st.textContent = "html{--safe-l:env(safe-area-inset-left,0px);--safe-r:env(safe-area-inset-right,0px)}" +
      ".top,nav,#tabs,.tabs,.mini,#toast,.sheet,.sheet2,.ux-sheet{padding-left:max(var(--safe-l),var(--pl,0px));padding-right:max(var(--safe-r),var(--pr,0px))}" +
      ".wrap,main{padding-left:max(var(--safe-l),16px);padding-right:max(var(--safe-r),16px)}" +
      "#tabs,.tabs,nav[role=tablist]{padding-bottom:max(env(safe-area-inset-bottom,0px),4px)}" +
      ".sheet2,.ux-sheet{padding-bottom:calc(16px + env(safe-area-inset-bottom,0px))}";
    document.head.append(st);
  }

  /* ------------------------------------------------------------------ the service worker (apk_service_worker) */
  async function sw() {
    if (!("serviceWorker" in navigator)) return;
    const want = on("apk_service_worker") && (NATIVE || new URLSearchParams(location.search).has("app"));
    try {
      const regs = await navigator.serviceWorker.getRegistrations();
      if (want && !regs.length) await navigator.serviceWorker.register(BASE + "/sw.js", { scope: (BASE || "") + "/" });
      if (!want) for (const r of regs) if ((r.active && r.active.scriptURL.endsWith("/sw.js")) || (r.installing && r.installing.scriptURL.endsWith("/sw.js"))) await r.unregister();
    } catch {}
  }

  /* ------------------------------------------------------------------ the network: data saver + cellular warning */
  let conn = null;
  async function network() {
    const N = P("Network");
    try { if (N) conn = await N.getStatus(); } catch {}
    if (N) { try { N.addListener("networkStatusChange", (s) => { conn = s; dataSaver(); }); } catch {} }
    dataSaver();
  }
  function cellular() {
    if (conn) return conn.connectionType === "cellular";
    const c = navigator.connection; return !!(c && (c.type === "cellular" || c.saveData));
  }
  function dataSaver() {
    const want = on("apk_data_saver") && (cellular() || !!(navigator.connection && navigator.connection.saveData));
    window.DATA_SAVER = want;
    document.documentElement.classList.toggle("data-saver", want);
  }
  async function confirmDownload(bytes, what) {
    if (!on("apk_network_aware") || !cellular()) return true;
    const limit = 50 * 1048576;
    if ((bytes || 0) < limit) return true;
    return confirm(`אתם בגלישה סלולרית. להוריד ${what || "את הקובץ"} (${Math.round(bytes / 1048576)}MB)?`);
  }

  /* ------------------------------------------------------------------ video mode: the trailer player */
  let wake = null, rotHandler = null;
  async function videoMode(onFlag, el) {
    const H = P("HubNative");
    if (on("apk_keep_awake")) {
      try { if (onFlag && navigator.wakeLock) wake = await navigator.wakeLock.request("screen"); else if (wake) { wake.release(); wake = null; } } catch {}
      if (H) H.keepAwake({ on: !!onFlag }).catch(() => {});
    }
    if (H && on("apk_immersive")) H.immersive({ on: !!onFlag }).catch(() => {});
    if (H && on("apk_pip_video")) H.autoPip({ on: !!onFlag }).catch(() => {});
    if (on("apk_rotate_fullscreen") && screen.orientation) {
      if (rotHandler) { screen.orientation.removeEventListener("change", rotHandler); rotHandler = null; }
      if (onFlag && el) {
        rotHandler = () => {
          const land = /landscape/.test(screen.orientation.type);
          try { if (land && !document.fullscreenElement && el.requestFullscreen) el.requestFullscreen().catch(() => {}); else if (!land && document.fullscreenElement) document.exitFullscreen().catch(() => {}); } catch {}
        };
        screen.orientation.addEventListener("change", rotHandler);
      } else if (document.fullscreenElement) { try { document.exitFullscreen(); } catch {} }
    }
  }
  function castButton(url) {
    if (!on("apk_cast")) return null;
    const b = document.createElement("button"); b.type = "button"; b.className = "btn ghost block"; b.style.marginTop = "8px";
    b.textContent = "📺 הצגה בטלוויזיה (Cast)"; b.setAttribute("aria-label", "הצגה בטלוויזיה");
    b.onclick = () => { location.href = url; };       // opens YouTube / Chrome, where Cast is built in
    return b;
  }

  /* ------------------------------------------------------------------ music: lock screen + background audio */
  let svcOn = false, svcT = null;
  function nowPlaying(t, playing) {
    if (on("apk_media_session") && "mediaSession" in navigator && t) {
      try {
        navigator.mediaSession.metadata = new MediaMetadata({ title: t.title || "", artist: t.artist || "", album: t.album || "",
          artwork: t.cover ? [96, 256, 512].map((s) => ({ src: t.cover, sizes: `${s}x${s}`, type: "image/jpeg" })) : [] });
        navigator.mediaSession.playbackState = playing ? "playing" : "paused";
      } catch {}
    }
    const H = P("HubNative");
    if (!H || !on("apk_bg_audio")) return;
    clearTimeout(svcT);
    if (playing && t) { H.audioService({ on: true, title: t.title || "", text: t.artist || "" }).catch(() => {}); svcOn = true; }
    else if (svcOn) svcT = setTimeout(() => { H.audioService({ on: false }).catch(() => {}); svcOn = false; }, 60000);   // a short pause keeps it
  }

  /* ------------------------------------------------------------------ songs on the device (apk_offline_songs) */
  const DB = "hub_offline", ST = "songs";
  function idb() { return new Promise((ok, bad) => { const r = indexedDB.open(DB, 1); r.onupgradeneeded = () => r.result.createObjectStore(ST, { keyPath: "id" }); r.onsuccess = () => ok(r.result); r.onerror = () => bad(r.error); }); }
  async function tx(mode, fn) { const db = await idb(); return new Promise((ok, bad) => { const t = db.transaction(ST, mode); const s = t.objectStore(ST); const out = fn(s); t.oncomplete = () => ok(typeof IDBRequest !== "undefined" && out instanceof IDBRequest ? out.result : out); t.onerror = () => bad(t.error); }); }
  const offline = {
    get enabled() { return on("apk_offline_songs") && "indexedDB" in window; },
    limitMB() { return Number(ls.get("apkx_off_limit") || 500); },
    async list() { if (!this.enabled) return []; return tx("readonly", (s) => s.getAll()).then((r) => (r || []).map((x) => ({ id: x.id, title: x.title, artist: x.artist, size: x.size, ts: x.ts }))); },
    async used() { return (await this.list()).reduce((n, x) => n + (x.size || 0), 0); },
    async has(id) { if (!this.enabled) return false; return !!(await tx("readonly", (s) => s.getKey(id))); },
    async url(id) {
      if (!this.enabled) return null;
      const rec = await tx("readonly", (s) => s.get(id)); return rec && rec.blob ? URL.createObjectURL(rec.blob) : null;
    },
    async save(t, src) {
      if (!this.enabled) return false;
      const r = await fetch(src, { headers: hd(false) });
      if (!r.ok) throw new Error("ההורדה נכשלה");
      const size = Number(r.headers.get("content-length") || 0);
      if (!(await confirmDownload(size, `"${t.title}"`))) return false;
      if ((await this.used()) + size > this.limitMB() * 1048576) throw new Error(`נגמר המקום ששמרתם לשירים (${this.limitMB()}MB). אפשר למחוק שירים או להגדיל.`);
      const blob = await r.blob();
      await tx("readwrite", (s) => s.put({ id: t.id, title: t.title, artist: t.artist || "", cover: t.cover || "", size: blob.size, ts: Date.now(), blob }));
      return true;
    },
    async remove(id) { return tx("readwrite", (s) => s.delete(id)); },
    async clear() { return tx("readwrite", (s) => s.clear()); },
  };

  /* ------------------------------------------------------------------ the admin panel behind a fingerprint (apk_biometric) */
  let unlockedAt = 0;
  async function unlockAdmin() {
    if (!on("apk_biometric") || !NATIVE) return true;
    const B = P("BiometricAuth");
    if (!B) return true;                                     // an older app without the plugin: as before
    if (Date.now() - unlockedAt < 5 * 60000) return true;
    try {
      const c = await B.checkBiometry();
      if (!c || !c.isAvailable) return true;                  // no fingerprint on this phone: nothing to ask
      await B.authenticate({ reason: "כניסה לפאנל הניהול", cancelTitle: "ביטול", allowDeviceCredential: true, androidTitle: "פאנל הניהול" });
      unlockedAt = Date.now();
      return true;
    } catch { return false; }
  }

  /* ------------------------------------------------------------------ share + clipboard */
  function share() {
    const S = P("Share");
    if (!S || !on("apk_native_share")) return;
    navigator.share = (d) => S.share({ title: d && d.title, text: d && d.text, url: d && d.url, dialogTitle: "שיתוף" });
    navigator.canShare = () => true;
  }
  async function clipboardHint() {
    const C = P("Clipboard");
    if (!C || !on("apk_clipboard_hint")) return;
    try {
      const r = await C.read(); const v = String((r && r.value) || "").trim();
      if (!v || v.length > 300) return;
      const m = v.match(/[?&#](?:start=|m=)(?:mv_)?(\d{1,9})/) || v.match(/\/movie\/(\d{1,9})/);
      if (!m || !/t\.me\/|movies\.html/.test(v)) return;
      const seen = (ls.get("apkx_clip_seen") || "").split(",");
      if (seen.includes(m[1])) return;
      ls.set("apkx_clip_seen", [...seen.slice(-30), m[1]].join(","));
      toast("יש בלוח קישור לכותר. לפתוח?", { label: "פתח", run: () => { location.href = "movies.html" + (location.search.includes("app") ? "?app=1" : "") + "#m=" + m[1]; } });
    } catch {}
  }

  /* ------------------------------------------------------------------ updates (apk_update_check / apk_force_update) */
  async function updates() {
    if (!NATIVE || !(on("apk_update_check") || on("apk_force_update"))) return;
    const info = await appInfo(); if (!info) return;
    let d; try { d = await (await fetch(BASE + "/api/app/apps", { cache: "no-store" })).json(); } catch { return; }
    const mine = Number(info.build || 0), latest = (d.apps || {})[KIND], min = Number(((d.min_builds || {})[KIND]) || 0);
    if (on("apk_force_update") && min && mine < min) return block(latest);
    if (on("apk_update_check") && latest && Number(latest.build) > mine && ls.get("apkx_upd_seen") !== String(latest.build)) {
      ls.set("apkx_upd_seen", String(latest.build));
      toast(`יש גרסה חדשה (${latest.version})`, { label: "להורדה", run: () => { location.href = latest.url; } });
    }
  }
  function block(latest) {
    const w = document.createElement("div"); w.setAttribute("role", "alertdialog"); w.setAttribute("aria-modal", "true"); w.setAttribute("aria-label", "נדרש עדכון");
    w.style.cssText = "position:fixed;inset:0;z-index:500;display:grid;place-items:center;padding:24px;background:var(--bg,#0D0F14);color:var(--text,#eee);text-align:center;font:16px/1.6 system-ui,sans-serif";
    const c = document.createElement("div"); c.style.maxWidth = "340px";
    const h = document.createElement("h2"); h.textContent = "⬆️ צריך לעדכן את האפליקציה"; h.style.margin = "0 0 8px";
    const p = document.createElement("p"); p.textContent = "הגרסה הזו ישנה מדי ולא עובדת יותר עם השרת. העדכון לוקח דקה, וכל מה ששמרתם נשאר."; p.style.cssText = "margin:0 0 20px;color:var(--muted,#aaa)";
    const b = document.createElement("button"); b.type = "button"; b.textContent = "להורדת העדכון";
    b.style.cssText = "width:100%;min-height:52px;border:0;border-radius:14px;background:var(--primary,#5CCBB8);color:var(--primary-ink,#06201B);font:inherit;font-weight:800";
    b.onclick = () => { if (latest && latest.url) location.href = latest.url; };
    c.append(h, p, b); w.append(c); document.body.append(w); b.focus();
  }

  /* ------------------------------------------------------------------ start */
  async function init() {
    if (window.Features && Features.ready) { try { await Features.ready; } catch {} }
    edges(); sw();
    if (!NATIVE) { homeScreen(); return; }
    document.documentElement.classList.add("apk");
    splash(); bars(); backButton(); deepLinks(); share(); network(); updates();
    setTimeout(() => pushSetup(false), 4000);
    takeShare(); addEventListener("hubshare", takeShare);
    const A = P("App");
    if (A) A.addListener("resume", () => { clipboardHint(); updates(); });
    setTimeout(clipboardHint, 1500);
  }
  window.ApkX = { native: NATIVE, videoMode, castButton, nowPlaying, notify, confirmDownload, offline, unlockAdmin, pushSetup, report,
    get dataSaver() { return !!window.DATA_SAVER; } };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
