/* Wave 9: the advanced extensions in the 🧩 tab of the panel (loaded with admin-core.js). Every part shows only while its
   switch is on.
   banner      health lights, command palette (🔎 / Ctrl+K), scenes, kill switch (double press)
   pending     switch + layout drafts published in one atomic batch, with a list of what changes before publishing
   ideas       per-surface states, schedules, critical mark, "what happens if" report
   layouts     ready templates, folders, history with a visual diff and restore
   🛰 tab      snapshots, rollback in time, scenes, schedules, the critical list, the schema check
   📜 log      every change with its before and after                                                                  */
(function () {
  "use strict";
  let h, toast, call, go;
  const X = { d: null, m: null, pendLay: new Map(), health: null, ht: null, kArm: 0, layer: {}, costs: null, wt: null };
  const on = (k) => !!((X.d && X.d.on && X.d.on[k]) || (X.m && X.m.on && X.m.on[k]) || (X.c && X.c.on && X.c.on[k]) || (X.e && X.e.on && X.e.on[k]) || (X.k && X.k.on && X.k.on[k]));
  const fmtT = (t) => new Date(t * 1000).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" });
  const LVL = { ok: "🟢", warn: "🟡", bad: "🔴", off: "⚪" };
  const DAYS = ["א", "ב", "ג", "ד", "ה", "ו", "ש"];
  const KIND = { state: "🔀 מתגים", level: "👤 שליטת משתמש", layout: "🧱 פריסה", surfaces: "📱 משטחים", policy: "👤 מדיניות", system: "↩️ ביטול", prefs: "העדפות" };
  const CSS = `
.avx-row{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:8px}
.ab.mini .avx-row,.ab.mini .avx-scenes,.ab.mini .avx-w,.ab.mini .avx-tip,.ab.mini .avx-ai{display:none}
.avx-light{display:inline-flex;align-items:center;gap:4px;min-height:32px;padding:0 10px;border-radius:99px;background:var(--surface);border:1px solid var(--line);font-size:12px;font-weight:700}
.avx-kill{min-height:36px;padding:0 12px;border-radius:99px;border:1px solid var(--bad,#d64545);background:transparent;color:var(--bad,#d64545);font:inherit;font-weight:800}
.avx-kill.armed{background:var(--bad,#d64545);color:#fff}
.avx-killed{margin-top:8px;padding:10px 12px;border-radius:12px;background:rgba(214,69,69,.14);border:1px solid var(--bad,#d64545);display:flex;gap:8px;align-items:center}
.avx-killed b{flex:1}
.avx-scene{min-height:32px;padding:0 10px;border-radius:99px;border:1px solid var(--line-2);background:var(--surface);font:inherit;font-size:13px;font-weight:700}
.avx-scene[aria-pressed=true]{background:var(--primary-soft);border-color:var(--primary)}
.avx-pal{position:fixed;inset:0;z-index:60;background:var(--scrim);display:flex;align-items:flex-start;justify-content:center;padding:10vh 12px 12px}
.avx-pal .box{width:100%;max-width:560px;background:var(--surface);border-radius:16px;box-shadow:0 20px 50px rgba(0,0,0,.4);overflow:hidden}
.avx-pal input{width:100%;border:0;border-bottom:1px solid var(--line);background:transparent;padding:16px;font:inherit;font-size:17px;color:var(--text)}
.avx-pal .res{max-height:55vh;overflow:auto;padding:6px}
.avx-pal .it{display:flex;gap:8px;align-items:center;width:100%;min-height:44px;padding:0 10px;border:0;border-radius:10px;background:transparent;font:inherit;color:inherit;text-align:start}
.avx-pal .it[aria-selected=true]{background:var(--primary-soft)}
.avx-pal .it small{color:var(--muted);margin-inline-start:auto}
.avx-diff{display:grid;gap:4px;font-size:13px}
.avx-diff .a{color:var(--ok,#2e9e6a)} .avx-diff .r{color:var(--bad,#d64545);text-decoration:line-through} .avx-diff .m{color:var(--warn,#c98a1b)}
.avx-cols{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.avx-cols .col{border:1px solid var(--line);border-radius:10px;padding:6px;font-size:12px;min-width:0}
.avx-cols .col div{overflow-wrap:anywhere}
.avx-surf{display:flex;gap:6px;align-items:center;margin-top:6px;flex-wrap:wrap}
.avx-surf .tri button{min-width:36px;min-height:34px;font-size:14px}
.avx-days{display:flex;gap:4px;flex-wrap:wrap}
.avx-days button{min-width:38px;min-height:38px;border-radius:10px;border:1px solid var(--line-2);background:var(--surface);font:inherit;font-weight:700}
.avx-days button[aria-pressed=true]{background:var(--primary-soft);border-color:var(--primary)}
.avx-w{display:grid;grid-template-columns:repeat(auto-fill,minmax(104px,1fr));gap:6px;margin-top:8px}
.avx-w .w{border:1px solid var(--line);border-radius:12px;background:var(--surface);padding:6px 8px;min-height:58px}
.avx-w .w b{display:block;font-size:18px;font-variant-numeric:tabular-nums}
.avx-w .w span{font-size:11px;color:var(--muted)}
.avx-w svg{display:block;width:100%;height:18px;margin-top:2px}
.avx-tip{display:flex;gap:6px;align-items:center;font-size:13px;padding:6px 10px;border-radius:10px;background:var(--surface);border:1px solid var(--line);border-inline-start:3px solid var(--primary);margin-top:6px}
.avx-tip span{flex:1}
.avx-graph{width:100%;border:1px solid var(--line);border-radius:14px;background:var(--surface);touch-action:none}
.avx-graph text{font-size:10px;fill:var(--muted)}
.avx-peer{position:absolute;width:12px;height:12px;border-radius:50%;border:2px solid #fff;pointer-events:none;transform:translate(-50%,-50%);z-index:5}
.avx-peer span{position:absolute;top:12px;inset-inline-start:8px;font-size:10px;font-weight:800;color:#fff;padding:0 4px;border-radius:4px;white-space:nowrap}
.slot[data-lock]{outline:2px solid var(--lockc);outline-offset:2px;position:relative}
.slot[data-lock]::before{content:"✏️ " attr(data-lock);position:absolute;top:-10px;inset-inline-start:8px;font-size:10px;font-weight:800;background:var(--lockc);color:#fff;padding:0 6px;border-radius:6px;z-index:2}
.avx-heat{width:100%;aspect-ratio:9/16;max-width:320px;display:block;margin:6px auto;border:1px solid var(--line);border-radius:14px;background:var(--surface)}
.avx-ai{display:flex;gap:6px;margin-top:8px}
.avx-ai input{flex:1}
.avx-layer{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:6px 0;padding:6px 8px;border-radius:10px;background:var(--primary-soft)}
`;
  function css() { if (!document.getElementById("avx-css")) document.head.append(Object.assign(document.createElement("style"), { id: "avx-css", textContent: CSS })); }
  async function load() {
    const [d, m, c, e, k] = await Promise.all([call("/api/admin/adv"), call("/api/admin/advm").catch(() => ({ on: {} })), call("/api/admin/advc").catch(() => ({ on: {} })),
      call("/api/admin/advd").catch(() => ({ on: {} })), call("/api/admin/apkx").catch(() => ({ on: {} }))]);
    X.d = d; X.m = m; X.c = c; X.e = e; X.k = k;
    if (on("adv_state_cost_aware") && !X.costs) { try { X.costs = (await call("/api/admin/advm/costs")); } catch {} }
  }
  const sheet = (title, body, onClose) => {
    const close = () => { scrim.remove(); box.remove(); onClose && onClose(); };
    const scrim = h("div", { class: "scrim2", onclick: close });
    const box = h("div", { class: "sheet2", role: "dialog", "aria-label": title, style: "max-height:85vh;overflow:auto" },
      h("div", { class: "row between" }, h("b", {}, title), h("button", { class: "btn quiet small", "aria-label": "סגור", onclick: close }, "✕")), body);
    document.body.append(scrim, box);
    return close;
  };
  const kv = (label, val) => h("div", { class: "hint" }, label + ": " + val);

  /* ------------------------------------------------------------------ banner */
  function banner(el, c) {
    const row = h("div", { class: "avx-row" });
    if (on("adv_banner_command_palette")) row.append(h("button", { class: "chip", "aria-label": "פלטת פקודות (Ctrl+K)", title: "Ctrl+K", onclick: palette }, "🔎 פקודה"));
    if (on("adv_banner_health_lights")) {
      const box = h("span", { id: "avx-lights", style: "display:contents" });
      paintLights(box);
      row.append(box);
      if (!X.ht) { X.ht = setInterval(() => { if (!document.getElementById("avx-lights")) { clearInterval(X.ht); X.ht = null; return; } refreshHealth(); }, 30000); refreshHealth(); }
    }
    if (on("adv_banner_scenes") && X.d.scenes) {
      for (const s of X.d.scenes) row.append(h("button", { class: "avx-scene", "aria-pressed": String(!!s.active), onclick: () => sceneGo(s, c) }, `${s.icon} ${s.title}`));
      if (X.d.scene) row.append(h("button", { class: "avx-scene", onclick: () => sceneLeave(c) }, "↩️ חזרה למצב הקודם"));
    }
    if (on("adv_state_kill_switch") && !X.d.killed) {
      const b = h("button", { class: "avx-kill" + (Date.now() - X.kArm < 3000 ? " armed" : ""), onclick: () => kill(b, c) }, Date.now() - X.kArm < 3000 ? "🛑 לחצו שוב לאישור" : "🛑 מתג חירום");
      row.append(b);
    }
    if (on("adv_banner_voice")) row.append(h("button", { class: "chip", "aria-label": "פקודה קולית", onclick: () => voice(c) }, "🎙 קול"));
    if (on("adv_banner_ai_assistant")) {
      const inp = h("input", { class: "field", placeholder: "🤖 מה לשנות? (למשל: תעשה את האפליקציה פשוטה לילדים)", "aria-label": "בקשה לעוזר", maxlength: "400",
        onkeydown: (ev) => { if (ev.key === "Enter") assistant(inp.value, c); } });
      el.append(h("div", { class: "avx-ai" }, inp, h("button", { class: "btn small", onclick: () => assistant(inp.value, c) }, "הצע")));
    }
    if (on("adv_banner_live_viewers") && X.m.live) row.prepend(h("button", { class: "chip", id: "avx-live", "aria-label": "משתמשים עכשיו", onclick: () => sheet("👥 מחוברים עכשיו", h("div", { class: "avx-diff" },
      h("div", {}, `🤖 בוט: ${X.m.live.bot}`), h("div", {}, `📱 אפליקציה: ${X.m.live.app}`), h("div", {}, `🧩 מיני-אפליקציה: ${X.m.live.mini}`), h("p", { class: "hint" }, "מי שהיה פעיל בדקה האחרונה."))) }, `👥 ${X.m.live.total} עכשיו`));
    if (row.childNodes.length) el.append(row);
    if (on("adv_banner_widgets")) { const wb = h("div", { class: "avx-w", id: "avx-widgets" }); el.append(wb); paintWidgets(wb); if (!X.wt) X.wt = setInterval(() => { const n = document.getElementById("avx-widgets"); if (!n) { clearInterval(X.wt); X.wt = null; return; } paintWidgets(n, true); }, 30000); }
    if (on("adv_banner_tips")) for (const t of (X.m.tips || []).slice(0, 3)) el.append(h("div", { class: "avx-tip" }, h("span", {}, "💡 " + t.text),
      t.action === "layout" ? h("button", { class: "btn small", onclick: () => { c.S.tab = "layout"; c.render(); } }, "לפריסה")
        : h("button", { class: "btn small", onclick: async () => { try { const r = await call("/api/admin/advm/tips/" + encodeURIComponent(t.id), { method: "POST", body: { act: true } }); await load(); await c.refresh(); c.undoToast(r.batch ? [r.batch] : [], "בוצע"); } catch (e) { toast(e.message); } } }, "בצע"),
      h("button", { class: "btn quiet small", "aria-label": "הסתר הצעה", onclick: async () => { await call("/api/admin/advm/tips/" + encodeURIComponent(t.id), { method: "POST", body: { act: false } }).catch(() => {}); await load(); c.render(); } }, "✕")));
    if (on("adv_ops_change_windows") && X.c.in_window) el.append(h("div", { class: "avx-tip" }, h("span", {}, `🕒 שעות עומס (${X.c.in_window.start}–${X.c.in_window.end}): שינוי תכונות קריטיות חסום, חוץ מהמנהל הראשי.`)));
    if (on("adv_exp_auto_sunset")) for (const x of (X.c.sunset || []).slice(0, 2)) el.append(h("div", { class: "avx-tip" }, h("span", {}, `🌅 "${x.name}" לא בשימוש ${x.since_days} יום. להעביר ל-🚫 בטל?`),
      h("button", { class: "btn small", onclick: async () => { if (!confirm(`להעביר את "${x.name}" ל-🚫 בטל? אפשר להחזיר אחר כך.`)) return; try { const r = await call("/api/admin/advc/sunset/" + x.key, { method: "POST" }); await load(); await c.refresh(); c.undoToast(r.batch ? [r.batch] : [], "הועבר לבטלים"); } catch (e) { toast(e.message); } } }, "🚫 בטל")));
    if (on("adv_state_approval") && (X.m.approvals || []).length) for (const a of X.m.approvals) el.append(h("div", { class: "avx-tip" },
      h("span", {}, `🔐 בקשה #${a.id}: ${a.state === "on" ? "להפעיל" : "לכבות"} את "${a.name}" (מנהל ${a.by_uid})`),
      h("button", { class: "btn small", onclick: () => decide(a.id, true, c) }, "✅"), h("button", { class: "btn small ghost", "aria-label": "דחה", onclick: () => decide(a.id, false, c) }, "✋")));
    if (on("adv_state_kill_switch") && X.d.killed) {
      el.append(h("div", { class: "avx-killed", role: "alert" }, h("b", {}, `🛑 מתג החירום פעיל: ${X.d.killed.count} תכונות כבויות מאז ${fmtT(X.d.killed.ts)}`),
        h("button", { class: "btn small", onclick: async () => { try { await call("/api/admin/adv/unkill", { method: "POST" }); toast("♻️ המצב הקודם הוחזר"); await load(); c.refresh(); } catch (e) { toast(e.message); } } }, "♻️ שחזר")));
    }
    if (on("adv_dev_schema_validate") && (X.d.manifest_problems || []).length) {
      el.append(h("div", { class: "tip" }, h("span", {}, "🧬 קובץ התכונות לא תקין: " + X.d.manifest_problems.slice(0, 2).join(" · "))));
    }
  }
  function paintLights(box) {
    if (!box) return;
    const d = X.health;
    if (!d) return box.replaceChildren(h("span", { class: "avx-light" }, "⏳ בודק…"));
    box.replaceChildren(...d.lights.map((l) => h("button", { class: "avx-light", "aria-label": `${l.label}: ${l.text}`, title: l.text,
      onclick: () => sheet("בריאות המערכת", h("div", { style: "display:grid;gap:6px" }, d.lights.map((x) => h("div", { class: "card" }, h("b", {}, `${LVL[x.level]} ${x.label}`), h("div", { class: "hint" }, x.text))),
        h("p", { class: "hint" }, "נבדק " + fmtT(d.ts) + " · מתעדכן כל 30 שניות"))) }, LVL[l.level] + " " + l.label.split(" ").slice(1).join(" "))));
  }
  async function refreshHealth() { try { X.health = await call("/api/admin/adv/health"); paintLights(document.getElementById("avx-lights")); } catch {} }

  async function kill(btn, c) {
    if (Date.now() - X.kArm > 3000) {
      X.kArm = Date.now();
      try { const p = await call("/api/admin/adv/kill"); btn.textContent = `🛑 לחצו שוב: יכבו ${p.count} תכונות`; } catch { btn.textContent = "🛑 לחצו שוב לאישור"; }
      btn.classList.add("armed");
      setTimeout(() => { if (btn.isConnected) { btn.classList.remove("armed"); btn.textContent = "🛑 מתג חירום"; } }, 3000);
      return;
    }
    X.kArm = 0;
    try { const r = await call("/api/admin/adv/kill", { method: "POST", body: { confirm: "KILL" } }); toast(`🛑 כובו ${r.count} תכונות. אפשר לשחזר מהבאנר`); await load(); c.refresh(); }
    catch (e) { toast(e.message); }
  }
  async function sceneGo(s, c) {
    try {
      const p = await call(`/api/admin/adv/scenes/${encodeURIComponent(s.name)}/activate`, { method: "POST", body: { dry_run: true } });
      if (!p.changes.length && !Object.keys(p.layouts || {}).length) return toast("כבר במצב הזה");
      if (!confirm(`${s.icon} ${s.title}: ישתנו ${p.changes.length} מתגים${Object.keys(p.layouts || {}).length ? " ופריסות" : ""}. אפשר לחזור בלחיצה. להפעיל?`)) return;
      await call(`/api/admin/adv/scenes/${encodeURIComponent(s.name)}/activate`, { method: "POST", body: {} });
      toast(`${s.icon} ${s.title} הופעל`); await load(); c.refresh();
    } catch (e) { toast(e.message); }
  }
  async function sceneLeave(c) {
    try { await call("/api/admin/adv/scenes/leave", { method: "POST" }); toast("↩️ חזרנו למצב הקודם"); await load(); c.refresh(); } catch (e) { toast(e.message); }
  }

  const spark = (arr) => {
    if (!arr || arr.length < 2) return null;
    const mx = Math.max(...arr, 1), w = 100, hh = 18, pts = arr.map((v, i) => `${(i / (arr.length - 1)) * w},${hh - (v / mx) * (hh - 2) - 1}`).join(" ");
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), pl = document.createElementNS(ns, "polyline");
    svg.setAttribute("viewBox", `0 0 ${w} ${hh}`); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("aria-hidden", "true");
    pl.setAttribute("points", pts); pl.setAttribute("fill", "none"); pl.setAttribute("stroke", "currentColor"); pl.setAttribute("stroke-width", "1.5"); pl.setAttribute("style", "color:var(--primary)");
    svg.append(pl); return svg;
  };
  async function paintWidgets(box, fresh) {
    try {
      if (fresh || !X.wv) X.wv = await call("/api/admin/advm/widgets");
      box.replaceChildren(...X.wv.items.map((w) => h("div", { class: "w", title: w.label }, h("span", {}, w.label), h("b", {}, (w.unit === "$" ? "$" : "") + w.value + (w.unit === "%" ? "%" : "")), spark(w.spark))));
    } catch {}
  }
  async function decide(id, ok, c) { try { await call("/api/admin/advm/approvals/" + id, { method: "POST", body: { ok } }); toast(ok ? "✅ אושר והוחל" : "✋ נדחה"); await load(); c.refresh(); } catch (e) { toast(e.message); } }

  /* ------------------------------------------------------------------ 🤖 assistant + 🎙 voice (wave 9 D) */
  async function assistant(text, c) {
    if (!text.trim()) return toast("כתבו מה לשנות");
    let r;
    try { toast("🤖 חושב…"); r = await call("/api/admin/advd/assistant", { method: "POST", body: { text } }); } catch (e) { return toast(e.message); }
    const ST = c.ST;
    const close = sheet("🤖 הצעה" + (r.source === "ai" ? "" : " (לפי כללים, בלי AI)"), h("div", { style: "display:grid;gap:8px" },
      r.explain ? h("p", { style: "margin:0" }, r.explain) : null,
      r.changes.length ? h("div", { class: "avx-diff" }, r.changes.map((x) => h("div", {}, h("span", { class: "r" }, ST[x.old]), " → ", h("span", { class: "a" }, ST[x.new]), " · " + x.name))) : h("p", { class: "hint" }, "אין שינויי מתגים."),
      r.template ? h("div", { class: "insight" }, `🧱 תבנית מוצעת: ${r.template_title} (תיווצר טיוטה בבית של האפליקציה והמיני-אפליקציה, ${r.layout_diff ? r.layout_diff.count : 0} שינויים)`) : null,
      h("p", { class: "hint", style: "margin:0" }, "שום דבר לא השתנה עדיין."),
      h("button", { class: "btn", disabled: !r.changes.length && !r.template, onclick: async () => {
        try { const x = await call("/api/admin/advd/assistant/apply", { method: "POST", body: { states: r.states, template: r.template } }); close(); await c.refresh(); c.undoToast(x.batch ? [x.batch] : [], `הוחל: ${x.changes.length} מתגים` + (Object.keys(x.drafts || {}).length ? " וטיוטות פריסה" : "")); }
        catch (e) { toast(e.message); }
      } }, "✅ אשר והחל")));
  }
  function speak(t) { try { const u = new SpeechSynthesisUtterance(t); u.lang = "he-IL"; speechSynthesis.cancel(); speechSynthesis.speak(u); } catch {} }
  function listen() {
    return new Promise((ok, bad) => {
      const R = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!R) return bad(new Error("no speech"));
      const r = new R(); r.lang = "he-IL"; r.interimResults = false; r.maxAlternatives = 1;
      r.onresult = (e) => ok(e.results[0][0].transcript || ""); r.onerror = (e) => bad(new Error(e.error || "speech")); r.onend = () => ok("");
      r.start();
    });
  }
  async function voice(c) {
    let text = "";
    try { toast("🎙 מקשיב…"); text = await listen(); }
    catch { text = prompt("הדפדפן לא תומך בזיהוי דיבור. כתבו את הפקודה:", "") || ""; }
    if (!text) return;
    let r; try { r = await call("/api/admin/advd/voice", { method: "POST", body: { text } }); } catch (e) { return toast(e.message); }
    if (r.action.type === "unknown") { speak(r.say); return toast(r.say); }
    speak(r.say);
    const run = async () => {
      close();
      try {
        const a = r.action;
        if (a.type === "state") { const x = await call("/api/admin/features/" + a.key, { method: "POST", body: { state: a.state, with_deps: true, force: true } }); await c.refresh(); c.undoToast(x.batch ? [x.batch] : [], (a.state === "on" ? "הופעל: " : "כובה: ") + a.name); speak("בוצע"); }
        else if (a.type === "scene") { await call(`/api/admin/adv/scenes/${encodeURIComponent(a.name)}/activate`, { method: "POST", body: {} }); await load(); c.refresh(); toast(a.title + " הופעל"); speak("בוצע"); }
        else if (a.type === "kill") { const x = await call("/api/admin/adv/kill", { method: "POST", body: { confirm: "KILL" } }); await load(); c.refresh(); toast(`🛑 כובו ${x.count} תכונות`); speak("בוצע"); }
      } catch (e) { toast(e.message); }
    };
    const close = sheet("🎙 " + text, h("div", { style: "display:grid;gap:8px" }, h("p", { style: "margin:0" }, r.say),
      h("div", { class: "row" }, h("button", { class: "btn", onclick: run }, "✅ כן"), h("button", { class: "btn ghost", onclick: () => close() }, "✋ לא"))));
    try { const ans = (await listen()).trim(); if (/^(כן|בטח|אישור|יאללה)/.test(ans)) run(); else if (/^(לא|ביטול|עצור)/.test(ans)) { close(); toast("בוטל"); } } catch {}
  }

  /* ------------------------------------------------------------------ live collaboration in the editor (adv_layout_live_collab) */
  const CO = { t: null, surface: "", slot: null, cur: null, data: null };
  function collab(c) {
    if (!on("adv_layout_live_collab")) return;
    CO.surface = c.S.layName;
    if (CO.t) return;
    const tick = async () => {
      const phone = document.querySelector(".admin-core .phone");
      if (!phone) { clearInterval(CO.t); CO.t = null; CO.data = null; return; }
      if (!phone.dataset.co) {
        phone.dataset.co = "1";
        phone.addEventListener("pointermove", (ev) => { const r = phone.getBoundingClientRect(); CO.cur = { x: (ev.clientX - r.left) / r.width, y: (ev.clientY - r.top) / r.height }; const z = ev.target.closest(".slot"); CO.slot = z ? z.dataset.slot : null; }, { passive: true });
      }
      const editing = !!document.querySelector(".pi.ghost");
      const over = document.querySelector(".slot.over");
      try { CO.data = await call("/api/admin/advd/collab/" + CO.surface, { method: "POST", body: { slot: editing && over ? over.dataset.slot : CO.slot, cursor: CO.cur, editing } }); } catch { return; }
      paintCollab(phone);
    };
    CO.t = setInterval(tick, 1500); tick();
  }
  function paintCollab(phone) {
    const d = CO.data; if (!d) return;
    phone.style.position = "relative";
    phone.querySelectorAll(".avx-peer").forEach((x) => x.remove());
    phone.querySelectorAll(".slot[data-lock]").forEach((x) => { x.removeAttribute("data-lock"); x.style.removeProperty("--lockc"); });
    for (const p of d.peers) if (p.cursor) { const dot = h("i", { class: "avx-peer", style: `left:${p.cursor.x * 100}%;top:${p.cursor.y * 100}%;background:${p.color}` }, h("span", { style: `background:${p.color}` }, p.name)); phone.append(dot); }
    for (const [sid, l] of Object.entries(d.locks)) { if (l.admin === d.me.admin) continue; const z = phone.querySelector(`.slot[data-slot="${String(sid).replace(/["\\]/g, "")}"]`); if (z) { z.dataset.lock = l.name; z.style.setProperty("--lockc", l.color); } }
  }
  function locked(slot) { const d = CO.data; if (!d || !slot || !d.locks[slot]) return null; return d.locks[slot].admin !== d.me.admin ? d.locks[slot].name : null; }

  /* ------------------------------------------------------------------ command palette */
  let palOpen = false;
  async function palette() {
    if (palOpen || !on("adv_banner_command_palette")) return;
    palOpen = true;
    let idx = await call("/api/admin/adv/palette").catch(() => ({ screens: [], actions: [], features: [], users: [] }));
    let sel = 0, list = [], ut = null;
    const inp = h("input", { type: "search", placeholder: "חפשו תכונה, מסך, משתמש או פעולה…", "aria-label": "פלטת פקודות", autocomplete: "off" });
    const res = h("div", { class: "res", role: "listbox" });
    const close = () => { palOpen = false; wrap.remove(); document.removeEventListener("keydown", keys, true); };
    const wrap = h("div", { class: "avx-pal", onclick: (e) => { if (e.target === wrap) close(); } }, h("div", { class: "box", role: "dialog", "aria-label": "פלטת פקודות" }, inp, res));
    const ST = { on: "✅", off: "⬜", cancelled: "🚫" };
    const paint = () => {
      const q = inp.value.trim().toLowerCase();
      const m = (t) => !q || t.toLowerCase().includes(q);
      list = [
        ...idx.actions.filter((a) => m(a.label)).map((a) => ({ kind: "action", ...a, tag: "פעולה" })),
        ...idx.screens.filter((s) => m(s.label)).map((s) => ({ kind: "screen", ...s, tag: "מסך" })),
        ...(q ? idx.features.filter((f) => m(f.label + " " + f.id)).slice(0, 12).map((f) => ({ kind: "feature", ...f, label: `${ST[f.state] || ""} ${f.label}`, tag: f.id })) : []),
        ...idx.users.map((u) => ({ kind: "user", ...u, label: "👤 " + u.label, tag: "משתמש " + u.id })),
      ].slice(0, 30);
      sel = Math.min(sel, Math.max(0, list.length - 1));
      res.replaceChildren(...(list.length ? list.map((x, i) => h("button", { class: "it", role: "option", "aria-selected": String(i === sel), onclick: () => run(x) }, h("span", {}, x.label), h("small", {}, x.tag)))
        : [h("p", { class: "hint", style: "padding:10px" }, "לא נמצא")]));
    };
    const run = async (x) => {
      close();
      const c = X.ctx && X.ctx();
      try {
        if (x.kind === "screen") {
          const [a, b] = x.id.split(":");
          if (a === "core") return go(b);
          if (typeof state !== "undefined" && typeof loadAdmin === "function") { state.adminTab = "tools"; state.toolsTab = b; loadAdmin(); }
        } else if (x.kind === "user") {
          if (typeof state !== "undefined" && typeof loadAdmin === "function") { state.adminTab = "tools"; state.toolsTab = "users"; state.usersQ = String(x.id); state.usersOpen = x.id; loadAdmin(); }
        } else if (x.kind === "feature") {
          const next = x.state === "on" ? "off" : "on";
          if (!confirm(`${next === "on" ? "להפעיל" : "לכבות"} את "${x.label.slice(2)}"?`)) return;
          const r = await call("/api/admin/features/" + x.id, { method: "POST", body: { state: next, with_deps: true, force: true } });
          toast(next === "on" ? "הופעל" : "כובה"); if (c) { await c.refresh(); c.undoToast(r.batch ? [r.batch] : [], "עודכן"); }
        } else if (x.kind === "action") {
          if (x.id === "snapshot") { const n = prompt("שם לצילום המצב", "צילום מצב"); if (n === null) return; await call("/api/admin/adv/snapshots", { method: "POST", body: { name: n } }); toast("💾 נשמר"); }
          else if (x.id === "kill") { if (!confirm("לכבות את כל מה שלא קריטי?") || !confirm("בטוח? (אישור שני)")) return; const r = await call("/api/admin/adv/kill", { method: "POST", body: { confirm: "KILL" } }); toast(`🛑 כובו ${r.count} תכונות`); }
          else if (x.id === "unkill") { await call("/api/admin/adv/unkill", { method: "POST" }); toast("♻️ הוחזר"); }
          else if (x.id === "scene_leave") { await call("/api/admin/adv/scenes/leave", { method: "POST" }); toast("↩️ חזרנו"); }
          else if (x.id.startsWith("scene:")) { await call(`/api/admin/adv/scenes/${encodeURIComponent(x.id.slice(6))}/activate`, { method: "POST", body: {} }); toast("🎬 הופעל"); }
          else if (x.id === "normalize") { const r = await call("/api/admin/adv/normalize", { method: "POST" }); toast(Object.keys(r.fixed).length ? "🔧 תוקנו: " + Object.keys(r.fixed).join(", ") : "הפריסות כבר תקינות"); }
          await load(); if (c) c.refresh();
        }
      } catch (e) { toast(e.message); }
    };
    const keys = (e) => {
      if (e.key === "Escape") { e.preventDefault(); close(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); sel = Math.min(sel + 1, list.length - 1); paint(); }
      else if (e.key === "ArrowUp") { e.preventDefault(); sel = Math.max(sel - 1, 0); paint(); }
      else if (e.key === "Enter" && list[sel]) { e.preventDefault(); run(list[sel]); }
    };
    inp.addEventListener("input", () => {
      sel = 0; paint();
      clearTimeout(ut);
      if (inp.value.trim().length >= 2) ut = setTimeout(async () => { try { const r = await call("/api/admin/adv/palette?q=" + encodeURIComponent(inp.value.trim())); idx.users = r.users; paint(); } catch {} }, 300);
      else idx.users = [];
    });
    document.addEventListener("keydown", keys, true);
    document.body.append(wrap); paint(); inp.focus();
  }
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && (e.key === "k" || e.key === "K" || e.key === "כ") && X.d && on("adv_banner_command_palette") && document.querySelector(".admin-core")) { e.preventDefault(); palette(); }
  });

  /* ------------------------------------------------------------------ pending changes (atomic) */
  async function savePending(c) {
    const S = c.S;
    const states = Object.fromEntries(S.pending);
    const layouts = Object.fromEntries(X.pendLay);
    let dry;
    try { dry = await call("/api/admin/adv/apply", { method: "POST", body: { states, layouts, dry_run: true } }); } catch (e) { return toast(e.message); }
    const name = (k) => (S.byId && S.byId.get(k) && S.byId.get(k).name) || k;
    const errs = Object.entries(dry.layout_errors || {});
    const body = h("div", { style: "display:grid;gap:8px" },
      h("div", { class: "avx-diff" }, dry.changes.map(([k, o, n]) => h("div", {}, h("span", { class: "r" }, `${c.ST[o]} ${c.ST_HE[o]}`), " → ", h("span", { class: "a" }, `${c.ST[n]} ${c.ST_HE[n]}`), " · " + name(k))),
        Object.keys(layouts).map((s) => h("div", { class: "m" }, "🧱 פריסה חדשה: " + s))),
      dry.needs.length ? h("div", { class: "insight warn" }, "יופעלו גם (תלויות): " + dry.needs.map(name).join(", ")) : null,
      dry.dependents.length ? h("div", { class: "insight warn" }, "יפסיקו לרוץ (תלויים): " + dry.dependents.map(name).join(", ")) : null,
      errs.length ? h("div", { class: "insight bad" }, errs.map(([s, e]) => `${s}: ${e[0]}`).join(" · ")) : null,
      h("button", { class: "btn", disabled: errs.length > 0, onclick: async () => {
        try {
          const r = await call("/api/admin/adv/apply", { method: "POST", body: { states, layouts, with_deps: true, force: true } });
          close(); S.pending.clear(); X.pendLay.clear(); window.__unsaved = false; S.lay = null;
          await c.refresh(); c.undoToast(r.batch ? [r.batch] : [], `פורסמו ${r.changes.length} מתגים` + (Object.keys(r.layouts_published || {}).length ? ` ו-${Object.keys(r.layouts_published).length} פריסות` : "") + " יחד");
        } catch (e) { toast(e.message); }
      } }, "🚀 פרסם הכל יחד"));
    const close = sheet("שינויים ממתינים", body);
  }

  /* ------------------------------------------------------------------ idea card */
  function cardExtras(it, c) {
    const out = [];
    if (it.fixed || !X.d) return out;
    if (on("adv_state_per_surface") && (it.surfaces || []).length > 1) {
      const ss = it.surface_states || {};
      const surfs = (it.surfaces || []).filter((s) => ["bot", "app", "mini"].includes(s));
      const triS = (s) => {
        const v = it.state !== "on" ? it.state : (ss[s] || "on");
        return h("div", { class: "tri", role: "group", "aria-label": `מצב ב${c.SURF[s]}` }, ["on", "off", "cancelled"].map((st) => h("button", { "aria-pressed": String(v === st), "aria-label": c.ST_HE[st], disabled: it.state !== "on",
          onclick: async () => { try { await call("/api/admin/features/" + it.id, { method: "POST", body: { state: st, surface: s, force: true } }); toast("עודכן ב" + c.SURF[s]); c.refresh(); } catch (e) { toast(e.message); } } }, c.ST[st])));
      };
      out.push(h("div", { style: "margin-top:8px" }, h("b", {}, "מצב לכל משטח"),
        it.state !== "on" ? h("div", { class: "hint" }, "פעיל רק כשהמתג הראשי ✅") : null,
        ...surfs.map((s) => h("div", { class: "avx-surf" }, h("span", { style: "min-width:96px" }, c.SURF[s]), triS(s))),
        Object.keys(ss).length ? h("button", { class: "btn small ghost", style: "margin-top:6px", onclick: async () => { try { await call("/api/admin/adv/surfaces", { method: "POST", body: { key: it.id } }); toast("אותו מצב בכל המשטחים"); c.refresh(); } catch (e) { toast(e.message); } } }, "🔗 החל על כל המשטחים") : null));
    }
    const btns = [];
    if (on("adv_state_per_user")) btns.push(h("button", { class: "btn small ghost", onclick: () => perUser(it, c) }, "👤 לפי משתמש"));
    if (on("adv_user_own_toggles")) { const v = (X.c.user_toggles || []).includes(it.id);
      btns.push(h("button", { class: "btn small ghost", "aria-pressed": String(v), onclick: async () => { try { await call("/api/admin/advc/user-toggle", { method: "POST", body: { key: it.id, on: !v } }); await load(); toast(!v ? "🙋 משתמשים יכולים לכבות את זה לעצמם (ב\"ההתאמה שלי\")" : "רק המנהל"); c.render(); } catch (e) { toast(e.message); } } }, v ? "🙋 המשתמש יכול לכבות ✓" : "🙋 לתת למשתמש לכבות")); }
    if (on("adv_exp_beta_group")) { const b = (X.c.audience || {})[it.id] === "beta";
      btns.push(h("button", { class: "btn small ghost", "aria-pressed": String(b), onclick: async () => { try { await call("/api/admin/advc/audience", { method: "POST", body: { key: it.id, audience: b ? "all" : "beta" } }); await load(); toast(!b ? "🧪 רק למי שיש לו תגית beta (ולמנהלים)" : "לכולם"); c.render(); } catch (e) { toast(e.message); } } }, b ? "🧪 בודקים בלבד ✓" : "🧪 לבודקים קודם")); }
    if (on("adv_exp_early_access_codes")) btns.push(h("button", { class: "btn small ghost", onclick: () => codeForm(it) }, "🎟 קוד גישה"));
    if (on("adv_state_rollout")) { const ro = (X.e.rollouts || {})[it.id];
      btns.push(h("button", { class: "btn small ghost", onclick: async () => {
        if (ro) return toast(`בחשיפה: ${ro.pct}% (בלשונית 🛰)`);
        if (!confirm(`לפתוח את "${it.name}" בהדרגה: 5% → 25% → 100%, עם עצירה אוטומטית בשגיאות?`)) return;
        try { await call("/api/admin/advd/rollouts", { method: "POST", body: { key: it.id } }); await load(); toast("📈 התחיל ב-5%"); c.refresh(); } catch (e) { toast(e.message); }
      } }, ro ? `📈 ${ro.pct}%` : "📈 חשיפה הדרגתית")); }
    if (on("adv_exp_ab_tests")) btns.push(h("button", { class: "btn small ghost", onclick: async () => {
      const metric = confirm("מדד ההצלחה: אישור = חוזרים למחרת, ביטול = לוחצים יותר") ? "retention" : "taps";
      try { await call("/api/admin/advd/experiments", { method: "POST", body: { key: it.id, name: it.name, metric } }); toast("🧪 הניסוי התחיל: חצי מקבלים את התכונה"); } catch (e) { toast(e.message); }
    } }, "🧪 ניסוי A/B"));
    if (on("adv_ops_perf_budget") || on("adv_ops_rate_by_feature")) btns.push(h("button", { class: "btn small ghost", onclick: () => limitsForm(it, c) }, "⏱ תקרה ותקציב"));
    if (on("adv_state_expire")) btns.push(h("button", { class: "btn small ghost", onclick: () => tempForm(it, c) }, "⏳ זמני"));
    if (on("adv_state_cost_aware") && X.costs && X.costs.items[it.id]) {
      const k = X.costs.items[it.id];
      out.push(h("div", { class: "hint", style: "margin-top:6px" }, "עלות משוערת: " + [k.ai_usd_month != null ? `AI כ-$${k.ai_usd_month} בחודש` : "", k.hints.includes("disk") ? "דיסק" : "", k.hints.includes("tg") ? "הודעות טלגרם" : "", k.hints.includes("cpu") ? "מעבד" : "", `${k.uses_30d} שימושים ב-30 יום`].filter(Boolean).join(" · ")));
    }
    if (on("adv_state_dry_run")) btns.push(h("button", { class: "btn small ghost", onclick: () => whatIf([it.id], it.state === "on" ? "off" : "on") }, it.state === "on" ? "🔮 מה יקרה אם אכבה" : "🔮 מה יקרה אם אפעיל"));
    if (on("adv_state_schedule")) btns.push(h("button", { class: "btn small ghost", onclick: () => scheduleForm(it.id, c) }, "⏰ תזמון"));
    if (on("adv_state_kill_switch") && X.d.critical) {
      const crit = X.d.critical.includes(it.id);
      btns.push(h("button", { class: "btn small ghost", "aria-pressed": String(crit), onclick: async () => {
        try { await call("/api/admin/adv/critical", { method: "POST", body: { key: it.id, on: !crit } }); await load(); toast(!crit ? "⭐ מסומן כקריטי (לא יכובה במתג חירום)" : "לא קריטי"); c.render(); } catch (e) { toast(e.message); }
      } }, crit ? "⭐ קריטי" : "☆ סמן כקריטי"));
    }
    if (btns.length) out.push(h("div", { class: "row", style: "margin-top:8px" }, btns));
    return out;
  }
  function codeForm(it) {
    const uses = h("input", { class: "field", type: "number", min: "1", value: "1", "aria-label": "כמה שימושים", style: "width:90px" });
    const valid = h("input", { class: "field", type: "number", min: "1", value: "14", "aria-label": "תוקף הקוד בימים", style: "width:90px" });
    const grant = h("input", { class: "field", type: "number", min: "1", value: "30", "aria-label": "כמה ימים הגישה", style: "width:90px" });
    const out = h("div", {});
    sheet("🎟 קוד ל" + it.name, h("div", { style: "display:grid;gap:8px" },
      h("p", { class: "hint", style: "margin:0" }, "מי שמקבל את הקוד מפעיל אותו ב\"ההתאמה שלי\" או בבוט (/code), והתכונה נפתחת רק לו."),
      h("div", { class: "row" }, h("span", {}, "שימושים"), uses, h("span", {}, "תוקף (ימים)"), valid, h("span", {}, "גישה (ימים)"), grant),
      h("button", { class: "btn", onclick: async () => { try { const r = await call("/api/admin/advc/codes", { method: "POST", body: { key: it.id, uses: Number(uses.value), days_valid: Number(valid.value), grant_days: Number(grant.value) } });
        out.replaceChildren(h("div", { class: "insight ok" }, "הקוד: ", h("b", { dir: "ltr", style: "font-size:20px;letter-spacing:1px" }, r.code))); try { navigator.clipboard.writeText(r.code); toast("הקוד הועתק"); } catch {} } catch (e) { toast(e.message); } } }, "צור קוד"), out));
  }
  async function limitsForm(it, c) {
    let r = { items: [], budgets: {} };
    try { r = await call("/api/admin/advc/rates"); } catch {}
    const mine = r.items.filter((x) => x.key === it.id), perf = (r.perf || []).find((x) => x.key === it.id);
    const per = h("input", { class: "field", type: "number", min: "1", placeholder: "בקשות לדקה", "aria-label": "תקרת בקשות לדקה למשתמש", style: "width:130px" });
    const pre = h("input", { class: "field", dir: "ltr", placeholder: "/api/… (לא חובה)", "aria-label": "נתיב", style: "flex:1;min-width:140px" });
    const bud = h("input", { class: "field", type: "number", min: "10", value: r.budgets[it.id] || "", placeholder: "ms", "aria-label": "תקציב זמן במילישניות", style: "width:110px" });
    const close = sheet("⏱ " + it.name, h("div", { style: "display:grid;gap:8px" },
      on("adv_ops_rate_by_feature") ? h("div", {}, h("b", {}, "🚦 תקרת בקשות לכל משתמש"), h("p", { class: "hint", style: "margin:2px 0 6px" }, "בבוט: לפקודות ולכפתורים של התכונה. באתר: לנתיב שתכתבו."),
        mine.map((x) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `${x.per_min} לדקה` + (x.prefix ? ` · ${x.prefix}` : " · בוט")), h("button", { class: "btn small danger", "aria-label": "מחק", onclick: async () => { await call("/api/admin/advc/rates/" + x.id, { method: "DELETE" }); close(); limitsForm(it, c); } }, "🗑"))),
        h("div", { class: "row" }, per, pre, h("button", { class: "btn small", onclick: async () => { try { await call("/api/admin/advc/rates", { method: "POST", body: { key: it.id, per_min: Number(per.value), prefix: pre.value.trim() } }); close(); limitsForm(it, c); } catch (e) { toast(e.message); } } }, "הוסף"))) : null,
      on("adv_ops_perf_budget") ? h("div", {}, h("b", {}, "⏱ תקציב זמן"), h("p", { class: "hint", style: "margin:2px 0 6px" }, perf && perf.runs ? `נמדד: ממוצע ${perf.avg}ms, 95% עד ${perf.p95}ms (${perf.runs} ריצות)` : "עוד אין מדידות."),
        h("div", { class: "row" }, bud, h("button", { class: "btn small", onclick: async () => { try { await call("/api/admin/advc/budgets", { method: "POST", body: { key: it.id, ms: Number(bud.value) || null } }); toast("נשמר"); close(); } catch (e) { toast(e.message); } } }, "שמור"))) : null));
  }
  function cardTags(it) {
    if (!on("adv_state_cost_aware") || !X.costs || !X.costs.items[it.id]) return [];
    const k = X.costs.items[it.id], T = { ai: "💲 AI", disk: "💾 דיסק", tg: "✉️ טלגרם", cpu: "⚙️ מעבד" };
    return k.hints.map((x) => h("span", { class: "tg", title: "עלות משוערת" }, T[x]));
  }
  async function perUser(it, c) {
    let items = [];
    try { items = (await call("/api/admin/advm/overrides")).items.filter((x) => x.key === it.id); } catch {}
    const subj = h("input", { class: "field", dir: "ltr", placeholder: "u:12345 / t:kids / r:editor", "aria-label": "למי" });
    const st = c.sel([["on", "✅ פעיל אצלו"], ["off", "⬜ כבוי אצלו"]], "on", () => {}, "מצב");
    const close = sheet("👤 " + it.name + ": לפי משתמש", h("div", { style: "display:grid;gap:8px" },
      h("p", { class: "hint", style: "margin:0" }, "קודם משתמש (u:מספר), אחר כך תגית (t:שם, לפי עדיפות הקבוצה), אחר כך תפקיד (r:admin / editor / user). גובר על המצב הכללי."),
      items.length ? h("div", { style: "display:grid;gap:4px" }, items.map((o) => h("div", { class: "card fi" }, h("span", { class: "nm", dir: "ltr" }, o.subject), h("span", { class: "tg" }, o.state === "on" ? "✅" : "⬜"),
        h("button", { class: "btn small danger", "aria-label": "מחק", onclick: async () => { await call("/api/admin/advm/overrides", { method: "PUT", body: { key: it.id, subject: o.subject, state: null } }); close(); perUser(it, c); } }, "🗑")))) : h("p", { class: "hint" }, "אין חריגות."),
      h("div", { class: "row" }, subj, st, h("button", { class: "btn small", onclick: async () => { try { await call("/api/admin/advm/overrides", { method: "PUT", body: { key: it.id, subject: subj.value.trim(), state: st.value } }); toast("נשמר"); close(); perUser(it, c); } catch (e) { toast(e.message); } } }, "הוסף"))));
  }
  function tempForm(it, c) {
    const st = c.sel([["on", "✅ להפעיל"], ["off", "⬜ לכבות"]], it.state === "on" ? "off" : "on", () => {}, "מצב");
    const hrs = c.sel([["2", "שעתיים"], ["24", "יום"], ["48", "יומיים"], ["168", "שבוע"]], "48", () => {}, "לכמה זמן");
    const close = sheet("⏳ " + it.name + " לזמן מוגבל", h("div", { style: "display:grid;gap:8px" },
      h("p", { class: "hint", style: "margin:0" }, "בסוף הזמן התכונה חוזרת לבד למצב הקודם, וכל המנהלים מקבלים הודעה."), h("div", { class: "fl" }, st, hrs),
      h("button", { class: "btn", onclick: async () => { try { const r = await call("/api/admin/advm/temp", { method: "POST", body: { key: it.id, state: st.value, hours: Number(hrs.value) } }); toast("⏳ עד " + fmtT(r.revert_at)); close(); c.refresh(); } catch (e) { toast(e.message); } } }, "החל")));
  }
  async function whatIf(keys, st) {
    try {
      const r = await call("/api/admin/adv/dry-run", { method: "POST", body: { keys, state: st } });
      const list = (t, arr) => arr.length ? h("div", {}, h("b", {}, t), h("div", { class: "hint" }, arr.map((x) => x.name).join(", "))) : null;
      sheet("🔮 מה יקרה " + (st === "on" ? "בהפעלה" : "בכיבוי"), h("div", { style: "display:grid;gap:8px" },
        list(st === "on" ? "יופעלו" : "יכובו", r.changes), list("יופעלו גם (תלויות)", r.also_on), list("יפסיקו לעבוד (תלויים)", r.dependents_stop),
        h("div", {}, h("b", {}, `${r.buttons_count} כפתורים ${st === "on" ? "יופיעו" : "ייעלמו"}`), h("div", { class: "hint" }, r.buttons.slice(0, 12).map((b) => `${b.label} (${b.surface})`).join(" · "))),
        kv("מקומות בפריסות", r.placed_in_layouts), kv("משתמשים פעילים ב-30 יום", r.users_active_30d), kv("משתמשים עם התאמה אישית לתכונה", r.users_with_prefs),
        ...r.warnings.map((w) => h("div", { class: "insight warn" }, "⚠️ " + w)),
        h("p", { class: "hint" }, "זו הדמיה בלבד. שום דבר לא השתנה.")));
    } catch (e) { toast(e.message); }
  }
  async function scheduleForm(key, c) {
    let cur = null;
    try { cur = (await call("/api/admin/adv/schedules")).items.find((s) => s.key === key); } catch {}
    const days = new Set((cur && cur.days || "").split(""));
    const dayEl = h("div", { class: "avx-days" }, DAYS.map((d, i) => { const b = h("button", { "aria-pressed": String(days.has(String(i))), "aria-label": "יום " + d, onclick: () => { days.has(String(i)) ? days.delete(String(i)) : days.add(String(i)); b.setAttribute("aria-pressed", String(days.has(String(i)))); } }, d); return b; }));
    const st = h("input", { class: "field", type: "time", value: cur ? cur.start : "", "aria-label": "משעה" });
    const en = h("input", { class: "field", type: "time", value: cur ? cur.end : "", "aria-label": "עד שעה" });
    const un = h("input", { class: "field", type: "date", value: cur ? cur.until : "", "aria-label": "עד תאריך" });
    const cr = h("input", { class: "field", dir: "ltr", placeholder: "cron (לא חובה): * 20-23 * * 5", value: cur ? cur.cron : "", "aria-label": "כלל cron" });
    const close = sheet("⏰ תזמון: " + key, h("div", { style: "display:grid;gap:8px" },
      cur ? h("div", { class: "insight" }, "עכשיו: " + cur.text + (cur.now === true ? " · פעיל לפי התזמון" : cur.now === false ? " · כבוי לפי התזמון" : "")) : null,
      h("b", {}, "ימים (ריק = כל יום)"), dayEl, h("div", { class: "row" }, h("span", {}, "משעה"), st, h("span", {}, "עד"), en),
      h("div", { class: "row" }, h("span", {}, "עד תאריך"), un), cr,
      h("p", { class: "hint" }, "בשעות שבתזמון התכונה פועלת ומחוץ להן כבויה. שינוי ידני נשאר עד שהתזמון מתחלף. אחרי התאריך התכונה נכבית והתזמון נמחק."),
      h("div", { class: "row" },
        h("button", { class: "btn", onclick: async () => {
          try { await call("/api/admin/adv/schedules", { method: "PUT", body: { key, days: [...days].join(""), start: st.value, end: en.value, until: un.value, cron: cr.value.trim() } }); toast("⏰ נשמר"); close(); c.refresh(); } catch (e) { toast(e.message); }
        } }, "שמור"),
        cur ? h("button", { class: "btn ghost", onclick: async () => { await call("/api/admin/adv/schedules/" + key, { method: "DELETE" }); toast("התזמון נמחק"); close(); c.render(); } }, "🗑 מחק תזמון") : null)));
  }

  /* ------------------------------------------------------------------ layout editor */
  function layoutBar(c) {
    const S = c.S, out = [];
    if (on("adv_layout_folders") && !/tabbar|bot_menu/.test(S.layName)) out.push(h("button", { class: "btn small ghost", onclick: () => {
      const t = prompt("שם לתיקייה", "עוד"); if (!t) return;
      c.snapshot(); const w = S.lay.work;
      w.slots.splice(Math.max(0, w.slots.length - 1), 0, { id: "folder:" + Math.random().toString(36).slice(2, 8), title: t.slice(0, 30), icon: "📁", max: 0, items: [] });
      c.render(); toast("נוספה תיקייה. גררו אליה כפתורים");
    } }, "📁 תיקייה"));
    if (on("adv_layout_templates") && X.d.templates) out.push(h("select", { class: "field", style: "width:auto;min-height:36px", "aria-label": "תבנית מוכנה", onchange: async (e) => {
      const name = e.target.value; e.target.value = ""; if (!name) return;
      if (S.lay.dirty && !confirm("יש שינויים שלא נשמרו. התבנית תיצור טיוטה חדשה. להמשיך?")) return;
      try { const r = await call(`/api/admin/adv/layouts/${S.layName}/template`, { method: "POST", body: { name } }); toast(`נוצרה טיוטה (גרסה ${r.version}) רק מהתכונות הפעילות. בדקו ופרסמו`); S.lay = null; window.__unsaved = false; c.render(); }
      catch (err) { toast(err.message); }
    } }, h("option", { value: "" }, "🎨 תבנית…"), Object.entries(X.d.templates).map(([k, l]) => h("option", { value: k }, l))));
    if (on("adv_layout_time_travel")) out.push(h("button", { class: "btn small ghost", onclick: () => timeTravel(c) }, "🕰 היסטוריה"));
    collab(c);
    if (on("adv_layout_ai_arrange")) out.push(h("button", { class: "btn small ghost", onclick: async () => {
      try { const r = await call("/api/admin/advd/arrange/" + S.layName, { method: "POST" }); if (!r.changed) return toast(r.note);
        sheet("🤖 סידור לפי שימוש", h("div", { style: "display:grid;gap:8px" }, h("p", { class: "hint", style: "margin:0" }, `נוצרה טיוטה (גרסה ${r.version}): ${r.moved} כפתורים זזו לפי 30 ימים של לחיצות.`),
          h("div", { class: "avx-diff" }, r.diff.moved.map((m) => h("div", { class: "m" }, `↕ ${m.key}: ${m.from_pos + 1} → ${m.to_pos + 1}`))),
          h("button", { class: "btn", onclick: async () => { try { await call(`/api/admin/layouts/${S.layName}/publish`, { method: "POST", body: { version: r.version } }); toast("פורסם"); S.lay = null; c.render(); document.querySelector(".scrim2") && document.querySelector(".scrim2").click(); } catch (e) { toast(e.message); } } }, "🚀 פרסם"))); S.lay = null; c.render(); }
      catch (e) { toast(e.message); }
    } }, "🤖 סדר לפי שימוש"));
    if (on("adv_layout_ab")) out.push(h("button", { class: "btn small ghost", onclick: () => abLayout(c) }, "🆎 ניסוי"));
    if (on("adv_user_own_layout") && /_home$/.test(S.layName)) out.push(h("button", { class: "btn small ghost", onclick: () => {
      const free = new Set((X.c.free_slots || {})[S.layName] || []);
      const rows = S.lay.work.slots.filter((x) => x.id !== "new").map((x) => { const b = c.sw(free.has(x.id), () => { free.has(x.id) ? free.delete(x.id) : free.add(x.id); b.setAttribute("aria-checked", String(free.has(x.id))); }, x.title || x.id); return h("div", { class: "kv" }, h("span", {}, x.title || x.id), b); });
      const close = sheet("🔓 אזורים שהמשתמשים מסדרים", h("div", {}, h("p", { class: "hint" }, "באזור פתוח כל משתמש יכול לשנות סדר ולהסתיר (ב\"ההתאמה שלי\"). אזור סגור נשאר כמו שקבעתם."), ...rows,
        h("button", { class: "btn", style: "margin-top:8px;width:100%", onclick: async () => { try { await call("/api/admin/advc/free-slots", { method: "PUT", body: { surface: S.layName, slots: [...free] } }); await load(); toast("נשמר"); close(); } catch (e) { toast(e.message); } } }, "שמור")));
    } }, "🔓 אזורים פתוחים"));
    if (on("adv_layout_schedule") && S.layName !== "admin_banner") out.push(h("button", { class: "btn small ghost", onclick: () => layoutRules(c) }, "📅 תזמון פריסה"));
    if (on("adv_layout_copy_between")) out.push(h("select", { class: "field", style: "width:auto;min-height:36px", "aria-label": "העתקה למשטח", onchange: async (e) => {
      const dst = e.target.value; e.target.value = ""; if (!dst) return;
      if (!confirm(`להעתיק את הפריסה החיה של ${S.layName} אל ${dst} (כטיוטה)?`)) return;
      try { const r = await call("/api/admin/advm/copy", { method: "POST", body: { src: S.layName, dst } }); sheet("📋 הועתק אל " + dst, h("div", { style: "display:grid;gap:6px" }, h("p", { class: "hint" }, `נוצרה טיוטה (גרסה ${r.version}): ${r.moved.length} כפתורים עברו.`),
        r.skipped.length ? h("div", { class: "avx-diff" }, h("b", {}, "מה לא עבר:"), r.skipped.map((x) => h("div", { class: "r", style: "text-decoration:none" }, `${x.key}: ${x.why}`))) : h("p", { class: "hint" }, "הכל עבר."))); }
      catch (err) { toast(err.message); }
    } }, h("option", { value: "" }, "📋 העתק אל…"), c.LAYOUTS.filter(([id]) => id !== S.layName).map(([id, l]) => h("option", { value: id }, l))));
    if ((on("adv_layout_per_role") || on("adv_layout_per_device")) && S.layName !== "admin_banner") {
      const L = [["", "שכבה: בסיס (כולם)"]];
      if (on("adv_layout_per_role")) { for (const [r, l] of Object.entries(X.m.roles)) L.push(["role:" + r, "תפקיד: " + l]); L.push(["tag:?", "תגית…"]); }
      if (on("adv_layout_per_device")) for (const [d, l] of Object.entries(X.m.devices)) L.push(["device:" + d, l]);
      const cur = X.layer[S.layName] || "";
      if (cur.startsWith("tag:") && !L.some(([v]) => v === cur)) L.push([cur, "תגית: " + cur.slice(4)]);
      out.push(h("select", { class: "field", style: "width:auto;min-height:36px", "aria-label": "שכבת פריסה", onchange: (e) => {
        let v = e.target.value;
        if (v === "tag:?") { const t = prompt("שם התגית (כמו בקבוצות המשתמשים)"); if (!t) return c.render(); v = "tag:" + t.trim(); }
        if (S.lay.dirty && !confirm("יש שינויים שלא נשמרו. לעבור בכל זאת?")) return c.render();
        X.layer[S.layName] = v; S.lay = null; window.__unsaved = false; c.render();
      } }, L.map(([v, l]) => h("option", { value: v, selected: v === cur }, l))));
    }
    if (on("adv_banner_pending_changes")) out.push(h("button", { class: "btn small ghost", onclick: () => {
      X.pendLay.set(S.layName, c.clone(S.lay.work)); S.lay.dirty = false; window.__unsaved = false; toast("נוסף לשינויים הממתינים. מפרסמים מהבאנר"); c.render();
    } }, "➕ לממתינים" + (X.pendLay.has(S.layName) ? " ✓" : "")));
    return out;
  }
  async function abLayout(c) {
    const S = c.S, surf = S.layName;
    let vs = [], tests = [];
    try { vs = (await call("/api/admin/layouts/" + surf)).versions; tests = (await call("/api/admin/advd/ab-layouts")).items.filter((t) => t.surface === surf); } catch (e) { return toast(e.message); }
    const opt = (v) => h("option", { value: v.version }, `גרסה ${v.version}${v.published ? " (חיה)" : ""}${v.note ? " · " + v.note : ""}`);
    const A = h("select", { class: "field", "aria-label": "גרסה א" }, h("option", { value: "0" }, "ברירת מחדל"), vs.map(opt));
    const B = h("select", { class: "field", "aria-label": "גרסה ב" }, h("option", { value: "0" }, "ברירת מחדל"), vs.map(opt));
    if (vs[0]) B.value = String(vs[0].version);
    const stat = (t) => { const a = t.stats.A, b = t.stats.B; return `א: ${a.users} משתמשים, ${Math.round(a.rate * 100)}% לחצו · ב: ${b.users} משתמשים, ${Math.round(b.rate * 100)}% לחצו · p=${t.stats.p}`; };
    const close = sheet("🆎 ניסוי פריסה " + surf, h("div", { style: "display:grid;gap:8px" },
      h("p", { class: "hint", style: "margin:0" }, "כל משתמש מקבל תמיד את אותה גרסה (לפי hash). נמדד כמה מהמשתמשים לחצו על משהו."),
      tests.length ? h("div", { style: "display:grid;gap:6px" }, tests.map((t) => h("div", { class: "card" }, h("b", {}, `#${t.id} גרסה ${t.a_version} מול ${t.b_version} · ${t.status === "running" ? "🟢 רץ" : "הסתיים" + (t.winner ? " · ניצחה " + t.winner : "")}`), h("div", { class: "hint" }, stat(t)),
        t.status === "running" ? h("div", { class: "row", style: "margin-top:6px" }, ["A", "B"].map((w) => h("button", { class: "btn small", onclick: async () => { if (!confirm(`לאמץ את ${w} ולפרסם?`)) return; await call(`/api/admin/advd/ab-layouts/${t.id}/end`, { method: "POST", body: { winner: w } }); toast("אומץ ופורסם"); close(); S.lay = null; c.render(); } }, `🏆 אמץ ${w}`)),
          h("button", { class: "btn small ghost", onclick: async () => { await call(`/api/admin/advd/ab-layouts/${t.id}/end`, { method: "POST", body: { winner: null } }); close(); } }, "עצור")) : null))) : null,
      h("b", {}, "ניסוי חדש"), h("div", { class: "fl" }, A, B),
      h("button", { class: "btn", onclick: async () => { try { await call("/api/admin/advd/ab-layouts", { method: "POST", body: { surface: surf, a: Number(A.value), b: Number(B.value) } }); toast("🆎 הניסוי התחיל"); close(); } catch (e) { toast(e.message); } } }, "▶️ התחל")));
  }
  async function loadLayer(c) {
    const S = c.S, layer = X.layer[S.layName] || "";
    S.lay.layer = "";
    if (S.layName === "admin_banner" && on("adv_banner_per_admin")) {
      try { const r = await call("/api/admin/advm/my-banner"); S.lay.work = c.clone(r.layout); S.lay.layer = "me"; S.lay.own = r.own; } catch {}
      return;
    }
    if (!layer) return;
    try { const r = await call(`/api/admin/advm/variants?surface=${S.layName}&layer=${encodeURIComponent(layer)}`); if (r.layout) S.lay.work = c.clone(r.layout); S.lay.layer = layer; S.lay.hasVariant = !!r.layout; } catch {}
  }
  async function saveLayer(c, publish) {
    const S = c.S;
    if (!S.lay || !S.lay.layer) return false;
    try {
      if (S.lay.layer === "me") { await call("/api/admin/advm/my-banner", { method: "PUT", body: { layout: S.lay.work } }); toast("נשמר לבאנר שלך בלבד"); }
      else { await call("/api/admin/advm/variants/" + S.layName, { method: "PUT", body: { layer: S.lay.layer, layout: S.lay.work } }); toast(`נשמר לשכבה ${S.lay.layer}. אזורים שלא שונו יורשים מהבסיס`); }
      void publish; S.lay = null; window.__unsaved = false; X.wv = null; c.render();
    } catch (e) { toast(e.message); }
    return true;
  }
  function layerNote(c) {
    const S = c.S;
    if (!S.lay || !S.lay.layer) return null;
    if (S.lay.layer === "me") return h("div", { class: "avx-layer" }, h("b", {}, "🧑‍💼 הבאנר שלך בלבד"), h("span", { class: "hint" }, S.lay.own ? "שונה ממה שאחרים רואים" : "כרגע זהה לבאנר המשותף"),
      S.lay.own ? h("button", { class: "btn small ghost", onclick: async () => { await call("/api/admin/advm/my-banner", { method: "PUT", body: { layout: null } }); toast("חזרת לבאנר המשותף"); S.lay = null; c.render(); } }, "↺ לבאנר המשותף") : null);
    return h("div", { class: "avx-layer" }, h("b", {}, "שכבה: " + S.lay.layer), h("span", { class: "hint" }, S.lay.hasVariant ? "שמירה מעדכנת רק את השכבה" : "עוד אין שכבה: שמירה תיצור אותה מהבסיס"),
      S.lay.hasVariant ? h("button", { class: "btn small ghost", onclick: async () => { if (!confirm("למחוק את השכבה? יחזרו לבסיס.")) return; await call("/api/admin/advm/variants/" + S.layName, { method: "PUT", body: { layer: S.lay.layer, layout: null } }); S.lay = null; c.render(); } }, "🗑 מחק שכבה") : null);
  }
  async function layoutRules(c) {
    const S = c.S, surf = S.layName;
    let rs = [], vs = [];
    try { rs = (await call("/api/admin/advm/layout-rules")).items.filter((r) => r.surface === surf); vs = (await call("/api/admin/layouts/" + surf)).versions; } catch (e) { return toast(e.message); }
    const ver = h("select", { class: "field", "aria-label": "גרסה" }, vs.map((v) => h("option", { value: v.version }, `גרסה ${v.version}${v.published ? " (חיה)" : ""}${v.note ? " · " + v.note : ""}`)));
    const days = new Set();
    const dayEl = h("div", { class: "avx-days" }, DAYS.map((d, i) => { const b = h("button", { "aria-pressed": "false", "aria-label": "יום " + d, onclick: () => { days.has(String(i)) ? days.delete(String(i)) : days.add(String(i)); b.setAttribute("aria-pressed", String(days.has(String(i)))); } }, d); return b; }));
    const st = h("input", { class: "field", type: "time", "aria-label": "משעה" }), en = h("input", { class: "field", type: "time", "aria-label": "עד שעה" });
    const ti = h("input", { class: "field", placeholder: "שם (למשל: ערב)", "aria-label": "שם הכלל" }), pr = h("input", { class: "field", type: "number", value: "0", "aria-label": "עדיפות", style: "width:90px" });
    const close = sheet("📅 תזמון פריסה " + surf, h("div", { style: "display:grid;gap:8px" },
      h("p", { class: "hint", style: "margin:0" }, "בזמן שהכלל פעיל, המשתמשים רואים את הגרסה שבחרתם במקום הפריסה החיה. כמה כללים: העדיפות הגבוהה קובעת. המעבר קורה לבד, בלי רענון."),
      rs.length ? h("div", { style: "display:grid;gap:4px" }, rs.map((r) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `${r.now ? "🟢" : "⚪"} ${r.title || "כלל"} · גרסה ${r.version}`, h("div", { class: "hint" }, [r.days ? "ימים " + r.days.split("").map((x) => DAYS[+x]).join(",") : "", r.start ? `${r.start}–${r.end}` : "", r.cron ? "cron " + r.cron : "", "עדיפות " + r.priority].filter(Boolean).join(" · "))),
        h("button", { class: "btn small danger", "aria-label": "מחק כלל", onclick: async () => { await call("/api/admin/advm/layout-rules/" + r.id, { method: "DELETE" }); close(); layoutRules(c); } }, "🗑")))) : h("p", { class: "hint" }, "אין כללים."),
      h("b", {}, "כלל חדש"), ti, ver, dayEl, h("div", { class: "row" }, h("span", {}, "משעה"), st, h("span", {}, "עד"), en), h("div", { class: "row" }, h("span", {}, "עדיפות"), pr),
      h("button", { class: "btn", onclick: async () => { try { await call("/api/admin/advm/layout-rules", { method: "POST", body: { surface: surf, version: Number(ver.value), title: ti.value, days: [...days].join(""), start: st.value, end: en.value, priority: Number(pr.value) || 0 } }); toast("📅 נשמר"); close(); layoutRules(c); } catch (e) { toast(e.message); } } }, "הוסף כלל")));
  }
  function itemExtras(it, c) {
    const g0 = gestureExtras(it, c), r0 = ruleExtras(it);
    if (!g0 && !r0) return null;
    return { els: [...(r0 ? r0.els : []), ...(g0 ? g0.els : [])], async apply(cp) { if (r0 && !(await r0.apply(cp))) return false; return g0 ? g0.apply(cp) : true; } };
  }
  function ruleExtras(it) {
    if (!on("adv_layout_conditional")) return null;
    const inp = h("input", { class: "field", dir: "ltr", value: it.rule || "", placeholder: "hour >= 18 and weekday in (5, 6)", "aria-label": "תנאי להופעה", maxlength: "300" });
    const msg = h("div", { class: "hint" }, "ריק = תמיד. משתנים: hour, weekday (0=ראשון), new_user, quota_left, days_since_join, surface, is_admin, device.");
    let t; inp.addEventListener("input", () => { clearTimeout(t); t = setTimeout(async () => { if (!inp.value.trim()) return; try { const r = await call("/api/admin/advd/rule-check", { method: "POST", body: { text: inp.value } }); msg.textContent = r.ok ? `✓ תקין · עכשיו: ${r.now ? "מופיע" : "מוסתר"}` : "⛔ " + r.error; } catch {} }, 350); });
    return { els: [h("label", { class: "hint", style: "display:grid;gap:4px" }, "🔀 מופיע רק כש…", inp), msg],
      async apply(cp) { const v = inp.value.trim(); if (!v) { delete cp.rule; return true; } try { const r = await call("/api/admin/advd/rule-check", { method: "POST", body: { text: v } }); if (!r.ok) { msg.textContent = "⛔ " + r.error; return false; } } catch (e) { toast(e.message); return false; } cp.rule = v; return true; } };
  }
  function gestureExtras(it, c) {
    if (!on("adv_layout_gesture_map")) return null;
    const g = { ...(it.gestures || {}) };
    const A = { none: "—", open: "פתיחה", share: "שיתוף", copy: "העתקת קישור", hide: "הסתרה" };
    const sels = Object.entries(X.m.gestures).map(([k, l]) => h("label", { class: "hint", style: "display:grid;gap:2px" }, l, c.sel(Object.entries(A), g[k] || "none", (v) => { if (v === "none") delete g[k]; else g[k] = v; }, l)));
    const warn = h("div", { class: "hint" });
    return {
      els: [h("details", {}, h("summary", { style: "min-height:40px;font-weight:700;cursor:pointer" }, "👆 מחוות"), h("div", { class: "fl" }, sels), warn)],
      async apply(cp) {
        if (!Object.keys(g).length) { delete cp.gestures; return true; }
        try {
          const r = await call("/api/admin/advm/gestures/check", { method: "POST", body: { surface: c.S.layName, item: { gestures: g } } });
          if (r.errors.length) { warn.textContent = "⛔ " + r.errors.join(" · "); return false; }
          if (r.warnings.length) toast("⚠️ " + r.warnings[0]);
        } catch (e) { toast(e.message); return false; }
        cp.gestures = g; return true;
      },
    };
  }
  async function timeTravel(c) {
    const S = c.S, surf = S.layName;
    let r;
    try { r = await call(`/api/admin/adv/layouts/${surf}/history`); } catch (e) { return toast(e.message); }
    const vs = r.versions;
    if (!vs.length) return toast("עוד אין גרסאות לפריסה הזו");
    const opt = (v) => h("option", { value: v.version }, `גרסה ${v.version}${v.version === r.live ? " (חיה)" : ""} · ${fmtT(v.created_at)}${v.note ? " · " + v.note : ""}`);
    const A = h("select", { class: "field", "aria-label": "גרסה א" }, h("option", { value: "0" }, "ברירת מחדל"), vs.map(opt));
    const B = h("select", { class: "field", "aria-label": "גרסה ב" }, h("option", { value: "0" }, "ברירת מחדל"), vs.map(opt));
    A.value = String(vs[1] ? vs[1].version : 0); B.value = String(vs[0].version);
    const out = h("div", {});
    const compare = async () => {
      try {
        const d = await call(`/api/admin/adv/layouts/${surf}/diff?a=${A.value}&b=${B.value}`), x = d.diff;
        const mark = new Map();
        x.added.forEach((i) => mark.set(i.key + "/" + i.entry, "a")); x.moved.forEach((i) => mark.set(i.key + "/" + i.entry, "m"));
        const rem = new Set(x.removed.map((i) => i.key + "/" + i.entry));
        const col = (lay, side) => h("div", { class: "col" }, lay.slots.filter((s) => s.items.length).map((s) => h("div", {}, h("b", {}, s.title || s.id),
          ...s.items.map((it) => { const k = it.feature_key + "/" + it.entry; const cl = side === "a" ? (rem.has(k) ? "r" : "") : (mark.get(k) || ""); return h("div", { class: cl }, it.label || (d.names || {})[it.feature_key] || it.entry); }))));
        out.replaceChildren(
          h("p", { class: "hint" }, x.count ? `${x.added.length} נוספו · ${x.removed.length} הוסרו · ${x.moved.length} זזו · ${x.changed.length} שונו` : "אין הבדל בין הגרסאות"),
          h("div", { class: "avx-diff" }, x.added.map((i) => h("div", { class: "a" }, `+ ${i.name} (${i.slot})`)), x.removed.map((i) => h("div", { class: "r" }, `− ${i.name} (${i.slot})`)),
            x.moved.map((i) => h("div", { class: "m" }, `↕ ${i.name}: ${i.from} ${i.from_pos + 1} → ${i.to} ${i.to_pos + 1}`)), x.changed.map((i) => h("div", { class: "m" }, `✎ ${i.name}: ${i.field} "${i.old}" → "${i.new}"`))),
          h("div", { class: "avx-cols", style: "margin-top:8px" }, col(d.layout_a, "a"), col(d.layout_b, "b")),
          h("div", { class: "row", style: "margin-top:8px" },
            h("button", { class: "btn small", onclick: async () => { if (!confirm(`להחזיר את ${A.value === "0" ? "ברירת המחדל" : "גרסה " + A.value} ולפרסם אותה?`)) return; try { const r2 = await call(`/api/admin/adv/layouts/${surf}/restore`, { method: "POST", body: { version: Number(A.value) } }); toast(`שוחזר ופורסם כגרסה ${r2.version}`); close(); S.lay = null; c.render(); } catch (e) { toast(e.message); } } }, "⏪ שחזר את א"),
            h("button", { class: "btn small ghost", onclick: async () => { try { const r2 = await call(`/api/admin/adv/layouts/${surf}/restore`, { method: "POST", body: { version: Number(B.value) } }); toast(`שוחזר ופורסם כגרסה ${r2.version}`); close(); S.lay = null; c.render(); } catch (e) { toast(e.message); } } }, "⏪ שחזר את ב")));
      } catch (e) { toast(e.message); }
    };
    A.onchange = compare; B.onchange = compare;
    const close = sheet("🕰 היסטוריית הפריסה " + surf, h("div", { style: "display:grid;gap:8px" }, h("div", { class: "fl" }, A, B), out));
    compare();
  }

  /* ------------------------------------------------------------------ 📜 log with before / after */
  async function logTab(c) {
    const r = await call("/api/admin/adv/audit?limit=40");
    const show = (v) => v === "" || v == null ? "—" : typeof v === "object" ? JSON.stringify(v) : (c.ST[v] ? `${c.ST[v]} ${c.ST_HE[v]}` : String(v));
    return h("div", { style: "display:grid;gap:8px" }, r.items.length ? r.items.map((g) => {
      const keys = Object.keys(g.after);
      return h("div", { class: "card", style: "font-size:14px" },
        h("div", { class: "row between" }, h("b", {}, (g.note || g.kinds.map((k) => KIND[k] || k).join(", ")) + (g.undone ? " · בוטל" : "")), h("span", { class: "hint" }, fmtT(g.ts) + (g.by ? " · " + g.by : ""))),
        keys.length ? h("div", { class: "avx-cols", style: "margin-top:6px" },
          h("div", { class: "col" }, h("b", {}, "לפני"), ...keys.slice(0, 20).map((k) => h("div", { class: "r", style: "text-decoration:none" }, `${k}: ${show(g.before[k])}`))),
          h("div", { class: "col" }, h("b", {}, "אחרי"), ...keys.slice(0, 20).map((k) => h("div", { class: "a" }, `${k}: ${show(g.after[k])}`)))) : null,
        keys.length > 20 ? h("p", { class: "hint" }, `ועוד ${keys.length - 20}`) : null,
        ...g.layouts.map((l) => h("div", { style: "margin-top:6px" }, h("b", {}, `🧱 ${l.surface}: גרסה ${l.from || "ברירת מחדל"} ← ${l.to}`),
          l.diff ? h("div", { class: "avx-diff" }, l.diff.added.map((i) => h("div", { class: "a" }, "+ " + i.name)), l.diff.removed.map((i) => h("div", { class: "r" }, "− " + i.name)),
            l.diff.moved.map((i) => h("div", { class: "m" }, `↕ ${i.name}`)), l.diff.changed.map((i) => h("div", { class: "m" }, `✎ ${i.name}: ${i.old} → ${i.new}`)), l.diff.count ? null : h("div", { class: "hint" }, "בלי הבדל")) : null)));
    }) : h("p", { class: "empty" }, "עוד אין שינויים ביומן."));
  }

  /* ------------------------------------------------------------------ 🛰 tab */
  async function tab(c) {
    await load();
    const parts = [];
    const sec = (t, ...body) => parts.push(h("h3", { style: "margin:16px 0 6px" }, t), ...body);
    if (on("adv_state_snapshots") || on("adv_ops_one_click_rollback")) {
      const r = await call("/api/admin/adv/snapshots");
      const nm = h("input", { class: "field", placeholder: "שם לצילום המצב", maxlength: "60", "aria-label": "שם לצילום המצב", style: "flex:1;min-width:160px" });
      const row = (s) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `#${s.id} ${s.name}`, h("div", { class: "hint" }, `${s.kind_he} · ${fmtT(s.created_at)}`)),
        h("button", { class: "btn small", onclick: () => restoreSnap(s, c) }, "♻️ שחזר"),
        on("adv_state_snapshots") ? h("button", { class: "btn small danger", "aria-label": "מחק " + s.name, onclick: async () => { if (!confirm("למחוק?")) return; await call("/api/admin/adv/snapshots/" + s.id, { method: "DELETE" }); c.render(); } }, "🗑") : null);
      if (on("adv_state_snapshots")) sec("💾 צילומי מצב", h("p", { class: "hint", style: "margin:0 0 6px" }, "שומרים את כל המתגים, הרמות והפריסות בשם ומחזירים בלחיצה (בבת אחת)."),
        h("div", { class: "row" }, nm, h("button", { class: "btn small", onclick: async () => { await call("/api/admin/adv/snapshots", { method: "POST", body: { name: nm.value } }); toast("💾 נשמר"); c.render(); } }, "💾 שמור עכשיו")),
        h("div", { style: "display:grid;gap:6px;margin-top:8px" }, r.items.filter((s) => s.kind !== "hourly").slice(0, 25).map(row)));
      if (on("adv_ops_one_click_rollback")) {
        const t = await call("/api/admin/adv/timeline");
        const byDay = new Map();
        for (const s of t.items.filter((x) => x.kind === "hourly")) { const d = new Date(s.created_at * 1000).toLocaleDateString("he-IL"); if (!byDay.has(d)) byDay.set(d, []); byDay.get(d).push(s); }
        sec("⏪ חזרה לנקודת זמן", h("p", { class: "hint", style: "margin:0 0 6px" }, "כל שעה נשמר מצב מלא (7 ימים אחורה). החזרה מחזירה את כל המתגים והפריסות לאותה שעה, ונשמר צילום של המצב לפני."),
          byDay.size ? h("div", { style: "display:grid;gap:6px" }, [...byDay].map(([d, arr]) => h("details", { class: "card" }, h("summary", {}, `${d} · ${arr.length} נקודות`),
            h("div", { class: "row", style: "margin-top:6px" }, arr.map((s) => h("button", { class: "btn small ghost", onclick: () => restoreSnap(s, c) }, new Date(s.created_at * 1000).toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" }))))))) : h("p", { class: "hint" }, "הנקודה הראשונה תישמר בשעה הקרובה."));
      }
    }
    if (on("adv_banner_scenes")) {
      const r = await call("/api/admin/adv/scenes");
      const t = h("input", { class: "field", placeholder: "שם לסצנה (למשל: לילה)", maxlength: "30", "aria-label": "שם לסצנה", style: "flex:1;min-width:140px" });
      const ic = h("input", { class: "field", value: "🎬", maxlength: "4", "aria-label": "אייקון", style: "width:64px" });
      const cats = new Set();
      const catEl = h("div", { class: "row" }, r.cats.map((x) => { const b = h("button", { class: "avx-scene", "aria-pressed": "false", onclick: () => { cats.has(x.id) ? cats.delete(x.id) : cats.add(x.id); b.setAttribute("aria-pressed", String(cats.has(x.id))); } }, x.title); return b; }));
      let withLay = false;
      const lw = c.sw(false, () => { withLay = !withLay; lw.setAttribute("aria-checked", String(withLay)); }, "כולל הפריסות");
      sec("🎬 סצנות", h("div", { style: "display:grid;gap:6px" }, r.scenes.map((s) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `${s.icon} ${s.title}`, h("div", { class: "hint" }, `${s.count} מתגים` + (s.layouts ? ` · ${s.layouts} פריסות` : "") + (s.builtin ? " · מובנית" : "") + (s.active ? " · פעילה" : ""))),
          h("button", { class: "btn small", onclick: () => sceneGo(s, c) }, "הפעל"),
          s.builtin ? null : h("button", { class: "btn small danger", "aria-label": "מחק " + s.title, onclick: async () => { if (!confirm("למחוק את הסצנה?")) return; await call("/api/admin/adv/scenes/" + encodeURIComponent(s.name), { method: "DELETE" }); c.render(); } }, "🗑")))),
        h("p", { class: "hint", style: "margin:10px 0 4px" }, "סצנה חדשה מהמצב הנוכחי: בחרו נושאים (בלי בחירה = כל הרעיונות הבנויים)."), catEl,
        h("div", { class: "kv" }, h("span", {}, "לשמור גם את הפריסות הנוכחיות"), lw),
        h("div", { class: "row" }, ic, t, h("button", { class: "btn small", onclick: async () => { try { await call("/api/admin/adv/scenes", { method: "POST", body: { title: t.value, icon: ic.value, cats: [...cats], with_layouts: withLay } }); toast("🎬 נשמרה"); await load(); c.render(); } catch (e) { toast(e.message); } } }, "שמור סצנה")));
    }
    if (on("adv_state_schedule")) {
      const r = await call("/api/admin/adv/schedules");
      const pick = h("input", { class: "field", list: "avx-keys", placeholder: "מזהה תכונה לתזמון", dir: "ltr", "aria-label": "תכונה לתזמון", style: "flex:1;min-width:180px" });
      const dl = h("datalist", { id: "avx-keys" }, (c.S.d.items || []).filter((i) => !i.fixed && i.state !== "cancelled").map((i) => h("option", { value: i.id }, i.name)));
      sec("⏰ תזמונים", r.items.length ? h("div", { style: "display:grid;gap:6px" }, r.items.map((s) => h("div", { class: "card fi" }, h("span", { class: "nm" }, s.name, h("div", { class: "hint" }, s.text + (s.now === true ? " · 🟢 עכשיו פעיל" : s.now === false ? " · ⚪ עכשיו כבוי" : ""))),
          h("button", { class: "btn small ghost", onclick: () => scheduleForm(s.key, c) }, "ערוך")))) : h("p", { class: "hint" }, "אין תזמונים. גם מכל רעיון: פרטים ← ⏰ תזמון."),
        h("div", { class: "row", style: "margin-top:6px" }, pick, dl, h("button", { class: "btn small", onclick: () => pick.value.trim() && scheduleForm(pick.value.trim(), c) }, "➕ תזמון")));
    }
    if (on("adv_state_kill_switch")) {
      const k = await call("/api/admin/adv/kill");
      const name = (key) => (c.S.byId && c.S.byId.get(key) && c.S.byId.get(key).name) || key;
      sec("🛑 מתג חירום", h("p", { class: "hint", style: "margin:0 0 6px" }, k.killed ? `פעיל: ${k.killed.count} תכונות כבויות.` : `לחיצה כפולה בבאנר תכבה ${k.count} תכונות. ${k.critical.length} תכונות קריטיות נשארות פעילות (סימון ⭐ בפרטים של כל רעיון).`),
        h("details", { class: "card" }, h("summary", {}, `⭐ קריטיות (${k.critical.length})`), h("div", { class: "hint", style: "margin-top:6px" }, k.critical.map(name).join(" · "))));
    }
    if (on("adv_adapt_migrate_layout")) sec("🔧 תיקון פריסות", h("p", { class: "hint", style: "margin:0 0 6px" }, "רץ לבד אחרי כל שינוי מתגים: מסיר כפתורים שלא קיימים, סוגר חורים ומכניס תכונות שהופעלו למקום שלהן."),
      h("button", { class: "btn small", onclick: async () => { const r = await call("/api/admin/adv/normalize", { method: "POST" }); const f = Object.entries(r.fixed); toast(f.length ? "תוקנו: " + f.map(([s, n]) => `${s} (${n.length})`).join(", ") : "הכל כבר תקין"); } }, "🔧 תקן עכשיו"));
    if (on("adv_dev_schema_validate")) {
      const r = await call("/api/admin/adv/schema");
      sec("🧬 בדיקת מבנה", h("div", { class: "insight " + (r.manifest_problems.length ? "bad" : "ok") }, r.manifest_problems.length ? "קובץ התכונות לא תקין: " + r.manifest_problems.slice(0, 5).join(" · ") : "✅ קובץ התכונות תקין. פריסות, ייבוא וצילומי מצב נבדקים לפני כל פרסום."));
    }
    await tabB(c, sec);
    return h("div", {}, parts.length ? parts : h("p", { class: "empty" }, "אין כאן כלים פעילים."));
  }
  async function tabB(c, sec) {
    const name = (key) => (c.S.byId && c.S.byId.get(key) && c.S.byId.get(key).name) || key;
    if (on("adv_state_approval")) {
      const r = await call("/api/admin/advm/approvals");
      const HE = { pending: "⏳ ממתין", approved: "✅ אושר", refused: "✋ נדחה", expired: "⌛ פג" };
      sec("🔐 אישורים לתכונות קריטיות", h("p", { class: "hint", style: "margin:0 0 6px" }, "שינוי של תכונה קריטית (⭐) מחכה למנהל נוסף, עד שעה. עובד כשיש 2 מנהלים או יותר."),
        r.items.length ? h("div", { style: "display:grid;gap:6px" }, r.items.slice(0, 15).map((a) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `#${a.id} ${a.state === "on" ? "הפעלה" : "כיבוי"}: ${a.name}`, h("div", { class: "hint" }, `${HE[a.status]} · מנהל ${a.by_uid} · ${fmtT(a.ts)}`)),
          a.status === "pending" ? h("button", { class: "btn small", onclick: () => decide(a.id, true, c) }, "✅") : null, a.status === "pending" ? h("button", { class: "btn small ghost", "aria-label": "דחה", onclick: () => decide(a.id, false, c) }, "✋") : null))) : h("p", { class: "hint" }, "אין בקשות."));
    }
    if (on("adv_state_expire")) {
      const r = await call("/api/admin/advm/temp");
      sec("⏳ מתגים זמניים", r.items.length ? h("div", { style: "display:grid;gap:6px" }, r.items.map((x) => h("div", { class: "card fi" }, h("span", { class: "nm" }, x.name, h("div", { class: "hint" }, `חוזר ל-${x.revert_to} ב-${fmtT(x.revert_at)}`)),
        h("button", { class: "btn small ghost", onclick: async () => { await call("/api/admin/advm/temp/" + x.key, { method: "DELETE" }); toast("יישאר כך"); c.render(); } }, "השאר קבוע")))) : h("p", { class: "hint" }, "אין. מכל רעיון: פרטים ← ⏳ זמני."));
    }
    if (on("adv_state_per_user")) {
      const r = await call("/api/admin/advm/overrides");
      sec("👤 חריגות לפי משתמש", r.items.length ? h("div", { class: "avx-diff" }, r.items.slice(0, 40).map((o) => h("div", {}, `${o.state === "on" ? "✅" : "⬜"} ${o.name} · `, h("span", { dir: "ltr" }, o.subject)))) : h("p", { class: "hint" }, "אין. מכל רעיון: פרטים ← 👤 לפי משתמש."));
    }
    if (on("adv_state_graph")) {
      const g = await call("/api/admin/advm/graph");
      sec("🕸 מפת תלויות", h("p", { class: "hint", style: "margin:0 0 6px" }, `${g.nodes.length} רעיונות עם תלויות. ירוק = פועל, אפור = כבוי, אדום מקווקו = התנגשות. לחיצה על נקודה משנה את המצב.`), graphEl(g, c));
    }
    if (on("adv_state_cost_aware") && X.costs) sec("💲 עלויות", h("p", { class: "hint", style: "margin:0" }, `AI החודש: $${X.costs.ai_month}` + (Object.keys(X.costs.disk_mb).length ? " · דיסק: " + Object.entries(X.costs.disk_mb).map(([k, v]) => `${k} ${v}MB`).join(", ") : "") + ". ליד כל רעיון מופיעה ההערכה שלו."));
    if (on("adv_state_webhooks")) {
      const r = await call("/api/admin/advm/webhooks");
      const url = h("input", { class: "field", dir: "ltr", placeholder: "https://…", "aria-label": "כתובת webhook", style: "flex:2;min-width:180px" });
      const chat = h("input", { class: "field", dir: "ltr", inputmode: "numeric", placeholder: "מזהה ערוץ (לא חובה)", "aria-label": "מזהה ערוץ", style: "flex:1;min-width:120px" });
      sec("🔔 webhooks", h("p", { class: "hint", style: "margin:0 0 6px" }, "כל שינוי מצב נשלח כ-JSON חתום (X-Hub-Signature-256) לכתובת, או כהודעה לערוץ בטלגרם."),
        h("div", { style: "display:grid;gap:6px" }, r.items.map((w) => h("div", { class: "card fi" }, h("span", { class: "nm", dir: "ltr" }, w.url || ("chat " + w.chat_id), h("div", { class: "hint" }, `${w.kinds} · ${w.active ? "פעיל" : "מושבת"}${w.last_status ? " · " + w.last_status : ""}`)),
          h("button", { class: "btn small danger", "aria-label": "מחק", onclick: async () => { await call("/api/admin/advm/webhooks/" + w.id, { method: "DELETE" }); c.render(); } }, "🗑")))),
        h("div", { class: "row", style: "margin-top:6px" }, url, chat, h("button", { class: "btn small", onclick: async () => { try { const r2 = await call("/api/admin/advm/webhooks", { method: "POST", body: { url: url.value.trim(), chat_id: Number(chat.value) || 0, kinds: "state,layout,restore,undo,import" } }); sheet("🔑 הסוד לחתימה", h("div", {}, h("p", { class: "hint" }, "שמרו אותו עכשיו. הוא לא יוצג שוב:"), h("code", { dir: "ltr", style: "word-break:break-all" }, r2.secret))); c.render(); } catch (e) { toast(e.message); } } }, "הוסף")));
    }
    if (on("adv_adapt_self_heal")) {
      const r = await call("/api/admin/advm/broken");
      sec("🩹 כפתורים מוסתרים", r.items.length ? h("div", { style: "display:grid;gap:6px" }, r.items.map((b) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `${b.name} · ${b.entry}`, h("div", { class: "hint" }, `${b.n} כשלים · עד ${fmtT(b.hidden_until)} · ${b.last_error}`)),
        h("button", { class: "btn small", onclick: async () => { await call("/api/admin/advm/heal", { method: "POST", body: { key: b.key, id: b.entry } }); toast("הוחזר"); c.render(); } }, "✅ תוקן")))) : h("p", { class: "hint" }, "כל הכפתורים עובדים."));
    }
    if (on("adv_adapt_whatsnew_gen")) {
      const r = await call("/api/admin/advm/whatsnew");
      sec("✨ מה חדש (טיוטות)", h("p", { class: "hint", style: "margin:0 0 6px" }, "כל תכונה שמופעלת יוצרת טיוטה. שום דבר לא נשלח בלי אישור."),
        r.drafts.length ? h("div", { style: "display:grid;gap:8px" }, r.drafts.map((d) => { const ta = h("textarea", { class: "field", rows: "3", "aria-label": "טקסט ההודעה" }, d.text); return h("div", { class: "card" }, ta,
          h("div", { class: "row", style: "margin-top:6px" },
            h("button", { class: "btn small", onclick: async () => { if (!confirm("לשלוח לכל המשתמשים?")) return; try { await call(`/api/admin/advm/whatsnew/${d.id}`, { method: "PUT", body: { text: ta.value } }); await call(`/api/admin/advm/whatsnew/${d.id}/send`, { method: "POST", body: { target: "all" } }); toast("📢 נשלח"); c.render(); } catch (e) { toast(e.message); } } }, "📢 שלח"),
            h("button", { class: "btn small ghost", onclick: async () => { try { const x = await call(`/api/admin/advm/whatsnew/${d.id}/ai`, { method: "POST" }); ta.value = x.text || ta.value; } catch (e) { toast(e.message); } } }, "✍️ שכתב עם AI"),
            h("button", { class: "btn small ghost", onclick: async () => { await call(`/api/admin/advm/whatsnew/${d.id}`, { method: "PUT", body: { text: ta.value } }); toast("נשמר"); } }, "💾"),
            h("button", { class: "btn small danger", "aria-label": "מחק טיוטה", onclick: async () => { await call(`/api/admin/advm/whatsnew/${d.id}`, { method: "DELETE" }); c.render(); } }, "🗑"))); })) : h("p", { class: "hint" }, "אין טיוטות."));
    }
    if (on("adv_adapt_text_i18n")) {
      const lang = X.lang || "en";
      const r = await call("/api/admin/advm/strings?lang=" + lang);
      sec("🌐 שמות בשפות", h("div", { class: "row" }, r.langs.map((l) => h("button", { class: "avx-scene", "aria-pressed": String(l === lang), onclick: () => { X.lang = l; c.render(); } }, l))),
        h("div", { style: "display:grid;gap:4px;margin-top:6px" }, r.items.slice(0, 60).map((x) => { const inp = h("input", { class: "field", value: x.text, placeholder: x.he, dir: lang === "ar" ? "rtl" : "ltr", "aria-label": x.he, style: "min-height:40px" });
          inp.onchange = async () => { try { await call("/api/admin/advm/strings", { method: "PUT", body: { key: x.key, lang, text: inp.value } }); toast("נשמר"); } catch (e) { toast(e.message); } };
          return h("div", { class: "fl", style: "align-items:center" }, h("span", {}, x.he), inp); })),
        h("p", { class: "hint" }, "ריק = עברית. השינוי מגיע לכל המכשירים תוך 30 שניות."));
    }
    void name;
    await tabC(c, sec);
    await tabD(c, sec);
    await tabApk(c, sec);
  }
  /* wave 10: the bot's own Android apps */
  async function tabApk(c, sec) {
    let r; try { r = await call("/api/admin/apkx"); X.k = r; } catch { return; }
    if (!Object.values(r.on).some(Boolean)) return;
    const fmtD = (t) => (t ? new Date(t * 1000).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" }) : "—");
    const nat = r.native_keys.filter((k) => r.on[k]);
    sec("📱 האפליקציות של הבוט", h("p", { class: "hint", style: "margin:0 0 6px" }, `${nat.length} תכונות מובנות דלוקות. אלה נכנסות לאפליקציה רק בבנייה חדשה.`),
      r.native_changed ? h("div", { class: "card", style: "border-color:var(--warn,#c90)" }, h("b", {}, "⚠️ השינויים עוד לא באפליקציות"), h("div", { class: "hint" }, "הדלקתם או כיביתם תכונה מובנית. צריך לבנות מחדש כדי שתגיע למשתמשים.")) : null,
      r.bot_apps.length ? h("div", { style: "display:grid;gap:4px;margin:6px 0" }, r.bot_apps.map((a) => h("div", { class: "fl" }, h("span", {}, `${a.name} · ${({ movies: "סרטים", music: "מוזיקה", admin: "ניהול" })[a.kind] || a.kind}`), h("span", { class: "hint" }, a.code ? `build ${a.code} · ${fmtD(a.built)}` : "לא נבנתה")))) : h("p", { class: "hint" }, "עוד אין אפליקציות של הבוט. בונים מ-🛠 כלים ← 📦 אפליקציות."),
      r.bot_apps.length ? h("button", { class: "btn small", onclick: async () => { if (!confirm(`לבנות מחדש ${r.bot_apps.length} אפליקציות?`)) return; try { const x = await call("/api/admin/apkx/rebuild", { method: "POST" }); toast(x.started.map((s) => s.app + (s.error ? " ❌" : " ✓")).join(" · ")); c.render(); } catch (e) { toast(e.message); } } }, "🔨 בנייה מחדש") : null);
    if (r.versions && Object.keys(r.versions).length) {
      sec("🔄 גרסאות", h("div", { style: "display:grid;gap:4px" }, Object.entries(r.versions).map(([k, v]) => h("div", { class: "fl" }, h("span", {}, ({ movies: "סרטים", music: "מוזיקה", admin: "ניהול" })[k] || k), h("span", { dir: "ltr" }, `${v.version} (${v.build})`)))),
        h("p", { class: "hint" }, r.on.apk_force_update ? ["חסימת גרסה ישנה: בהגדרות של התכונה, השדה min_builds. למשל ", h("span", { dir: "ltr" }, '{"movies": 12}')] : "בדיקת עדכון: האפליקציה מציעה את הגרסה החדשה."));
    }
    if (r.errors) {
      sec("🐞 שגיאות מהאפליקציות", r.errors.length ? h("div", { style: "display:grid;gap:6px" }, r.errors.map((e) => h("details", { class: "card" },
        h("summary", {}, h("b", {}, `×${e.count} `), e.msg), h("div", { class: "hint" }, `${e.page || "—"} · ${e.app_version || "web"} · ${e.model || ""} · אחרונה ${fmtD(e.last)}`),
        e.stack ? h("pre", { dir: "ltr", style: "white-space:pre-wrap;font-size:11px;max-height:180px;overflow:auto" }, e.stack) : null))) : h("p", { class: "hint" }, "אין שגיאות 🎉"),
        r.errors.length ? h("button", { class: "btn small ghost", onclick: async () => { await call("/api/admin/apkx/errors", { method: "DELETE" }); c.render(); } }, "🗑 ניקוי") : null);
    }
    if (r.push) {
      const p = r.push;
      const gs = h("textarea", { class: "field", rows: "3", dir: "ltr", placeholder: "google-services.json", "aria-label": "google-services.json" });
      const sa = h("textarea", { class: "field", rows: "3", dir: "ltr", placeholder: "service account JSON", "aria-label": "service account" });
      const ti = h("input", { class: "field", placeholder: "כותרת", "aria-label": "כותרת ההתראה" });
      const tx = h("textarea", { class: "field", rows: "2", placeholder: "טקסט", "aria-label": "טקסט ההתראה" });
      const tg = h("select", { class: "field", "aria-label": "למי" }, ["all", "movies", "music", "admin"].map((v) => h("option", { value: v }, v === "all" ? "כל האפליקציות" : v)));
      sec("🔔 התראות", h("p", { class: "hint", style: "margin:0 0 6px" }, `google-services: ${p.google_services ? "✅" : "❌"} · מפתח שרת: ${p.service_account ? "✅ " + (p.project || "") : "❌"} · ${p.devices} מכשירים`),
        h("details", {}, h("summary", {}, "קבצי Firebase"), gs, sa, h("button", { class: "btn small", style: "margin-top:6px", onclick: async () => { try { await call("/api/admin/apkx/push-config", { method: "PUT", body: { google_services: gs.value.trim() || null, service_account: sa.value.trim() || null } }); toast("נשמר מוצפן"); c.render(); } catch (e) { toast(e.message); } } }, "💾 שמירה"),
          h("p", { class: "hint" }, "google-services נכנס לאפליקציה בבנייה הבאה. מפתח השרת נשמר מוצפן ולא יוצא לשום מקום.")),
        p.service_account ? h("div", { style: "display:grid;gap:6px;margin-top:8px" }, ti, tx, tg, h("button", { class: "btn small", onclick: async () => { try { const x = await call("/api/admin/push", { method: "POST", body: { title: ti.value, text: tx.value, target: tg.value } }); toast(`נשלח ל-${x.sent} · נכשלו ${x.failed}`); } catch (e) { toast(e.message); } } }, "📤 שליחה")) : null);
    }
  }
  async function tabD(c, sec) {
    const name = (k) => (c.S.byId && c.S.byId.get(k) && c.S.byId.get(k).name) || k;
    if (on("adv_state_rollout")) {
      const ro = X.e.rollouts || {};
      sec("📈 חשיפה הדרגתית", Object.keys(ro).length ? h("div", { style: "display:grid;gap:6px" }, Object.entries(ro).map(([k, r]) => h("div", { class: "card" }, h("b", {}, `${name(k)} · ${r.pct}%`),
        h("div", { class: "hint" }, (r.auto ? "עולה לבד כל יממה בלי שגיאות" : "ידני") + ` · מאז ${fmtT(r.since)}`),
        h("div", { class: "row", style: "margin-top:6px" }, [5, 25, 50, 100].map((p) => h("button", { class: "btn small ghost", "aria-pressed": String(r.pct === p), onclick: async () => { await call("/api/admin/advd/rollouts/" + k, { method: "POST", body: { pct: p } }); await load(); c.render(); } }, p + "%")),
          h("button", { class: "btn small danger", onclick: async () => { await call("/api/admin/advd/rollouts/" + k, { method: "POST", body: { pct: 0 } }); await load(); c.render(); } }, "⏸ 0%"))))) : h("p", { class: "hint" }, "אין. מכל רעיון: פרטים ← 📈 חשיפה הדרגתית."));
    }
    if (on("adv_exp_ab_tests")) {
      const r = await call("/api/admin/advd/experiments");
      sec("🧪 ניסויים", r.items.length ? h("div", { style: "display:grid;gap:6px" }, r.items.map((e) => { const a = e.stats.A, b = e.stats.B; return h("div", { class: "card" },
        h("b", {}, `${e.name} · ${e.status === "running" ? "🟢 רץ" : "הוכרע: " + (e.winner || "—")}`),
        h("div", { class: "hint" }, `${e.metric === "retention" ? "חוזרים למחרת" : "לחיצות"} · א (בלי): ${a.success}/${a.users} · ב (עם): ${b.success}/${b.users} · p=${e.stats.p}${e.status === "running" ? ` · הכרעה ב-${e.min_n} לכל צד ו-p<0.05` : ""}`),
        e.status === "running" ? h("div", { class: "row", style: "margin-top:6px" }, ["A", "B"].map((w) => h("button", { class: "btn small ghost", onclick: async () => { if (!confirm(`להכריע ${w}? ${w === "B" ? "התכונה תופעל לכולם" : "התכונה תכובה"}`)) return; await call(`/api/admin/advd/experiments/${e.id}/decide`, { method: "POST", body: { winner: w } }); c.refresh(); } }, `🏆 ${w}`))) : null); })) : h("p", { class: "hint" }, "אין. מכל רעיון: פרטים ← 🧪 ניסוי A/B."));
    }
    if (on("adv_exp_heatmap_taps")) {
      const page = X.heatPage || "index.html";
      const r = await call("/api/admin/advd/heat?page=" + encodeURIComponent(page));
      const cv = h("canvas", { class: "avx-heat", width: "180", height: "320", role: "img", "aria-label": `מפת חום של ${page}: ${r.total} לחיצות` });
      const ctx2 = cv.getContext("2d"), mx = Math.max(1, ...r.cells.map((x) => x[2]));
      for (const [gx, gy, n] of r.cells) { const a = n / mx; ctx2.fillStyle = `rgba(${Math.round(255 * a)},${Math.round(120 * (1 - a))},60,${0.25 + a * 0.7})`; ctx2.fillRect(gx * 180 / r.grid, gy * 320 / r.grid, 180 / r.grid + 1, 320 / r.grid + 1); }
      sec("🔥 מפת לחיצות", h("div", { class: "row" }, (r.pages.length ? r.pages : [page]).map((p) => h("button", { class: "avx-scene", "aria-pressed": String(p === page), onclick: () => { X.heatPage = p; c.render(); } }, p))),
        cv, h("p", { class: "hint", style: "text-align:center;margin:0" }, `${r.total} לחיצות ב-30 יום · בלי תוכן ובלי מזהים · משתמש יכול לבטל בהגדרות`));
    }
    if (on("adv_exp_session_replay_lite")) {
      const r = await call("/api/admin/advd/sessions");
      sec("🎞 מסלולי שימוש (14 יום)", r.items.length ? h("div", { style: "display:grid;gap:6px" }, r.items.slice(0, 20).map((x) => h("button", { class: "card", style: "text-align:start;font:inherit;color:inherit;cursor:pointer", onclick: async () => {
        const e = await call("/api/admin/advd/sessions?sid=" + encodeURIComponent(x.sid));
        const I = { nav: "📄", tab: "🗂", click: "👆", error: "⚠️", back: "↩️" };
        sheet("🎞 " + x.sid.slice(0, 8), h("div", { class: "avx-diff" }, e.events.map((v) => h("div", { class: v.k === "error" ? "r" : "", style: "text-decoration:none" }, `${new Date(v.t).toLocaleTimeString("he-IL")} ${I[v.k] || ""} ${v.v}`))));
      } }, h("b", {}, `${fmtT(x.start)} · ${x.batches} קטעים`), h("div", { class: "hint" }, (x.errs ? `⚠️ ${x.errs} שגיאות · ` : "") + "משתמש " + x.who)))) : h("p", { class: "hint" }, "עוד אין מסלולים."));
    }
    if (on("adv_ops_staging") || on("adv_ops_chaos_test") || on("adv_ops_canary_bot")) {
      const st = X.e.staging || { exists: false };
      const parts = [h("p", { class: "hint", style: "margin:0 0 6px" }, "עותק של המתגים והפריסות: משנים כאן, בודקים (מגרש משחקים / בוט קנרי) ורק אז מעבירים לייצור.")];
      if (!st.exists) parts.push(h("button", { class: "btn small", onclick: async () => { await call("/api/admin/advd/staging", { method: "POST" }); await load(); c.render(); } }, "🧪 צור סביבת בדיקה מהייצור"));
      else {
        const pick = h("input", { class: "field", list: "avx-keys2", dir: "ltr", placeholder: "מזהה תכונה", "aria-label": "תכונה בסביבת הבדיקה", style: "flex:1;min-width:160px" });
        const dl = h("datalist", { id: "avx-keys2" }, (c.S.d.items || []).filter((i) => !i.fixed).map((i) => h("option", { value: i.id }, i.name)));
        const setSt = (v) => async () => { if (!pick.value.trim()) return; try { await call("/api/admin/advd/staging", { method: "PUT", body: { key: pick.value.trim(), state: v } }); await load(); c.render(); } catch (e) { toast(e.message); } };
        parts.push(h("div", { class: "insight" }, `נוצרה ${fmtT(st.created)} · ${st.states.length} מתגים שונים מהייצור` + (Object.keys(st.layouts).length ? ` · ${Object.keys(st.layouts).length} פריסות` : "")),
          st.states.length ? h("div", { class: "avx-diff" }, st.states.slice(0, 30).map((x) => h("div", {}, h("span", { class: "r" }, c.ST[x.prod]), " → ", h("span", { class: "a" }, c.ST[x.staging]), " · " + x.name))) : null,
          on("adv_ops_staging") ? h("div", { class: "row", style: "margin-top:6px" }, pick, dl, h("button", { class: "btn small ghost", onclick: setSt("on") }, "✅"), h("button", { class: "btn small ghost", onclick: setSt("off") }, "⬜")) : null,
          on("adv_ops_staging") ? h("div", { class: "row", style: "margin-top:6px" },
            on("adv_dev_playground") ? h("button", { class: "btn small ghost", onclick: async () => { const r = await call("/api/admin/advd/staging/preview", { method: "POST" }); open("index.html?preview=" + encodeURIComponent(r.token), "_blank"); } }, "👁 תצוגה") : null,
            h("button", { class: "btn small", onclick: async () => { if (!confirm(`להעביר לייצור ${st.states.length} מתגים${Object.keys(st.layouts).length ? " ופריסות" : ""}? נשמר צילום לפני.`)) return; try { const r = await call("/api/admin/advd/staging/promote", { method: "POST" }); await c.refresh(); c.undoToast(r.batch ? [r.batch] : [], "🚀 הועבר לייצור"); } catch (e) { toast(e.message); } } }, "🚀 העבר לייצור"),
            h("button", { class: "btn small danger", onclick: async () => { if (!confirm("למחוק את סביבת הבדיקה?")) return; await call("/api/admin/advd/staging", { method: "DELETE" }); await load(); c.render(); } }, "🗑")) : null);
        if (on("adv_ops_chaos_test")) {
          const n = h("input", { class: "field", type: "number", min: "1", max: "30", value: "5", "aria-label": "כמה לכבות", style: "width:80px" });
          const out = h("div", {});
          parts.push(h("b", { style: "display:block;margin-top:10px" }, "🌪 בדיקת כאוס"), h("div", { class: "row" }, h("span", {}, "לכבות באקראי"), n, h("button", { class: "btn small", onclick: async () => {
            try { const r = await call("/api/admin/advd/chaos", { method: "POST", body: { n: Number(n.value) } });
              out.replaceChildren(h("div", { class: "insight " + (r.verdict === "ok" ? "ok" : "warn") }, r.verdict === "ok" ? "✅ שום דבר אחר לא נשבר" : "⚠️ יש השפעה"),
                h("div", { class: "avx-diff" }, h("div", {}, "כובו (רק בבדיקה): " + r.killed.map((k) => k.name + (k.critical ? " ⭐" : "")).join(", ")),
                  r.dependents_broken.length ? h("div", { class: "r", style: "text-decoration:none" }, "יפסיקו לעבוד: " + r.dependents_broken.map((k) => k.name).join(", ")) : null,
                  ...Object.entries(r.entries_lost).filter(([, v]) => v.length).map(([s, v]) => h("div", { class: "m" }, `${s}: ${v.length} כפתורים ייעלמו`)))); }
            catch (e) { toast(e.message); }
          } }, "▶️ הרץ")), out);
        }
      }
      if (on("adv_ops_canary_bot")) {
        const tk = h("input", { class: "field", dir: "ltr", placeholder: "טוקן של בוט נוסף מ-@BotFather", "aria-label": "טוקן בוט הקנרי", autocomplete: "off", style: "flex:1;min-width:180px" });
        const cn = X.e.canary || {};
        parts.push(h("b", { style: "display:block;margin-top:10px" }, "🐤 בוט קנרי"), h("p", { class: "hint", style: "margin:2px 0 6px" }, (cn.token ? (cn.running ? "🟢 רץ" : "⏳ יתחיל בדקה הקרובה") : "אין טוקן") + ". בוט שני שמריץ את המתגים של סביבת הבדיקה, רק למנהלים ולבודקים (תגית beta). הוא לא יכול לשנות מתגים."),
          h("div", { class: "row" }, tk, h("button", { class: "btn small", onclick: async () => { try { await call("/api/admin/advd/canary", { method: "PUT", body: { token: tk.value } }); await load(); toast(tk.value ? "נשמר (מוצפן)" : "הוסר"); c.render(); } catch (e) { toast(e.message); } } }, cn.token ? "החלף" : "שמור")));
      }
      sec("🧪 סביבת בדיקה", ...parts);
    }
    if (on("adv_dev_plugin_sdk")) {
      const r = await call("/api/admin/advd/plugins");
      const nm = h("input", { class: "field", dir: "ltr", placeholder: "my_plugin", "aria-label": "שם הקובץ", style: "width:160px" });
      const code = h("textarea", { class: "field", dir: "ltr", rows: "8", "aria-label": "קוד התוסף", style: "font-family:monospace;font-size:12px" },
        'MANIFEST = {"key": "plug_hello", "name": "שלום מתוסף", "surfaces": ["bot"]}\n\n\ndef register(api):\n    async def hello(ctx):\n        await ctx.reply("שלום! 👋")\n    api.command("hello", hello, help="ברכה")\n');
      sec("🔌 תוספים (SDK)", h("p", { class: "hint", style: "margin:0 0 6px" }, `כל קובץ ב-${r.dir} עם MANIFEST ו-register(api) הופך לרעיון עם מתג (כבוי בהתחלה). קובץ שלא נחתם כאן, או שהשתנה אחרי החתימה, לא נטען.`),
        h("div", { style: "display:grid;gap:6px" }, r.items.map((p) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `${p.ok ? "✅" : "⛔"} ${p.title || p.name}`, h("div", { class: "hint" }, p.ok ? p.key : p.error)),
          p.ok ? null : h("button", { class: "btn small", onclick: async () => { if (!confirm("קראתם את הקוד ומאשרים אותו?")) return; try { await call(`/api/admin/advd/plugins/${p.name}/sign`, { method: "POST" }); c.refresh(); } catch (e) { toast(e.message); } } }, "✍️ חתום")))),
        h("div", { class: "row", style: "margin-top:6px" }, nm, h("button", { class: "btn small ghost", onclick: async () => { await call("/api/admin/advd/plugins/scan", { method: "POST" }); c.refresh(); } }, "🔄 סרוק")), code,
        h("button", { class: "btn small", style: "margin-top:6px", onclick: async () => { if (!nm.value.trim()) return toast("חסר שם"); try { await call("/api/admin/advd/plugins", { method: "POST", body: { name: nm.value.trim(), code: code.value } }); toast("נוסף ונחתם. מפעילים מהמתג שלו"); c.refresh(); } catch (e) { toast(e.message); } } }, "➕ הוסף וחתום"));
    }
    if (on("adv_dev_generator")) {
      const r = await call("/api/admin/advd/generated");
      const ta = h("textarea", { class: "field", rows: "3", placeholder: "תארו רעיון חדש, למשל: תזכורת לסרט שנכנס לקטלוג", "aria-label": "תיאור הרעיון" });
      const out = h("div", {});
      sec("✨ מחולל רעיונות", h("p", { class: "hint", style: "margin:0 0 6px" }, "תיאור ← רשומה במניפסט ובלוק פקודה. אחרי אישור הרעיון נוסף לרשימה (🔧 ממתין לבנייה, ⬜ כבוי) ולקבצים ב-data/ideas_generated."), ta,
        h("button", { class: "btn small", style: "margin-top:6px", onclick: async () => { try { toast("✨ מכין…"); const g = await call("/api/admin/advd/generate", { method: "POST", body: { text: ta.value } });
          out.replaceChildren(h("div", { class: "card" }, h("b", {}, `${g.record.name} · `, h("span", { dir: "ltr" }, g.record.key)), h("pre", { style: "white-space:pre-wrap;font-size:12px;margin:6px 0" }, g.block),
            h("div", { class: "row" }, h("button", { class: "btn small", onclick: async () => { try { await call("/api/admin/advd/generated/" + g.id, { method: "POST" }); toast("נוסף לרשימה"); c.refresh(); } catch (e) { toast(e.message); } } }, "✅ הוסף"),
              h("button", { class: "btn small ghost", onclick: async () => { await call("/api/admin/advd/generated/" + g.id, { method: "DELETE" }); out.replaceChildren(); } }, "🗑")))); } catch (e) { toast(e.message); } } }, "✨ צור"), out,
        r.items.filter((x) => x.status === "added").length ? h("div", { class: "avx-diff", style: "margin-top:8px" }, r.items.filter((x) => x.status === "added").slice(0, 10).map((x) => h("div", {}, "✅ " + x.record.name))) : null);
    }
  }
  async function tabC(c, sec) {
    if (on("adv_exp_funnels")) {
      const r = await call("/api/admin/advc/funnels");
      sec("🔻 משפכים (14 יום)", r.items.length ? h("div", { style: "display:grid;gap:6px" }, r.items.slice(0, 20).map((f) => h("div", { class: "card" }, h("b", {}, f.name),
        h("div", { class: "row", style: "gap:4px;margin-top:6px;align-items:flex-end" }, [["ראו", f.seen], ["לחצו", f.tap], ["השלימו", f.done]].map(([l, n]) => h("div", { style: "flex:1;text-align:center" },
          h("div", { style: `height:${Math.max(4, Math.round(40 * n / Math.max(1, f.seen)))}px;background:var(--primary);border-radius:6px 6px 2px 2px;opacity:.85`, "aria-hidden": "true" }), h("div", { class: "hint" }, `${l} ${n}`)))),
        h("div", { class: "hint" }, `${Math.round(f.tap_rate * 100)}% לחצו · ${Math.round(f.done_rate * 100)}% מהלוחצים השלימו`)))) : h("p", { class: "hint" }, "עוד אין נתונים. נאסף בבוט ובמסכים."));
    }
    if (on("adv_exp_feedback_inline")) {
      const r = await call("/api/admin/advc/feedback");
      const voted = r.items.filter((x) => x.up || x.down).sort((a, b) => (b.up + b.down) - (a.up + a.down));
      sec("👍 משוב על תכונות חדשות", h("p", { class: "hint", style: "margin:0 0 6px" }, `${r.items.length} תכונות חדשות (7 ימים) מציגות 👍 / 👎 למשתמשים.`),
        voted.length ? h("div", { class: "avx-diff" }, voted.slice(0, 20).map((x) => h("div", {}, `${x.name}: 👍 ${x.up} · 👎 ${x.down}`))) : h("p", { class: "hint" }, "עוד אין הצבעות."));
    }
    if (on("adv_exp_early_access_codes")) {
      const r = await call("/api/admin/advc/codes");
      sec("🎟 קודי גישה מוקדמת", r.items.length ? h("div", { style: "display:grid;gap:6px" }, r.items.map((x) => h("div", { class: "card fi" }, h("span", { class: "nm" }, h("b", { dir: "ltr" }, x.code), " · " + x.name, h("div", { class: "hint" }, `נשארו ${x.uses_left} · מומש ${x.grants} · תוקף עד ${fmtT(x.expires_at)}`)),
        h("button", { class: "btn small danger", "aria-label": "מחק קוד", onclick: async () => { await call("/api/admin/advc/codes/" + encodeURIComponent(x.code), { method: "DELETE" }); c.render(); } }, "🗑")))) : h("p", { class: "hint" }, "אין קודים. מכל רעיון: פרטים ← 🎟 קוד גישה."));
    }
    if (on("adv_exp_auto_sunset") && (X.c.sunset || []).length) sec("🌅 לא בשימוש 60 יום", h("div", { class: "avx-diff" }, X.c.sunset.map((x) => h("div", {}, `${x.name} (${x.since_days} יום)`))));
    if (on("adv_ops_change_windows")) {
      const rules = (X.c.windows || []).map((w) => ({ ...w }));
      const list = h("div", { style: "display:grid;gap:6px" });
      const paint = () => list.replaceChildren(...rules.map((w, i) => h("div", { class: "card fi" }, h("span", { class: "nm" }, `${w.days ? w.days.split("").map((x) => DAYS[+x]).join(",") : "כל יום"} · ${w.start}–${w.end}`),
        h("button", { class: "btn small danger", "aria-label": "מחק", onclick: () => { rules.splice(i, 1); paint(); } }, "🗑"))));
      paint();
      const st = h("input", { class: "field", type: "time", "aria-label": "משעה" }), en = h("input", { class: "field", type: "time", "aria-label": "עד שעה" });
      const dd = h("input", { class: "field", placeholder: "ימים 0-6 (ריק = כל יום)", inputmode: "numeric", "aria-label": "ימים", style: "width:170px" });
      sec("🕒 שעות בלי שינויים", h("p", { class: "hint", style: "margin:0 0 6px" }, `בשעות האלה אי אפשר לשנות תכונות קריטיות (⭐). המנהל הראשי (${X.c.main_admin}) תמיד יכול.`), list,
        h("div", { class: "row", style: "margin-top:6px" }, dd, st, en, h("button", { class: "btn small ghost", onclick: () => { if (st.value && en.value) { rules.push({ days: dd.value, start: st.value, end: en.value }); paint(); } } }, "➕")),
        h("button", { class: "btn small", style: "margin-top:6px", onclick: async () => { try { await call("/api/admin/advc/windows", { method: "PUT", body: { rules } }); await load(); toast("נשמר"); } catch (e) { toast(e.message); } } }, "💾 שמור"));
    }
    if (on("adv_ops_rate_by_feature") || on("adv_ops_perf_budget")) {
      const r = await call("/api/admin/advc/rates");
      const name = (k) => (c.S.byId && c.S.byId.get(k) && c.S.byId.get(k).name) || k;
      sec("🚦 תקרות ותקציבי זמן", h("div", { class: "avx-diff" },
        ...r.items.map((x) => h("div", {}, `🚦 ${name(x.key)}: ${x.per_min} לדקה` + (x.prefix ? ` (${x.prefix})` : " (בוט)"))),
        ...(r.perf || []).filter((p) => p.runs || p.budget).slice(0, 20).map((p) => h("div", { class: p.budget && p.p95 > p.budget ? "r" : "", style: "text-decoration:none" }, `⏱ ${p.name}: 95% עד ${p.p95}ms` + (p.budget ? ` / תקציב ${p.budget}ms` : "") + ` · ${p.runs} ריצות`))),
        !r.items.length && !(r.perf || []).length ? h("p", { class: "hint" }, "מכל רעיון: פרטים ← ⏱ תקרה ותקציב.") : null);
    }
    if (on("adv_dev_api_public")) {
      const r = await call("/api/admin/advc/keys");
      const nm = h("input", { class: "field", placeholder: "שם (למשל: אוטומציה)", "aria-label": "שם המפתח", style: "flex:1;min-width:140px" });
      const scopes = new Set(["read"]);
      const scEl = h("div", { class: "row" }, Object.entries(X.c.scopes).map(([k, l]) => { const b = h("button", { class: "avx-scene", "aria-pressed": String(scopes.has(k)), onclick: () => { scopes.has(k) ? scopes.delete(k) : scopes.add(k); b.setAttribute("aria-pressed", String(scopes.has(k))); } }, l); return b; }));
      sec("🔑 מפתחות API", h("p", { class: "hint", style: "margin:0 0 6px" }, "לסקריפטים ולשירותי אוטומציה: /api/ext/* עם הכותרת X-Api-Key. כל מפתח עם הרשאות משלו ו-60 בקשות לדקה."),
        h("div", { style: "display:grid;gap:6px" }, r.items.map((k) => h("div", { class: "card fi" }, h("span", { class: "nm" }, k.name + (k.active ? "" : " · בוטל"), h("div", { class: "hint" }, `${k.scopes} · ${k.uses} שימושים` + (k.last_used ? " · אחרון " + fmtT(k.last_used) : ""))),
          k.active ? h("button", { class: "btn small danger", "aria-label": "בטל מפתח", onclick: async () => { if (!confirm("לבטל את המפתח?")) return; await call("/api/admin/advc/keys/" + k.id, { method: "DELETE" }); c.render(); } }, "בטל") : null))),
        scEl, h("div", { class: "row", style: "margin-top:6px" }, nm, h("button", { class: "btn small", onclick: async () => { try { const x = await call("/api/admin/advc/keys", { method: "POST", body: { name: nm.value, scopes: [...scopes] } });
          sheet("🔑 המפתח החדש", h("div", {}, h("p", { class: "hint" }, "שמרו אותו עכשיו. הוא לא יוצג שוב:"), h("code", { dir: "ltr", style: "word-break:break-all;font-size:15px" }, x.key),
            on("adv_dev_cli") ? h("p", { class: "hint", dir: "ltr", style: "text-align:left;margin-top:10px" }, `HUB_URL=${location.origin} HUB_KEY=${x.key} python3 scripts/feat.py list`) : null)); c.render(); } catch (e) { toast(e.message); } } }, "צור מפתח")));
    }
    if (on("adv_dev_cli")) sec("⌨️ שורת פקודה", h("p", { class: "hint", style: "margin:0" }, "על השרת או מכל מחשב: scripts/feat.py (בלי חבילות נוספות)."),
      h("pre", { dir: "ltr", style: "text-align:left;font-size:12px;background:var(--surface);padding:10px;border-radius:10px;overflow:auto" }, "feat list ai\nfeat on smart_search\nfeat off smart_search\nfeat layout export app_home\nfeat snapshot save before-update"));
    if (on("adv_dev_git_sync")) {
      const r = await call("/api/admin/advc/git");
      sec("🗂 היסטוריה ב-git", h("p", { class: "hint", style: "margin:0 0 6px" }, `כל שינוי נשמר כקבצי JSON ב-${r.dir} ונעשה commit (עד 20 שניות אחרי השינוי).` + (r.remote ? " נדחף גם לריפו המרוחק." : " לדחיפה לריפו פרטי: הגדרת remote בפרטי התכונה.")),
        r.log.length ? h("div", { class: "avx-diff" }, r.log.slice(0, 12).map((g) => h("div", {}, h("span", { dir: "ltr" }, g.hash), ` · ${fmtT(g.ts)} · ${g.msg}` + (g.stat ? ` · ${g.stat}` : "")))) : h("p", { class: "hint" }, "עוד אין commits."),
        h("button", { class: "btn small", style: "margin-top:6px", onclick: async () => { try { const x = await call("/api/admin/advc/git", { method: "POST" }); toast(x.committed ? "✅ נשמר commit" : x.git === false ? x.note : "אין שינויים"); c.render(); } catch (e) { toast(e.message); } } }, "💾 שמור עכשיו"));
    }
    if (on("adv_dev_playground")) sec("🧪 מגרש משחקים", h("p", { class: "hint", style: "margin:0 0 6px" }, "הבוט, האפליקציה והמיני-אפליקציה זה לצד זה. משנים מתגים רק בתצוגה, בלי לשמור כלום."),
      h("a", { class: "btn small", href: "playground.html", target: "_blank", rel: "noopener" }, "🧪 פתח"));
    if (on("adv_dev_telemetry_export")) sec("📤 ייצוא סטטיסטיקה", h("p", { class: "hint", style: "margin:0 0 6px" }, "סיכומים בלבד, בלי מזהי משתמשים. גם דרך /api/ext/telemetry עם מפתח בהרשאת סטטיסטיקה."),
      h("div", { class: "row" },
        h("button", { class: "btn small", onclick: async () => { const d = await call("/api/admin/advc/telemetry"); const a = h("a", { href: URL.createObjectURL(new Blob([JSON.stringify(d, null, 2)], { type: "application/json" })), download: "telemetry.json" }); a.click(); } }, "⬇️ JSON"),
        h("button", { class: "btn small ghost", onclick: async () => { const d = await call("/api/admin/advc/telemetry"); const csv = "key,day,uses\n" + d.usage.map((u) => `${u.key},${u.day},${u.n}`).join("\n"); const a = h("a", { href: URL.createObjectURL(new Blob([csv], { type: "text/csv" })), download: "telemetry.csv" }); a.click(); } }, "⬇️ CSV")));
  }
  function graphEl(g, c) {
    const W = 360, H = Math.max(360, Math.min(720, 12 * g.nodes.length)), ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg"); svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("class", "avx-graph"); svg.style.height = Math.round(H * 1.0) + "px"; svg.setAttribute("role", "img"); svg.setAttribute("aria-label", "מפת תלויות");
    const N = g.nodes.map((n, i) => ({ ...n, x: W / 2 + Math.cos(i * 6.283 / g.nodes.length) * W * 0.35, y: H / 2 + Math.sin(i * 6.283 / g.nodes.length) * H * 0.35, dx: 0, dy: 0 }));
    const by = new Map(N.map((n) => [n.id, n]));
    const E = g.edges.filter((e) => by.has(e.from) && by.has(e.to));
    const k = Math.sqrt((W - 60) * (H - 40) / Math.max(1, N.length)) * 0.55;   // Fruchterman-Reingold (no library needed)
    let temp = W / 6;
    for (let it = 0; it < 300; it++) {
      for (const n of N) { n.dx = 0; n.dy = 0; }
      for (let i = 0; i < N.length; i++) for (let j = i + 1; j < N.length; j++) {
        const a = N[i], b = N[j], dx = a.x - b.x, dy = a.y - b.y, d = Math.max(0.5, Math.hypot(dx, dy));
        if (d > 2.5 * k) continue;                                     // only near ones push (keeps islands together)
        const f = k * k / d;
        a.dx += dx / d * f; a.dy += dy / d * f; b.dx -= dx / d * f; b.dy -= dy / d * f;
      }
      for (const e of E) { const a = by.get(e.from), b = by.get(e.to), dx = a.x - b.x, dy = a.y - b.y, d = Math.max(0.5, Math.hypot(dx, dy)), f = d * d / k;
        a.dx -= dx / d * f; a.dy -= dy / d * f; b.dx += dx / d * f; b.dy += dy / d * f; }
      for (const n of N) { n.dx += (W / 2 - 25 - n.x) * 0.06; n.dy += (H / 2 - n.y) * 0.06; }      // gravity: islands stay near the middle
      for (const n of N) { const l = Math.max(0.01, Math.hypot(n.dx, n.dy)); n.x += n.dx / l * Math.min(l, temp); n.y += n.dy / l * Math.min(l, temp);
        n.x = Math.min(W - 70, Math.max(16, n.x)); n.y = Math.min(H - 14, Math.max(14, n.y)); }
      temp *= 0.985;
    }
    for (const e of E) { const a = by.get(e.from), b = by.get(e.to), l = document.createElementNS(ns, "line");
      l.setAttribute("x1", a.x); l.setAttribute("y1", a.y); l.setAttribute("x2", b.x); l.setAttribute("y2", b.y);
      l.setAttribute("stroke", e.kind === "conflicts" ? "var(--bad,#d64545)" : "var(--line-2)"); l.setAttribute("stroke-width", "1.2"); if (e.kind === "conflicts") l.setAttribute("stroke-dasharray", "4 3"); svg.append(l); }
    for (const n of N) {
      const gg = document.createElementNS(ns, "g"), ci = document.createElementNS(ns, "circle"), t = document.createElementNS(ns, "text"), ti = document.createElementNS(ns, "title");
      ci.setAttribute("cx", n.x); ci.setAttribute("cy", n.y); ci.setAttribute("r", "7"); ci.setAttribute("fill", n.state === "cancelled" ? "var(--bad,#d64545)" : n.on ? "var(--ok,#2e9e6a)" : "var(--line-2)");
      ci.setAttribute("tabindex", "0"); ci.setAttribute("role", "button"); ci.setAttribute("aria-label", `${n.name}: ${n.on ? "פועל" : "כבוי"}`); ci.style.cursor = "pointer";
      t.setAttribute("x", n.x + 9); t.setAttribute("y", n.y + 3); t.setAttribute("direction", "ltr"); t.setAttribute("unicode-bidi", "plaintext"); t.textContent = n.name.slice(0, 14); ti.textContent = n.name + " · " + n.id;
      const act = async () => { const next = n.state === "on" ? "off" : "on"; if (!confirm(`${next === "on" ? "להפעיל" : "לכבות"} את "${n.name}"?`)) return; try { const r = await call("/api/admin/features/" + n.id, { method: "POST", body: { state: next, with_deps: true, force: true } }); await c.refresh(); c.undoToast(r.batch ? [r.batch] : [], "עודכן"); } catch (e) { toast(e.message); } };
      ci.addEventListener("click", act); ci.addEventListener("keydown", (ev) => { if (ev.key === "Enter") act(); });
      gg.append(ti, ci, t); svg.append(gg);
    }
    return g.nodes.length ? svg : h("p", { class: "hint" }, "אין תלויות בין רעיונות רשומים.");
  }
  async function restoreSnap(s, c) {
    try {
      const d = await call(`/api/admin/adv/snapshots/${s.id}/diff`);
      if (!d.count) return toast("אין הבדל מהמצב הנוכחי");
      const name = (k) => (c.S.byId && c.S.byId.get(k) && c.S.byId.get(k).name) || k;
      const close = sheet(`♻️ שחזור: ${s.name}`, h("div", { style: "display:grid;gap:8px" },
        h("p", { class: "hint", style: "margin:0" }, `ישתנו ${d.count} דברים. לפני השחזור נשמר צילום של המצב הנוכחי.`),
        h("div", { class: "avx-diff" }, d.states.slice(0, 40).map(([k, o, n]) => h("div", {}, h("span", { class: "r" }, c.ST[o] || o), " → ", h("span", { class: "a" }, c.ST[n] || n), " · " + name(k))),
          d.levels.slice(0, 10).map(([k, o, n]) => h("div", { class: "m" }, `שליטה: ${name(k)} ${o} → ${n}`)), d.layouts.map(([sf, o, n]) => h("div", { class: "m" }, `🧱 ${sf}: גרסה ${o} → ${n}`))),
        h("button", { class: "btn", onclick: async () => { try { const r = await call(`/api/admin/adv/snapshots/${s.id}/restore`, { method: "POST" }); close(); await c.refresh(); c.undoToast(r.batch ? [r.batch] : [], "♻️ שוחזר"); } catch (e) { toast(e.message); } } }, "♻️ שחזר בבת אחת")));
    } catch (e) { toast(e.message); }
  }

  window.AdvX = {
    ready: false,
    async init(c) { h = c.h; toast = c.toast; call = c.call; go = c.go; css(); await load(); this.ready = true; },
    on,
    hasTab() { return ["adv_state_snapshots", "adv_ops_one_click_rollback", "adv_banner_scenes", "adv_state_schedule", "adv_state_kill_switch", "adv_adapt_migrate_layout", "adv_dev_schema_validate",
      "adv_state_approval", "adv_state_expire", "adv_state_per_user", "adv_state_graph", "adv_state_cost_aware", "adv_state_webhooks", "adv_adapt_self_heal", "adv_adapt_whatsnew_gen", "adv_adapt_text_i18n",
      "adv_exp_funnels", "adv_exp_feedback_inline", "adv_exp_early_access_codes", "adv_exp_auto_sunset", "adv_ops_change_windows", "adv_ops_rate_by_feature", "adv_ops_perf_budget",
      "adv_dev_api_public", "adv_dev_cli", "adv_dev_git_sync", "adv_dev_playground", "adv_dev_telemetry_export",
      "adv_state_rollout", "adv_exp_ab_tests", "adv_exp_heatmap_taps", "adv_exp_session_replay_lite", "adv_ops_staging", "adv_ops_chaos_test", "adv_ops_canary_bot",
      "adv_dev_plugin_sdk", "adv_dev_generator"].some(on) || Object.values((X.k && X.k.on) || {}).some(Boolean); },
    locked,
    layouts(L) { return (on("adv_banner_widgets") || on("adv_banner_per_admin")) ? [...L, ["admin_banner", "🧑‍💼 באנר מנהל"]] : L; },
    cardTags, itemExtras, loadLayer, saveLayer, layerNote,
    pendingCount() { return on("adv_banner_pending_changes") ? X.pendLay.size : 0; },
    clearPending() { X.pendLay.clear(); },
    banner(el, c) { X.ctx = () => c; try { banner(el, c); } catch (e) { console.warn("adv banner", e); } },
    savePending, cardExtras, layoutBar, logTab, tab, palette,
  };
})();
