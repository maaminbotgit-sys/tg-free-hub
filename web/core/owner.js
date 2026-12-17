/* 2.31.0: the owner's settings and "⚙️ רץ עכשיו" in the admin app and the movies app.
     Owner.banner({ api, toast, me })   -> the owner's card (🎭 visible genres, 🔞 who sees 18+), or null for anyone else
     Owner.open({ api, toast })         -> the full-screen settings (genres per audience, titles too, allowed users)
     Running.card({ api })              -> a live card of what runs and waits (admins), refreshed every 3 seconds
   The server checks everything again: these screens only show what it allows. */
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
  const ICON = {
    eye: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
    shield: '<path d="M12 3 4 6v6c0 5 3.4 8.4 8 9 4.6-.6 8-4 8-9V6l-8-3Z"/>',
    close: '<path d="M18 6 6 18M6 6l12 12"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4 21v-1a6 6 0 0 1 12 0v1"/>',
    crown: '<path d="m3 7 4 5 5-7 5 7 4-5-2 12H5L3 7Z"/>',
    gear: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1Z"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    filter: '<path d="M3 5h18l-7 8v6l-4-2v-4L3 5Z"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    x: '<path d="M18 6 6 18M6 6l12 12"/>',
    edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
  };
  const icon = (n, cls) => { const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("aria-hidden", "true"); s.setAttribute("class", "ownx-i " + (cls || ""));
    s.innerHTML = ICON[n] || ""; return s; };
  const AUD = [["user", "משתמשים", "user"], ["admin", "מנהלים", "shield"], ["main", "המנהל הראשי", "crown"]];

  let styled = false;
  function css() {
    if (styled) return; styled = true;
    const st = document.createElement("style");
    st.textContent = `
.ownx-i{width:20px;height:20px;flex:none;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.ownx-card{display:flex;align-items:center;gap:14px;padding:14px 16px;margin:0 0 var(--s4,16px);border:1px solid var(--line);border-radius:var(--r-lg,18px);background:var(--surface);color:var(--text)}
.ownx-ico{flex:none;width:44px;height:44px;border-radius:12px;display:grid;place-items:center;background:var(--primary-soft);color:var(--primary)}
.ownx-txt{flex:1;min-width:0}.ownx-txt b{display:block;font-size:var(--t16,16px);line-height:1.3}
.ownx-txt small{display:block;color:var(--muted);font-size:var(--t14,14px);margin-top:2px}
.ownx-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:44px;padding:0 16px;border-radius:12px;border:1px solid transparent;font:inherit;font-weight:700;cursor:pointer;background:var(--primary);color:var(--primary-ink);white-space:nowrap;transition:transform .12s cubic-bezier(.23,1,.32,1),opacity .2s}
.ownx-btn:active{transform:scale(.97)}.ownx-btn:disabled{opacity:.5;cursor:default}
.ownx-btn.ghost{background:transparent;color:var(--text);border-color:var(--line-2)}
.ownx-btn:focus-visible,.ownx-tg:focus-visible,.ownx-x:focus-visible,.ownx-in:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
dialog.ownx{inset:0;margin:0;width:100%;max-width:none;height:100dvh;max-height:none;padding:0;border:0;background:var(--bg);color:var(--text);overscroll-behavior:contain}
dialog.ownx[open]{display:flex;flex-direction:column;animation:ownx-in .3s cubic-bezier(.32,.72,0,1)}
dialog.ownx::backdrop{background:var(--scrim)}
@keyframes ownx-in{from{transform:translateY(24px);opacity:0}}
@media (min-width:760px){dialog.ownx{inset:0;margin:auto;width:min(720px,94vw);height:min(86dvh,900px);border-radius:22px;border:1px solid var(--line);box-shadow:0 30px 80px rgba(0,0,0,.4)}}
@media (prefers-reduced-motion:reduce){dialog.ownx[open]{animation:none}.ownx-btn,.ownx-tg{transition:none}}
.ownx-head{position:sticky;top:0;z-index:2;padding:calc(12px + env(safe-area-inset-top,0px)) 16px 12px;background:var(--bg);border-bottom:1px solid var(--line)}
.ownx-top{display:flex;align-items:center;gap:10px}.ownx-top h2{flex:1;margin:0;font-size:var(--t20,20px);line-height:1.25}
.ownx-x{flex:none;width:44px;height:44px;border-radius:12px;border:0;background:var(--surface);color:var(--text);display:grid;place-items:center;cursor:pointer}
.ownx-tabs{display:flex;gap:6px;margin-top:10px}
.ownx-tab{flex:1;min-height:40px;border-radius:999px;border:1px solid var(--line-2);background:transparent;color:var(--muted);font:inherit;font-weight:600;cursor:pointer}
.ownx-tab[aria-selected="true"]{background:var(--text);color:var(--bg);border-color:transparent}
.ownx-body{flex:1;overflow-y:auto;padding:8px 16px calc(24px + env(safe-area-inset-bottom,0px))}
.ownx-note{margin:12px 0;padding:12px 14px;border-radius:12px;background:var(--surface);border:1px solid var(--line);color:var(--muted);font-size:var(--t14,14px)}
.ownx-legend{display:flex;gap:12px;flex-wrap:wrap;color:var(--muted);font-size:13px;margin:4px 0 8px}
.ownx-legend span{display:inline-flex;align-items:center;gap:4px}.ownx-legend .ownx-i{width:15px;height:15px}
.ownx-row{display:flex;align-items:center;gap:10px;padding:10px 0;border-bottom:1px solid var(--line)}
.ownx-name{flex:1;min-width:0;font-weight:600}.ownx-name small{display:block;color:var(--muted);font-weight:400;font-size:13px;font-variant-numeric:tabular-nums}
.ownx-acts{display:flex;gap:6px;flex:none}
.ownx-tg{display:inline-grid;place-items:center;width:44px;height:44px;border-radius:12px;border:1px solid var(--line-2);background:var(--primary-soft);color:var(--primary);cursor:pointer;transition:background-color .2s,color .2s,transform .12s cubic-bezier(.23,1,.32,1)}
.ownx-tg:active{transform:scale(.94)}
.ownx-tg[aria-pressed="false"]{background:transparent;color:var(--bad);border-style:dashed}
.ownx-tg[aria-pressed="false"] .ownx-i{opacity:.75}
.ownx-tg[aria-busy="true"]{opacity:.6;pointer-events:none}
.ownx-sw{display:flex;align-items:center;gap:12px;padding:14px 0;border-bottom:1px solid var(--line);cursor:pointer}
.ownx-sw input{appearance:none;flex:none;width:48px;height:28px;border-radius:999px;background:var(--line-2);position:relative;cursor:pointer;transition:background .2s}
.ownx-sw input::after{content:"";position:absolute;top:3px;inset-inline-start:3px;width:22px;height:22px;border-radius:50%;background:#fff;transition:inset-inline-start .2s cubic-bezier(.23,1,.32,1)}
.ownx-sw input:checked{background:var(--primary)}.ownx-sw input:checked::after{inset-inline-start:23px}
.ownx-add{display:flex;gap:8px;margin:12px 0}
.ownx-in{flex:1;min-width:0;min-height:46px;padding:0 12px;border-radius:12px;border:1px solid var(--line-2);background:var(--surface);color:inherit;font:inherit;font-size:16px}
.ownx-chip{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px;border:1px solid var(--line);border-radius:12px;margin-top:6px;font-variant-numeric:tabular-nums}
.ownx-empty{text-align:center;color:var(--muted);padding:32px 8px}
.ownx-skel{height:56px;border-radius:12px;margin:8px 0;background:linear-gradient(90deg,var(--surface) 0 40%,var(--raised) 50%,var(--surface) 60% 100%) 0 0/300% 100%;animation:ownx-sh 1.4s linear infinite}
@keyframes ownx-sh{to{background-position:-150% 0}}
.runx{padding:14px 16px;margin:0 0 var(--s4,16px);border:1px solid var(--line);border-radius:var(--r-lg,18px);background:var(--surface)}
.runx h3{display:flex;align-items:center;gap:8px;margin:0 0 8px;font-size:var(--t16,16px)}
.runx-it{padding:8px 0;border-top:1px solid var(--line)}.runx-it:first-of-type{border-top:0}
.runx-l{display:flex;justify-content:space-between;gap:8px;font-weight:600;font-size:var(--t14,14px)}
.runx-l span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.runx-d{color:var(--muted);font-size:13px;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.runx-bar{height:6px;border-radius:999px;background:var(--raised);overflow:hidden;margin-top:6px}
.runx-bar i{display:block;height:100%;background:var(--primary);border-radius:inherit;transition:width .4s cubic-bezier(.23,1,.32,1)}
.runx-meta{color:var(--muted);font-size:13px;margin-top:8px;font-variant-numeric:tabular-nums}
`;
    document.head.append(st);
  }

  /* ------------------------------------------------------------------ the owner's card */
  function banner(opts) {
    if (!opts.me) {                                // not known yet: a slot that fills in for the owner only
      const slot = h("div", { class: "ownx-slot" });
      opts.api("/api/me").then((me) => { if (me && me.is_owner && slot.isConnected) slot.replaceWith(banner({ ...opts, me })); }).catch(() => {});
      return slot;
    }
    if (!opts.me.is_owner) return null;
    css();
    return h("section", { class: "ownx-card", "aria-label": "הגדרות הבעלים" },
      h("span", { class: "ownx-ico" }, icon("eye")),
      h("span", { class: "ownx-txt" }, h("b", {}, "מה רואים המשתמשים"), h("small", {}, "ז'אנרים גלויים ומי רואה תוכן 18+. רק אצלך.")),
      h("button", { class: "ownx-btn", type: "button", onclick: () => open(opts) }, "הגדרות"));
  }

  let dlg = null;
  async function open(opts) {
    css();
    if (dlg) dlg.remove();
    const body = h("div", { class: "ownx-body" }, h("div", { class: "ownx-skel" }), h("div", { class: "ownx-skel" }), h("div", { class: "ownx-skel" }));
    const tabs = [["genres", "🎭 ז'אנרים"], ["adult", "🔞 18+"]];
    let cur = "genres", data = null;
    const tabEls = tabs.map(([id, label]) => h("button", { class: "ownx-tab", role: "tab", type: "button", "aria-selected": String(id === cur),
      onclick: () => { cur = id; tabEls.forEach((b, i) => b.setAttribute("aria-selected", String(tabs[i][0] === cur))); draw(); } }, label));
    dlg = h("dialog", { class: "ownx", "aria-label": "הגדרות הבעלים" },
      h("div", { class: "ownx-head" },
        h("div", { class: "ownx-top" }, h("h2", {}, "מה רואים המשתמשים"),
          h("button", { class: "ownx-x", type: "button", "aria-label": "סגירה", onclick: () => dlg.close() }, icon("close"))),
        h("div", { class: "ownx-tabs", role: "tablist" }, tabEls)),
      body);
    dlg.addEventListener("close", () => { dlg.remove(); dlg = null; });
    document.body.append(dlg);
    dlg.showModal();
    try { data = await opts.api("/api/owner/settings"); }
    catch (e) { body.replaceChildren(h("div", { class: "ownx-empty" }, e.message || "לא הצלחתי לטעון", h("p", {}, h("button", { class: "ownx-btn ghost", onclick: () => open(opts) }, "נסו שוב")))); return; }
    draw();

    function draw() {
      if (!data) return;
      if (cur === "genres") return drawGenres();
      drawAdult();
    }
    function drawGenres() {
      const rows = data.genres.map((g) => {
        const acts = AUD.map(([aud, label, ic]) => {
          const vis = !g.hidden_for.includes(aud);
          const b = h("button", { class: "ownx-tg", type: "button", "aria-pressed": String(vis),
            "aria-label": `${g.name}: ${vis ? "מופיע" : "מוסתר"} ל${label}`, title: `${label}: ${vis ? "מופיע" : "מוסתר"}`,
            onclick: async () => {
              const next = vis ? [...g.hidden_for, aud] : g.hidden_for.filter((x) => x !== aud);
              b.setAttribute("aria-busy", "true");
              try { const r = await opts.api("/api/owner/genres", { method: "PUT", body: { genre: g.id, hidden_for: next } }); g.hidden_for = r.hidden_for; drawGenres(); }
              catch (e) { opts.toast(e.message); b.removeAttribute("aria-busy"); }
            } }, icon(ic));
          return b;
        });
        return h("div", { class: "ownx-row" }, h("div", { class: "ownx-name" }, g.name, h("small", {}, g.count ? `${Number(g.count).toLocaleString("he-IL")} כותרים` : "אין כותרים")),
          h("div", { class: "ownx-acts" }, acts));
      });
      const tt = h("input", { type: "checkbox", checked: data.titles_too, onchange: async () => {
        try { const r = await opts.api("/api/owner/titles-too", { method: "PUT", body: { on: tt.checked } }); data.titles_too = r.titles_too; opts.toast("נשמר"); }
        catch (e) { tt.checked = !tt.checked; opts.toast(e.message); } } });
      body.replaceChildren(
        h("p", { class: "ownx-note" }, "לכל ז'אנר: למי הוא מופיע. כפתור מלא = מופיע, מקווקו = מוסתר. ההסתרה נאכפת בשרת: בקטלוג, בחיפוש, בעמודים ובאפליקציה בטלפון."),
        h("div", { class: "ownx-legend" }, AUD.map(([_a, label, ic]) => h("span", {}, icon(ic), label))),
        h("label", { class: "ownx-sw" }, tt, h("span", {}, "ז'אנר מוסתר מסתיר גם את הכותרים שלו")),
        ...rows);
    }
    function drawAdult() {
      const inp = h("input", { class: "ownx-in", inputmode: "numeric", placeholder: "מזהה משתמש (מספר)", "aria-label": "מזהה משתמש להוספה" });
      const save = async (uids) => {
        try { const r = await opts.api("/api/owner/adult", { method: "PUT", body: { uids } }); data.adult_allowed = r.adult_allowed; drawAdult(); }
        catch (e) { opts.toast(e.message); }
      };
      const list = data.adult_allowed.length ? data.adult_allowed.map((u) => h("div", { class: "ownx-chip" }, h("span", {}, u),
        h("button", { class: "ownx-btn ghost", type: "button", onclick: () => save(data.adult_allowed.filter((x) => x !== u)) }, "הסרה")))
        : [h("p", { class: "ownx-empty" }, "אף אחד לא מאושר. רק את/ה רואה קבצים שסומנו 18+.")];
      body.replaceChildren(
        h("p", { class: "ownx-note" }, "רק הבעלים רואה קבצים שסומנו 18+, ורק משתמשים שאושרו כאן בשמם. לאף מנהל, גם לא למנהל הראשי, אין ז'אנר ארוטי. תוכן מיני עם קטינים, או חשד לכך, חסום לכולם ואין דרך לאשר אותו."),
        h("div", { class: "ownx-add" }, inp, h("button", { class: "ownx-btn", type: "button", onclick: () => {
          const v = parseInt(inp.value, 10); if (!v || v < 1) return opts.toast("כתבו מזהה משתמש במספרים");
          save([...new Set([...data.adult_allowed, v])]); } }, icon("plus"), "הוספה")),
        ...list);
    }
  }

  /* ------------------------------------------------------------------ ⚙️ רץ עכשיו */
  function card(opts) {
    css();
    const list = h("div", {}, h("div", { class: "ownx-skel" }));
    const meta = h("div", { class: "runx-meta" });
    const el = h("section", { class: "runx", "aria-label": "רץ עכשיו", "aria-live": "polite" }, h("h3", {}, icon("gear"), "רץ עכשיו"), list, meta);
    let t = null;
    const tick = async () => {
      if (!el.isConnected && t) { clearTimeout(t); return; }
      try {
        const s = await opts.api("/api/admin/running");
        const items = [...s.running, ...s.queued];
        list.replaceChildren(...(items.length ? items.slice(0, 12).map((i) => h("div", { class: "runx-it" },
          h("div", { class: "runx-l" }, h("span", {}, `${i.status === "queued" ? "🕒" : "⏳"} ${i.name} · ${i.label}`),
            h("span", {}, i.progress != null ? `${Math.round(i.progress * 100)}%` : "")),
          i.detail ? h("div", { class: "runx-d" }, i.detail) : null,
          i.progress != null ? h("div", { class: "runx-bar", role: "progressbar", "aria-valuenow": Math.round(i.progress * 100), "aria-valuemin": 0, "aria-valuemax": 100 },
            h("i", { style: `width:${Math.round(i.progress * 100)}%` })) : null)) : [h("p", { class: "runx-d" }, "אין כרגע משימות שרצות או ממתינות.")]));
        const g = s.governor || {};
        meta.textContent = [g.rate ? `קצב החשבון: ${g.rate} בקשות בשנייה` : "", g.halted_for ? `⛔️ עצור עוד ${Math.ceil(g.halted_for / 60)} דקות` : "",
          `סריקות במקביל: עד ${s.lanes.scan}`].filter(Boolean).join(" · ");
      } catch (e) { list.replaceChildren(h("p", { class: "runx-d" }, e.message || "לא הצלחתי לטעון")); }
      if (el.isConnected || !t) t = setTimeout(tick, 3000);
    };
    tick();
    return el;
  }

  window.Owner = { banner, open };
  window.Running = { card };
  window.OwnerUI = { h, icon, css };            // shared by review.js (2.32.0) and the next screens
})();
