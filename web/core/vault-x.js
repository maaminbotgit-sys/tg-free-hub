/* 2.34.0 in the admin app: our own categories, groups of chosen genres, the background copy into the storage group.
     VaultX.card({ api, toast }) -> a card that opens the screen (admins; the server checks everything again) */
(function () {
  const U = () => window.OwnerUI;
  const on = (k) => !!(window.Features && Features.on && Features.on(k));
  let styled = false;
  function css() {
    U().css();
    if (styled) return; styled = true;
    const st = document.createElement("style");
    st.textContent = `
.vxx-row{padding:14px 0;border-bottom:1px solid var(--line)}
.vxx-row b{font-size:var(--t16,16px)}.vxx-row small{display:block;color:var(--muted);font-size:13px;margin-top:2px}
.vxx-chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:10px}
.vxx-chip{min-height:40px;padding:0 12px;border-radius:999px;border:1px solid var(--line-2);background:transparent;color:var(--text);font:inherit;font-size:14px;cursor:pointer}
.vxx-chip[aria-pressed="true"]{background:var(--primary);color:var(--primary-ink);border-color:transparent;font-weight:700}
.vxx-chip:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
.vxx-acts{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.vxx-stat{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:6px 0 4px}
.vxx-stat div{padding:12px;border-radius:14px;background:var(--surface);border:1px solid var(--line);text-align:center}
.vxx-stat b{display:block;font-size:22px;font-variant-numeric:tabular-nums}.vxx-stat small{color:var(--muted);font-size:12px}
@media (max-width:420px){.vxx-stat{grid-template-columns:1fr 1fr}}
`;
    document.head.append(st);
  }

  function card(opts) {
    if (!window.OwnerUI || !(on("custom_categories") || on("genre_mirror") || on("vault_bg_copy"))) return null;
    css();
    const { h, icon } = U();
    const sub = h("small", {}, "קטגוריות שלנו, קבוצות של ז'אנרים, העתקה ברקע");
    const el = h("section", { class: "ownx-card", "aria-label": "מחסן וקטגוריות" },
      h("span", { class: "ownx-ico" }, icon("filter")),
      h("span", { class: "ownx-txt" }, h("b", {}, "מחסן וקטגוריות"), sub),
      h("button", { class: "ownx-btn", type: "button", onclick: () => open(opts) }, "פתיחה"));
    if (on("vault_bg_copy")) opts.api("/api/admin/vault-copy").then((r) => {
      sub.textContent = `📥 היום הועתקו ${r.today} · ממתינים ${r.waiting.titles} כותרים ו-${r.waiting.songs} שירים`;
    }).catch(() => {});
    return el;
  }

  let dlg = null;
  function open(opts) {
    css();
    const { h, icon } = U();
    if (dlg) dlg.remove();
    const tabs = [["cats", "🏷 קטגוריות", "custom_categories"], ["mirrors", "🎭 ז'אנרים", "genre_mirror"], ["copy", "📥 העתקה", "vault_bg_copy"]].filter((t) => on(t[2]));
    let tab = tabs[0][0];
    const body = h("div", { class: "ownx-body" });
    const tabEls = tabs.map(([id, l]) => h("button", { class: "ownx-tab", role: "tab", type: "button", "aria-selected": String(id === tab),
      onclick: () => { tab = id; tabEls.forEach((b, i) => b.setAttribute("aria-selected", String(tabs[i][0] === tab))); draw(); } }, l));
    dlg = h("dialog", { class: "ownx", "aria-label": "מחסן וקטגוריות" },
      h("div", { class: "ownx-head" }, h("div", { class: "ownx-top" }, h("h2", {}, "מחסן וקטגוריות"),
        h("button", { class: "ownx-x", type: "button", "aria-label": "סגירה", onclick: () => dlg.close() }, icon("close"))),
        h("div", { class: "ownx-tabs", role: "tablist" }, tabEls)), body);
    dlg.addEventListener("close", () => { dlg.remove(); dlg = null; });
    document.body.append(dlg); dlg.showModal();
    draw();

    async function draw() {
      body.replaceChildren(h("div", { class: "ownx-skel" }), h("div", { class: "ownx-skel" }));
      try { await ({ cats: drawCats, mirrors: drawMirrors, copy: drawCopy })[tab](); }
      catch (e) { body.replaceChildren(h("div", { class: "ownx-empty" }, e.message || "לא הצלחתי לטעון", h("p", {}, h("button", { class: "ownx-btn ghost", onclick: draw }, "נסו שוב")))); }
    }

    async function drawCats() {
      const r = await opts.api("/api/admin/categories");
      const name = h("input", { class: "ownx-in", placeholder: "שם (למשל: קלאסיקות)", "aria-label": "שם הקטגוריה", maxlength: "40" });
      const words = h("input", { class: "ownx-in", placeholder: "מילים בכיתוב, מופרדות בפסיק", "aria-label": "מילים" });
      body.replaceChildren(
        h("p", { class: "ownx-note" }, "קטגוריה שלנו מופיעה כמו ז'אנר: בשורות, בעמוד הז'אנרים ובסינון. כותר נכנס אליה מקבוצה שסימנתם, ממילה בכיתוב, או מסימון ידני."),
        ...r.items.map((c) => catRow(c, r.groups)),
        h("div", { class: "vxx-row" }, h("b", {}, "קטגוריה חדשה"), h("div", { class: "ownx-add" }, name), h("div", { class: "ownx-add" }, words),
          h("div", { class: "vxx-acts" }, h("button", { class: "ownx-btn", type: "button", onclick: async () => {
            try { await opts.api("/api/admin/categories", { method: "POST", body: { name: name.value, words: words.value.split(","), chats: [] } }); opts.toast("נוספה"); draw(); }
            catch (e) { opts.toast(e.message); } } }, icon("plus"), "הוספה"))));
    }
    function catRow(c, groups) {
      const chosen = new Set(c.chats);
      const words = h("input", { class: "ownx-in", value: c.words.join(", "), "aria-label": "מילים בכיתוב" });
      const save = async () => { try { await opts.api(`/api/admin/categories/${c.id}`, { method: "PUT", body: { name: c.name, words: words.value.split(","), chats: [...chosen] } }); opts.toast("נשמר"); draw(); } catch (e) { opts.toast(e.message); } };
      return h("div", { class: "vxx-row" }, h("b", {}, c.name), h("small", {}, `${c.count} כותרים`),
        h("div", { class: "ownx-add" }, words),
        groups.length ? h("div", { class: "vxx-chips", role: "group", "aria-label": "קבוצות של " + c.name }, groups.slice(0, 40).map((g) =>
          h("button", { class: "vxx-chip", type: "button", "aria-pressed": String(chosen.has(g.id)), onclick: (e) => {
            chosen.has(g.id) ? chosen.delete(g.id) : chosen.add(g.id); e.currentTarget.setAttribute("aria-pressed", String(chosen.has(g.id))); } }, g.title || String(g.id)))) : null,
        h("div", { class: "vxx-acts" }, h("button", { class: "ownx-btn", type: "button", onclick: save }, icon("check"), "שמירה"),
          h("button", { class: "ownx-btn ghost", type: "button", onclick: async () => { if (!confirm(`למחוק את הקטגוריה «${c.name}»?`)) return;
            try { await opts.api(`/api/admin/categories/${c.id}`, { method: "DELETE" }); draw(); } catch (e) { opts.toast(e.message); } } }, icon("x"), "מחיקה")));
    }

    async function drawMirrors() {
      const r = await opts.api("/api/admin/genre-mirrors");
      if (!r.items.length) return body.replaceChildren(h("div", { class: "ownx-empty" }, "עוד אין קבוצות של ז'אנרים.",
        h("p", {}, "הוסיפו את הבוט כמנהל בקבוצה, ובשאלה שתגיע בבוט בחרו \"🎭 קבוצה של ז'אנרים נבחרים\".")));
      body.replaceChildren(h("p", { class: "ownx-note" }, "כל כותר מהז'אנרים שבחרתם נשלח לקבוצה עם פוסט, תוכן עניינים ומפרידי עונות, ומתעדכן לבד כמו קבוצת המחסן. תוכן מוגבל לא נשלח אליה."),
        ...r.items.map((m) => {
          const chosen = new Set(m.genres);
          return h("div", { class: "vxx-row" }, h("b", {}, m.title), h("small", {}, `${m.posts} כותרים בקבוצה · ${m.waiting} בתור`),
            h("div", { class: "vxx-chips", role: "group", "aria-label": "ז'אנרים" }, r.genres.map((g) => h("button", { class: "vxx-chip", type: "button",
              "aria-pressed": String(chosen.has(g.id)), onclick: (e) => { chosen.has(g.id) ? chosen.delete(g.id) : chosen.add(g.id); e.currentTarget.setAttribute("aria-pressed", String(chosen.has(g.id))); } }, g.name))),
            h("div", { class: "vxx-acts" }, h("button", { class: "ownx-btn", type: "button", onclick: async () => {
              try { const x = await opts.api(`/api/admin/genre-mirrors/${m.chat_id}`, { method: "PUT", body: { genres: [...chosen] } }); opts.toast(`נשמר · ${x.queued} כותרים בתור`); draw(); } catch (e) { opts.toast(e.message); } } }, icon("check"), "שמירה"),
              h("button", { class: "ownx-btn ghost", type: "button", onclick: async () => { if (!confirm(`להפסיק לעדכן את «${m.title}»?`)) return;
                try { await opts.api(`/api/admin/genre-mirrors/${m.chat_id}`, { method: "DELETE" }); draw(); } catch (e) { opts.toast(e.message); } } }, "להפסיק")));
        }));
    }

    async function drawCopy() {
      const r = await opts.api("/api/admin/vault-copy");
      body.replaceChildren(
        h("div", { class: "vxx-stat" }, h("div", {}, h("b", {}, String(r.today)), h("small", {}, "הועתקו היום")),
          h("div", {}, h("b", {}, String(r.left)), h("small", {}, `נשארו היום מתוך ${r.per_day}`)),
          h("div", {}, h("b", {}, String(r.waiting.titles)), h("small", {}, `כותרים ממתינים · ${r.waiting.songs} שירים`))),
        h("p", { class: "ownx-note" }, "מה שמישהו ביקש או צפה בו מועתק מיד. כל השאר מועתק ברקע, מהפופולרי והחדש, עד התקרה היומית. ההעתקה ממשיכה מאיפה שעצרה, וההתקדמות מופיעה ב-📣 בקבוצת המחסן. את התקרה משנים בהגדרות של התכונה ", h("bdi", { dir: "ltr" }, "vault_bg_copy"), "."),
        h("p", { class: "ownx-note" }, r.stickers ? "✅ חבילת מדבקות המפריד מוכנה." : "חבילת מדבקות המפריד תיווצר בפעם הראשונה שצריך מפריד."),
        r.owner_group ? h("p", { class: "ownx-note" }, "🔒 הקבוצה הפרטית לתוכן מוגבל מוגדרת.") : null);
    }
  }
  window.VaultX = { card, open };
})();
