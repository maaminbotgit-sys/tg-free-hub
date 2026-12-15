/* content_sources (2.30.0): the admin's Telegram groups, searchable, each with 🎬 movies / 🎵 music switches.
   Used by the admin app (index.html), the movies app and the music app:
     Sources.banner({ api, toast, kind })  -> a card ("where do the movies come from") that opens the picker, or null
     Sources.open({ api, toast, kind })     -> the full-screen picker
   kind: "movies" | "music" | "" (which switch leads). Admins only; the server enforces it as well. */
(function () {
  const KEY = "content_sources";
  const on = () => !!(window.Features && Features.on && Features.on(KEY));
  const fmt = (n) => (n == null ? "" : Number(n).toLocaleString("he-IL"));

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

  const ICON = {
    film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
    music: '<path d="M9 18V5l11-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="17" cy="16" r="3"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    close: '<path d="M18 6 6 18M6 6l12 12"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 4v5h-5"/>',
    users: '<path d="M16 19v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1"/><circle cx="9" cy="7" r="4"/><path d="M22 19v-1a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/>',
    channel: '<path d="M3 11v2a1 1 0 0 0 1 1h2l5 4V6L6 10H4a1 1 0 0 0-1 1Z"/><path d="M15.5 8.5a5 5 0 0 1 0 7M18.5 5.5a9 9 0 0 1 0 13"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    chev: '<path d="m15 18-6-6 6-6"/>',
  };
  const icon = (n, cls) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("fill", "none"); s.setAttribute("stroke", "currentColor");
    s.setAttribute("stroke-width", "2"); s.setAttribute("stroke-linecap", "round"); s.setAttribute("stroke-linejoin", "round");
    s.setAttribute("aria-hidden", "true"); s.setAttribute("class", "srcx-i " + (cls || "")); s.innerHTML = ICON[n] || ""; return s; };

  let styled = false;
  function css() {
    if (styled) return; styled = true;
    const st = document.createElement("style");
    st.textContent = `
.srcx-banner{display:flex;align-items:center;gap:14px;padding:14px 16px;margin:0 0 var(--s4,16px);border:1px solid var(--line,#2a2f39);
  border-radius:var(--r-lg,16px);background:linear-gradient(135deg,var(--primary-soft,rgba(90,140,255,.14)),transparent 70%),var(--surface,#151922);color:var(--text,#eef0f3)}
.srcx-banner .srcx-ico{flex:none;width:44px;height:44px;border-radius:12px;display:grid;place-items:center;background:var(--primary-soft,rgba(90,140,255,.16));color:var(--primary,#7aa2ff)}
.srcx-banner .srcx-ico .srcx-i{width:22px;height:22px}
.srcx-banner b{display:block;font-size:var(--t16,16px);line-height:1.3}
.srcx-banner small{display:block;color:var(--muted,#a3aab6);font-size:var(--t14,14px);margin-top:2px}
.srcx-banner .srcx-txt{flex:1;min-width:0}
.srcx-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:44px;padding:0 16px;border-radius:12px;border:1px solid transparent;
  font:inherit;font-weight:600;cursor:pointer;background:var(--primary,#7aa2ff);color:var(--primary-ink,#0b1020);white-space:nowrap;
  transition:transform .12s cubic-bezier(.23,1,.32,1),background-color .2s ease,opacity .2s ease;-webkit-tap-highlight-color:transparent}
.srcx-btn:active{transform:scale(.97)}.srcx-btn:disabled{opacity:.5;cursor:default}
.srcx-btn.ghost{background:transparent;color:var(--text,#eef0f3);border-color:var(--line-2,#3a404c)}
.srcx-btn:focus-visible,.srcx-tg:focus-visible,.srcx-chip:focus-visible,.srcx-x:focus-visible,.srcx-q:focus-visible{outline:2px solid var(--primary,#7aa2ff);outline-offset:2px}
dialog.srcx{inset:0;margin:0;width:100%;max-width:none;height:100dvh;max-height:none;padding:0;border:0;background:var(--bg,#0c0f14);color:var(--text,#eef0f3);
  overscroll-behavior:contain}
dialog.srcx[open]{display:flex;flex-direction:column;animation:srcx-in .32s cubic-bezier(.32,.72,0,1)}
dialog.srcx::backdrop{background:var(--scrim,rgba(0,0,0,.55))}
@keyframes srcx-in{from{transform:translateY(24px);opacity:0}}
@media (min-width:760px){dialog.srcx{inset:auto;margin:auto;width:min(720px,94vw);height:min(86dvh,900px);border-radius:var(--r-xl,22px);border:1px solid var(--line,#2a2f39);box-shadow:0 30px 80px rgba(0,0,0,.45)}}
@media (prefers-reduced-motion:reduce){dialog.srcx[open]{animation:none}.srcx-btn,.srcx-tg{transition:none}}
.srcx-head{position:sticky;top:0;z-index:2;padding:calc(12px + var(--safe-t,env(safe-area-inset-top,0px))) 16px 12px;background:var(--bg,#0c0f14);border-bottom:1px solid var(--line,#2a2f39)}
.srcx-top{display:flex;align-items:center;gap:10px}
.srcx-top h2{flex:1;margin:0;font-size:var(--t20,20px);line-height:1.25}
.srcx-sub{color:var(--muted,#a3aab6);font-size:var(--t14,14px);margin:2px 0 10px}
.srcx-x{flex:none;width:44px;height:44px;border-radius:12px;border:0;background:var(--surface,#151922);color:var(--text,#eef0f3);display:grid;place-items:center;cursor:pointer}
.srcx-x .srcx-i{width:20px;height:20px}
.srcx-sbar{display:flex;align-items:center;gap:8px;min-height:46px;padding-inline:12px;border:1px solid var(--line-2,#3a404c);border-radius:12px;background:var(--surface,#151922)}
.srcx-sbar .srcx-i{width:18px;height:18px;color:var(--muted,#a3aab6);flex:none}
.srcx-q{flex:1;min-width:0;min-height:44px;border:0;background:transparent;color:inherit;font:inherit;font-size:16px;outline:none}
.srcx-q::-webkit-search-cancel-button{-webkit-appearance:none}
.srcx-chips{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;margin-top:10px;padding-bottom:2px}
.srcx-chips::-webkit-scrollbar{display:none}
.srcx-chip{flex:none;min-height:36px;padding:0 14px;border-radius:999px;border:1px solid var(--line-2,#3a404c);background:transparent;color:var(--muted,#a3aab6);font:inherit;font-size:var(--t14,14px);cursor:pointer}
.srcx-chip[aria-pressed="true"]{background:var(--text,#eef0f3);color:var(--bg,#0c0f14);border-color:transparent;font-weight:600}
.srcx-body{flex:1;overflow-y:auto;padding:8px 16px calc(24px + var(--safe-b,env(safe-area-inset-bottom,0px)))}
.srcx-note{margin:12px 0;padding:12px 14px;border-radius:12px;background:var(--surface,#151922);border:1px solid var(--line,#2a2f39);color:var(--muted,#a3aab6);font-size:var(--t14,14px)}
.srcx-note b{color:var(--text,#eef0f3)}
.srcx-list{list-style:none;margin:0;padding:0}
.srcx-row{display:flex;align-items:center;gap:12px;padding:12px 0;border-bottom:1px solid var(--line,#2a2f39)}
.srcx-av{flex:none;width:44px;height:44px;border-radius:50%;display:grid;place-items:center;font-weight:700;font-size:18px;background:var(--raised,#1d2230);color:var(--muted,#a3aab6)}
.srcx-row.lit .srcx-av{background:var(--primary-soft,rgba(90,140,255,.16));color:var(--primary,#7aa2ff)}
.srcx-main{flex:1;min-width:0}
.srcx-name{display:flex;align-items:center;gap:6px;font-weight:600;line-height:1.3}
.srcx-name span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.srcx-name .srcx-i{width:14px;height:14px;flex:none;color:var(--muted,#a3aab6)}
.srcx-meta{color:var(--muted,#a3aab6);font-size:13px;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-variant-numeric:tabular-nums}
.srcx-acts{display:flex;gap:6px;flex:none}
.srcx-tg{display:inline-flex;align-items:center;gap:6px;min-height:40px;min-width:44px;padding:0 12px;border-radius:999px;border:1px solid var(--line-2,#3a404c);
  background:transparent;color:var(--muted,#a3aab6);font:inherit;font-size:var(--t14,14px);font-weight:600;cursor:pointer;
  transition:background-color .2s ease,color .2s ease,border-color .2s ease,transform .12s cubic-bezier(.23,1,.32,1)}
.srcx-tg .srcx-i{width:16px;height:16px}
.srcx-tg .srcx-ck{width:14px;height:14px;stroke-width:3}
dialog.srcx:focus{outline:none}
.srcx-tg:active{transform:scale(.96)}
.srcx-tg[aria-pressed="true"]{background:var(--primary,#7aa2ff);border-color:transparent;color:var(--primary-ink,#0b1020)}
.srcx-tg[aria-busy="true"]{pointer-events:none;opacity:.75}
.srcx-tg[aria-busy="true"] .srcx-i{animation:srcx-spin .9s linear infinite}
@keyframes srcx-spin{to{transform:rotate(360deg)}}
.srcx-confirm{display:flex;align-items:center;gap:8px;flex-wrap:wrap;font-size:var(--t14,14px);margin-top:8px;color:var(--text,#eef0f3)}
.srcx-more{display:flex;justify-content:center;padding:16px 0}
.srcx-skel{height:68px;border-bottom:1px solid var(--line,#2a2f39);display:flex;align-items:center;gap:12px}
.srcx-skel i{display:block;border-radius:8px;background:linear-gradient(90deg,var(--surface,#151922) 0 40%,var(--raised,#1d2230) 50%,var(--surface,#151922) 60% 100%) 0 0/300% 100%;animation:srcx-sh 1.4s linear infinite}
@keyframes srcx-sh{to{background-position:-150% 0}}
.srcx-empty{text-align:center;color:var(--muted,#a3aab6);padding:48px 16px}
.srcx-empty .srcx-i{width:40px;height:40px;margin:0 auto 10px;display:block;opacity:.7}
@media (max-width:420px){.srcx-tg .srcx-l{display:none}.srcx-tg{padding:0 10px}}
`;
    document.head.append(st);
  }

  /* the banner: where movies / songs come from, with the button that opens the picker */
  function banner(opts) {
    if (!on()) {                                   // the switches may still be loading: a slot that fills in when they arrive
      if (!(window.Features && Features.ready)) return null;
      const slot = h("div", { class: "srcx-slot" });
      Features.ready.then(() => { if (on() && slot.isConnected) slot.replaceWith(banner(opts)); }).catch(() => {});
      return slot;
    }
    css();
    const kind = opts.kind || "";
    const sub = h("small", {}, kind === "music" ? "בחרו מאילו קבוצות בטלגרם הבוט לוקח שירים" : kind === "movies" ? "בחרו מאילו קבוצות בטלגרם הבוט לוקח סרטים" : "בחרו מאילו קבוצות בטלגרם הבוט לוקח סרטים ושירים");
    const el = h("section", { class: "srcx-banner", "aria-label": "קבוצות המקור" },
      h("span", { class: "srcx-ico" }, icon(kind === "music" ? "music" : kind === "movies" ? "film" : "users")),
      h("span", { class: "srcx-txt" }, h("b", {}, kind === "music" ? "מאיפה מגיעים השירים?" : kind === "movies" ? "מאיפה מגיעים הסרטים?" : "קבוצות לסרטים ולמוזיקה"), sub),
      h("button", { class: "srcx-btn", type: "button", onclick: () => open(opts) }, "בחירת קבוצות"));
    opts.api("/api/admin/sources?lite=1").then((r) => {
      const t = r.totals || {};
      const n = (x, what) => (x === 1 ? `קבוצת ${what} אחת` : x ? `${fmt(x)} קבוצות ${what}` : `עוד אין קבוצות ${what}`);
      sub.textContent = kind === "music" ? n(t.music, "מוזיקה") : kind === "movies" ? n(t.movies, "סרטים")
        : `🎬 ${n(t.movies, "סרטים")} · 🎵 ${n(t.music, "מוזיקה")}`;
    }).catch(() => {});
    return el;
  }

  /* the picker */
  let dlg = null;
  function open(opts) {
    if (!on()) return;
    css();
    const kind = opts.kind || "";
    const S = { q: "", f: "", show: 60, data: null, poll: null, confirm: null, seq: 0 };
    if (dlg) dlg.remove();
    const q = h("input", { class: "srcx-q", type: "search", enterkeyhint: "search", placeholder: "חיפוש לפי שם, @שם משתמש או מזהה", "aria-label": "חיפוש קבוצה", autocomplete: "off" });
    const sub = h("p", { class: "srcx-sub" }, "טוען את הקבוצות מהחשבון שלך…");
    const chips = h("div", { class: "srcx-chips", role: "group", "aria-label": "סינון" });
    const body = h("div", { class: "srcx-body" });
    const close = () => { clearInterval(S.poll); dlg.close(); };
    dlg = h("dialog", { class: "srcx", "aria-labelledby": "srcx-title", dir: "rtl" },
      h("div", { class: "srcx-head" },
        h("div", { class: "srcx-top" },
          h("h2", { id: "srcx-title" }, kind === "music" ? "קבוצות למוזיקה" : kind === "movies" ? "קבוצות לסרטים" : "קבוצות לסרטים ולמוזיקה"),
          h("button", { class: "srcx-x", type: "button", "aria-label": "רענון הרשימה מהחשבון", onclick: () => load(true) }, icon("refresh")),
          h("button", { class: "srcx-x", type: "button", "aria-label": "סגירה", onclick: close }, icon("close"))),
        sub, h("label", { class: "srcx-sbar" }, icon("search"), q), chips),
      body);
    dlg.addEventListener("close", () => { clearInterval(S.poll); dlg.remove(); dlg = null; });
    dlg.addEventListener("click", (e) => { if (e.target === dlg) close(); });
    document.body.append(dlg);
    dlg.setAttribute("tabindex", "-1");
    dlg.showModal();
    dlg.focus();                       // no focus ring on the first button when the picker opens
    const FILTERS = [["", "הכול"], ["movies", "🎬 בסרטים"], ["music", "🎵 במוזיקה"], ["groups", "👥 קבוצות"], ["channels", "📣 ערוצים"]];
    const drawChips = () => chips.replaceChildren(...FILTERS.map(([v, l]) => h("button", { class: "srcx-chip", type: "button", "aria-pressed": String(S.f === v),
      onclick: () => { S.f = v; S.show = 60; drawChips(); draw(); } }, l)));
    drawChips();
    let t; q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(() => { S.q = q.value.trim(); S.show = 60; draw(); }, 160); });

    body.replaceChildren(h("div", {}, ...Array.from({ length: 7 }, () => h("div", { class: "srcx-skel" },
      h("i", { style: "width:44px;height:44px;border-radius:50%" }), h("span", { style: "flex:1;display:grid;gap:8px" }, h("i", { style: "height:14px;width:60%" }), h("i", { style: "height:12px;width:35%" }))))));

    async function load(refresh) {
      const my = ++S.seq;
      try {
        const r = await opts.api("/api/admin/sources" + (refresh ? "?refresh=1" : ""));
        if (my !== S.seq) return;
        S.data = r; draw();
        clearInterval(S.poll);
        if (r.groups.some((g) => g.busy)) S.poll = setInterval(() => load(false), 4000);
      } catch (e) { if (my === S.seq) body.replaceChildren(h("div", { class: "srcx-note" }, e.message)); }
    }

    function match(g) {
      const ql = S.q.toLowerCase().replace(/^@/, "");
      if (ql && !((g.title || "").toLowerCase().includes(ql) || (g.username || "").toLowerCase().includes(ql) || String(g.id).includes(ql))) return false;
      if (S.f === "movies") return g.movies;
      if (S.f === "music") return g.music;
      if (S.f === "groups") return !g.channel;
      if (S.f === "channels") return g.channel;
      return true;
    }

    function draw() {
      const r = S.data; if (!r) return;
      const T = r.totals || {};
      sub.textContent = r.configured ? `${fmt(T.all)} קבוצות וערוצים בחשבון · 🎬 ${fmt(T.movies)} לסרטים · 🎵 ${fmt(T.music)} למוזיקה` : "החשבון לא מחובר";
      const notes = [];
      if (!r.configured) notes.push(h("div", { class: "srcx-note" }, h("b", {}, "צריך לחבר את חשבון הטלגרם שלך."), " הבוט קורא את הקבוצות דרך החשבון שלך. בבוט: שלחו ", h("bdi", {}, "/login"), " ועקבו אחרי ההוראות."));
      if (r.error) notes.push(h("div", { class: "srcx-note" }, r.error));
      if (r.configured && !r.stores.music && kind !== "movies") notes.push(h("div", { class: "srcx-note" }, h("b", {}, "למוזיקה צריך ערוץ מחסן."), " בבוט: ⚙️ ניהול ← 🎬 תוכן ← 📦 ערוצי המחסן."));
      const list = r.groups.filter(match);
      const shown = list.slice(0, S.show);
      const items = shown.map(row);
      body.replaceChildren(...notes,
        list.length ? h("ul", { class: "srcx-list" }, items) : r.configured ? h("div", { class: "srcx-empty" }, icon("search"), S.q ? "לא נמצאה קבוצה בשם הזה." : "אין כאן קבוצות.") : null,
        list.length > S.show ? h("div", { class: "srcx-more" }, h("button", { class: "srcx-btn ghost", type: "button", onclick: () => { S.show += 80; draw(); } }, `עוד ${fmt(list.length - S.show)} קבוצות`)) : null);
    }

    function row(g) {
      const meta = [];
      if (g.username) meta.push(h("bdi", { dir: "ltr" }, "@" + g.username));
      if (g.members) meta.push(`${fmt(g.members)} חברים`);
      if (g.videos != null) meta.push(`${fmt(g.videos)} סרטונים`);
      if (g.movies && g.movie_titles) meta.push(`${fmt(g.movie_titles)} כותרים בקטלוג`);
      if (g.music && g.songs) meta.push(`${fmt(g.songs)} שירים`);
      if (g.busy) meta.unshift(g.busy === "music" ? "⏳ מייבא שירים…" : "⏳ קורא את הקבוצה…");
      if (!g.member) meta.push("לא בחשבון");
      const letter = (g.title || "?").trim().charAt(0) || "?";
      const tg = (what, label, ic) => {
        const lit = !!g[what];
        return h("button", { class: "srcx-tg", type: "button", "aria-pressed": String(lit), "aria-busy": g.busy && ((what === "movies" && g.busy === "sync") || (what === "music" && g.busy === "music")) ? "true" : null,
          "aria-label": `${label}: ${lit ? "מופעל, להסרה" : "כבוי, להוספה"} · ${g.title}`,
          onclick: () => lit ? ask(g, what) : setIt(g, what, true) }, icon(ic), h("span", { class: "srcx-l" }, label), lit ? icon("check", "srcx-ck") : null);
      };
      const pair = kind === "music" ? [tg("music", "מוזיקה", "music"), tg("movies", "סרטים", "film")] : [tg("movies", "סרטים", "film"), tg("music", "מוזיקה", "music")];
      const li = h("li", { class: "srcx-row" + (g.movies || g.music ? " lit" : "") },
        h("span", { class: "srcx-av", "aria-hidden": "true" }, letter),
        h("div", { class: "srcx-main" },
          h("div", { class: "srcx-name" }, icon(g.channel ? "channel" : "users"), h("span", {}, g.title)),
          h("div", { class: "srcx-meta" }, meta.length ? meta.flatMap((m, i) => (i ? [" · ", m] : [m])) : (g.channel ? "ערוץ" : "קבוצה")),
          S.confirm && S.confirm.id === g.id ? h("div", { class: "srcx-confirm", role: "alert" },
            S.confirm.what === "movies" ? "להסיר מהסרטים? כותרים שהגיעו רק ממנה יוסתרו." : "להסיר מהמוזיקה? שירים שעוד לא נוגנו יוסרו.",
            h("button", { class: "srcx-btn", type: "button", onclick: () => { const w = S.confirm.what; S.confirm = null; setIt(g, w, false); } }, "הסרה"),
            h("button", { class: "srcx-btn ghost", type: "button", onclick: () => { S.confirm = null; draw(); } }, "ביטול")) : null),
        h("div", { class: "srcx-acts" }, pair));
      return li;
    }
    function ask(g, what) { S.confirm = { id: g.id, what }; draw(); }

    async function setIt(g, what, val) {
      const prev = g[what];
      g[what] = val; if (val) g.busy = what === "movies" ? "sync" : "music";
      draw();
      try {
        const r = await opts.api(`/api/admin/sources/${g.id}`, { method: "POST", body: { [what]: val } });
        const res = r[what] || {};
        if (opts.toast) opts.toast(res.text || "נשמר");
        if (window.Telegram && Telegram.WebApp && Telegram.WebApp.HapticFeedback) try { Telegram.WebApp.HapticFeedback.notificationOccurred("success"); } catch (e) { /* older client */ }
        load(false);
      } catch (e) {
        g[what] = prev; g.busy = ""; draw();
        if (opts.toast) opts.toast(e.message);
      }
    }
    load(false);
  }

  window.Sources = { banner, open, enabled: on };
})();
