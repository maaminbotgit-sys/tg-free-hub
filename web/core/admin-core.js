/* The admin side of the core (loaded only when the 🧩 tab is opened - lazy):
   - core_smart_banner        counts, health light, pending changes (save / discard), quick search with tri-state
                               switches, "layout edit" switch, smart tips
   - core_admin_toggle_ui     every idea with ✅ ⬜ 🚫, filters (topic, surface, build, state), bulk per topic, presets,
                               the "🚫 בטלים" tab, export / import, change log, health
   - core_user_control_banner the second layer: master + per-surface switches, levels per idea, presets, preview
   - core_layout_editor       drag & drop of buttons into the defined slots of every surface, draft / publish,
                               undo / redo, reset, JSON export / import, versions (rollback)
   Uses the page's h() and toast(); its own fetch keeps the details of a refusal (what to switch on, what stops). */
(function () {
  "use strict";
  const tg = window.Telegram && Telegram.WebApp;
  const BASE = ((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "");
  const ST = { on: "✅", off: "⬜", cancelled: "🚫" };
  const ST_HE = { on: "פעיל", off: "כבוי", cancelled: "בטל" };
  const LV = { locked: "🔒 נעול", hide: "👁 הסתרה", arrange: "🎛 סידור" };
  const SURF = { bot: "🤖 בוט", app: "📱 אפליקציה", mini: "🧩 מיני", server: "🖥 שרת" };
  const LAYOUTS = [["bot_menu", "🤖 תפריט /"], ["bot_keyboards", "🤖 מקלדות"], ["app_tabbar", "📱 סרגל"], ["app_home", "📱 בית"],
    ["mini_tabbar", "🧩 סרגל"], ["mini_home", "🧩 בית"]];
  const PAGE = 40;
  let h, toast;
  const S = {
    tab: "ideas", d: null, pending: new Map(), f: { cat: "", surf: "", build: "", st: "", q: "" }, shown: PAGE,
    uc: null, ucf: { q: "", cat: "" }, lay: null, layName: "app_home", hist: [], fut: [], lastBatches: [],
  };

  async function call(path, opts = {}) {
    const headers = { "Content-Type": "application/json", "X-Requested-With": "hub" };   // csrf_admin (on since 2.31.0)
    if (tg && tg.initData) headers["X-Init-Data"] = tg.initData;
    else { try { const t = localStorage.getItem("hub_token"); if (t) headers["Authorization"] = "Bearer " + t; } catch {} }
    let res;
    try { res = await fetch(BASE + path, { ...opts, headers, body: opts.body ? JSON.stringify(opts.body) : undefined }); }
    catch { throw Object.assign(new Error("אין חיבור לשרת"), { offline: true }); }
    let data = {}; try { data = await res.json(); } catch {}
    if (!res.ok) throw Object.assign(new Error(data.detail || "שגיאה " + res.status), { status: res.status, data });
    return data;
  }

  const CSS = `
.ab{position:sticky;top:0;z-index:4;background:var(--bg);padding:6px 0 8px;margin:-4px 0 8px;border-bottom:1px solid var(--line)}
.ab .chips{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.ab .chip{display:inline-flex;align-items:center;gap:4px;min-height:32px;padding:0 10px;border-radius:99px;background:var(--surface);
  border:1px solid var(--line);font-size:13px;font-weight:700;font-variant-numeric:tabular-nums}
.ab .light{width:10px;height:10px;border-radius:50%;background:var(--ok)}
.ab .light.warn{background:var(--warn)}
.ab .pend{display:flex;align-items:center;gap:8px;margin-top:8px;padding:8px 10px;border-radius:12px;background:var(--primary-soft);
  border:1px solid var(--primary)}
.ab .pend b{flex:1}
.ab .tips{margin-top:8px;display:grid;gap:6px}
.ab .tip{display:flex;gap:8px;align-items:center;font-size:13px;padding:6px 10px;border-radius:10px;background:var(--surface);
  border:1px solid var(--line);border-inline-start:3px solid var(--warn)}
.ab .tip span{flex:1}
.ab.mini .tips,.ab.mini .qs{display:none}
.ab .qs{margin-top:8px}
.ab .qres{display:grid;gap:4px;margin-top:6px}
.tri{display:inline-flex;border:1px solid var(--line-2);border-radius:10px;overflow:hidden;flex:none}
.tri button{min-width:44px;min-height:40px;border:0;background:var(--surface);font-size:16px}
.tri button+button{border-inline-start:1px solid var(--line)}
.tri button[aria-pressed=true]{background:var(--primary-soft);box-shadow:inset 0 -3px 0 var(--primary)}
.fi{display:flex;align-items:center;gap:8px;justify-content:space-between}
.fi .nm{min-width:0;flex:1;font-weight:700;overflow-wrap:anywhere}
.fi .tags{display:flex;gap:4px;flex-wrap:wrap;margin-top:2px}
.tg{font-size:11px;color:var(--muted);border:1px solid var(--line-2);border-radius:99px;padding:0 6px;white-space:nowrap}
.tg.warn{color:var(--warn);border-color:var(--warn)}
.card.pending{border-color:var(--primary);box-shadow:0 0 0 1px var(--primary) inset}
.fl{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-top:8px}
.sub{display:flex;gap:6px;overflow-x:auto;margin-bottom:8px;scrollbar-width:none}
.sub::-webkit-scrollbar{display:none}
.lvsel{min-height:40px;padding:0 8px;border-radius:10px;border:1px solid var(--line-2);background:var(--surface);font-size:13px}
.sw{position:relative;flex:none;width:52px;height:32px;border-radius:99px;border:0;background:var(--line-2);padding:0}
.sw::after{content:"";position:absolute;top:4px;inset-inline-start:4px;width:24px;height:24px;border-radius:50%;background:#fff;transition:inset-inline-start .18s}
.sw[aria-checked=true]{background:var(--primary)} .sw[aria-checked=true]::after{inset-inline-start:24px}
.kv{display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:52px;border-top:1px solid var(--line)}
.kv:first-child{border-top:0}
/* layout editor */
.le{display:grid;gap:10px}
@media (min-width:760px){.le{grid-template-columns:1fr 300px}}
.phone{border:2px solid var(--line-2);border-radius:28px;padding:14px 10px;background:var(--bg);min-height:420px;max-width:360px;margin-inline:auto;width:100%}
.slot{border:1.5px dashed var(--line-2);border-radius:12px;padding:6px;margin-bottom:8px;min-height:56px}
.slot.over{border-color:var(--primary);background:var(--primary-soft)}
.slot>.st{font-size:12px;color:var(--muted);font-weight:700;margin:0 4px 4px;display:flex;justify-content:space-between}
.pi{display:flex;align-items:center;gap:6px;min-height:44px;padding:6px 8px;margin:4px 0;border-radius:10px;background:var(--surface);
  border:1px solid var(--line);touch-action:none;user-select:none;-webkit-user-select:none;cursor:grab}
.pi.s{min-height:36px;font-size:13px} .pi.l{min-height:60px;font-weight:800}
.pi.off{opacity:.45}
.pi .gr{color:var(--faint)}
.pi .lb{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.slot.folder{border-style:solid;background:var(--surface)}
.snap-guide{height:3px;border-radius:2px;background:var(--primary);margin:3px 0;position:relative}
.snap-guide::after{content:attr(data-m);position:absolute;inset-inline-end:0;top:-18px;font-size:11px;font-weight:700;color:var(--primary);background:var(--bg);padding:0 4px;border-radius:4px}
.phone.grid .slot.home-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:4px}
.phone.grid .slot.home-grid>.st{grid-column:1/-1}
.phone.grid .slot.home-grid .pi{grid-column:span 2;margin:0}
.phone.grid .pi.s1x1{grid-column:span 1}.phone.grid .pi.s2x2{grid-row:span 2;min-height:96px}.phone.grid .pi.s4x1{grid-column:span 4}
.pi.ghost{position:fixed;z-index:50;pointer-events:none;box-shadow:0 10px 30px rgba(0,0,0,.35);opacity:.95;width:240px}
.pi.ph{opacity:.25}
.kbrow{display:flex;gap:4px}
.kbrow .pi{flex:1;justify-content:center;text-align:center}
.tray{max-height:420px;overflow:auto}
.bar{display:flex;gap:6px;flex-wrap:wrap;margin:6px 0}
.sheet2{position:fixed;inset:auto 0 0 0;z-index:40;background:var(--surface);border-radius:18px 18px 0 0;padding:16px 16px calc(16px + env(safe-area-inset-bottom,0px));
  box-shadow:0 -10px 30px rgba(0,0,0,.3);display:grid;gap:8px;max-width:560px;margin-inline:auto}
.scrim2{position:fixed;inset:0;z-index:39;background:var(--scrim)}
`;
  function css() { if (!document.getElementById("admin-core-css")) document.head.append(Object.assign(document.createElement("style"), { id: "admin-core-css", textContent: CSS })); }
  const sel = (opts, val, onchange, label) => h("select", { class: "field", "aria-label": label, onchange: (e) => onchange(e.target.value) },
    opts.map(([v, l]) => h("option", { value: v, selected: v === val }, l)));
  const sw = (on, onclick, label) => h("button", { class: "sw", role: "switch", "aria-checked": String(!!on), "aria-label": label, onclick });

  /* ------------------------------------------------------------------ data */
  async function loadAll() {
    S.d = await call("/api/admin/features");
    S.byId = new Map(S.d.items.map((i) => [i.id, i]));
  }
  const cur = (it) => S.pending.has(it.id) ? S.pending.get(it.id) : it.state;

  /* ------------------------------------------------------------------ banner */
  function banner(root) {
    const d = S.d, c = d.counts, b = d.banner || {};
    const bad = !b.health_ok;
    const qres = h("div", { class: "qres" });
    const q = h("input", { class: "field", type: "search", placeholder: "חיפוש מהיר של רעיון", "aria-label": "חיפוש מהיר של רעיון", oninput: () => {
      const t = q.value.trim().toLowerCase();
      if (!t) return qres.replaceChildren();
      const hits = d.items.filter((i) => i.state !== "cancelled" && (i.name + " " + i.id).toLowerCase().includes(t)).slice(0, 6);
      qres.replaceChildren(...hits.map((it) => h("div", { class: "fi card", style: "padding:6px 10px" }, h("span", { class: "nm" }, it.name), tri(it, () => banner(root)))));
    } });
    const tips = (b.tips || []).filter((t) => !(S.tab === "uc" && t.kind === "policy")).map((t) => h("div", { class: "tip" }, h("span", {}, t.text),
      t.kind === "deps" && t.key ? h("button", { class: "btn small ghost", onclick: () => fixDeps(t.key) }, "תקן") : null,
      t.kind === "layout" ? h("button", { class: "btn small ghost", onclick: () => { S.tab = "layout"; render(); } }, "לפריסה") : null));
    const el = h("div", { class: "ab", id: "ab" },
      h("div", { class: "chips" },
        h("span", { class: "chip", title: "בריאות" }, h("i", { class: "light" + (bad ? " warn" : ""), "aria-hidden": "true" }), bad ? "יש בעיות" : "תקין"),
        h("span", { class: "chip" }, "✅ " + c.on), h("span", { class: "chip" }, "⬜ " + c.off), h("span", { class: "chip" }, "🚫 " + c.cancelled),
        h("span", { class: "chip" }, "⚡ " + c.built + " נבנו"),
        h("button", { class: "chip", "aria-pressed": String(S.tab === "layout"), onclick: () => { S.tab = S.tab === "layout" ? "ideas" : "layout"; render(); } }, "🧱 עריכת פריסה")),
      (S.pending.size || (X() && X().pendingCount())) ? h("div", { class: "pend", role: "status" }, h("b", {}, `${S.pending.size + (X() ? X().pendingCount() : 0)} שינויים לא שמורים`),
        h("button", { class: "btn small", onclick: savePending }, X() && X().on("adv_banner_pending_changes") ? "פרסם הכל" : "שמור"),
        h("button", { class: "btn small ghost", onclick: () => { S.pending.clear(); X() && X().clearPending(); render(); } }, "בטל")) : null,
      S.tab === "ideas" ? h("div", { class: "qs" }, q, qres) : null,
      tips.length ? h("div", { class: "tips" }, tips) : null);
    if (X()) X().banner(el, ctx());
    const old = root.querySelector("#ab");
    old ? old.replaceWith(el) : root.prepend(el);
  }

  function tri(it, after) {
    const v = cur(it);
    const set = (st) => () => {
      if (st === it.state) S.pending.delete(it.id); else S.pending.set(it.id, st);
      try { tg && tg.HapticFeedback && tg.HapticFeedback.selectionChanged(); } catch {}
      after ? after() : render();
    };
    return h("div", { class: "tri", role: "group", "aria-label": "מצב: " + it.name },
      ["on", "off", "cancelled"].map((st) => h("button", { "aria-pressed": String(v === st), "aria-label": ST_HE[st], title: ST_HE[st], onclick: set(st) }, ST[st])));
  }

  async function savePending() {
    if (X() && X().on("adv_banner_pending_changes")) return X().savePending(ctx());
    const groups = {};
    for (const [k, st] of S.pending) (groups[st] = groups[st] || []).push(k);
    const batches = [];
    for (const [st, keys] of Object.entries(groups)) {
      const body = { keys, state: st };
      for (let attempt = 0; attempt < 3; attempt++) {
        try { const r = await call("/api/admin/features/bulk", { method: "POST", body }); if (r.batch) batches.push(r.batch); break; }
        catch (e) {
          const dd = e.data || {};
          if (dd.needs && confirm(`להפעלה צריך להפעיל גם: ${dd.needs.join(", ")}\nלהפעיל אותן יחד?`)) { body.with_deps = true; continue; }
          if (dd.dependents && confirm(`${dd.dependents.length} רעיונות תלויים ויפסיקו לרוץ: ${dd.dependents.slice(0, 8).join(", ")}\nלשנות בכל זאת?`)) { body.force = true; continue; }
          toast(e.message); return render();
        }
      }
    }
    S.pending.clear();
    S.lastBatches = batches;
    await refresh();
    undoToast(batches, "השינויים נשמרו בכל המשטחים");
  }

  function undoToast(batches, msg) {
    toast(msg + (batches.length ? " · אפשר לבטל ב-30 השניות הקרובות (כפתור ↩️ למעלה)" : ""));
    if (batches.length) { S.undo = { batches, until: Date.now() + 30000 }; setTimeout(() => { S.undo = null; if (S.root && S.root.isConnected) render(); }, 30500); render(); }
  }

  async function undo() {
    if (!S.undo) return;
    try { for (const b of S.undo.batches.slice().reverse()) await call("/api/admin/features/undo", { method: "POST", body: { batch: b } }); toast("בוטל"); }
    catch (e) { toast(e.message); }
    S.undo = null; await refresh();
  }

  async function fixDeps(key) {
    try { const r = await call("/api/admin/features/" + key, { method: "POST", body: { state: "on", with_deps: true } }); undoToast(r.batch ? [r.batch] : [], "התלויות הופעלו"); await refresh(); }
    catch (e) { toast(e.message); }
  }

  async function refresh() { await loadAll(); render(); try { window.Features && Features.check(); } catch {} }
  /* wave 9 (adv-x.js): what the extensions get */
  const X = () => window.AdvX && AdvX.ready ? AdvX : null;
  const ctx = () => ({ S, h, toast, call, render, refresh, undoToast, tri, sel, sw, ST, ST_HE, SURF, LAYOUTS, loadLayout, snapshot, clone });

  /* ------------------------------------------------------------------ ideas */
  function ideas() {
    const d = S.d, f = S.f;
    const q = f.q.trim().toLowerCase();
    const cancelledTab = f.st === "cancelled";
    const items = d.items.filter((i) => (cancelledTab ? i.state === "cancelled" : i.state !== "cancelled")
      && (!f.cat || i.cat === f.cat) && (!f.st || cancelledTab || i.state === f.st)
      && (!f.surf || (i.surfaces || []).includes(f.surf)) && (!f.build || (f.build === "built" ? (i.live || i.build === "built") : !(i.live || i.build === "built")))
      && (!q || (i.name + " " + i.desc + " " + i.id).toLowerCase().includes(q)));
    const list = h("div", { style: "display:grid;gap:8px;margin-top:10px" }, items.slice(0, S.shown).map(card));
    const more = items.length > S.shown ? h("button", { class: "btn ghost", style: "width:100%;margin-top:8px", onclick: () => { S.shown += PAGE; render(); } }, `עוד ${Math.min(PAGE, items.length - S.shown)} (${items.length - S.shown} נשארו)`) : null;
    const search = h("input", { class: "field", type: "search", placeholder: "חיפוש בשם, בתיאור או במזהה", value: f.q, "aria-label": "חיפוש רעיון",
      oninput: (e) => { f.q = e.target.value; S.shown = PAGE; const pos = e.target.selectionStart; render(); const s = S.root.querySelector("#fq"); if (s) { s.focus(); s.setSelectionRange(pos, pos); } } });
    search.id = "fq";
    const cats = [["", "כל הנושאים"], ...d.cats.map((c) => [c.id, c.title])];
    const bulk = f.cat && !cancelledTab ? h("div", { class: "row", style: "margin-top:8px" },
      h("button", { class: "btn small ghost", onclick: () => bulkCat("on") }, "✅ הפעל את כל הנושא"),
      h("button", { class: "btn small ghost", onclick: () => bulkCat("off") }, "⬜ כבה את כל הנושא")) : null;
    return h("div", {},
      h("div", { class: "sub", role: "tablist" }, [["", "הכל"], ["on", "✅ פעילים"], ["off", "⬜ כבויים"], ["cancelled", `🚫 בטלים (${d.counts.cancelled})`]].map(([v, l]) =>
        h("button", { class: "seg-b", role: "tab", "aria-selected": String(f.st === v), onclick: () => { f.st = v; S.shown = PAGE; render(); } }, l))),
      search,
      h("div", { class: "fl" },
        sel(cats, f.cat, (v) => { f.cat = v; S.shown = PAGE; render(); }, "נושא"),
        sel([["", "כל המשטחים"], ["bot", SURF.bot], ["app", SURF.app], ["mini", SURF.mini]], f.surf, (v) => { f.surf = v; render(); }, "משטח"),
        sel([["", "כל סטטוס בנייה"], ["built", "⚡ נבנה"], ["planned", "🔧 ממתין לבנייה"]], f.build, (v) => { f.build = v; render(); }, "סטטוס בנייה"),
        sel([["", "פריסט מצבים…"], ...Object.entries(d.presets || {})], "", presetStates, "פריסט")),
      bulk,
      h("p", { class: "hint", style: "margin:6px 0 0" }, `${items.length} רעיונות` + (cancelledTab ? " בטלים: לא רצים ולא מופיעים ברשימות. שום נתון לא נמחק." : "")),
      list, more);
  }

  function card(it) {
    const open = h("div", { class: "hint", style: "display:none;margin-top:6px" },
      h("div", {}, it.desc), h("div", { style: "margin-top:6px" }, "איך בונים: " + it.how),
      it.requires && it.requires.length ? h("div", { style: "margin-top:6px" }, "תלוי ב: " + it.requires.join(", ")) : null,
      h("div", { style: "margin-top:6px;direction:ltr;text-align:end" }, it.id), ...(X() ? X().cardExtras(it, ctx()) : []));
    const cfgRow = Object.keys(it.cfg || {}).length ? h("div", { class: "row", style: "margin-top:8px" }, ...Object.entries(it.cfg).map(([k, v]) => {
      const f = h("input", { class: "field", value: String(v), style: "min-height:40px;flex:1;min-width:120px", "aria-label": k });
      return h("div", { class: "row", style: "flex:1" }, h("span", { class: "hint" }, k), f,
        h("button", { class: "btn small", onclick: async () => { try { await call("/api/admin/features/" + it.id, { method: "POST", body: { cfg: { [k]: f.value } } }); toast("נשמר"); } catch (e) { toast(e.message); } } }, "שמור"));
    })) : null;
    const built = it.fixed ? "🛠 תוקן בקוד" : (it.live || it.build === "built") ? "⚡ נבנה" : "🔧 ממתין לבנייה";
    const broken = it.state === "on" && it.effective === false;
    return h("div", { class: "card" + (S.pending.has(it.id) ? " pending" : ""), style: "content-visibility:auto;contain-intrinsic-size:auto 96px" },
      h("div", { class: "fi" },
        h("div", { class: "nm" }, it.name,
          h("div", { class: "tags" }, h("span", { class: "tg" }, built), it.level ? h("span", { class: "tg" }, LV[it.level]) : null,
            ...(it.surfaces || []).map((s) => h("span", { class: "tg" }, SURF[s] || s)),
            broken ? h("span", { class: "tg warn" }, "⚠️ תלות כבויה") : null, ...(X() && X().cardTags ? X().cardTags(it) : []),
            it.fail_streak ? h("span", { class: "tg warn" }, `🩺 ${it.fail_streak} קריסות`) : null)),
        it.fixed ? null : tri(it)),
      h("div", { class: "row between", style: "margin-top:6px" },
        h("button", { class: "btn quiet small", "aria-expanded": "false", onclick: (e) => { const o = open.style.display === "none"; open.style.display = o ? "block" : "none"; e.target.setAttribute("aria-expanded", String(o)); } }, "פרטים"),
        it.level ? h("select", { class: "lvsel", "aria-label": "רמת שליטת משתמש: " + it.name, onchange: (e) => setLevel([it.id], e.target.value) },
          Object.entries(LV).map(([v, l]) => h("option", { value: v, selected: v === it.level }, l))) : null),
      open, cfgRow);
  }

  async function bulkCat(st) {
    const keys = S.d.items.filter((i) => i.cat === S.f.cat && i.state !== "cancelled" && !i.fixed).map((i) => i.id);
    try {
      const p = await call("/api/admin/features/bulk", { method: "POST", body: { keys, state: st, dry_run: true, with_deps: true, force: true } });
      if (!p.changes.length) return toast("אין מה לשנות");
      if (!confirm(`${st === "on" ? "להפעיל" : "לכבות"} ${p.changes.length} רעיונות?` + (p.dependents && p.dependents.length ? `\nיפסיקו לרוץ גם: ${p.dependents.slice(0, 6).join(", ")}` : ""))) return;
      const r = await call("/api/admin/features/bulk", { method: "POST", body: { keys, state: st, with_deps: true, force: true } });
      await refresh(); undoToast([r.batch], `${r.changes.length} רעיונות עודכנו`);
    } catch (e) { toast(e.message); }
  }

  async function presetStates(p) {
    if (!p) return;
    try {
      const dry = await call("/api/admin/features/preset", { method: "POST", body: { preset: p, dry_run: true } });
      if (!dry.changes.length) { toast("כבר במצב הזה"); return render(); }
      if (!confirm(`הפריסט ישנה ${dry.changes.length} רעיונות. להמשיך?`)) return render();
      const r = await call("/api/admin/features/preset", { method: "POST", body: { preset: p } });
      await refresh(); undoToast(r.batches || [], "הפריסט הוחל");
    } catch (e) { toast(e.message); render(); }
  }

  async function setLevel(keys, level) {
    try {
      const r = await call("/api/admin/features/bulk", { method: "POST", body: { keys, level } });
      keys.forEach((k) => { const it = S.byId.get(k); if (it) it.level = level; });
      undoToast([r.batch], "הרמה עודכנה");
    } catch (e) { toast(e.message); }
  }

  /* ------------------------------------------------------------------ user control (second layer) */
  async function userControl() {
    if (!S.uc) S.uc = await call("/api/admin/user-control");
    if (!S.ux) S.ux = await call("/api/admin/uc");
    const u = S.uc, p = u.policy, f = S.ucf;
    const put = async (body, msg) => {
      try { const r = await call("/api/admin/user-control", { method: "PUT", body }); S.uc = null; await refreshUC(); undoToast(r.batch ? [r.batch] : [], msg || "עודכן"); }
      catch (e) { toast(e.message); }
    };
    const surfRow = (s) => h("div", { class: "kv" }, h("span", {}, SURF[s]), sw(p.per_surface[s] === "on", () => put({ per_surface: { [s]: p.per_surface[s] === "on" ? "off" : "on" } }), "התאמה אישית ב" + SURF[s]));
    const q = f.q.trim();
    const cats = [...new Set(u.items.map((i) => i.category))];
    const items = u.items.filter((i) => i.state !== "cancelled" && (!f.cat || i.category === f.cat) && (!q || i.name.includes(q) || i.key.includes(q)));
    const prevUid = h("input", { class: "field", inputmode: "numeric", placeholder: "מזהה משתמש (לא חובה)", "aria-label": "מזהה משתמש לתצוגה מקדימה", style: "flex:1;min-width:140px" });
    const prevSurf = sel([["mini", SURF.mini], ["app", SURF.app], ["bot", SURF.bot]], "mini", () => {}, "משטח לתצוגה");
    const prevOut = h("div", { class: "hint" });
    const X = S.ux, on = X.on;
    const prevTag = on.adv_uc_per_group && X.groups.length ? sel([["", "בלי קבוצה"], ...X.groups.map((g) => [g.tag, g.title || g.tag])], "", () => {}, "קבוצה לתצוגה") : null;
    const preview = async () => {
      try {
        const r = await call(`/api/admin/user-control/preview?uid=${Number(prevUid.value) || 0}&surface=${prevSurf.value}&tag=${encodeURIComponent(prevTag ? prevTag.value : "")}`);
        const m = r.manifest, by = (slot) => m.entries.filter((e) => e.slot === slot);
        const mock = on.adv_uc_preview_as_user ? h("div", { class: "phone", style: "min-height:0;margin-top:8px", "aria-label": "תצוגה מקדימה, קריאה בלבד" },
          h("div", { class: "tg warn", style: "display:inline-block;margin-bottom:6px" }, "👁 תצוגה מקדימה · קריאה בלבד" + (r.dummy ? " · משתמש דמה" : "") + (r.group ? ` · קבוצה: ${r.group.title || r.group.tag}` : "")),
          ...["tabbar", "home", "settings", "menu", "new"].filter((sl) => by(sl).length).map((sl) => h("div", { class: "slot" }, h("div", { class: "st" }, sl), by(sl).map((e) => h("div", { class: "pi", style: "cursor:default" }, h("span", { class: "lb" }, e.label || e.id))))),
          r.open ? h("div", { class: "slot" }, h("div", { class: "st" }, "ההתאמה שלי"), r.personal.length ? r.personal.slice(0, 12).map((i) => h("div", { class: "pi" + (i.hidden ? " off" : ""), style: "cursor:default" }, h("span", { class: "lb" }, (i.hidden ? "🙈 " : "") + (i.label || i.name)), h("span", { class: "tg" }, LV[i.level]))) : h("p", { class: "hint" }, "אין תכונות פתוחות להתאמה")) : null) : null;
        prevOut.replaceChildren(...[h("div", {}, `כך המשתמש רואה: ${m.features.length} תכונות פעילות, ${m.entries.length} כפתורים.`),
          h("div", {}, r.open ? `"ההתאמה שלי": ${r.personal.length} תכונות שאפשר להתאים` + (r.personal.filter((i) => i.hidden).length ? `, ${r.personal.filter((i) => i.hidden).length} מוסתרות אצלו` : "") : `"ההתאמה שלי" סגור במשטח הזה.`), mock].filter(Boolean));
      } catch (e) { toast(e.message); }
    };
    return h("div", {},
      h("div", { class: "card" },
        h("div", { class: "kv" }, h("b", {}, "אפשר למשתמשים התאמה אישית"), sw(p.master === "on", () => {
          if (p.master !== "on" || confirm("לכבות? כל ההעדפות האישיות יושעו (לא יימחקו).")) put({ master: p.master === "on" ? "off" : "on" });
        }, "מתג ראשי")),
        p.master === "on" ? ["bot", "app", "mini"].map(surfRow) : h("p", { class: "hint", style: "margin:0" }, "סגור: אף משתמש לא יכול להתאים כלום, וההעדפות שכבר נשמרו מושעות.")),
      h("div", { class: "row", style: "margin-top:10px" }, h("span", { class: "tag" }, `🔒 ${u.levels.locked}`), h("span", { class: "tag" }, `👁 ${u.levels.hide}`), h("span", { class: "tag" }, `🎛 ${u.levels.arrange}`)),
      (u.suggestions || []).map((t) => h("div", { class: "insight warn" }, t)),
      h("h3", { style: "margin:16px 0 6px" }, "פריסטים"),
      h("div", { class: "row" }, Object.entries(u.presets).map(([k, l]) => h("button", { class: "btn small ghost", onclick: () => confirm(`להחיל "${l}"${f.cat ? " על " + f.cat : " על כל הרעיונות"}?`) && put({ preset: k, category: f.cat || null }, "הפריסט הוחל") }, l))),
      h("h3", { style: "margin:16px 0 6px" }, "כך המשתמש רואה"),
      h("div", { class: "row" }, ...[prevUid, prevSurf, prevTag, h("button", { class: "btn small", onclick: preview }, "הצג")].filter(Boolean)), prevOut,
      ...ucExtras(put),
      h("h3", { style: "margin:16px 0 6px" }, "רמה לכל רעיון"),
      h("input", { class: "field", type: "search", placeholder: "חיפוש", value: f.q, "aria-label": "חיפוש רעיון", oninput: (e) => { f.q = e.target.value; clearTimeout(S.ucT); S.ucT = setTimeout(render, 250); } }),
      h("div", { class: "fl" }, sel([["", "כל הנושאים"], ...cats.map((c) => [c, c])], f.cat, (v) => { f.cat = v; render(); }, "נושא"),
        f.cat ? sel([["", "כל הנושא ל…"], ...Object.entries(LV)], "", (v) => v && put({ category: f.cat, level: v }, "הרמה הוחלה על הנושא"), "רמה לכל הנושא") : h("span")),
      h("div", { style: "display:grid;gap:6px;margin-top:8px" }, items.slice(0, S.shown).map((i) => h("div", { class: "card fi", style: "content-visibility:auto;contain-intrinsic-size:auto 60px" },
        h("div", { class: "nm" }, i.name, h("div", { class: "tags" }, h("span", { class: "tg" }, ST[i.state] + " " + ST_HE[i.state]), i.level !== i.suggested ? h("span", { class: "tg" }, "הוצע: " + LV[i.suggested]) : null)),
        h("select", { class: "lvsel", "aria-label": "רמה: " + i.name, onchange: (e) => put({ levels: { [i.key]: e.target.value } }, "הרמה עודכנה") },
          Object.entries(LV).map(([v, l]) => h("option", { value: v, selected: v === i.level }, l)))))),
      items.length > S.shown ? h("button", { class: "btn ghost", style: "width:100%;margin-top:8px", onclick: () => { S.shown += PAGE; render(); } }, "עוד") : null);
  }
  async function refreshUC() { S.uc = await call("/api/admin/user-control"); S.ux = null; await loadAll(); render(); }

  /* wave 2: saved presets, groups, access requests, limits, usage report, forced notices (each one only when on) */
  function ucExtras(put) {
    const X = S.ux, on = X.on, out = [];
    const act = async (fn, msg) => { try { const r = await fn(); S.ux = null; S.uc = null; await refreshUC(); if (msg) undoToast(r && r.batch ? [r.batch] : [], msg); } catch (e) { toast(e.message); } };
    if (on.adv_uc_presets) {
      const nm = h("input", { class: "field", placeholder: "שם לפריסט מהמצב הנוכחי", maxlength: "30", style: "flex:1;min-width:160px", "aria-label": "שם פריסט" });
      out.push(h("h3", { style: "margin:16px 0 6px" }, "💾 פריסטים שמורים"),
        h("div", { style: "display:grid;gap:6px" }, X.presets.filter((p) => !p.builtin).map((p) => h("div", { class: "card fi" }, h("span", { class: "nm" }, p.title),
          h("button", { class: "btn small", onclick: () => confirm(`להחיל "${p.title}"?`) && act(() => call("/api/admin/uc/presets/apply", { method: "POST", body: { name: p.name } }), "הוחל") }, "החל"),
          p.name !== "_before" ? h("button", { class: "btn small danger", "aria-label": "מחק " + p.title, onclick: () => confirm("למחוק?") && act(() => call("/api/admin/uc/presets/" + encodeURIComponent(p.name), { method: "DELETE" })) }, "🗑") : null))),
        h("div", { class: "row", style: "margin-top:6px" }, nm, h("button", { class: "btn small", onclick: () => nm.value.trim() && act(() => call("/api/admin/uc/presets", { method: "POST", body: { name: nm.value } }), "נשמר") }, "שמור")));
    }
    if (on.adv_uc_per_group) {
      const tag = h("input", { class: "field", placeholder: "תגית (למשל kids)", "aria-label": "תגית", style: "flex:1;min-width:110px" });
      const ttl = h("input", { class: "field", placeholder: "שם (ילדים)", "aria-label": "שם הקבוצה", style: "flex:1;min-width:110px" });
      const mode = sel([["locked", "🔒 נעול"], ["moderate", "👁 מתון"], ["free", "🎛 חופשי"]], "moderate", () => {}, "מצב");
      const pr = h("input", { class: "field", type: "number", value: "10", "aria-label": "עדיפות", style: "width:90px" });
      const uid = h("input", { class: "field", inputmode: "numeric", placeholder: "מזהה משתמש", "aria-label": "מזהה משתמש", style: "flex:1;min-width:120px" });
      const utag = h("input", { class: "field", placeholder: "תגית", "aria-label": "תגית למשתמש", style: "flex:1;min-width:100px" });
      out.push(h("h3", { style: "margin:16px 0 6px" }, "👥 קבוצות משתמשים"),
        h("p", { class: "hint", style: "margin:0 0 6px" }, "כשלמשתמש יש כמה תגיות, הקבוצה עם העדיפות הגבוהה קובעת."),
        h("div", { style: "display:grid;gap:6px" }, X.groups.map((g) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `${g.title || g.tag} · ${g.tag}`, h("div", { class: "tags" }, h("span", { class: "tg" }, { locked: "🔒 נעול", moderate: "👁 מתון", free: "🎛 חופשי" }[g.mode]), h("span", { class: "tg" }, "עדיפות " + g.priority), h("span", { class: "tg" }, g.users + " משתמשים"))),
          h("button", { class: "btn small danger", "aria-label": "מחק קבוצה " + g.tag, onclick: () => confirm("למחוק את הקבוצה?") && act(() => call("/api/admin/uc/groups/" + encodeURIComponent(g.tag), { method: "DELETE" })) }, "🗑")))),
        h("div", { class: "row", style: "margin-top:6px" }, tag, ttl, mode, pr, h("button", { class: "btn small", onclick: () => tag.value.trim() && act(() => call("/api/admin/uc/groups", { method: "PUT", body: { tag: tag.value, title: ttl.value, mode: mode.value, priority: Number(pr.value) || 0 } }), "הקבוצה נשמרה") }, "הוסף")),
        h("div", { class: "row", style: "margin-top:6px" }, uid, utag,
          h("button", { class: "btn small", onclick: () => uid.value && utag.value && act(() => call("/api/admin/uc/tags", { method: "PUT", body: { user_id: Number(uid.value), tag: utag.value, on: true } }), "התגית נוספה") }, "תייג"),
          h("button", { class: "btn small ghost", onclick: () => uid.value && utag.value && act(() => call("/api/admin/uc/tags", { method: "PUT", body: { user_id: Number(uid.value), tag: utag.value, on: false } }), "התגית הוסרה") }, "הסר")));
    }
    if (on.adv_uc_request_access) {
      out.push(h("h3", { style: "margin:16px 0 6px" }, `🙋 בקשות שליטה (${X.requests.length})`),
        X.requests.length ? h("div", { style: "display:grid;gap:6px" }, X.requests.map((r) => h("div", { class: "card fi" },
          h("span", { class: "nm" }, r.name, h("div", { class: "hint" }, `משתמש ${r.user_id}` + (r.note ? " · " + r.note : ""))),
          h("button", { class: "btn small", onclick: () => act(() => call("/api/admin/uc/requests/" + r.id, { method: "POST", body: { approve: true, level: "hide" } }), "אושר") }, "👁"),
          h("button", { class: "btn small", "aria-label": "אשר סידור", onclick: () => act(() => call("/api/admin/uc/requests/" + r.id, { method: "POST", body: { approve: true, level: "arrange" } }), "אושר") }, "🎛"),
          h("button", { class: "btn small danger", "aria-label": "דחה", onclick: () => act(() => call("/api/admin/uc/requests/" + r.id, { method: "POST", body: { approve: false } }), "נדחה") }, "✋")))) : h("p", { class: "hint" }, "אין בקשות ממתינות."));
    }
    if (on.adv_uc_limits) {
      const mx = h("input", { class: "field", type: "number", min: "0", value: String(X.limits.max_hidden), "aria-label": "מקסימום הסתרות למשתמש", style: "width:110px" });
      const pin = h("input", { class: "field", value: X.limits.pinned.join(", "), placeholder: "מזהים מופרדים בפסיק", "aria-label": "תכונות נעוצות", style: "flex:1;min-width:180px", dir: "ltr" });
      out.push(h("h3", { style: "margin:16px 0 6px" }, "📏 מגבלות התאמה"),
        h("p", { class: "hint", style: "margin:0 0 6px" }, "0 = בלי מגבלה. תכונות נעוצות תמיד נעולות לכולם."),
        h("div", { class: "row" }, mx, pin, h("button", { class: "btn small", onclick: () => act(() => call("/api/admin/uc/limits", { method: "PUT", body: { max_hidden: Number(mx.value) || 0, pinned: pin.value.split(",").map((x) => x.trim()).filter(Boolean) } }), "המגבלות נשמרו") }, "שמור")));
    }
    if (on.adv_uc_usage_report && X.report) {
      const R = X.report;
      out.push(h("h3", { style: "margin:16px 0 6px" }, "📊 מה משתמשים מסתירים"),
        h("p", { class: "hint", style: "margin:0 0 6px" }, `${R.users_with_prefs} משתמשים עם התאמות. ${R.note}`),
        R.top_hidden.length ? h("div", { style: "display:grid;gap:4px" }, R.top_hidden.slice(0, 10).map((x) => h("div", { class: "card fi", style: "padding:6px 10px" }, h("span", { class: "nm" }, x.name),
          h("span", { class: "tg" }, `${x.count}` + (x.share != null ? ` · ${Math.round(x.share * 100)}%` : ""))))) : h("p", { class: "hint" }, "עוד אין נתונים."));
    }
    if (on.adv_uc_forced_notices) {
      const tx = h("textarea", { class: "field", rows: "3", maxlength: "600", placeholder: "הודעה שכל המשתמשים יראו ויאשרו שקראו", "aria-label": "טקסט ההודעה" });
      out.push(h("h3", { style: "margin:16px 0 6px" }, "📢 הודעות חובה"), tx,
        h("button", { class: "btn small", style: "margin-top:6px", onclick: () => tx.value.trim() && confirm("לפרסם לכל המשתמשים?") && act(() => call("/api/admin/notices", { method: "POST", body: { text: tx.value } }), "ההודעה פורסמה") }, "📢 פרסם"),
        h("div", { style: "display:grid;gap:6px;margin-top:8px" }, X.notices.map((n) => h("div", { class: "card fi" }, h("span", { class: "nm" }, n.text, h("div", { class: "hint" }, `${n.acks} קראו` + (n.active ? "" : " · הסתיימה"))),
          n.active ? h("button", { class: "btn small ghost", onclick: () => act(() => call(`/api/admin/notices/${n.id}/end`, { method: "POST" }), "ההודעה הסתיימה") }, "סיים") : null))));
    }
    void put;
    return out;
  }

  /* ------------------------------------------------------------------ layout editor */
  const clone = (o) => JSON.parse(JSON.stringify(o));
  async function loadLayout() {
    const r = await call("/api/admin/layouts/" + S.layName);
    S.lay = { ...r, work: clone(r.draft.layout), dirty: false };
    S.hist = []; S.fut = [];
    if (X() && X().loadLayer) await X().loadLayer(ctx());           // wave 9: a variant (role / tag / device / my banner)
  }
  function snapshot() { S.hist.push(JSON.stringify(S.lay.work)); if (S.hist.length > 50) S.hist.shift(); S.fut = []; S.lay.dirty = true; window.__unsaved = true; }
  const entryOf = (k, e) => S.lay.tray.find((t) => t.key === k && t.id === e);

  async function layoutTab() {
    if (!S.lay || S.lay.surface !== S.layName) await loadLayout();
    const L = S.lay, w = L.work;
    const placed = new Set(w.slots.flatMap((s) => s.items.map((i) => i.feature_key + "/" + i.entry)));
    const tray = L.tray.filter((t) => !placed.has(t.key + "/" + t.id));
    const isKb = S.layName === "bot_keyboards";
    const gridOn = X() && X().on("adv_layout_widgets_home") && /_home$/.test(S.layName);
    const phone = h("div", { class: "phone" + (gridOn ? " grid" : ""), "aria-label": "תצוגה מקדימה" }, w.slots.map((slot) => {
      const folder = String(slot.id).startsWith("folder:");
      const zone = h("div", { class: "slot" + (folder ? " folder" : "") + (gridOn && slot.id !== "new" ? " home-grid" : ""), "data-slot": slot.id }, h("div", { class: "st" }, h("span", {}, (folder ? (slot.icon || "📁") + " " : "") + (slot.title || slot.id)),
        folder ? h("button", { class: "btn quiet small", "aria-label": "מחק תיקייה " + (slot.title || ""), onclick: () => { if (!confirm("למחוק את התיקייה? הכפתורים יחזרו למגש.")) return; snapshot(); w.slots = w.slots.filter((x) => x !== slot); render(); } }, "✕")
          : h("span", {}, slot.max ? `${slot.items.length}/${slot.max}` : "")));
      if (isKb) {
        const rows = new Map();
        slot.items.forEach((it, idx) => { const r = it.row || 0; if (!rows.has(r)) rows.set(r, []); rows.get(r).push(pi(it, slot.id, idx)); });
        [...rows.keys()].sort((a, b) => a - b).forEach((r) => zone.append(h("div", { class: "kbrow" }, rows.get(r))));
      } else slot.items.forEach((it, idx) => zone.append(pi(it, slot.id, idx)));
      return zone;
    }));
    const trayEl = h("div", { class: "card tray" }, h("b", {}, "מגש הכפתורים"), h("p", { class: "hint", style: "margin:4px 0" }, "גוררים לאזור בטלפון. במגע: לחיצה ארוכה ואז גרירה."),
      tray.length ? tray.map((t) => pi({ feature_key: t.key, entry: t.id, label: "", size: "m", roles: t.roles }, "__tray", -1)) : h("p", { class: "hint" }, "כל הכפתורים כבר במקום."));
    const versions = h("select", { class: "field", "aria-label": "גרסאות", onchange: async (e) => {
      const v = Number(e.target.value); if (!v) return;
      if (!confirm(`להחזיר את גרסה ${v} כגרסה החיה?`)) return;
      try { await call(`/api/admin/layouts/${S.layName}/publish`, { method: "POST", body: { version: v } }); toast("הגרסה הוחזרה ופורסמה"); S.lay = null; render(); } catch (err) { toast(err.message); }
    } }, h("option", { value: "" }, "גרסאות…"), (L.versions || []).map((v) => h("option", { value: v.version }, `גרסה ${v.version}${v.published ? " (חיה)" : ""} · ${new Date(v.created_at * 1000).toLocaleString("he-IL")}`)));
    const fileIn = h("input", { type: "file", accept: "application/json", class: "hidden", onchange: async (e) => {
      try { const j = JSON.parse(await e.target.files[0].text()); if (!j.slots) throw new Error(); snapshot(); L.work = j; render(); toast("נטען. בדקו ושמרו"); } catch { toast("קובץ לא תקין"); }
    } });
    return h("div", {},
      h("div", { class: "sub", role: "tablist" }, (X() && X().layouts ? X().layouts(LAYOUTS) : LAYOUTS).map(([id, l]) => h("button", { class: "seg-b", role: "tab", "aria-selected": String(S.layName === id),
        onclick: () => { if (L.dirty && !confirm("יש שינויים שלא נשמרו. לעבור בכל זאת?")) return; S.layName = id; S.lay = null; render(); } }, l))),
      h("div", { class: "bar" },
        h("button", { class: "btn small ghost", disabled: !S.hist.length, "aria-label": "בטל פעולה", onclick: () => { S.fut.push(JSON.stringify(L.work)); L.work = JSON.parse(S.hist.pop()); render(); } }, "↶"),
        h("button", { class: "btn small ghost", disabled: !S.fut.length, "aria-label": "בצע שוב", onclick: () => { S.hist.push(JSON.stringify(L.work)); L.work = JSON.parse(S.fut.pop()); render(); } }, "↷"),
        h("button", { class: "btn small", onclick: () => saveLayout(false) }, "💾 טיוטה"),
        h("button", { class: "btn small", onclick: () => saveLayout(true) }, "🚀 פרסם"),
        h("button", { class: "btn small ghost", onclick: () => { if (confirm("לאפס לברירת המחדל (בטיוטה)?")) { snapshot(); L.work = clone(L.default); render(); } } }, "↺ ברירת מחדל"),
        h("button", { class: "btn small ghost", onclick: () => { const a = h("a", { href: URL.createObjectURL(new Blob([JSON.stringify(L.work, null, 2)], { type: "application/json" })), download: `layout-${S.layName}.json` }); a.click(); } }, "⬇️ JSON"),
        h("button", { class: "btn small ghost", onclick: () => fileIn.click() }, "⬆️ JSON"), fileIn, ...(X() ? X().layoutBar(ctx()) : [])),
      h("p", { class: "hint", style: "margin:4px 0" }, `${L.dirty ? "● טיוטה לא שמורה · " : ""}חי: גרסה ${L.live.version || "ברירת מחדל"}. מותר לגרור רק לאזורים המוגדרים, ולכן אי אפשר לשבור את הממשק.`),
      X() && X().layerNote ? X().layerNote(ctx()) : null,
      h("div", { class: "le" }, phone, h("div", {}, trayEl, h("div", { style: "margin-top:8px" }, versions))));
  }

  function pi(it, slotId, idx) {
    const e = entryOf(it.feature_key, it.entry) || { label: it.entry, name: it.feature_key, active: false };
    const el = h("div", { class: `pi ${/^\dx\d$/.test(it.size || "") ? "s" + it.size : it.size || "m"}${e.active === false ? " off" : ""}`, tabindex: "0", role: "button",
      "aria-label": `${it.label || e.label} (${e.name})${e.active === false ? " · כבוי" : ""}. Enter לעריכה`,
      "data-slot": slotId, "data-idx": String(idx), "data-k": it.feature_key, "data-e": it.entry },
      h("span", { class: "gr", "aria-hidden": "true" }, "⋮⋮"), h("span", { class: "lb" }, it.label || e.label || it.entry),
      it.roles === "admin" ? h("span", { class: "tg" }, "מנהלים") : null, e.active === false ? h("span", { class: "tg" }, "כבוי") : null);
    el.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && slotId !== "__tray") editItem(slotId, idx); });
    drag(el, it, slotId, idx);
    return el;
  }

  /* drag: mouse at once, touch after a 300ms press (so scrolling still works) */
  function drag(el, it, from, idx) {
    let timer = null, ghost = null, start = null, over = null;
    const begin = (x, y) => {
      ghost = el.cloneNode(true); ghost.classList.add("ghost"); document.body.append(ghost); el.classList.add("ph");
      move(x, y); try { tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred("light"); } catch {}
    };
    const snapOn = X() && X().on("adv_layout_snap_grid");
    let guide = null;
    const move = (x, y) => {
      const gx = snapOn ? Math.round((x - 120) / 8) * 8 : x - 120, gy = snapOn ? Math.round((y - 22) / 8) * 8 : y - 22;   // adv_layout_snap_grid
      ghost.style.left = gx + "px"; ghost.style.top = gy + "px";
      ghost.style.visibility = "hidden";
      const t = document.elementFromPoint(x, y);
      ghost.style.visibility = "";
      const z = t && t.closest(".slot");
      if (over && over !== z) over.classList.remove("over");
      over = z; if (z) z.classList.add("over");
      if (snapOn) {
        if (!guide) { guide = document.createElement("div"); guide.className = "snap-guide"; }
        if (!z) { guide.remove(); return; }
        const nodes = [...z.querySelectorAll(".pi:not(.ph)")];
        const nxt = nodes.find((n) => y < n.getBoundingClientRect().top + n.getBoundingClientRect().height / 2);
        nxt ? nxt.before(guide) : z.append(guide);
        const sl = slotOf(z.dataset.slot);
        guide.dataset.m = sl ? `${(sl.items.length + (from === z.dataset.slot ? 0 : 1))}${sl.max ? "/" + sl.max : ""} · ${Math.round((y - z.getBoundingClientRect().top) / 8) * 8}px` : "";
      }
    };
    const end = (x, y) => {
      if (guide) guide.remove();
      el.classList.remove("ph"); if (ghost) ghost.remove();
      if (over) over.classList.remove("over");
      const was = ghost; ghost = null;
      if (!was) return false;
      const z = over; over = null;
      if (!z) { if (from !== "__tray" && confirm("להחזיר את הכפתור למגש?")) { snapshot(); slotOf(from).items.splice(idx, 1); render(); } return true; }
      const to = z.dataset.slot, slot = slotOf(to);
      const lockName = X() && X().locked ? X().locked(to) || X().locked(from) : null;          // adv_layout_live_collab
      if (lockName) { toast(`האזור הזה בעריכה אצל ${lockName} עכשיו`); return true; }
      if (slot.max && slot.items.length >= slot.max && to !== from) { toast(`באזור הזה עד ${slot.max} כפתורים`); return true; }
      let at = slot.items.length;
      for (const node of z.querySelectorAll(".pi")) { const r = node.getBoundingClientRect(); if (y < r.top + r.height / 2) { at = Number(node.dataset.idx); break; } }
      snapshot();
      let item = it;
      if (from !== "__tray") { item = slotOf(from).items.splice(idx, 1)[0]; if (from === to && at > idx) at -= 1; }
      else item = { feature_key: it.feature_key, entry: it.entry, label: "", icon: "", size: "m", row: 0, col: 0, roles: it.roles || "all" };
      const kb = S.layName === "bot_keyboards";
      if (kb && from !== to) item.row = slot.items.reduce((m, x) => Math.max(m, (x.row || 0) + 1), 0);   // its own row
      slot.items.splice(at, 0, item);
      if (!kb) slot.items.forEach((x, n) => { x.row = n; });
      render(); return true;
    };
    el.addEventListener("pointerdown", (ev) => {
      if (ev.button > 0) return;
      start = { x: ev.clientX, y: ev.clientY, id: ev.pointerId };
      if (ev.pointerType === "mouse") return;
      timer = setTimeout(() => { el.setPointerCapture(start.id); begin(start.x, start.y); }, 300);
    });
    el.addEventListener("pointermove", (ev) => {
      if (!start) return;
      if (ghost) { ev.preventDefault(); return move(ev.clientX, ev.clientY); }
      const dist = Math.hypot(ev.clientX - start.x, ev.clientY - start.y);
      if (ev.pointerType === "mouse" && dist > 6) { el.setPointerCapture(ev.pointerId); begin(ev.clientX, ev.clientY); }
      else if (ev.pointerType !== "mouse" && dist > 10) { clearTimeout(timer); start = null; }
    });
    const up = (ev) => {
      clearTimeout(timer);
      const moved = end(ev.clientX, ev.clientY);
      if (!moved && start && from !== "__tray") editItem(from, idx);
      start = null;
    };
    el.addEventListener("pointerup", up);
    el.addEventListener("pointercancel", () => { clearTimeout(timer); start = null; if (ghost) { ghost.remove(); ghost = null; el.classList.remove("ph"); } });
  }
  const slotOf = (id) => S.lay.work.slots.find((s) => s.id === id);

  function editItem(slotId, idx) {
    const it = slotOf(slotId).items[idx]; if (!it) return;
    const e = entryOf(it.feature_key, it.entry) || { label: it.entry };
    const close = () => { scrim.remove(); sh.remove(); };
    const label = h("input", { class: "field", value: it.label || "", placeholder: e.label, maxlength: "40", "aria-label": "שם הכפתור" });
    const iconIn = h("input", { class: "field", value: it.icon || "", placeholder: "אייקון (לא חובה)", maxlength: "20", "aria-label": "אייקון" });
    const sizes = [["s", "קטן"], ["m", "בינוני"], ["l", "גדול"]];
    if (X() && X().on("adv_layout_widgets_home") && /_home$/.test(S.layName)) sizes.push(["1x1", "▫️ 1×1"], ["2x1", "▭ 2×1"], ["2x2", "◻️ 2×2"], ["4x1", "▬ 4×1"]);
    const size = sel(sizes, it.size || "m", () => {}, "גודל");
    const more = X() && X().itemExtras ? X().itemExtras(it, ctx()) : null;
    const roles = sel([["all", "כולם"], ["admin", "מנהלים בלבד"]], it.roles || "all", () => {}, "מי רואה");
    const row = S.layName === "bot_keyboards" ? h("input", { class: "field", type: "number", min: "1", max: "100", value: String((it.row || 0) + 1), "aria-label": "שורה במקלדת" }) : null;
    const scrim = h("div", { class: "scrim2", onclick: close });
    const sh = h("div", { class: "sheet2", role: "dialog", "aria-label": "עריכת כפתור" },
      h("b", {}, e.name || it.feature_key), label, iconIn, h("div", { class: "fl" }, size, roles), row ? h("label", { class: "hint" }, "שורה במקלדת", row) : null,
      ...(more ? more.els : []),
      h("div", { class: "row" },
        h("button", { class: "btn", onclick: async () => { const cp = { ...it }; if (more && !(await more.apply(cp))) return; snapshot(); Object.assign(it, cp, { label: label.value.trim(), icon: iconIn.value.trim(), size: size.value, roles: roles.value }); if (!cp.gestures) delete it.gestures; if (row) it.row = Math.max(0, Number(row.value) - 1); close(); render(); } }, "שמור"),
        h("button", { class: "btn danger", onclick: () => { snapshot(); slotOf(slotId).items.splice(idx, 1); close(); render(); } }, "הסר למגש"),
        h("button", { class: "btn ghost", onclick: close }, "סגור")));
    document.body.append(scrim, sh); label.focus();
  }

  async function saveLayout(publish) {
    if (X() && X().saveLayer && await X().saveLayer(ctx(), publish)) return;
    try {
      const r = await call("/api/admin/layouts/" + S.layName, { method: "PUT", body: { layout: S.lay.work, publish } });
      toast(publish ? `פורסם (גרסה ${r.version}). מתעדכן בכל המכשירים תוך 30 שניות` : `נשמרה טיוטה (גרסה ${r.version})`);
      S.lay = null; window.__unsaved = false; render(); try { window.Features && Features.check(); } catch {}
    } catch (e) { toast((e.data && e.data.errors) ? e.data.errors.slice(0, 3).join(" · ") : e.message); }
  }

  /* ------------------------------------------------------------------ log + health */
  async function logTab() {
    const r = await call("/api/admin/features/audit?limit=80");
    const fmt = (t) => window.UX ? UX.ago(t) : new Date(t * 1000).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" });
    const name = (k) => (S.byId && S.byId.get(k) && S.byId.get(k).name) || k;
    const onoff = (v) => v === "on" ? "פתוח" : "סגור";
    const describe = (x) => {
      if (x.kind === "state" || x.kind.startsWith("state:")) return `${ST[x.old] || ""} ${ST_HE[x.old] || x.old} ← ${ST[x.new] || ""} ${ST_HE[x.new] || x.new}` + (x.kind.includes(":") ? ` (רק ב${SURF[x.kind.split(":")[1]] || ""})` : "");
      if (x.kind === "level") return `שליטת משתמש: ${LV[x.old] || x.old} ← ${LV[x.new] || x.new}`;
      if (x.kind === "policy") {
        try {
          const a = JSON.parse(x.old), b = JSON.parse(x.new), out = [];
          if (a.master !== b.master) out.push(`מתג ראשי: ${onoff(b.master)}`);
          for (const k of Object.keys(b.per_surface || {})) if ((a.per_surface || {})[k] !== b.per_surface[k]) out.push(`${SURF[k]}: ${onoff(b.per_surface[k])}`);
          return out.join(" · ") || "מדיניות";
        } catch { return "מדיניות שליטת משתמש"; }
      }
      if (x.kind === "layout") return `פריסה ${x.key}: ${x.new}${x.note === "publish" ? " (פורסם)" : ""}`;
      if (x.key === "undo") return "ביטול שינוי: " + x.new;
      return `${x.kind}: ${x.new}`;
    };
    return h("div", { style: "display:grid;gap:6px" }, r.items.length ? r.items.map((x) => h("div", { class: "card", style: "font-size:14px" },
      h("div", { class: "row between" }, h("b", {}, x.kind === "policy" ? "שליטת משתמש" : x.key === "undo" ? "↩️ ביטול" : name(x.key)), h("span", { class: "hint" }, fmt(x.ts))),
      h("div", { class: "hint" }, describe(x) + (x.undone ? " · בוטל" : "") + (x.note && x.note !== "publish" ? " · " + x.note : "")))) : h("p", { class: "empty" }, "עוד אין שינויים ביומן."));
  }
  async function healthTab() {
    const r = await call("/api/admin/features/health");
    const fileIn = h("input", { type: "file", accept: "application/json", class: "hidden", onchange: async (e) => {
      try { const data = JSON.parse(await e.target.files[0].text()); const res = await call("/api/admin/features/import", { method: "POST", body: { data } }); await refresh(); undoToast([res.batch], `יובאו ${res.changed} שינויים`); }
      catch (err) { toast(err.message || "קובץ לא תקין"); }
    } });
    const line = (ok, t) => h("div", { class: "insight " + (ok ? "ok" : "bad") }, t);
    return h("div", {},
      line(r.ok, r.ok ? "✅ הכל תקין: אין תלויות שבורות, התנגשויות או קריסות." : "⚠️ נמצאו בעיות"),
      r.broken_deps.length ? line(false, "פעילים בלי התלויות שלהם: " + r.broken_deps.join(", ")) : null,
      r.conflicts.length ? line(false, "התנגשויות: " + r.conflicts.map((c) => c.join("↔")).join(", ")) : null,
      r.cycles.length ? line(false, "מעגלי תלות: " + r.cycles.map((c) => c.join(" → ")).join("; ")) : null,
      r.failing.map((f) => line(false, `${f.key}: ${f.streak} קריסות ברצף (${f.error})`)),
      h("h3", { style: "margin:16px 0 6px" }, "גיבוי המצבים"),
      h("div", { class: "row" },
        h("button", { class: "btn small ghost", onclick: async () => { const d = await call("/api/admin/features/export"); const a = h("a", { href: URL.createObjectURL(new Blob([JSON.stringify(d, null, 2)], { type: "application/json" })), download: "features.json" }); a.click(); } }, "⬇️ ייצוא"),
        h("button", { class: "btn small ghost", onclick: () => fileIn.click() }, "⬆️ ייבוא"), fileIn),
      h("h3", { style: "margin:16px 0 6px" }, "מנוע המתגים"),
      h("div", { class: "card kv" }, h("span", {}, "registry פעיל (כבוי = חזרה לשיטה הישנה, בלי לאבד מצבים)"),
        sw(S.d.registry_enabled, async () => {
          if (S.d.registry_enabled && !confirm("לחזור לשיטת המתגים הישנה? כל המצבים נשמרים.")) return;
          try { await call("/api/admin/registry", { method: "POST", body: { enabled: !S.d.registry_enabled } }); await refresh(); } catch (e) { toast(e.message); }
        }, "registry פעיל")));
  }

  /* ------------------------------------------------------------------ shell */
  const TABS0 = [["ideas", "🧩 רעיונות"], ["uc", "👤 שליטת משתמש"], ["layout", "🧱 פריסה"], ["log", "📜 יומן"], ["health", "🩺 בריאות"]];
  const tabs = () => X() && X().hasTab() ? [...TABS0, ["adv", "🛰 מתקדם"]] : TABS0;
  async function render() {
    const root = S.root;
    if (!root || !root.isConnected) return;
    let body;
    try {
      if (S.tab === "adv" && !(X() && X().hasTab())) S.tab = "ideas";
      body = S.tab === "ideas" ? ideas() : S.tab === "uc" ? await userControl() : S.tab === "layout" ? await layoutTab()
        : S.tab === "log" ? (X() && X().on("adv_ops_audit_diff") ? await X().logTab(ctx()) : await logTab()) : S.tab === "adv" ? await X().tab(ctx()) : await healthTab();
    } catch (e) {
      body = h("div", { class: "empty", role: "alert" }, h("p", {}, e.message), h("button", { class: "btn", onclick: render }, "נסה שוב"));
    }
    const y = root.closest("main") ? root.closest("main").scrollTop : 0;
    root.replaceChildren(
      h("div", { class: "sub", role: "tablist", style: "margin-top:4px" }, tabs().map(([id, l]) => h("button", { class: "seg-b", role: "tab", "aria-selected": String(S.tab === id), onclick: () => { S.tab = id; S.shown = PAGE; render(); } }, l))),
      ...[S.undo ? h("button", { class: "btn small", style: "margin-bottom:8px", onclick: undo }, "↩️ ביטול השינוי האחרון") : null,
        body, window.prevNext ? window.prevNext(tabs(), S.tab, (id) => { S.tab = id; S.shown = PAGE; render(); }, "מעבר בין מסכי התכונות") : null].filter(Boolean));
    banner(root);
    if (root.closest("main")) root.closest("main").scrollTop = y;
  }

  window.AdminCore = {
    async view(ctx) {
      h = ctx.h; toast = ctx.toast; css();
      await loadAll();
      if (!window.AdvX) await new Promise((ok) => { const sc = document.createElement("script"); sc.src = "core/adv-x.js"; sc.onload = ok; sc.onerror = ok; document.head.append(sc); });
      if (window.AdvX) { try { await AdvX.init({ h, toast, call, go: (t) => { S.tab = t; S.shown = PAGE; render(); } }); } catch {} }
      S.root = h("div", { class: "admin-core" });
      const main = document.querySelector("main");
      if (main && !main.dataset.abScroll) {
        main.dataset.abScroll = "1";
        main.addEventListener("scroll", () => { const ab = document.getElementById("ab"); if (ab) ab.classList.toggle("mini", main.scrollTop > 80); }, { passive: true });
      }
      setTimeout(render, 0);
      return S.root;
    },
  };
})();
