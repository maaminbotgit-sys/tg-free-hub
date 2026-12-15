/* ✨ החדשים (2.30.0): the recent ideas (waves 9 and 10 + latest) in three groups, each switch one tap.
     QuickNew.card({ api, toast, compact })  -> a card element (loads itself)
   Switching goes through /api/admin/features/bulk (with_deps + force), so a needed idea comes along, and
   every change can be undone with /api/admin/features/undo. Admins only; the server enforces it. */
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

  let styled = false;
  function css() {
    if (styled) return; styled = true;
    const st = document.createElement("style");
    st.textContent = `
.qn{border:1px solid var(--line,#2a2f39);border-radius:var(--r-lg,16px);background:var(--surface,#151922);color:var(--text,#eef0f3);margin:0 0 var(--s4,16px);overflow:hidden}
.qn-head{display:flex;align-items:center;gap:12px;padding:14px 16px;background:linear-gradient(135deg,var(--primary-soft,rgba(90,140,255,.14)),transparent 70%)}
.qn-head .qn-badge{flex:none;width:44px;height:44px;border-radius:12px;display:grid;place-items:center;font-size:22px;background:var(--primary-soft,rgba(90,140,255,.16))}
.qn-head b{display:block;font-size:var(--t16,16px);line-height:1.3}
.qn-head small{display:block;color:var(--muted,#a3aab6);font-size:var(--t14,14px);margin-top:2px}
.qn-head .qn-txt{flex:1;min-width:0}
.qn-g{border-top:1px solid var(--line,#2a2f39)}
.qn-gh{display:flex;align-items:center;gap:10px;width:100%;min-height:56px;padding:10px 16px;border:0;background:none;color:inherit;font:inherit;text-align:start;cursor:pointer;-webkit-tap-highlight-color:transparent}
.qn-gh:focus-visible,.qn-sw:focus-visible,.qn-mini:focus-visible{outline:2px solid var(--primary,#7aa2ff);outline-offset:-2px}
.qn-gh .qn-gt{flex:1;min-width:0}
.qn-gh .qn-gt b{display:block;font-size:var(--t15,15px)}
.qn-gh .qn-gt small{display:block;color:var(--muted,#a3aab6);font-size:var(--t13,13px);margin-top:2px}
.qn-count{flex:none;font-size:var(--t13,13px);color:var(--muted,#a3aab6);font-variant-numeric:tabular-nums;padding:4px 10px;border-radius:999px;background:var(--raised,#1c212b)}
.qn-chev{flex:none;width:18px;height:18px;transition:transform .2s cubic-bezier(.23,1,.32,1);color:var(--muted,#a3aab6)}
.qn-g[data-open="1"] .qn-chev{transform:rotate(-90deg)}
.qn-body{display:none;padding:0 16px 12px}
.qn-g[data-open="1"] .qn-body{display:block}
.qn-tools{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 8px}
.qn-mini{min-height:40px;padding:0 14px;border-radius:10px;border:1px solid var(--line-2,#3a404c);background:transparent;color:var(--text,#eef0f3);font:inherit;font-size:var(--t14,14px);cursor:pointer}
.qn-mini:active{transform:scale(.97)}
.qn-row{display:flex;align-items:center;gap:12px;padding:10px 0;border-top:1px solid var(--line,#2a2f39)}
.qn-row:first-of-type{border-top:0}
.qn-row .qn-rt{flex:1;min-width:0}
.qn-row .qn-rt b{display:block;font-size:var(--t15,15px);font-weight:600;line-height:1.35;overflow-wrap:anywhere}
.qn-row .qn-rt small{display:block;color:var(--muted,#a3aab6);font-size:var(--t13,13px);margin-top:2px;line-height:1.45}
.qn-row .qn-rt .qn-why{color:var(--warn,#e8b04a)}
.qn-sw{flex:none;position:relative;width:52px;height:32px;border-radius:999px;border:0;background:var(--line-2,#3a404c);cursor:pointer;transition:background-color .2s ease;-webkit-tap-highlight-color:transparent}
.qn-sw::after{content:"";position:absolute;top:4px;inset-inline-start:4px;width:24px;height:24px;border-radius:50%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.3);transition:transform .22s cubic-bezier(.23,1,.32,1)}
.qn-sw[aria-checked="true"]{background:var(--primary,#7aa2ff)}
.qn-sw[aria-checked="true"]::after{transform:translateX(20px)}
[dir="rtl"] .qn-sw[aria-checked="true"]::after{transform:translateX(-20px)}
.qn-sw[aria-busy="true"]{opacity:.55;cursor:progress}
.qn-note{margin:0 16px 12px;padding:10px 12px;border-radius:10px;background:var(--raised,#1c212b);color:var(--muted,#a3aab6);font-size:var(--t13,13px);line-height:1.5}
.qn-tag{display:inline-block;margin-inline-start:6px;padding:1px 7px;border-radius:999px;font-size:11px;font-weight:600;vertical-align:middle;background:var(--raised,#1c212b);color:var(--muted,#a3aab6)}
@media (prefers-reduced-motion:reduce){.qn-sw,.qn-sw::after,.qn-chev{transition:none}}
`;
    document.head.append(st);
  }

  const CHEV = '<svg class="qn-chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 18-6-6 6-6"/></svg>';
  const open = {};                                   // which groups the admin left open (per page load)

  function card({ api, toast, compact }) {
    css();
    const root = h("section", { class: "qn", "aria-label": "הרעיונות החדשים" });
    let data = null;

    async function load() {
      try { data = await api("/api/admin/quick-features"); draw(); }
      catch (e) { root.replaceChildren(h("div", { class: "qn-note", role: "alert" }, e.message || "לא נטען")); }
    }

    async function setKeys(keys, on, btns) {
      btns.forEach((b) => b.setAttribute("aria-busy", "true"));
      try {
        const r = await api("/api/admin/features/bulk", { method: "POST", body: { keys, state: on ? "on" : "off", with_deps: true, force: true } });
        const n = (r.changes || []).length;
        const batch = r.batch;
        if (toast) toast(n ? (on ? "הופעל" : "כובה") + (n > 1 ? " · " + n + " רעיונות" : "") : "לא היה מה לשנות",
          batch && n ? { label: "ביטול", run: async () => { try { await api("/api/admin/features/undo", { method: "POST", body: { batch } }); load(); if (window.Features && Features.check) Features.check(); } catch (e) { toast(e.message); } } } : undefined);
        if (window.Features && Features.check) Features.check();
        await load();
      } catch (e) {
        btns.forEach((b) => b.removeAttribute("aria-busy"));
        if (toast) toast(e.message || "לא הצליח");
      }
    }

    function draw() {
      const groups = data.groups || [];
      const all = groups.reduce((a, g) => a + g.items.length, 0), on = groups.reduce((a, g) => a + g.on, 0);
      const head = h("div", { class: "qn-head" }, h("div", { class: "qn-badge", "aria-hidden": "true" }, "✨"),
        h("div", { class: "qn-txt" }, h("b", {}, "הרעיונות החדשים"),
          h("small", {}, on + " פעילים מתוך " + all + " · כל מתג נכנס לתוקף מיד")));
      const parts = [head];
      if (data.native_changed) parts.push(h("div", { class: "qn-note", role: "status" },
        "📱 יש שינויים בחלקים המובנים שעוד לא נכנסו לאפליקציות. כדי שייכנסו צריך לבנות אותן מחדש: כפתור APK למעלה, או בבוט 📱 מפעל APK."));
      for (const g of groups) {
        if (compact && g.id === "w9") continue;
        const sec = h("div", { class: "qn-g", "data-open": open[g.id] ? "1" : "0" });
        const body = h("div", { class: "qn-body", id: "qn-b-" + g.id });
        const gh = h("button", { class: "qn-gh", "aria-expanded": String(!!open[g.id]), "aria-controls": "qn-b-" + g.id,
          onclick: () => { open[g.id] = !open[g.id]; sec.dataset.open = open[g.id] ? "1" : "0"; gh.setAttribute("aria-expanded", String(!!open[g.id])); } },
          h("span", { class: "qn-gt" }, h("b", {}, g.title), h("small", {}, g.sub)),
          h("span", { class: "qn-count" }, g.on + "/" + g.items.length));
        gh.insertAdjacentHTML("beforeend", CHEV);
        const sws = [];
        const rows = g.items.map((it) => {
          const isOn = it.state === "on";
          const sw = h("button", { class: "qn-sw", role: "switch", "aria-checked": String(isOn), "aria-label": it.name,
            onclick: () => setKeys([it.key], !isOn, [sw]) });
          sws.push(sw);
          return h("div", { class: "qn-row" },
            h("div", { class: "qn-rt" },
              h("b", {}, it.name, it.native ? h("span", { class: "qn-tag" }, "📱 בנייה") : null),
              it.desc ? h("small", {}, it.desc) : null,
              it.off_reason && !isOn ? h("small", { class: "qn-why" }, "כבוי בכוונה: " + it.off_reason) : null),
            sw);
        });
        const safe = g.items.filter((i) => !i.off_reason).map((i) => i.key);
        body.append(h("div", { class: "qn-tools" },
          h("button", { class: "qn-mini", onclick: () => setKeys(safe, true, sws) }, "הפעל הכל" + (safe.length < g.items.length ? " (בלי המסומנים)" : "")),
          h("button", { class: "qn-mini", onclick: () => setKeys(g.items.map((i) => i.key), false, sws) }, "כבה הכל")), ...rows);
        sec.append(gh, body);
        parts.push(sec);
      }
      root.replaceChildren(...parts);
    }

    root.append(h("div", { class: "qn-note" }, "טוען…"));
    load();
    return root;
  }

  window.QuickNew = { card };
})();
