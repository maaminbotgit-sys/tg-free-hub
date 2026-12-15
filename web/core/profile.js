/* The account on every page (wave 6 D). Each piece is a switch (Features.on) and does nothing while it is off.
   multi_profiles + profile_pin  a "who is watching?" screen; the chosen profile goes with every /api call (X-Profile)
   prefs_cloud_sync              display / design / sound choices follow the user to every device
   unread_badge                  a 🔔 with the number of unread notifications in the header
   report_problem                the last errors of the page are kept, to be attached to a problem report       */
(function () {
  "use strict";
  const tg = window.Telegram && Telegram.WebApp;
  const on = (k) => !!(window.Features && Features.on(k));
  const BASE = ((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "");
  const PKEY = "hub_profile", SYNC = ["ux_prefs", "ux_design", "mx_audio"];

  /* ---------------- every /api call carries the chosen profile */
  const ofetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    try {
      const url = typeof input === "string" ? input : (input && input.url) || "";
      const prof = localStorage.getItem(PKEY);
      if (prof && /\/api\//.test(url) && (url.startsWith("/") || url.startsWith(BASE) || url.startsWith(location.origin))) {
        init = init || {};
        const hd = new Headers(init.headers || (typeof input !== "string" && input.headers) || {});
        if (!hd.has("X-Profile")) hd.set("X-Profile", prof);
        init = { ...init, headers: hd };
      }
    } catch {}
    return ofetch(input, init);
  };
  function auth() {
    const hd = { "Content-Type": "application/json" };
    if (tg && tg.initData) hd["X-Init-Data"] = tg.initData;
    else { try { const t = localStorage.getItem("hub_token"); if (t) hd.Authorization = "Bearer " + t; } catch {} }
    return hd;
  }
  async function call(path, opts = {}) {
    const r = await fetch(BASE + path, { ...opts, headers: auth(), body: opts.body ? JSON.stringify(opts.body) : undefined });
    let d = {}; try { d = await r.json(); } catch {}
    if (!r.ok) throw Object.assign(new Error(d.detail || "שגיאה " + r.status), { status: r.status });
    return d;
  }
  const signedIn = () => !!((tg && tg.initData) || (() => { try { return localStorage.getItem("hub_token"); } catch { return ""; } })());

  /* ---------------- report_problem: keep the last errors of this tab */
  function keepErr(msg) { try { const a = JSON.parse(sessionStorage.getItem("err_log") || "[]"); a.push({ t: Date.now(), m: String(msg).slice(0, 300), p: location.pathname }); sessionStorage.setItem("err_log", JSON.stringify(a.slice(-10))); } catch {} }
  addEventListener("error", (e) => keepErr(e.message || "error"));
  addEventListener("unhandledrejection", (e) => keepErr((e.reason && e.reason.message) || e.reason || "promise"));

  /* ---------------- multi_profiles: who is watching? */
  let picked = false;
  async function picker(force) {
    if (!on("multi_profiles") || !signedIn() || picked) return;
    if (!force && sessionStorage.getItem("profile_chosen")) return;
    picked = true;
    let items = [];
    try { items = (await call("/api/account/profiles")).items; } catch { picked = false; return; }
    if (!items.length) { sessionStorage.setItem("profile_chosen", "1"); picked = false; return; }
    const css = ".pf-ov{position:fixed;inset:0;z-index:250;background:var(--bg,#0D0F14);color:var(--text,#eee);display:grid;place-items:center;padding:24px;direction:rtl}" +
      ".pf-ov h2{text-align:center;margin:0 0 20px;font-size:24px}.pf-grid{display:flex;flex-wrap:wrap;gap:18px;justify-content:center;max-width:520px}" +
      ".pf-b{display:grid;justify-items:center;gap:8px;background:none;border:0;color:inherit;font:inherit;cursor:pointer;min-width:96px}" +
      ".pf-a{width:84px;height:84px;border-radius:22px;display:grid;place-items:center;font-size:44px;background:var(--surface,#151922);border:2px solid var(--line-2,#333)}" +
      ".pf-b:focus-visible .pf-a,.pf-b:hover .pf-a{border-color:var(--primary,#5CCBB8)}.pf-b small{color:var(--muted,#999)}";
    if (!document.getElementById("pf-css")) { const st = document.createElement("style"); st.id = "pf-css"; st.textContent = css; document.head.append(st); }
    const ov = document.createElement("div"); ov.className = "pf-ov"; ov.setAttribute("role", "dialog"); ov.setAttribute("aria-label", "מי צופה?");
    const box = document.createElement("div");
    const h2 = document.createElement("h2"); h2.textContent = "מי צופה?";
    const grid = document.createElement("div"); grid.className = "pf-grid";
    const btn = (label, avatar, sub, fn) => { const b = document.createElement("button"); b.className = "pf-b";
      const a = document.createElement("span"); a.className = "pf-a"; a.textContent = avatar; const n = document.createElement("b"); n.textContent = label;
      b.append(a, n); if (sub) { const s = document.createElement("small"); s.textContent = sub; b.append(s); } b.onclick = fn; return b; };
    const done = (hdr) => { try { hdr ? localStorage.setItem(PKEY, hdr) : localStorage.removeItem(PKEY); sessionStorage.setItem("profile_chosen", "1"); } catch {} ov.remove(); picked = false; location.reload(); };
    grid.append(btn("החשבון הראשי", "👤", "", () => done("")));
    for (const p of items) grid.append(btn(p.name, p.avatar || "🙂", p.kids ? "ילדים" + (p.kids !== "on" ? " " + p.kids : "") : p.pin ? "🔒" : "", async () => {
      let pin = "";
      if (p.pin) { pin = prompt("קוד PIN של " + p.name + ":") || ""; if (!pin) return; }
      try { done((await call(`/api/account/profiles/${p.id}/enter`, { method: "POST", body: { pin } })).header); }
      catch (e) { alert(e.message); }
    }));
    box.append(h2, grid); ov.append(box); document.body.append(ov);
  }

  /* ---------------- prefs_cloud_sync */
  let pushT = null, syncing = false;
  const oset = Storage.prototype.setItem;
  Storage.prototype.setItem = function (k, v) {
    oset.call(this, k, v);
    if (this === localStorage && SYNC.includes(k) && !syncing && on("prefs_cloud_sync")) { clearTimeout(pushT); pushT = setTimeout(push, 1500); }
  };
  function snapshot() { const d = {}; for (const k of SYNC) { try { const v = localStorage.getItem(k); if (v) d[k] = JSON.parse(v); } catch {} } return d; }
  async function push() {
    if (!signedIn()) return;
    const ts = Date.now() / 1000;
    try { await call("/api/account/prefs", { method: "PUT", body: { data: snapshot(), ts } }); oset.call(localStorage, "sync_ts", String(ts)); } catch {}
  }
  let pulled = false;
  async function pull() {
    if (pulled || !on("prefs_cloud_sync") || !signedIn()) return;
    pulled = true;
    try {
      const r = await call("/api/account/prefs");
      const mine = Number(localStorage.getItem("sync_ts") || 0);
      if (r.ts > mine && r.data && Object.keys(r.data).length) {
        syncing = true;
        let changed = false;
        for (const k of SYNC) if (r.data[k]) { const v = JSON.stringify(r.data[k]); if (localStorage.getItem(k) !== v) { oset.call(localStorage, k, v); changed = true; } }
        oset.call(localStorage, "sync_ts", String(r.ts));
        syncing = false;
        if (changed && !sessionStorage.getItem("sync_reloaded")) { sessionStorage.setItem("sync_reloaded", "1"); location.reload(); }
      } else if (!r.ts) push();
    } catch { syncing = false; }
  }

  /* ---------------- unread_badge */
  let bell = null;
  async function badge() {
    const top = document.getElementById("top") || document.querySelector("header");
    if (!on("unread_badge") || !on("notif_center") || !signedIn() || !top || /me\.html/.test(location.pathname)) { if (bell) { bell.remove(); bell = null; } return; }
    if (!bell) {
      bell = document.createElement("a"); bell.className = "icon-btn"; bell.id = "bellBtn"; bell.href = "me.html" + (location.search.includes("app=1") ? "?app=1" : "") + "#notifs";
      bell.style.cssText = "position:relative;display:inline-grid;place-items:center;min-width:44px;min-height:44px;text-decoration:none;color:inherit;font-size:19px";
      bell.textContent = "🔔"; bell.setAttribute("aria-label", "התראות");
      const ref = top.querySelector(".icon-btn"); ref ? ref.before(bell) : top.append(bell);
    }
    try {
      const n = (await call("/api/notifs/unread")).unread;
      let dot = bell.querySelector("i");
      if (n && !dot) { dot = document.createElement("i"); dot.style.cssText = "position:absolute;top:4px;inset-inline-end:2px;min-width:18px;height:18px;padding:0 4px;border-radius:9px;background:#E5484D;color:#fff;font:700 11px/18px system-ui;font-style:normal;text-align:center"; bell.append(dot); }
      if (dot) { dot.textContent = n > 99 ? "99+" : String(n); dot.hidden = !n; }
      bell.setAttribute("aria-label", n ? `התראות: ${n} שלא נקראו` : "התראות");
    } catch {}
  }

  window.Profile = { picker: () => picker(true), current: () => { try { return localStorage.getItem(PKEY) || ""; } catch { return ""; } }, errors: () => { try { return JSON.parse(sessionStorage.getItem("err_log") || "[]"); } catch { return []; } } };
  function tick() { picker(false); pull(); badge(); }
  if (window.Features) Features.subscribe(() => { if (document.body) tick(); });
  addEventListener("DOMContentLoaded", tick);
  setInterval(badge, 60000);
})();
