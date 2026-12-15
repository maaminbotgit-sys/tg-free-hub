/* Signing in outside Telegram (the Android app, or a phone browser): one tap of approval in the bot.
   Inside Telegram this file does nothing (Telegram already says who you are).
   Uses the page's own design tokens and classes (.btn, .spin): no styles of its own beyond the layout. */
(function () {
  "use strict";
  const KEY = "hub_token", PENDING = "hub_login_code";
  const store = {
    get(k) { try { return localStorage.getItem(k) || ""; } catch { return ""; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch {} },
    del(k) { try { localStorage.removeItem(k); } catch {} },
    sget(k) { try { return sessionStorage.getItem(k) || ""; } catch { return ""; } },
    sset(k, v) { try { v ? sessionStorage.setItem(k, v) : sessionStorage.removeItem(k); } catch {} },
  };
  const inTelegram = () => !!(window.Telegram && Telegram.WebApp && Telegram.WebApp.initData);

  function el(tag, attrs, ...kids) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
    }
    for (const c of kids.flat()) if (c != null) e.append(c.nodeType ? c : document.createTextNode(c));
    return e;
  }
  function openExternal(url) {
    // the Android app (Capacitor) hands addresses outside the site to Telegram; a browser opens a new tab
    if (window.Capacitor) { location.href = url; return; }
    const w = window.open(url, "_blank", "noopener");
    if (!w) location.href = url;
  }

  const css = `.al-wrap{min-height:100dvh;display:grid;place-items:center;padding:calc(24px + env(safe-area-inset-top,0px)) 24px calc(24px + env(safe-area-inset-bottom,0px))}
.al-card{width:100%;max-width:380px;display:grid;justify-items:center;text-align:center;gap:12px}
.al-card img{width:88px;height:88px;border-radius:22px;box-shadow:0 10px 30px rgba(0,0,0,.35)}
.al-card h1{margin:8px 0 0;font-size:30px;font-weight:800;line-height:1.15}
.al-card p{margin:0;color:var(--muted);font-size:16px;line-height:1.65;max-width:34ch}
.al-card .btn{width:100%;margin-top:12px}
.al-steps{display:grid;gap:8px;margin:6px 0 0;padding:0;list-style:none;text-align:start;width:100%;color:var(--muted);font-size:14px}
.al-steps li{display:flex;gap:10px;align-items:center}
.al-steps b{display:grid;place-items:center;flex:none;width:24px;height:24px;border-radius:50%;background:var(--raised);color:var(--text);font-size:12px}
.al-wait{display:flex;align-items:center;gap:10px;color:var(--text);font-weight:600;min-height:48px}
.al-err{color:var(--danger);font-size:14px;min-height:20px}`;

  async function call(base, path, opts) {
    const r = await fetch(base + path, opts);
    let d = {}; try { d = await r.json(); } catch {}
    if (!r.ok) throw Object.assign(new Error(d.detail || "שגיאה " + r.status), { status: r.status });
    return d;
  }

  window.AppLogin = {
    token: () => store.get(KEY),
    needed: () => !inTelegram() && !store.get(KEY),
    signOut() { store.del(KEY); },
    show({ root, title, icon, base = "", onDone }) {
      if (!document.getElementById("al-css")) document.head.append(el("style", { id: "al-css" }, css));
      const err = el("p", { class: "al-err", role: "alert" });
      const body = el("div", { class: "al-card" });
      root.replaceChildren(el("div", { class: "al-wrap" }, body));
      let timer = null, [code, url] = (store.sget(PENDING) + " ").split(" ");

      function idle(msg) {
        clearInterval(timer); store.sset(PENDING, "");
        err.textContent = msg || "";
        body.replaceChildren(
          el("img", { src: icon, alt: "", width: "88", height: "88" }),
          el("h1", {}, title),
          el("p", {}, "נכנסים פעם אחת דרך הבוט בטלגרם, ומאז האפליקציה זוכרת אתכם."),
          el("ol", { class: "al-steps" },
            el("li", {}, el("b", {}, "1"), "לוחצים על הכפתור, וטלגרם נפתחת"),
            el("li", {}, el("b", {}, "2"), "בבוט לוחצים \"כן, זה אני\""),
            el("li", {}, el("b", {}, "3"), "חוזרים לכאן: הכניסה קורית לבד")),
          el("button", { class: "btn primary", onclick: start }, "כניסה דרך טלגרם"), codeBtn, err);
      }
      /* link_devices: a 6-digit code from a device that is already signed in */
      const codeBtn = el("button", { class: "btn quiet", style: "display:none", onclick: () => withCode() }, "יש לי קוד ממכשיר אחר");
      call(base, "/api/auth/code").then((r) => { if (r.enabled) codeBtn.style.display = ""; }).catch(() => {});
      function withCode() {
        const inp = el("input", { class: "al-code", inputmode: "numeric", maxlength: "6", placeholder: "000000", "aria-label": "הקוד", autocomplete: "one-time-code",
          style: "font-size:28px;letter-spacing:8px;text-align:center;width:100%;min-height:56px;border-radius:12px;border:1px solid var(--line-2,#444);background:var(--surface,#151922);color:var(--text,#eee)" });
        const go = el("button", { class: "btn primary", onclick: async () => {
          go.disabled = true;
          try { const r = await call(base, "/api/auth/code", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ code: inp.value }) });
            store.set(KEY, r.token); onDone && onDone(); }
          catch (e) { err.textContent = e.message; go.disabled = false; }
        } }, "כניסה");
        body.replaceChildren(el("img", { src: icon, alt: "", width: "88", height: "88" }), el("h1", {}, "כניסה עם קוד"),
          el("p", {}, "במכשיר שכבר מחובר: האזור שלי ← חשבון ← \"קוד לחיבור מכשיר\" (או /linkcode בבוט)."), inp, go,
          el("button", { class: "btn quiet", onclick: () => idle() }, "חזרה"), err);
        inp.focus();
      }
      function waiting() {
        body.replaceChildren(
          el("img", { src: icon, alt: "", width: "88", height: "88" }),
          el("h1", {}, "מחכים לאישור בבוט"),
          el("div", { class: "al-wait", role: "status" }, el("span", { class: "spin", "aria-hidden": "true" }), "לחצו בבוט \"כן, זה אני\""),
          el("button", { class: "btn ghost", onclick: () => url && openExternal(url) }, "פתיחת הבוט שוב"),
          el("button", { class: "btn quiet", onclick: () => idle() }, "ביטול"), err);
      }
      async function poll() {
        if (!code) return;
        try {
          const r = await call(base, "/api/auth/link/" + encodeURIComponent(code));
          if (r.status === "ok") {
            clearInterval(timer); store.sset(PENDING, ""); store.set(KEY, r.token);
            onDone && onDone();
          } else if (r.status === "denied") idle("הכניסה נדחתה בבוט.");
        } catch (e) {
          if (e.status === 404) idle("הבקשה פגה. נסו שוב.");
        }
      }
      async function start(ev) {
        const b = ev && ev.currentTarget; if (b) { b.disabled = true; b.replaceChildren(el("span", { class: "spin" }), "פותח את טלגרם…"); }
        try {
          const r = await call(base, "/api/auth/link", { method: "POST" });
          code = r.code; url = r.url; store.sset(PENDING, code + " " + url);
          waiting(); openExternal(url);
          clearInterval(timer); timer = setInterval(poll, 2000);
        } catch (e) { idle(e.message === "Failed to fetch" ? "אין חיבור לשרת. בדקו את האינטרנט ונסו שוב." : e.message); }
      }
      document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); });
      if (code) { waiting(); clearInterval(timer); timer = setInterval(poll, 2000); poll(); } else idle();
    },
  };
})();
