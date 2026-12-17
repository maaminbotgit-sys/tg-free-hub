/* 2.32.0: the review queue and "🛡 כללי סינון" in the admin app (admins; the server checks too).
     Review.card({ api, toast }) -> a card with the counts that opens the screen, or null when the switch is off */
(function () {
  const U = () => window.OwnerUI;
  let styled = false;
  function css() {
    U().css();
    if (styled) return; styled = true;
    const st = document.createElement("style");
    st.textContent = `
.rvx-item{padding:14px 0;border-bottom:1px solid var(--line)}
.rvx-guess{font-weight:700;font-size:var(--t16,16px);line-height:1.35}
.rvx-file{color:var(--muted);font-size:13px;margin-top:2px;word-break:break-all}
.rvx-cap{margin-top:6px;font-size:var(--t14,14px);color:var(--text);opacity:.85;white-space:pre-wrap;max-height:5.4em;overflow:hidden}
.rvx-meta{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.rvx-chip{display:inline-flex;align-items:center;min-height:26px;padding:0 10px;border-radius:999px;background:var(--raised);color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums}
.rvx-chip.warn{background:color-mix(in srgb,var(--warn) 16%,transparent);color:var(--warn)}
.rvx-score{font-weight:800;color:var(--text)}
.rvx-acts{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}
.rvx-acts .ownx-btn{flex:1;min-width:120px}
.rvx-btn-no{background:transparent!important;color:var(--bad)!important;border-color:var(--line-2)!important}
.rvx-rule{display:flex;align-items:center;gap:10px;padding:12px 0;border-bottom:1px solid var(--line)}
.rvx-rule .t{flex:1;min-width:0;font-weight:600}.rvx-rule small{display:block;color:var(--muted);font-weight:400;font-size:12px}
.rvx-seg{display:inline-flex;border:1px solid var(--line-2);border-radius:12px;overflow:hidden;flex:none}
.rvx-seg button{min-height:40px;min-width:56px;padding:0 10px;border:0;background:transparent;color:var(--muted);font:inherit;font-size:13px;font-weight:600;cursor:pointer}
.rvx-seg button[aria-pressed="true"]{background:var(--primary);color:var(--primary-ink)}
.rvx-seg button[aria-pressed="true"].rej{background:var(--bad);color:#fff}
.rvx-seg button:focus-visible{outline:2px solid var(--primary);outline-offset:-2px}
@media (max-width:420px){.rvx-rule{flex-wrap:wrap}.rvx-seg{width:100%}.rvx-seg button{flex:1}}
`;
    document.head.append(st);
  }

  function card(opts) {
    if (!(window.Features && Features.on && Features.on("movie_accuracy")) || !window.OwnerUI) return null;
    css();
    const { h, icon } = U();
    const sub = h("small", {}, "קבצים שמחכים להחלטה, וכללי הסינון");
    const el = h("section", { class: "ownx-card", "aria-label": "תור הבדיקה" },
      h("span", { class: "ownx-ico" }, icon("filter")),
      h("span", { class: "ownx-txt" }, h("b", {}, "תור הבדיקה"), sub),
      h("button", { class: "ownx-btn", type: "button", onclick: () => open(opts) }, "פתיחה"));
    opts.api("/api/admin/review?kind=movie").then((r) => {
      const c = r.counts || {};
      sub.textContent = `🎬 ${c.movie || 0} סרטים · 🎵 ${c.song || 0} שירים מחכים להחלטה`;
    }).catch(() => {});
    return el;
  }

  let dlg = null;
  function open(opts) {
    css();
    const { h, icon } = U();
    if (dlg) dlg.remove();
    let tab = "movie";
    const body = h("div", { class: "ownx-body" });
    const tabs = [["movie", "🎬 סרטים"], ["song", "🎵 שירים"], ["rules", "🛡 כללי סינון"]];
    const tabEls = tabs.map(([id, l]) => h("button", { class: "ownx-tab", role: "tab", type: "button", "aria-selected": String(id === tab),
      onclick: () => { tab = id; tabEls.forEach((b, i) => b.setAttribute("aria-selected", String(tabs[i][0] === tab))); draw(); } }, l));
    dlg = h("dialog", { class: "ownx", "aria-label": "תור הבדיקה" },
      h("div", { class: "ownx-head" }, h("div", { class: "ownx-top" }, h("h2", {}, "תור הבדיקה"),
        h("button", { class: "ownx-x", type: "button", "aria-label": "סגירה", onclick: () => dlg.close() }, icon("close"))),
        h("div", { class: "ownx-tabs", role: "tablist" }, tabEls)), body);
    dlg.addEventListener("close", () => { dlg.remove(); dlg = null; });
    document.body.append(dlg); dlg.showModal();
    draw();

    async function draw() {
      body.replaceChildren(h("div", { class: "ownx-skel" }), h("div", { class: "ownx-skel" }));
      try { tab === "rules" ? await drawRules() : await drawQueue(); }
      catch (e) { body.replaceChildren(h("div", { class: "ownx-empty" }, e.message || "לא הצלחתי לטעון", h("p", {}, h("button", { class: "ownx-btn ghost", onclick: draw }, "נסו שוב")))); }
    }
    async function drawQueue() {
      const r = await opts.api(`/api/admin/review?kind=${tab}`);
      if (!r.items.length) return body.replaceChildren(h("div", { class: "ownx-empty" }, "אין כרגע קבצים שמחכים להחלטה. 🎉"));
      const mb = (n) => (n >= 1073741824 ? (n / 1073741824).toFixed(1) + "GB" : Math.round(n / 1048576) + "MB");
      body.replaceChildren(h("p", { class: "ownx-note" }, "ציון 80 ומעלה נכנס לבד, מתחת ל-50 נדחה. אלה באמצע: אשרו, דחו או כתבו את השם הנכון. ההחלטה מלמדת את הבוט על קבצים דומים מאותה קבוצה."),
        ...r.items.map((it) => {
          const inp = h("input", { class: "ownx-in", value: it.guess || "", "aria-label": "השם הנכון", placeholder: "השם הנכון (אפשר עם שנה)" });
          const row = h("div", { class: "rvx-item" },
            h("div", { class: "rvx-guess" }, (tab === "movie" ? "🎬 " : "🎵 ") + (it.guess || "לא זוהה שם")),
            h("div", { class: "rvx-file" }, it.name || "—"),
            it.caption && tab === "movie" ? h("div", { class: "rvx-cap", dir: "auto" }, it.caption) : null,
            h("div", { class: "rvx-meta" }, h("span", { class: "rvx-chip", dir: "ltr" }, h("span", { class: "rvx-score" }, `${it.score}`), "/100"),
              h("span", { class: "rvx-chip" }, it.group || String(it.chat_id)), h("span", { class: "rvx-chip" }, mb(it.size || 0)),
              h("span", { class: "rvx-chip" }, `${Math.round((it.duration || 0) / 60)} דק'`),
              ...it.reasons.map((x) => h("span", { class: "rvx-chip warn" }, typeof x === "string" ? x : x.he))),
            h("div", { class: "ownx-add" }, inp),
            h("div", { class: "rvx-acts" },
              h("button", { class: "ownx-btn", type: "button", onclick: () => decide(it.id, true, inp.value !== (it.guess || "") ? inp.value : "", row) }, icon("check"), "אשר"),
              h("button", { class: "ownx-btn rvx-btn-no", type: "button", onclick: () => decide(it.id, false, "", row) }, icon("x"), "דחה")));
          return row;
        }));
    }
    async function decide(id, approve, title, row) {
      row.style.opacity = ".5";
      try { await opts.api(`/api/admin/review/${id}`, { method: "POST", body: { approve, title } }); row.remove(); opts.toast(approve ? "אושר ונכנס" : "נדחה"); }
      catch (e) { row.style.opacity = ""; opts.toast(e.message); }
    }
    async function drawRules() {
      const r = await opts.api("/api/admin/filter-rules");
      const order = [["reject", "פסול"], ["review", "לבדיקה"], ["ignore", "התעלם"]];
      body.replaceChildren(h("p", { class: "ownx-note" }, `ציון ${r.accept} ומעלה נכנס לקטלוג, ${r.reject}–${r.accept - 1} לתור הבדיקה, מתחת ל-${r.reject} נדחה. אורך, רזולוציה, צורה וגודל לא פוסלים קובץ לבד, אלא אם בוחרים כאן "פסול".`),
        ...Object.entries(r.signals).map(([code, sg]) => {
          const seg = h("div", { class: "rvx-seg", role: "group", "aria-label": sg.he }, order.map(([a, l]) => h("button", {
            type: "button", class: a === "reject" ? "rej" : "", "aria-pressed": String(r.rules[code] === a),
            onclick: async () => { try { const x = await opts.api("/api/admin/filter-rules", { method: "PUT", body: { code, action: a } }); r.rules = x.rules; drawRulesFrom(); } catch (e) { opts.toast(e.message); } } }, l)));
          return h("div", { class: "rvx-rule" }, h("div", { class: "t" }, sg.he, sg.protected ? h("small", {}, "לא פוסל לבד") : null), seg);
        }));
      function drawRulesFrom() { drawRules().catch(() => {}); }
    }
  }
  window.Review = { card, open };
})();
