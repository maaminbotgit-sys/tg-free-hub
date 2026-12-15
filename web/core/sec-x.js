/* Wave 8 C in the pages: the one-time terms consent, the 🚩 content report, the 18+ question, my data / forget me.
   Every piece checks its switch on the server too. */
(function () {
  "use strict";
  const on = (k) => !!(window.Features && Features.on(k));
  const BASE = ((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "");
  const tg = window.Telegram && Telegram.WebApp;
  function hd() {
    const h = { "Content-Type": "application/json" };
    try { if (tg && tg.initData) h["X-Init-Data"] = tg.initData; else { const t = localStorage.getItem("hub_token"); if (t) h.Authorization = "Bearer " + t; } } catch {}
    return h;
  }
  async function call(path, opts = {}) {
    const r = await fetch(BASE + path, { ...opts, headers: hd(), body: opts.body ? JSON.stringify(opts.body) : undefined });
    let d = {}; try { d = await r.json(); } catch {}
    if (!r.ok) throw new Error(d.detail || "שגיאה " + r.status);
    return d;
  }
  const signedIn = () => { try { return !!((tg && tg.initData) || localStorage.getItem("hub_token")); } catch { return false; } };
  const say = (m) => (window.UX ? UX.toast(m) : alert(m));
  const el = (tag, attrs, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) { if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else if (v != null && v !== false) e.setAttribute(k, v === true ? "" : v); }
    for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(c));
    return e;
  };
  const BTN = "min-height:46px;padding:0 14px;border-radius:12px;border:1px solid var(--line-2,var(--line));background:var(--surface);color:var(--text);font:inherit;font-weight:700;cursor:pointer";
  function sheet(title, kids, closable = true) {
    const scrim = el("div", { style: "position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:120" });
    const s = el("div", { role: "dialog", "aria-modal": "true", "aria-label": title, style: "position:fixed;inset-inline:0;bottom:0;z-index:121;max-height:85vh;overflow:auto;background:var(--bg);color:var(--text);border-radius:18px 18px 0 0;padding:18px 16px calc(18px + env(safe-area-inset-bottom,0px));display:grid;gap:10px" },
      el("b", { style: "font-size:18px" }, title), ...kids);
    const close = () => { scrim.remove(); s.remove(); };
    if (closable) scrim.addEventListener("click", close);
    document.body.append(scrim, s);
    return close;
  }

  /* terms_privacy_pages: once, before using the apps */
  let asked = false;
  async function consent() {
    if (asked || !on("terms_privacy_pages") || !signedIn()) return;
    asked = true;
    let d; try { d = await call("/api/me/sec"); } catch { return; }
    if (!d.consent_needed) return;
    let close;
    const ok = el("button", { type: "button", style: BTN + ";background:var(--primary);color:var(--primary-ink,#fff);border:0", onclick: async () => {
      try { await call("/api/me/consent", { method: "POST" }); close(); } catch (e) { say(e.message); } } }, "✅ קראתי ואני מסכים/ה");
    close = sheet("📜 לפני שמתחילים", [el("p", { style: "margin:0;line-height:1.6" }, "השימוש בבוט ובאפליקציות כפוף ל",
      el("a", { href: "terms.html", target: "_blank" }, "תנאי השימוש"), " ול", el("a", { href: "privacy.html", target: "_blank" }, "מדיניות הפרטיות"), "."), ok], false);
  }

  /* content_report: a 🚩 button for a title / song / comment */
  function reportButton(kind, ref, label = "🚩 דיווח על תוכן") {
    if (!on("content_report")) return null;
    return el("button", { type: "button", style: BTN, onclick: async () => {
      let d; try { d = await call("/api/me/sec"); } catch (e) { return say(e.message); }
      const note = el("textarea", { rows: "2", placeholder: "פרטים (לא חובה)", "aria-label": "פרטים", style: "width:100%;border-radius:12px;border:1px solid var(--line-2,var(--line));background:var(--surface);color:var(--text);padding:10px;font:inherit" });
      let close;
      const opts = Object.entries(d.reasons || {}).map(([k, l]) => el("button", { type: "button", style: BTN + ";text-align:start", onclick: async () => {
        try { await call("/api/report", { method: "POST", body: { kind, ref, reason: k, note: note.value } }); close(); say("🚩 הדיווח נשלח למנהל. תודה!"); } catch (e) { say(e.message); } } }, l));
      close = sheet("🚩 מה הבעיה?", [...opts, note]);
    } }, label);
  }

  /* age_gate: an 18+ title asks once */
  function ageGate(onOk) {
    let close;
    close = sheet("🔞 תוכן למבוגרים", [el("p", { style: "margin:0" }, "הכותר הזה מסומן לגיל 18 ומעלה. אפשר להמשיך רק אם את/ה מעל גיל 18."),
      el("button", { type: "button", style: BTN + ";background:var(--primary);color:var(--primary-ink,#fff);border:0", onclick: async () => {
        try { await call("/api/me/age-confirm", { method: "POST" }); close(); onOk && onOk(); } catch (e) { say(e.message); } } }, "אני מעל גיל 18"),
      el("button", { type: "button", style: BTN, onclick: () => close() }, "חזרה")]);
  }

  /* data_export_user + privacy_forget_me: for the "my area" page */
  function privacyBox() {
    const box = el("div", { style: "display:grid;gap:8px" });
    if (on("data_export_user")) box.append(el("button", { type: "button", style: BTN, onclick: async () => {
      const r = await fetch(BASE + "/api/me/data", { headers: hd() }); if (!r.ok) return say("לא הצליח");
      const a = el("a", { href: URL.createObjectURL(await r.blob()), download: "my-data.json" }); document.body.append(a); a.click(); a.remove();
    } }, "📦 הורדת כל המידע שלי"));
    if (on("privacy_forget_me")) box.append(el("button", { type: "button", style: BTN + ";color:#E5484D", onclick: async () => {
      if (!window.confirm("למחוק את כל ההיסטוריה והמידע האישי שלך (רשימות, חיפושים, שיחות, התראות)? החשבון עצמו נשאר. אי אפשר לבטל.")) return;
      try { const r = await call("/api/me/forget", { method: "POST" }); say(`🗑 נמחקו ${Object.values(r.deleted || {}).reduce((a, b) => a + b, 0)} רשומות`); } catch (e) { say(e.message); }
    } }, "🗑 מחיקת כל המידע האישי שלי"));
    return box.children.length ? box : null;
  }

  window.SECX = { reportButton, ageGate, privacyBox, consent };
  if (window.Features) Features.subscribe(() => { if (document.body) setTimeout(consent, 800); });
})();
