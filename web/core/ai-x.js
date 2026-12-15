/* Wave 8 A in the pages: the assistant's tools (chat), the 🧠 box on a title, help when a search found nothing, "for you" row.
   Uses the page's own helpers when they exist (h, api, toast, card, openItem). Every piece checks its switch on the server. */
(function () {
  "use strict";
  const on = (k) => !!(window.Features && Features.on(k));
  const el = (tag, attrs, ...kids) => {
    if (typeof h === "function") return h(tag, attrs, ...kids);
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) { if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else if (v != null && v !== false) e.setAttribute(k, v === true ? "" : v); }
    for (const c of kids.flat()) if (c != null && c !== false) e.append(c.nodeType ? c : document.createTextNode(c));
    return e;
  };
  const say = (m) => (typeof toast === "function" ? toast(m) : window.UX ? UX.toast(m) : alert(m));
  const BTN = "min-height:40px;padding:0 12px;border-radius:12px;border:1px solid var(--line-2,var(--line));background:var(--surface);color:var(--text);font:inherit;font-size:14px;cursor:pointer";
  const b = (label, fn, extra = "") => el("button", { type: "button", style: BTN + ";" + extra, onclick: async (e) => { try { await fn(e); } catch (err) { say(err.message || "משהו השתבש"); } } }, label);
  const box = (...kids) => el("div", { style: "display:grid;gap:8px;padding:12px;border:1px solid var(--line);border-radius:14px;background:var(--surface);margin:8px 0" }, ...kids);
  const txt = (t) => el("div", { style: "white-space:pre-wrap;line-height:1.6;font-size:15px;overflow-wrap:anywhere" }, t);

  /* ---------------- the chat tab (index.html) */
  async function chatTools(host, input) {
    if (!host) return;
    let me;
    try { me = await api("/api/ai/me"); } catch { return; }
    const O = me.on, P = me.prefs || {};
    const row = el("div", { style: "display:flex;gap:6px;flex-wrap:wrap;justify-content:center;margin:6px 0" });
    if (O.ai_clear_memory) row.append(b("🧹 שיחה חדשה", async () => { await api("/api/chat/reset", { method: "POST" }); say("🧹 העוזר שכח את השיחה"); if (typeof viewChat === "function") viewChat(); }));
    if (O.ai_chat_export) row.append(b("⬇️ ייצוא השיחה", async () => {
      const base = ((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "");
      const r = await fetch(base + "/api/ai/export", { headers: authHd() }); if (!r.ok) throw new Error("לא הצליח");
      const a = el("a", { href: URL.createObjectURL(await r.blob()), download: "chat.txt" }); document.body.append(a); a.click(); a.remove();
    }));
    if (O.ai_persona || O.ai_context_length || O.ai_safe_mode || O.weekly_digest || O.ai_user_weekly) row.append(b("⚙️ העוזר", () => settings(me)));
    if (O.voice_command && navigator.mediaDevices && window.MediaRecorder) row.append(mic(input));
    const kids = [row];
    if (O.ai_prompt_library) {
      const chips = el("div", { style: "display:flex;gap:6px;flex-wrap:wrap;justify-content:center" });
      const draw = () => chips.replaceChildren(...(me.prompts || []).map((p) => b("📝 " + p.name, () => { if (input) { input.value = p.text; input.focus(); } })),
        b("＋ שמירת פרומפט", async () => { const t = input && input.value.trim(); if (!t) return say("כתבו קודם את הטקסט בתיבה"); const n = prompt("שם לפרומפט"); if (!n) return;
          const r = await api("/api/ai/prompts", { method: "POST", body: { name: n, text: t } }); me.prompts = [...(me.prompts || []), { id: r.id, name: n, text: t }]; draw(); }));
      draw(); kids.push(chips);
    }
    if (me.tip) kids.push(el("p", { class: "hint", style: "text-align:center;margin:4px 0" }, "💡 " + me.tip));
    if (P.left_today !== undefined) kids.push(el("p", { class: "hint", style: "text-align:center;margin:0" }, `נשארו לך היום ${P.left_today} שאלות לעוזר`));
    if (O.ai_cost_estimate && input) {
      const est = el("p", { class: "hint", style: "text-align:center;margin:0" });
      let t; input.addEventListener("input", () => { clearTimeout(t); t = setTimeout(async () => {
        if (!input.value.trim()) return est.replaceChildren();
        try { const r = await api("/api/ai/estimate", { method: "POST", body: { q: input.value } }); est.textContent = r.paid ? `💲 עלות משוערת: ~$${r.usd} (${r.model})` : ""; } catch {}
      }, 600); });
      kids.push(est);
    }
    host.prepend(el("div", { id: "aixTools" }, ...kids));
  }
  function authHd() {
    const hd = {};
    try { if (window.Telegram && Telegram.WebApp && Telegram.WebApp.initData) hd["X-Init-Data"] = Telegram.WebApp.initData; else { const t = localStorage.getItem("hub_token"); if (t) hd.Authorization = "Bearer " + t; } } catch {}
    return hd;
  }
  function sheet(title, ...kids) {
    const scrim = el("div", { style: "position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:90" });
    const s = el("div", { role: "dialog", "aria-label": title, style: "position:fixed;inset-inline:0;bottom:0;z-index:91;max-height:85vh;overflow:auto;background:var(--bg);border-radius:18px 18px 0 0;padding:16px 16px calc(16px + env(safe-area-inset-bottom,0px));display:grid;gap:10px" },
      el("b", { style: "font-size:18px" }, title), ...kids, b("סגירה", () => close()));
    const close = () => { scrim.remove(); s.remove(); };
    scrim.onclick = close; document.body.append(scrim, s);
    return close;
  }
  function settings(me) {
    const P = me.prefs || {}, kids = [];
    if (P.personas) {
      const sel = el("select", { style: BTN, "aria-label": "סגנון" }, Object.entries(P.personas).map(([k, l]) => el("option", { value: k, selected: k === (P.persona || "") }, l)));
      sel.onchange = async () => { await api("/api/ai/prefs", { method: "POST", body: { persona: sel.value } }); say("נשמר"); };
      kids.push(el("label", { class: "hint" }, "🎭 סגנון התשובות"), sel);
    }
    if (P.ctx) {
      const r = el("input", { type: "range", min: "2", max: String(P.ctx_max || 40), value: String(P.ctx), "aria-label": "כמה הודעות לזכור" });
      const v = el("span", {}, String(P.ctx));
      r.oninput = () => { v.textContent = r.value; };
      r.onchange = async () => { await api("/api/ai/prefs", { method: "POST", body: { ctx: Number(r.value) } }); say("נשמר"); };
      kids.push(el("label", { class: "hint" }, "🧠 כמה הודעות העוזר זוכר: ", v), r);
    }
    if (P.safe !== undefined) kids.push(toggle("🛡 מצב בטוח (מתאים לילדים)", P.safe, (x) => api("/api/ai/prefs", { method: "POST", body: { safe: x } })));
    if (me.digest !== undefined) kids.push(toggle("🗞 סיכום שבועי של מה שנוסף", me.digest, (x) => api("/api/ai/optin", { method: "POST", body: { kind: "weekly_digest", on: x } })));
    if (me.myweek !== undefined) kids.push(toggle("📅 סיכום אישי של השבוע שלי", me.myweek, (x) => api("/api/ai/optin", { method: "POST", body: { kind: "ai_user_weekly", on: x } })));
    sheet("⚙️ העוזר", ...kids);
  }
  function toggle(label, val, save) {
    const cb = el("input", { type: "checkbox", checked: !!val, style: "width:22px;height:22px" });
    cb.onchange = async () => { try { await save(cb.checked); say("נשמר"); } catch (e) { cb.checked = !cb.checked; say(e.message); } };
    return el("label", { style: "display:flex;gap:10px;align-items:center;min-height:44px" }, cb, label);
  }
  function mic(input) {
    let rec = null, parts = [];
    const btn = b("🎙", async () => {
      if (rec) { rec.stop(); return; }
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      parts = []; rec = new MediaRecorder(stream);
      rec.ondataavailable = (e) => parts.push(e.data);
      rec.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop()); btn.textContent = "⏳"; const blob = new Blob(parts, { type: rec.mimeType || "audio/webm" }); rec = null;
        try {
          const data = await new Promise((res) => { const r = new FileReader(); r.onload = () => res(r.result); r.readAsDataURL(blob); });
          const r = await api("/api/ai/voice", { method: "POST", body: { data, mime: blob.type } });
          if (input) { input.value = r.text; input.focus(); if (typeof sendChat === "function" && r.text) sendChat(); }
        } catch (e) { say(e.message); } finally { btn.textContent = "🎙"; }
      };
      rec.start(); btn.textContent = "⏹ עצירה";
    });
    btn.setAttribute("aria-label", "הקלטה קולית");
    return btn;
  }

  /* ---------------- the title page (movies.html) */
  const KINDS = [["summary", "📖 תקציר"], ["spoiler_free", "🙈 בלי ספוילרים"], ["review", "👍👎 ביקורת קצרה"], ["short", "✨ במשפט אחד"],
    ["overview_he", "🌐 תקציר בעברית"], ["glossary", "📚 מונחים"], ["ending", "🔚 הסבר הסוף"]];
  function itemBox(it) {
    const host = el("div", { "aria-live": "polite", style: "padding:0 var(--s2,8px)" });
    api("/api/ai/title/" + it.id).then((x) => {
      const A = x.ai || {}, kids = [];
      if (x.tagline_ai) kids.push(el("p", { class: "note", style: "font-style:italic" }, "✨ " + x.tagline_ai));
      if (x.overview_he && x.overview_he !== it.overview) kids.push(txt(x.overview_he));
      if (x.summary) kids.push(txt("📖 " + x.summary));
      if ((x.moods || []).length) kids.push(el("div", { style: "display:flex;gap:6px;flex-wrap:wrap" }, x.moods.map((m) => el("span", { class: "fact" }, m))));
      const out = el("div", {});
      const btns = KINDS.filter(([k]) => A[k] && !(k === "glossary" && it.type !== "series") && !(k === "overview_he" && (x.overview_he || !it.overview || /[א-ת]/.test(it.overview.slice(0, 80)))))
        .map(([k, l]) => b(l, async (e) => {
          if (k === "ending" && !confirm("⚠️ זה מגלה את הסוף. להמשיך?")) return;
          const bt = e.currentTarget; bt.disabled = true; out.replaceChildren(el("p", { class: "hint" }, "🧠 חושב…"));
          try { const r = await api(`/api/ai/title/${it.id}/${k}`, { method: "POST" }); out.replaceChildren(box(el("b", {}, l), txt(r.text))); }
          catch (err) { out.replaceChildren(el("p", { class: "hint" }, err.message)); } finally { bt.disabled = false; }
        }));
      if (A.compare) btns.push(b("⚖️ השוואה", () => compare(it, out)));
      if (btns.length) kids.push(el("b", {}, "🧠 העוזר"), el("div", { style: "display:flex;gap:6px;flex-wrap:wrap" }, btns), out);
      if (kids.length) host.replaceChildren(box(...kids));
    }).catch(() => {});
    return host;
  }
  function compare(it, out) {
    const q = el("input", { class: "field", placeholder: "השוואה עם…", "aria-label": "כותר להשוואה", style: "min-height:44px" });
    const res = el("div", { style: "display:grid;gap:4px" });
    let t; q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(async () => {
      if (q.value.trim().length < 2) return res.replaceChildren();
      const r = await api("/api/movies/browse?limit=6&q=" + encodeURIComponent(q.value.trim())).catch(() => ({ items: [] }));
      res.replaceChildren(...r.items.filter((m) => m.id !== it.id).map((m) => b(`${m.title}${m.year ? " (" + m.year + ")" : ""}`, async () => {
        out.replaceChildren(el("p", { class: "hint" }, "🧠 משווה…"));
        try { const x = await api("/api/ai/compare", { method: "POST", body: { a: it.id, b: m.id } }); out.replaceChildren(box(el("b", {}, `⚖️ ${it.title} מול ${m.title}`), txt(x.text))); }
        catch (err) { out.replaceChildren(el("p", { class: "hint" }, err.message)); }
      }, "text-align:start")));
    }, 300); });
    out.replaceChildren(box(q, res)); q.focus();
  }

  /* ---------------- a search that found nothing (movies.html) */
  function searchHelp(q, cardFn, onPick) {
    const host = el("div");
    if (!q || !(on("smart_search_tmdb") || on("ai_search_fallback"))) return host;
    host.append(el("p", { class: "hint" }, "🧠 מחפש עוד…"));
    api("/api/ai/search-help?q=" + encodeURIComponent(q)).then((r) => {
      const items = [...((r.tmdb || {}).items || []), ...((r.ai || {}).items || [])];
      const names = [...((r.tmdb || {}).names || []), ...((r.ai || {}).names || [])].filter((v, i, a) => v && a.indexOf(v) === i).slice(0, 6);
      const kids = [];
      if (items.length) kids.push(el("b", {}, "🧠 אולי התכוונתם ל:"), el("div", { class: "grid" }, items.slice(0, 12).map((c) => (cardFn ? cardFn(c) : b(c.title, () => onPick && onPick(c.id))))));
      else if (names.length) kids.push(el("p", { class: "hint" }, "🧠 אולי זה נקרא: " + names.join(" · ") + " (לא בספרייה)"));
      host.replaceChildren(...kids);
    }).catch(() => host.replaceChildren());
    return host;
  }

  /* ---------------- 🎯 for you (movies.html home) + 🧠 free search */
  function homeRows(rowFn) {
    const host = el("div");
    if (on("personal_recs")) api("/api/ai/recs").then((r) => { if (r.items.length && rowFn) host.append(rowFn({ title: "🎯 בשבילך", items: r.items })); }).catch(() => {});
    if (on("ai_chat_search")) {
      const q = el("input", { class: "field", placeholder: "🧠 ספרו מה בא לכם: \"משהו מצחיק עם ג'ים קרי\"", "aria-label": "חיפוש במילים חופשיות", style: "min-height:44px" });
      const res = el("div");
      const go = async () => {
        if (q.value.trim().length < 3) return;
        res.replaceChildren(el("p", { class: "hint" }, "🧠 מחפש…"));
        try { const r = await api("/api/ai/find", { method: "POST", body: { q: q.value.trim() } });
          res.replaceChildren(r.items.length ? (rowFn ? rowFn({ title: "🧠 מצאתי", items: r.items }) : el("div")) : el("p", { class: "hint" }, "לא מצאתי משהו שמתאים בספרייה.")); }
        catch (e) { res.replaceChildren(el("p", { class: "hint" }, e.message)); }
      };
      q.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
      host.append(el("section", { class: "row", style: "padding:0 var(--s4,16px)" }, el("div", { style: "display:flex;gap:6px" }, q, b("חיפוש", go))), res);
    }
    if (on("ai_trivia")) host.append(el("div", { style: "padding:0 var(--s4,16px) 8px" }, b("🎲 חידון סרטים", trivia)));
    return host;
  }
  async function trivia() {
    const q = await api("/api/ai/trivia", { method: "POST" });
    const res = el("div");
    let close;
    const opts = q.options.map((o, i) => b(o, async () => {
      const r = await api("/api/ai/trivia/answer", { method: "POST", body: { id: q.id, choice: i } });
      res.replaceChildren(el("p", {}, (r.ok ? "🎉 נכון!" : "❌ התשובה: " + r.answer) + ` · ניקוד ${r.score}/${r.played}`),
        typeof openItem === "function" ? b("🎬 לכותר", () => { close(); openItem(r.movie_id); }) : null, b("🎲 עוד שאלה", () => { close(); trivia(); }));
    }, "text-align:start"));
    close = sheet("🎲 חידון", txt(q.question), ...opts, res);
  }

  /* ---------------- ai_playlist_cover (music.html): the 2x2 cover, fetched with the sign-in */
  function plCover(id, size = 44) {
    const img = el("img", { alt: "", width: String(size), height: String(size), style: `width:${size}px;height:${size}px;border-radius:8px;object-fit:cover;flex:none;background:var(--line)` });
    const base = ((window.APP_CONFIG && APP_CONFIG.API_BASE) || "").replace(/\/$/, "");
    fetch(base + `/api/music/playlists/${id}/cover.jpg`, { headers: authHd() }).then((r) => (r.ok ? r.blob() : null)).then((bl) => { if (bl) img.src = URL.createObjectURL(bl); }).catch(() => {});
    return img;
  }

  window.AIX = { chatTools, itemBox, searchHelp, homeRows, trivia, plCover };
})();
