/* Wave 7 B: the admin panel's "🛠 כלים" tab. Uses index.html's helpers (h, api, toast, uxConfirm, loadAdmin, state, fmt). */
(function () {
  "use strict";
  const SUB = [["dash", "📈 לוח"], ["todo", "📝 לטיפול"], ["users", "👤 משתמשים"], ["content", "🎞️ תוכן"], ["msgs", "📣 הודעות"], ["ops", "⚙️ משימות"],
    ["reports", "📊 דוחות"], ["aitab", "🧠 AI"], ["perf", "⚡ ביצועים"], ["security", "🔐 אבטחה"], ["system", "🛠 מערכת"], ["devtab", "🧪 פיתוח"]];
  const M = () => state.moreData || { on: {} };
  const mon = (k) => !!M().on[k];
  const fid = (id) => { const s = String(id); return mon("hide_user_ids") && s.length > 5 ? "…" + s.slice(-4) : s; };      // hide_user_ids (wave 8)
  const ago = (ts) => (window.UX && UX.ago ? UX.ago(ts) : new Date(ts * 1000).toLocaleString("he-IL"));
  const sec = (t, ...b) => h("div", {}, h("h3", { style: "margin:16px 0 6px" }, t), ...b);
  const card = (title, big, sub) => h("div", { class: "card" }, h("div", { class: "hint" }, title), h("div", { class: "big" }, big), h("div", { class: "hint" }, sub || ""));
  const empty = (t) => h("p", { class: "hint" }, t);
  const list = (items) => h("div", { style: "display:grid;gap:6px" }, items);
  const btn = (label, fn, ghost = true) => h("button", { class: "btn small" + (ghost ? " ghost" : ""), onclick: async (e) => { try { await fn(e); } catch (err) { toast(err.message || "משהו השתבש"); } } }, label);
  const input = (ph, val = "", extra = {}) => h("input", { class: "field", placeholder: ph, value: val, "aria-label": ph, ...extra });
  const area = (ph, val = "", rows = 3) => { const t = h("textarea", { class: "field", rows: String(rows), placeholder: ph, "aria-label": ph }); t.value = val; return t; };
  const LV = { ok: "🟢", warn: "🟡", bad: "🔴" };
  const ROLES = { "": "משתמש רגיל", editor: "עורך תוכן", sub_admin: "מנהל משנה" };

  function bars(series, key, label) {
    const max = Math.max(1, ...series.map((s) => s[key]));
    return h("div", { class: "card" }, h("div", { class: "hint" }, label),
      h("div", { style: "display:flex;align-items:flex-end;gap:2px;height:70px;margin-top:6px", role: "img", "aria-label": label },
        series.map((s) => h("div", { title: `${s.day}: ${fmt(s[key])}`, style: `flex:1;min-width:2px;border-radius:3px 3px 0 0;background:var(--primary);height:${Math.max(2, Math.round(s[key] / max * 100))}%;opacity:${s[key] ? 1 : 0.25}` }))));
  }

  function heat(grid) {
    const max = Math.max(1, ...grid.flat());
    const days = ["א", "ב", "ג", "ד", "ה", "ו", "ש"];
    return h("div", { class: "card", style: "overflow-x:auto" },
      h("div", { style: "display:grid;grid-template-columns:18px repeat(24,minmax(10px,1fr));gap:2px;min-width:300px;direction:ltr" },
        h("span"), ...Array.from({ length: 24 }, (_, i) => h("span", { class: "hint", style: "font-size:9px;text-align:center" }, i % 3 ? "" : String(i))),
        ...grid.flatMap((row, d) => [h("span", { class: "hint", style: "font-size:11px" }, days[d]),
          ...row.map((v, hr) => h("span", { title: `${days[d]} ${hr}:00 · ${v}`, style: `aspect-ratio:1;border-radius:3px;background:var(--primary);opacity:${v ? 0.15 + 0.85 * v / max : 0.05}` }))])));
  }

  /* ------------------------------------------------------------ 📈 dashboard */
  async function dash(d) {
    const top = [homeCards(), quickBar()];
    if (!d.on.live_dashboard) return h("div", {}, ...top, empty("לוח הבקרה כבוי (תכונות → live_dashboard)."));
    const x = d.dashboard;
    const out = [...top, h("div", { class: "cards" },
      card("פעילים היום", fmt(x.active[1]), `${fmt(x.active[7])} השבוע · ${fmt(x.active[30])} בחודש`), card("משתמשים", fmt(x.users), ""),
      card("משימות רצות", fmt(x.jobs), ""), card("שגיאות בשעה האחרונה", fmt(x.errors_hour), ""),
      card("עומס שרת", x.load == null ? "—" : String(x.load), x.memory_mb ? `${fmt(x.memory_mb)} MB זיכרון` : ""), card("מסד הנתונים", `${x.db_mb} MB`, ""))];
    out.push(sec("30 הימים האחרונים", list([bars(x.series, "titles", "🎬 כותרים שנשלחו"), bars(x.series, "plays", "🎵 השמעות"), bars(x.series, "ai", "🧠 קריאות AI")])));
    out.push(h("div", { class: "row", style: "margin-top:8px" }, btn("🔄 רענון", () => loadAdmin())));
    return h("div", {}, ...out);
  }

  /* ------------------------------------------------------------ 👤 users */
  async function users(d) {
    if (!d.on.users_panel) return empty("רשימת המשתמשים כבויה (users_panel).");
    const q = input("חיפוש לפי שם, @שם משתמש או מספר", state.usersQ || "");
    const openFirst = state.usersOpen; state.usersQ = ""; state.usersOpen = 0;     // from the command palette (wave 9)
    const box = h("div", { style: "display:grid;gap:6px;margin-top:8px" });
    const load = async () => {
      const r = await api("/api/admin/users?q=" + encodeURIComponent(q.value));
      box.replaceChildren(...(r.items.length ? r.items.map((u) => h("button", { class: "card", style: "text-align:start;cursor:pointer;font:inherit;color:inherit", onclick: () => openUser(u.id, box, load) },
        h("div", { class: "row between" }, h("b", {}, (u.note ? "📝 " : "") + u.name), h("span", { class: "hint" }, (u.blocked ? "⛔ חסום · " : "") + (u.inactive ? "🚫 חסם את הבוט · " : "") + (u.role ? ROLES[u.role] + " · " : "") + ago(u.last_seen))),
        h("div", { class: "hint" }, `${u.username ? "@" + u.username + " · " : ""}${fid(u.id)} · ${fmt(u.uses)} שימושים${(u.tags || []).length ? " · " + u.tags.map((x) => "#" + x).join(" ") : ""}`))) : [empty("לא נמצאו משתמשים.")]));
    };
    let t; q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(load, 300); });
    if (mon("admin_user_lookup")) q.placeholder = "🔎 שם, @שם, מספר" + (mon("admin_user_tags") ? " או #תגית" : "");
    await load();
    if (openFirst) openUser(openFirst, box, load);
    const extra = [];
    if (mon("saved_filters")) extra.push(filterChips("users", () => ({ q: q.value }), (p) => { q.value = p.q || ""; load(); }));
    if (mon("admin_user_tags") && (M().tags || []).length) extra.push(h("div", { class: "row", style: "margin-top:6px" }, M().tags.map((t) => btn(`#${t.tag} (${fmt(t.n)})`, () => { q.value = "#" + t.tag; load(); }))));
    const tail = [];
    if (mon("purge_blocked_users")) tail.push(sec("🚫 מי שחסם את הבוט", h("p", { class: "hint" }, `${fmt(M().inactive || 0)} משתמשים מסומנים כמי שחסמו את הבוט. הם לא נספרים בסטטיסטיקות ולא מקבלים הודעות לכולם, וחוזרים לבד כשהם כותבים שוב.`),
      btn("בדיקה עכשיו (שקט, בלי הודעה)", async () => { await api("/api/admin/purge/check", { method: "POST" }); toast("הבדיקה רצה ברקע. המספר יתעדכן בעוד כמה דקות."); })));
    if (mon("new_user_template")) {
      const T = M().template || {};
      const tg2 = input("תגיות (מופרדות בפסיק)", (T.tags || []).join(", ")), dl = input("הורדות ביום (ריק = רגיל)", T.downloads ?? "", { inputmode: "numeric" });
      const sg = input("שירים ביום (ריק = רגיל)", T.songs ?? "", { inputmode: "numeric" }), msg = area("הודעת פתיחה נוספת למשתמש חדש (ריק = בלי)", T.message || "", 2);
      tail.push(sec("🆕 תבנית למשתמש חדש", empty("מה שכל משתמש חדש מקבל אוטומטית בכניסה הראשונה."), tg2, dl, sg, msg, h("div", { class: "row", style: "margin-top:6px" },
        btn("שמירה", async () => { await api("/api/admin/new-user-template", { method: "POST", body: { data: { tags: tg2.value.split(",").map((x) => x.trim()).filter(Boolean), downloads: dl.value, songs: sg.value, message: msg.value } } }); toast("נשמר"); }, false))));
    }
    return h("div", {}, q, ...extra, box, ...tail);
  }

  function filterChips(scope, get, apply) {
    const row = h("div", { class: "row", style: "margin-top:6px" });
    const draw = () => {
      const items = ((M().filters || {})[scope]) || [];
      row.replaceChildren(...items.map((f) => h("span", { class: "row", style: "gap:2px" }, btn("⭐ " + f.name, () => apply(f.params)),
        btn("✕", async () => { await api(`/api/admin/filters/${f.id}/delete`, { method: "POST" }); M().filters[scope] = items.filter((x) => x.id !== f.id); draw(); }))),
        btn("＋ שמירת הסינון", async () => { const n = prompt("שם לסינון"); if (!n) return; const p = get();
          const r = await api("/api/admin/filters", { method: "POST", body: { scope, name: n, params: p } });
          (M().filters = M().filters || {})[scope] = [...items, { id: r.id, name: n, params: p }]; draw(); }));
    };
    draw();
    return row;
  }

  async function openUser(uid, box, back) {
    const u = await api("/api/admin/users/" + uid), d = state.toolsData;
    const parts = [h("div", { class: "row between" }, h("h3", { style: "margin:0" }, u.name), btn("→ חזרה", back)),
      h("div", { class: "hint" }, `${u.username ? "@" + u.username + " · " : ""}${fid(u.id)} · הצטרף ${ago(u.first_seen)} · נראה ${ago(u.last_seen)}`),
      h("div", { class: "cards", style: "margin-top:8px" }, card("כותרים", fmt(u.titles), ""), card("השמעות", fmt(u.plays), ""), card("הורדות שירים", fmt(u.song_downloads), ""),
        card("הודעות לעוזר", fmt(u.chats), `$${u.ai_cost}`))];
    if (u.invited) parts.push(h("p", { class: "hint" }, `הביא ${fmt(u.invited)} חברים`));
    if (d.on.user_block) parts.push(sec(u.blocked ? "⛔ חסום" : "חסימה", h("div", { class: "row" },
      btn(u.blocked ? "✅ לבטל חסימה" : "⛔ לחסום", async () => {
        if (!u.blocked && !(await uxConfirm(`לחסום את ${u.name}? הוא לא יוכל להשתמש בבוט ובאפליקציה.`, "חסימה"))) return;
        await api(`/api/admin/users/${uid}/block`, { method: "POST", body: { on: !u.blocked } }); toast("נשמר"); openUser(uid, box, back);
      }))));
    if (d.on.roles && d.owner) {
      const sel = h("select", { class: "field", "aria-label": "תפקיד" }, Object.entries(ROLES).map(([k, v]) => h("option", { value: k, selected: k === (u.role || "") }, v)));
      sel.onchange = async () => { try { await api(`/api/admin/users/${uid}/role`, { method: "POST", body: { value: sel.value } }); toast("התפקיד עודכן"); } catch (e) { toast(e.message); } };
      parts.push(sec("👔 תפקיד", sel, empty("עורך תוכן: רק כלי התוכן. מנהל משנה: כמו מנהל, בלי פעולות של הבעלים.")));
    }
    if (d.on.personal_quota) {
      const dl = input("הורדות ביום (ריק = רגיל, 0 = בלי הגבלה)", u.quota.downloads ?? "", { inputmode: "numeric" });
      const sg = input("שירים ביום (ריק = רגיל, 0 = בלי הגבלה)", u.quota.songs ?? "", { inputmode: "numeric" });
      const num = (el) => (el.value.trim() === "" ? null : Number(el.value));
      parts.push(sec("📦 מכסה אישית", dl, sg, h("div", { class: "row", style: "margin-top:6px" },
        btn("שמירה", async () => { await api(`/api/admin/users/${uid}/quota`, { method: "POST", body: { downloads: num(dl), songs: num(sg) } }); toast("נשמר"); }, false))));
    }
    if (d.on.per_feature_permission) {
      const feats = (window.Features && Features.manifest && Features.manifest.features) || [];
      const keys = [...new Set([...Object.keys(u.perms), ...(Array.isArray(feats) ? feats.map((f) => f.key || f) : Object.keys(feats))])].filter(Boolean).sort();
      const k = h("input", { class: "field", list: "ax-feat", placeholder: "מפתח התכונה (למשל music)", "aria-label": "מפתח התכונה", dir: "ltr" });
      const dl = h("datalist", { id: "ax-feat" }, keys.map((x) => h("option", { value: x })));
      const set = (allow) => async () => { await api(`/api/admin/users/${uid}/perm`, { method: "POST", body: { feature: k.value.trim(), allow } }); toast("נשמר"); openUser(uid, box, back); };
      parts.push(sec("🧩 הרשאות לתכונה",
        Object.keys(u.perms).length ? list(Object.entries(u.perms).map(([f, a]) => h("div", { class: "row between" }, h("span", { dir: "ltr" }, f), h("span", {}, a ? "✅ מותר" : "🚫 חסום"),
          btn("ביטול", async () => { await api(`/api/admin/users/${uid}/perm`, { method: "POST", body: { feature: f, allow: null } }); openUser(uid, box, back); })))) : empty("אין חריגות — הוא רואה את מה שכולם רואים."),
        k, dl, h("div", { class: "row", style: "margin-top:6px" }, btn("✅ לאפשר לו", set(true), false), btn("🚫 לחסום לו", set(false)))));
    }
    if (u.tags && mon("admin_user_tags")) {
      const ti = input("תגיות (מופרדות בפסיק), למשל VIP, בודקים", u.tags.join(", "));
      parts.push(sec("🏷️ תגיות", ti, h("div", { class: "row", style: "margin-top:6px" }, btn("שמירה", async () => {
        const r = await api(`/api/admin/users/${uid}/tags`, { method: "POST", body: { tags: ti.value.split(",").map((x) => x.trim()).filter(Boolean) } }); ti.value = r.tags.join(", "); toast("נשמר");
      }, false))));
    }
    if (u.history) {
      const H = u.history, li = (arr, f) => arr && arr.length ? list(arr.map(f)) : empty("אין.");
      parts.push(sec("🕓 היסטוריה", H.source ? h("p", { class: "hint" }, "הגיע מ: " + H.source) : null,
        h("details", { class: "card" }, h("summary", { style: "cursor:pointer;font-weight:700" }, "🎬 כותרים אחרונים"), li(H.titles, (t) => h("div", { class: "hint" }, `${ago(t.ts)} · ${t.title}${t.season ? ` ע${t.season}פ${t.episode}` : ""}`))),
        h("details", { class: "card" }, h("summary", { style: "cursor:pointer;font-weight:700" }, "🎵 שירים אחרונים"), li(H.songs, (t) => h("div", { class: "hint" }, `${ago(t.ts)} · ${t.title} · ${t.artist || ""}`))),
        h("details", { class: "card" }, h("summary", { style: "cursor:pointer;font-weight:700" }, "🔎 חיפושים"), li(H.searches, (t) => h("div", { class: "hint" }, `${ago(t.ts)} · ${t.q} (${t.n})`))),
        H.requests ? h("details", { class: "card" }, h("summary", { style: "cursor:pointer;font-weight:700" }, "🙋 בקשות"), li(H.requests, (t) => h("div", { class: "hint" }, `${ago(t.ts)} · ${t.query} · ${t.status}`))) : null));
    }
    if (mon("view_as_user")) parts.push(h("div", { class: "row", style: "margin-top:8px" },
      h("a", { class: "btn small ghost", href: `movies.html?view_as=${uid}`, target: "_blank" }, "👁 לראות את הסרטים כמוהו"),
      h("a", { class: "btn small ghost", href: `music.html?view_as=${uid}`, target: "_blank" }, "👁 המוזיקה כמוהו")));
    const note = area("הערה פנימית (רק מנהלים רואים)", u.note || "", 2);
    parts.push(sec("📝 הערה", note, h("div", { class: "row", style: "margin-top:6px" }, btn("שמירה", async () => { await api(`/api/admin/users/${uid}/note`, { method: "POST", body: { value: note.value } }); toast("נשמר"); }, false))));
    if (u.sessions) parts.push(sec("📱 מכשירים מחוברים", u.sessions.length ? list(u.sessions.map(sessionRow(() => openUser(uid, box, back)))) : empty("אין חיבורים מהאפליקציה.")));
    box.replaceChildren(...parts);
    box.scrollIntoView({ block: "start", behavior: "smooth" });
  }

  const sessionRow = (reload) => (s) => h("div", { class: "card" }, h("div", { class: "row between" },
    h("span", {}, (s.revoked ? "🚫 " : "📱 ") + (s.ua || "מכשיר").slice(0, 60)), s.revoked ? h("span", { class: "hint" }, "נותק") :
      btn("ניתוק", async () => { await api(`/api/admin/sessions/${encodeURIComponent(s.tid)}/revoke`, { method: "POST" }); toast("המכשיר נותק"); reload(); })),
    h("div", { class: "hint" }, `${s.name || s.user_id || ""} · נראה ${ago(s.last)} · מאז ${ago(s.first || s.last)}`));

  /* ------------------------------------------------------------ 🎞️ content */
  async function content(d) {
    const out = [];
    if (d.on.catalog_editor) {
      const q = input("חיפוש כותר לעריכה");
      const box = h("div", { style: "display:grid;gap:6px;margin-top:6px" });
      const sel = new Set(), bulkOn = mon("bulk_edit");
      const bar = h("div", { class: "card", style: "display:none;position:sticky;top:0;z-index:5;margin-top:6px" });
      const drawBar = async () => {
        bar.style.display = sel.size ? "" : "none";
        if (!sel.size) return;
        if (!state.genres) state.genres = (await api("/api/admin/genres")).items;
        const g = h("select", { class: "field", "aria-label": "ז'אנר" }, state.genres.map((x) => h("option", { value: x.id }, x.name)));
        const run = (action, value) => async () => { const r = await api("/api/admin/movies/bulk", { method: "POST", body: { ids: [...sel], action, value } }); toast(`שונו ${fmt(r.changed)}`); sel.clear(); load(); };
        bar.replaceChildren(h("b", {}, `נבחרו ${fmt(sel.size)}`), h("div", { class: "row", style: "margin-top:4px" }, btn("🙈 הסתרה", run("hide")), btn("👁 החזרה", run("unhide")),
          btn("🎬 סרט", run("type", "movie")), btn("📺 סדרה", run("type", "series")), btn("ניקוי בחירה", () => { sel.clear(); load(); })),
          h("div", { class: "row", style: "margin-top:4px" }, g, btn("＋ ז'אנר", () => run("genre_add", g.value)()), btn("− ז'אנר", () => run("genre_del", g.value)())));
      };
      const load = async () => {
        const r = await api("/api/admin/catalog?q=" + encodeURIComponent(q.value));
        box.replaceChildren(...(r.items.length ? r.items.map((m) => h("div", { class: "card row between" },
          bulkOn ? h("input", { type: "checkbox", checked: sel.has(m.id), "aria-label": "בחירה", style: "width:22px;height:22px", onchange: (e) => { e.target.checked ? sel.add(m.id) : sel.delete(m.id); drawBar(); } }) : null,
          h("a", { href: `movies.html#m=${m.id}`, target: "_blank", style: "color:inherit;flex:1" }, `${m.hidden ? "🙈 " : ""}${m.title}${m.year ? " (" + m.year + ")" : ""}`),
          btn(m.hidden ? "להחזיר" : "להסתיר", async () => { await api(`/api/admin/catalog/${m.id}/hide`, { method: "POST", body: { on: !m.hidden } }); toast("נשמר"); load(); }))) : [empty("לא נמצא.")]));
        drawBar();
      };
      let t; q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(load, 300); });
      load();
      out.push(sec("✏️ עריכת הקטלוג", empty("לחיצה על כותר פותחת אותו לעריכה מלאה (כפתור העריכה בדף הסרט)." + (bulkOn ? " סימון כמה כותרים פותח עריכה מרובה." : "")), q,
        mon("saved_filters") ? filterChips("catalog", () => ({ q: q.value }), (p) => { q.value = p.q || ""; load(); }) : null, bar, box));
    }
    if (mon("bulk_find_replace")) {
      const f = input("לחפש בשמות"), rp = input("להחליף ב (ריק = למחוק)"), rx = h("input", { type: "checkbox", "aria-label": "ביטוי רגולרי" }), res = h("div", {});
      const go = (apply) => async () => {
        if (apply && !(await uxConfirm(`להחליף ב-${res.dataset.n || "?"} כותרים? אפשר לבטל כל שינוי מהיסטוריית העריכות.`, "החלפה"))) return;
        const r = await api("/api/admin/movies/replace", { method: "POST", body: { find: f.value, replace: rp.value, regex: rx.checked, apply } });
        res.dataset.n = r.count;
        res.replaceChildren(h("p", { class: "hint" }, apply ? `✅ הוחלפו ${fmt(r.count)}` : `${fmt(r.count)} כותרים ישתנו. דוגמאות:`),
          ...(apply ? [] : r.samples.map((x) => h("div", { class: "hint" }, `${x.old} ← `, h("b", {}, x.new)))), !apply && r.count ? btn(`החלפה ב-${fmt(r.count)}`, go(true), false) : null);
      };
      out.push(sec("🔁 חיפוש והחלפה בשמות", f, rp, h("label", { class: "row hint" }, rx, "ביטוי רגולרי"), h("div", { class: "row", style: "margin-top:6px" }, btn("תצוגה מקדימה", go(false), false)), res));
    }
    if (d.on.review_lists) {
      const seenOn = mon("review_mark_seen");
      const r = await api(seenOn ? "/api/admin/review/unseen" : "/api/admin/review");
      const grp = (kind, title, arr) => h("details", { class: "card" }, h("summary", { style: "cursor:pointer;font-weight:700" }, `${title} (${fmt(arr.length)})`),
        arr.length ? list(arr.map((m) => { const el = h("div", { class: "row between" }, h("a", { href: `movies.html#m=${m.id}`, target: "_blank", style: "color:inherit;flex:1" }, `${m.title}${m.year ? " (" + m.year + ")" : ""}`),
          seenOn ? btn("✓ ראיתי", async () => { await api("/api/admin/todo/done", { method: "POST", body: { kind, ref: String(m.id) } }); el.remove(); }) : null); return el; })) : empty("ריק 🎉"));
      out.push(sec("🔎 לבדיקה", list([grp("no_poster", "🖼️ בלי פוסטר", r.no_poster), grp("guessed", "❓ לא זוהו בוודאות", r.guessed), grp("suspicious", "⚠️ שמות חשודים", r.suspicious)])));
    }
    if (d.on.music_library_panel) {
      const q = input("חיפוש שיר או אמן");
      const st = h("select", { class: "field", "aria-label": "מצב" }, [["", "הכל"], ["ready", "מוכנים"], ["failed", "נכשלו"], ["pending", "ממתינים"]].map(([v, l]) => h("option", { value: v }, l)));
      const box = h("div", { style: "display:grid;gap:6px;margin-top:6px" });
      const load = async () => {
        const r = await api(`/api/admin/songs?q=${encodeURIComponent(q.value)}&status=${st.value}`);
        box.replaceChildren(...(r.items.length ? r.items.map((s) => h("div", { class: "card" }, h("div", { class: "row between" },
          h("span", {}, `${s.status === "failed" ? "❌ " : s.status === "ready" ? "" : "⏳ "}${s.title}${s.artist ? " · " + s.artist : ""}`),
          btn("🗑️", async () => { if (!(await uxConfirm(`למחוק את "${s.title}" מהספרייה?`, "מחיקה"))) return; await api(`/api/admin/songs/${s.id}/delete`, { method: "POST" }); toast("נמחק"); load(); })),
          h("div", { class: "hint" }, `${fmt(s.plays)} השמעות${s.size ? " · " + (s.size / 2 ** 20).toFixed(1) + " MB" : ""}${s.error ? " · " + s.error : ""}`))) : [empty("אין שירים.")]));
      };
      let t; q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(load, 300); }); st.onchange = load;
      load();
      out.push(sec("🎵 ספריית המוזיקה", q, st, box));
    }
    if (d.on.stores_panel && d.stores) {
      const s = d.stores, row = (k, l) => s[k] ? card(l, `${fmt(s[k].files)} קבצים`, `${s[k].gb} GB · ${s[k].title || s[k].id}`) : card(l, "—", "לא הוגדר");
      out.push(sec("🗄️ ערוצי האחסון", h("div", { class: "cards" }, row("movies", "🎬 סרטים"), row("music", "🎵 מוזיקה")),
        Object.keys(s.health || {}).length ? h("pre", { class: "hint", style: "white-space:pre-wrap;font-size:12px" }, JSON.stringify(s.health, null, 1)) : null));
    }
    return out.length ? h("div", {}, ...out) : empty("כל כלי התוכן כבויים.");
  }

  /* ------------------------------------------------------------ 📣 messages */
  async function msgs(d) {
    const out = [];
    if (d.on.broadcast) {
      const txt = area("ההודעה לכולם (אפשר HTML של טלגרם)", "", 4);
      const opts = [["all", "כל המשתמשים"], ["admins", "רק מנהלים (בדיקה)"]];
      if (mon("targeted_broadcast")) {
        for (const [k, v] of Object.entries(M().targets || {})) if (k !== "all" && k !== "admins") opts.push([k, v]);
        for (const t of M().tags || []) opts.push(["tag:" + t.tag, `🏷️ #${t.tag} (${fmt(t.n)})`]);
        opts.push(["user", "👤 משתמש אחד (לפי מספר)"]);
      }
      const tgt = h("select", { class: "field", "aria-label": "למי" }, opts.map(([v, l]) => h("option", { value: v }, l)));
      const one = input("מספר המשתמש", "", { inputmode: "numeric", style: "display:none" });
      tgt.onchange = () => { one.style.display = tgt.value === "user" ? "" : "none"; };
      const target = () => (tgt.value === "user" ? one.value.trim() : tgt.value);
      const when = mon("scheduled_broadcast") ? h("input", { class: "field", type: "datetime-local", "aria-label": "מתי לשלוח (ריק = עכשיו)" }) : null;
      const tpls = d.on.broadcast_templates && d.templates && d.templates.length ? h("select", { class: "field", "aria-label": "תבנית", onchange: (e) => { const t = d.templates.find((x) => String(x.id) === e.target.value); if (t) txt.value = t.text; } },
        h("option", { value: "" }, "📋 מתבנית…"), d.templates.map((t) => h("option", { value: t.id }, t.name))) : null;
      const create = async (send) => api("/api/admin/broadcast", { method: "POST", body: { text: txt.value, target: target(), send } });
      out.push(sec("📣 הודעה לכולם", tpls, txt, tgt, one, when ? h("label", { class: "hint" }, "🕒 תזמון (ריק = עכשיו)", when) : null, h("div", { class: "row", style: "margin-top:6px" },
        btn(when ? "שליחה / תזמון" : "שליחה", async () => {
          if (!txt.value.trim()) return toast("כתוב הודעה");
          const at = when && when.value ? new Date(when.value).getTime() / 1000 : 0;
          if (!(await uxConfirm(at ? `לתזמן ל-${new Date(at * 1000).toLocaleString("he-IL")}?` : `לשלוח ל"${tgt.selectedOptions[0].textContent}"?`, at ? "תזמון" : "שליחה"))) return;
          if (at) { const r = await create(false); await api(`/api/admin/broadcast/${r.id}/schedule`, { method: "POST", body: { at } }); toast("🕒 תוזמן"); txt.value = ""; loadAdmin(); return; }
          const r = await create(true); toast("השליחה התחילה"); txt.value = ""; watch(r.id);
        }, false),
        mon("broadcast_preview") ? btn("👁 שלח לי לבדיקה", async () => { await api("/api/admin/broadcast/preview", { method: "POST", body: { text: txt.value } }); toast("נשלח אליך בטלגרם"); }) : null,
        mon("broadcast_drafts") ? btn("📝 שמירה כטיוטה", async () => { if (!txt.value.trim()) return toast("כתוב הודעה"); await create(false); toast("נשמר כטיוטה"); loadAdmin(); }) : null,
        d.on.broadcast_templates ? btn("💾 לשמור כתבנית", async () => { const n = prompt("שם התבנית"); if (!n) return; await api("/api/admin/templates", { method: "POST", body: { name: n, text: txt.value } }); toast("נשמר"); loadAdmin(); }) : null),
        d.broadcasts && d.broadcasts.length ? list(d.broadcasts.filter((b) => !["draft", "scheduled"].includes(b.status)).slice(0, 10).map(bcRow)) : null));
      const drafts = M().drafts || [];
      if ((mon("broadcast_drafts") || mon("scheduled_broadcast")) && drafts.length) out.push(sec("📝 טיוטות ומתוזמנות", list(drafts.map((b) => {
        const ta = area("", b.text, 3);
        return h("div", { class: "card" }, h("div", { class: "hint" }, `${b.status === "scheduled" ? "🕒 יישלח " + new Date(b.at * 1000).toLocaleString("he-IL") : "📝 טיוטה"} · ${M().targets && M().targets[b.target] || b.target}`), ta,
          h("div", { class: "row", style: "margin-top:4px" },
            btn("שמירה", async () => { await api(`/api/admin/broadcast/${b.id}/edit`, { method: "POST", body: { text: ta.value, target: b.target } }); toast("נשמר"); }),
            btn("📤 שליחה עכשיו", async () => { if (!(await uxConfirm("לשלוח עכשיו?", "שליחה"))) return; await api(`/api/admin/broadcast/${b.id}/send`, { method: "POST" }); toast("השליחה התחילה"); watch(b.id); }, false),
            btn("🗑️", async () => { await api(`/api/admin/broadcast/${b.id}/delete`, { method: "POST" }); loadAdmin(); })));
      }))));
    }
    if (d.on.broadcast_templates && d.templates && d.templates.length) out.push(sec("📋 תבניות", list(d.templates.map((t) => h("div", { class: "card row between" },
      h("span", {}, t.name), btn("🗑️", async () => { await api(`/api/admin/templates/${t.id}/delete`, { method: "POST" }); loadAdmin(); }))))));
    if (d.on.announcement_banner) {
      const b = d.banner || {}, t = area("שורת הודעה שמופיעה למעלה בכל הדפים", b.text || "", 2), hrs = input("לכמה שעות (ריק = עד שאמחק)", "", { inputmode: "decimal" });
      out.push(sec("📢 באנר הודעה", b.text ? empty(`עכשיו מוצג${b.until ? " עד " + new Date(b.until * 1000).toLocaleString("he-IL") : ""}`) : null, t, hrs,
        h("div", { class: "row", style: "margin-top:6px" }, btn("פרסום", async () => { await api("/api/admin/banner", { method: "POST", body: { text: t.value, hours: Number(hrs.value) || 0 } }); toast("פורסם"); loadAdmin(); }, false),
          b.text ? btn("הסרה", async () => { await api("/api/admin/banner", { method: "POST", body: { text: "" } }); toast("הוסר"); loadAdmin(); }) : null)));
    }
    if (d.on.branding) {
      const b = d.branding || {}, n = input("שם שמוצג בברכה", b.name || ""), c = h("input", { class: "field", type: "color", value: b.color || "#5b8cff", "aria-label": "הצבע הראשי", style: "min-height:48px;padding:4px" });
      const w = area("ברכת פתיחה ב-/start (ריק = הרגילה)", b.welcome || "", 3);
      out.push(sec("🎨 מיתוג", n, c, w, h("div", { class: "row", style: "margin-top:6px" },
        btn("שמירה", async () => { await api("/api/admin/branding", { method: "POST", body: { name: n.value, color: c.value, welcome: w.value } }); toast("נשמר · הצבע יתעדכן בכל הדפים"); }, false),
        btn("בלי צבע מותג", async () => { await api("/api/admin/branding", { method: "POST", body: { name: n.value, color: "", welcome: w.value } }); toast("נשמר"); }))));
    }
    if (mon("release_notes_admin")) {
      const t = area("מה חדש (כל שורה = נקודה). מוצג פעם אחת לכל משתמש בפתיחת האפליקציה.", "", 4), v = input("גרסה (ריק = הנוכחית)");
      out.push(sec("✨ \"מה חדש\" למשתמשים", t, v, h("div", { class: "row", style: "margin-top:6px" }, btn("פרסום", async () => { await api("/api/admin/notes", { method: "POST", body: { text: t.value, version: v.value } }); toast("פורסם"); loadAdmin(); }, false)),
        (M().notes || []).length ? list(M().notes.map((n) => h("div", { class: "card" }, h("div", { class: "row between" }, h("b", {}, n.version), h("span", { class: "hint" }, ago(n.ts)),
          btn("🗑️", async () => { await api(`/api/admin/notes/${n.id}/delete`, { method: "POST" }); loadAdmin(); })), h("div", { class: "hint", style: "white-space:pre-wrap" }, n.text)))) : null));
    }
    if (d.on.edit_all_texts && d.texts) out.push(sec("✍️ טקסטים של הבוט", empty("ריק = הנוסח הרגיל. אפשר {name} איפה שמופיע בנוסח הרגיל."),
      list(d.texts.map((t) => { const a = area(t.default, t.text, 2);
        return h("div", { class: "card" }, h("div", { class: "hint", dir: "ltr" }, t.key), a, h("div", { class: "row", style: "margin-top:4px" },
          btn("שמירה", async () => { await api("/api/admin/texts", { method: "POST", body: { key: t.key, text: a.value } }); toast("נשמר"); }, false))); }))));
    if (d.on.admin_notify_prefs && d.notify) out.push(sec("🔔 אילו התראות לקבל בטלגרם", list(Object.entries(d.notify).map(([k, v]) => {
      const cb = h("input", { type: "checkbox", checked: v.on, "aria-label": v.label, style: "width:22px;height:22px" });
      cb.onchange = async () => { const off = Object.entries(d.notify).filter(([kk, vv]) => (kk === k ? !cb.checked : !vv.on)).map(([kk]) => kk); d.notify[k].on = cb.checked;
        try { await api("/api/admin/notify-prefs", { method: "POST", body: { off } }); toast("נשמר"); } catch (e) { toast(e.message); } };
      return h("label", { class: "card row", style: "cursor:pointer" }, cb, h("span", {}, v.label));
    }))));
    return out.length ? h("div", {}, ...out) : empty("כל כלי ההודעות כבויים.");
  }

  const bcRow = (b) => h("div", { class: "card", id: "bc" + b.id }, h("div", { class: "row between" }, h("span", { style: "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1" }, b.text.slice(0, 80)),
    h("span", { class: "hint" }, { draft: "📝 טיוטה", running: "⏳ נשלח…", done: "✅ נשלח", scheduled: "🕒 מתוזמן" }[b.status] || b.status)),
    h("div", { class: "hint" }, `${ago(b.created || b.ts || 0)} · נשלח ${fmt(b.sent)} · נכשל ${fmt(b.failed)} · חסמו ${fmt(b.blocked)}${b.total ? " מתוך " + fmt(b.total) : ""}`));

  function watch(id) {
    let n = 0;
    const tick = async () => {
      if (++n > 120) return;
      try { const b = await api("/api/admin/broadcast/" + id); const el = document.getElementById("bc" + id); if (el) el.replaceWith(bcRow(b)); if (b.status === "running" || b.status === "draft") setTimeout(tick, mon("broadcast_progress") ? 2000 : 4000); else toast(`✅ נשלח ל-${fmt(b.sent)}`); } catch {}
    };
    setTimeout(() => { loadAdmin(); setTimeout(tick, 800); }, 300);
  }

  /* ------------------------------------------------------------ 📊 reports */
  async function reports(d) {
    let r = {};
    const more = await insights();
    try { r = await api("/api/admin/reports"); } catch (e) { if (!more.length) return empty(e.message); }
    const out = [...more];
    if (d.on.ai_costs_panel || d.on.monthly_ai_budget) {
      const a = d.ai;
      out.push(sec("🧠 עלויות AI", h("div", { class: "cards" }, card("החודש", "$" + (a.month_cost || 0).toFixed(2), a.budget ? `מתוך $${a.budget}` : "בלי תקציב"),
        card("מצב", a.over ? "⛔ מעל התקציב" : "✅ תקין", a.over ? "רק ספקים חינמיים עובדים" : "")),
        d.on.monthly_ai_budget ? (() => { const b = input("תקציב חודשי בדולרים (0 = בלי)", a.budget || "", { inputmode: "decimal" });
          return h("div", { class: "row", style: "margin-top:6px" }, b, btn("שמירה", async () => { const x = await api("/api/admin/ai-budget", { method: "POST", body: { usd: Number(b.value) || 0 } }); toast(x.over ? "נשמר — כבר עברת אותו" : "נשמר"); loadAdmin(); }, false)); })() : null,
        a.by_user && a.by_user.length ? list(a.by_user.map((u) => h("div", { class: "row between" }, h("span", {}, u.name), h("b", {}, `$${(u.cost || 0).toFixed(3)} · ${fmt(u.msgs)}`)))) : null));
    }
    if (r.heatmap) out.push(sec("🕒 מתי משתמשים (30 יום)", heat(r.heatmap)));
    if (r.top_users) out.push(sec("🏅 הכי פעילים השבוע", r.top_users.length ? list(r.top_users.map((u, i) => h("div", { class: "row between" }, h("span", {}, `${i + 1}. ${u.name}`), h("b", {}, fmt(u.actions))))) : empty("עוד אין.")));
    if (r.top_titles) out.push(sec("🎬 הכי נשלחו (30 יום)", r.top_titles.length ? list(r.top_titles.map((m) => h("div", { class: "row between" }, h("span", {}, m.title), h("b", {}, fmt(m.c))))) : empty("עוד אין.")));
    if (r.top_songs) out.push(sec("🎵 הכי הושמעו (30 יום)", r.top_songs.length ? list(r.top_songs.map((s) => h("div", { class: "row between" }, h("span", {}, `${s.title}${s.artist ? " · " + s.artist : ""}`), h("b", {}, fmt(s.c))))) : empty("עוד אין.")));
    if (r.zero) out.push(sec("🕳️ חיפושים בלי תוצאות", r.zero.length ? list(r.zero.map((z) => h("div", { class: "row between" }, h("span", {}, z.q), h("span", { class: "hint" }, `${fmt(z.c)} פעמים · ${fmt(z.users)} משתמשים`)))) : empty("אין 🎉")));
    return out.length ? h("div", {}, ...out) : empty("כל הדוחות כבויים.");
  }

  /* ------------------------------------------------------------ 🔐 security */
  async function security(d) {
    let r = {};
    try { r = await api("/api/admin/security"); } catch (e) { r = {}; }
    const out = [...await secMore()];
    if (r.sessions) out.push(sec("📱 מכשירים מחוברים", r.sessions.length ? list(r.sessions.map(sessionRow(loadAdmin))) : empty("אין.")));
    if (r.attempts) out.push(sec("🚪 ניסיונות כניסה שנכשלו (30 יום)", r.attempts.length ? list(r.attempts.slice(0, 60).map((a) => h("div", { class: "hint" }, `${ago(a.ts)} · ${a.kind} · ${a.who}${a.info ? " · " + a.info : ""}`))) : empty("אין 🎉")));
    if (r.audit) out.push(sec("📜 מה המנהלים שינו", r.audit.length ? list(r.audit.map((a) => h("div", { class: "card" }, h("div", { class: "hint" }, `${ago(a.ts)} · ${a.who}`), h("div", { dir: "ltr", style: "text-align:start;overflow-wrap:anywhere;font-size:13px" }, a.action + (a.detail ? " · " + a.detail : ""))))) : empty("עוד אין.")));
    return out.length ? h("div", {}, ...out) : empty("כלי האבטחה כבויים.");
  }

  /* wave 8 C: reports, takedown requests, downloads log, secrets audit, allowlist, key rotation, vulnerabilities */
  async function secMore() {
    let s; try { s = await api("/api/admin/sec"); } catch { return []; }
    const out = [], O = s.on;
    const LV2 = { ok: "🟢", warn: "🟡", bad: "🔴" };
    if (s.audit) out.push(sec("🔑 בדיקת הגדרות וסודות", list(s.audit.map((a) => h("div", { class: "row between" }, h("span", {}, `${LV2[a.level] || "⚪"} ${a.name}`), h("span", { class: "hint", style: "overflow-wrap:anywhere" }, a.detail))))));
    if (s.reports) out.push(sec(`🚩 דיווחים על תוכן (${fmt(s.reports.length)})`, s.reports.length ? list(s.reports.map((x) => { const el = h("div", { class: "card" },
      h("div", { class: "hint" }, `${ago(x.ts)} · ${x.who} · ${x.reason_he}`), x.kind === "movie" ? h("a", { href: `movies.html#m=${x.ref}`, target: "_blank", style: "color:inherit" }, x.title) : h("b", {}, x.title || `${x.kind} #${x.ref}`),
      x.note ? h("div", { class: "hint", style: "white-space:pre-wrap" }, x.note) : null,
      h("div", { class: "row", style: "margin-top:4px" }, btn("🙈 להסתיר", async () => { await api(`/api/admin/sec/report/${x.id}/hide`, { method: "POST" }); el.remove(); }, false),
        btn("✓ בסדר, לסגור", async () => { await api(`/api/admin/sec/report/${x.id}/dismiss`, { method: "POST" }); el.remove(); })));
      return el; })) : empty("אין דיווחים פתוחים 🎉")));
    if (s.takedowns) out.push(sec("⚖️ בקשות הסרה", empty("הטופס הציבורי: takedown.html"), s.takedowns.length ? list(s.takedowns.map((t) => h("div", { class: "card" },
      h("div", { class: "hint" }, `#${t.id} · ${ago(t.ts)} · ${t.name} <${t.email}> · ${{ open: "🟡 פתוחה", removed: "🔴 הוסר", rejected: "🟢 נדחתה" }[t.status] || t.status}`),
      h("b", {}, t.work), t.movie_id ? h("a", { href: `movies.html#m=${t.movie_id}`, target: "_blank" }, `כותר #${t.movie_id} (מוסתר עד החלטה)`) : h("div", { class: "hint", dir: "ltr" }, t.target),
      h("p", { class: "hint", style: "white-space:pre-wrap;margin:4px 0" }, t.claim), t.decision ? h("div", { class: "hint" }, "החלטה: " + t.decision) : null,
      t.status === "open" ? h("div", { class: "row" }, btn("✅ לקבל ולהסיר", async () => { const n = prompt("הערה להחלטה (לא חובה)") || ""; await api(`/api/admin/sec/takedown/${t.id}`, { method: "POST", body: { accept: true, note: n } }); loadAdmin(); }, false),
        btn("↩️ לדחות ולהחזיר", async () => { const n = prompt("סיבת הדחייה") || ""; await api(`/api/admin/sec/takedown/${t.id}`, { method: "POST", body: { accept: false, note: n } }); loadAdmin(); })) : null))) : empty("אין בקשות.")));
    if (s.dl_log) { const q = input("סינון לפי קישור או מספר משתמש"); const box = h("div", {});
      const draw = (items) => box.replaceChildren(items.length ? list(items.map((x) => h("div", { class: "hint", style: "overflow-wrap:anywhere" }, `${ago(x.ts)} · ${x.who} · ${x.kind} · `, h("span", { dir: "ltr" }, x.url)))) : empty("אין."));
      draw(s.dl_log);
      q.addEventListener("change", async () => draw((await api("/api/admin/sec/dl-log?q=" + encodeURIComponent(q.value))).items));
      out.push(sec("🔗 יומן קישורי הורדה (90 יום)", q, box)); }
    if (O.admin_allowlist && "allowlist" in s) { const a = input("מספרי משתמש מורשים לפאנל (מעבר ל-ADMIN_IDS), בפסיקים", s.allowlist || "", { dir: "ltr" });
      out.push(sec("👮 רשימת מנהלים מאושרת", empty("מנהל משנה שלא ברשימה לא ייכנס לפאנל."), a, h("div", { class: "row", style: "margin-top:6px" },
        btn("שמירה", async () => { const r = await api("/api/admin/sec/allowlist", { method: "POST", body: { value: a.value } }); a.value = r.ids.join(", "); toast("נשמר"); }, false)))); }
    if (O.token_rotation) out.push(sec("♻️ החלפת מפתחות הכניסה", empty("מנתק את כל המכשירים שמחוברים לאפליקציה מחוץ לטלגרם (גם שלך). טלגרם לא מושפע." + (s.rotated_at ? ` הוחלף לאחרונה ${ago(s.rotated_at)}.` : "")),
      btn("להחליף עכשיו", async () => { if (!(await uxConfirm("לנתק את כל המכשירים?", "החלפה"))) return; await api("/api/admin/sec/rotate", { method: "POST" }); toast("הוחלף. צריך להיכנס מחדש."); })));
    if (O.dep_vuln_scan) { const box = h("div", {});
      out.push(sec("🛡 פגיעויות ידועות בחבילות", btn("סריקה (pip-audit, עד 4 דקות)", async () => {
        box.replaceChildren(empty("סורק…")); const r = await api("/api/admin/sec/vulns", { method: "POST" });
        box.replaceChildren(!r.ok ? empty(r.error) : r.vulns.length ? list(r.vulns.map((v) => h("div", { class: "row between" }, h("span", { dir: "ltr" }, `${v.name} ${v.version}`), h("span", { class: "hint", dir: "ltr" }, `${v.id}${v.fix ? " → " + v.fix : ""}`)))) : empty("לא נמצאו פגיעויות ✅"));
      }, false), box)); }
    const on = Object.values(O).filter(Boolean).length;
    out.push(h("p", { class: "hint" }, `${on} מתוך ${Object.keys(O).length} הגנות פעילות (מדליקים בלשונית 🧩 תכונות).`));
    return out;
  }

  /* ------------------------------------------------------------ ⚙️ system */
  async function system(d) {
    const out = [];
    if (d.on.admin_search_everything) {
      const q = input("חיפוש בכל המערכת: משתמש, כותר, שיר, תכונה");
      const box = h("div", { style: "display:grid;gap:4px;margin-top:6px" });
      let t; q.addEventListener("input", () => { clearTimeout(t); t = setTimeout(async () => {
        if (q.value.trim().length < 2) return box.replaceChildren();
        const r = await api("/api/admin/search?q=" + encodeURIComponent(q.value));
        const g = (l, arr, f) => arr.length ? [h("b", { style: "margin-top:4px" }, l), ...arr.map(f)] : [];
        box.replaceChildren(...g("👤 משתמשים", r.users, (u) => h("div", { class: "hint" }, `${u.name} · ${u.id}`)), ...g("🎬 כותרים", r.titles, (m) => h("a", { href: `movies.html#m=${m.id}`, target: "_blank" }, m.title)),
          ...g("🎵 שירים", r.songs, (s) => h("div", { class: "hint" }, `${s.title} · ${s.artist || ""}`)), ...g("🧩 תכונות", r.features, (f) => h("div", { class: "hint", dir: "ltr" }, typeof f === "string" ? f : `${f.key} · ${f.name || ""} · ${f.state || ""}`)));
        if (!box.children.length) box.append(empty("לא נמצא."));
      }, 300); });
      out.push(sec("🔎 חיפוש בכל המערכת", q, box));
    }
    if (d.on.health_check_page) {
      const box = h("div", {}, empty("…"));
      api("/api/admin/health").then((r) => box.replaceChildren(list(r.checks.map((c) => h("div", { class: "row between" }, h("span", {}, `${LV[c.level] || "⚪"} ${c.name}`), h("span", { class: "hint", style: "overflow-wrap:anywhere" }, c.detail)))))).catch((e) => box.replaceChildren(empty(e.message)));
      out.push(sec("🩺 בדיקת תקינות", box));
    }
    if (d.on.live_log) {
      const lv = h("select", { class: "field", "aria-label": "רמה" }, [["", "הכל"], ["WARNING", "אזהרות ומעלה"], ["ERROR", "רק שגיאות"]].map(([v, l]) => h("option", { value: v }, l)));
      const q = input("סינון טקסט");
      const pre = h("pre", { dir: "ltr", style: "max-height:320px;overflow:auto;font-size:11px;white-space:pre-wrap;background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:8px;text-align:left" });
      let live = true, timer;
      const load = async () => {
        clearTimeout(timer);
        if (!pre.isConnected && pre.dataset.started) return;
        pre.dataset.started = "1";
        try { const r = await api(`/api/admin/log?level=${lv.value}&q=${encodeURIComponent(q.value)}`);
          const bottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 30;
          pre.textContent = r.items.map((x) => `${new Date(x.ts * 1000).toLocaleTimeString("he-IL")} ${x.level[0]} ${x.name}: ${x.msg}`).join("\n") || "ריק";
          if (bottom) pre.scrollTop = pre.scrollHeight; } catch (e) { pre.textContent = e.message; }
        if (live) timer = setTimeout(load, 4000);
      };
      lv.onchange = load; q.addEventListener("change", load);
      const pause = btn("⏸️ עצירה", () => { live = !live; pause.textContent = live ? "⏸️ עצירה" : "▶️ המשך"; if (live) load(); });
      setTimeout(load, 50);
      out.push(sec("📜 לוג חי", h("div", { class: "row" }, lv, q, pause, mon("log_download") ? btn("⬇️ קובץ", () => download("/api/admin/log.txt", "hub-log.txt")) : null), pre));
    } else if (mon("log_download")) out.push(sec("📜 הלוג", btn("⬇️ הורדת הלוג כקובץ", () => download("/api/admin/log.txt", "hub-log.txt"), false)));
    if (mon("admin_id_search")) {
      const q = input("file_id, message_id, מזהה משתמש / כותר / קבוצה", "", { dir: "ltr" }), box = h("div", {});
      const names = { users: "👤 משתמשים", movies: "🎬 כותרים", sources: "📁 קבצי כותרים", songs: "🎵 שירים", files: "📄 קבצים", groups: "👥 קבוצות" };
      out.push(sec("🔢 חיפוש לפי מזהה", q, h("div", { class: "row", style: "margin-top:6px" }, btn("חיפוש", async () => {
        const r = await api("/api/admin/find-id?q=" + encodeURIComponent(q.value.trim()));
        box.replaceChildren(...(Object.keys(r).length ? Object.entries(r).map(([k, rows]) => h("div", { class: "card", style: "margin-top:6px" }, h("b", {}, names[k] || k),
          ...rows.map((x) => k === "movies" || (k === "sources" && x.movie_id) ? h("a", { href: `movies.html#m=${x.movie_id || x.id}`, target: "_blank", style: "display:block;color:inherit" }, Object.values(x).filter((v) => v !== null && v !== "").join(" · "))
            : h("div", { class: "hint", style: "overflow-wrap:anywhere" }, Object.values(x).filter((v) => v !== null && v !== "").join(" · "))))) : [empty("לא נמצא כלום.")]));
      }, false)), box));
    }
    if (mon("time_based_access")) {
      const W = M().windows || {}, DN = ["א", "ב", "ג", "ד", "ה", "ו", "ש"];
      const k = input("מפתח התכונה (למשל my_list)", "", { dir: "ltr" });
      const days = DN.map((n, i) => h("label", { class: "row hint", style: "gap:2px" }, h("input", { type: "checkbox", value: String(i), checked: true }), n));
      const s = h("input", { class: "field", type: "time", value: "08:00", "aria-label": "משעה" }), e = h("input", { class: "field", type: "time", value: "22:00", "aria-label": "עד שעה" });
      const mins = (v) => { const [a, b] = v.split(":").map(Number); return a * 60 + b; };
      const fmtm = (m) => `${String(Math.floor(m / 60) % 24).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
      out.push(sec("🕰️ תכונות לפי שעות", empty("מחוץ לשעות התכונה נעלמת למשתמשים (מנהלים רואים תמיד)."),
        Object.keys(W).length ? list(Object.entries(W).map(([f, w]) => h("div", { class: "card row between" }, h("span", { dir: "ltr" }, f),
          h("span", { class: "hint" }, `${w.days.split("").map((x) => DN[+x]).join(",")} · ${fmtm(w.start)}–${fmtm(w.end)}`),
          btn("✕", async () => { await api("/api/admin/windows", { method: "POST", body: { feature: f, remove: true } }); loadAdmin(); })))) : null,
        k, h("div", { class: "row" }, ...days), h("div", { class: "row" }, s, e),
        h("div", { class: "row", style: "margin-top:6px" }, btn("הוספה", async () => {
          await api("/api/admin/windows", { method: "POST", body: { feature: k.value.trim(), days: days.map((l) => l.firstChild).filter((c) => c.checked).map((c) => c.value).join(""), start: mins(s.value), end: mins(e.value) || 1440 } });
          toast("נשמר"); loadAdmin(); }, false))));
    }
    if (mon("demo_mode")) out.push(sec("🎭 מצב הדגמה", empty("רק אצלך: שמות ופוסטרים מומצאים בסרטים, לצילומי מסך בלי תוכן אמיתי."),
      btn(M().demo ? "🎭 פעיל אצלך — לכבות" : "להפעיל אצלי", async () => { const r = await api("/api/admin/demo", { method: "POST", body: { on: !M().demo } }); M().demo = r.demo; toast(r.demo ? "מצב הדגמה פעיל" : "כבוי"); loadAdmin(); }, !M().demo)));
    if (d.on.version_rollback_ui && d.owner && d.versions) {
      const v = d.versions;
      out.push(sec("⏪ גרסאות של הבוט", empty(`פעילה עכשיו: ${v.active || "המקור"}`), v.list.length ? list(v.list.map((x) => h("div", { class: "card row between" },
        h("span", {}, `${x.label} · ${x.description || ""}`), btn("לחזור לזו", async () => {
          if (!(await uxConfirm(`לחזור לגרסה ${x.label}? הבוט יתחיל מחדש.`, "חזרה"))) return;
          const r = await api("/api/admin/rollback", { method: "POST", body: { value: x.label } }); toast(r.message.replace(/<[^>]+>/g, "").slice(0, 160));
        })))) : empty("אין גרסאות שמורות.")));
    }
    if (d.on.settings_import_export) {
      const file = h("input", { type: "file", accept: ".json,application/json", class: "field", "aria-label": "קובץ הגדרות" });
      out.push(sec("📦 ייצוא / ייבוא הגדרות", empty("מצבי התכונות, מיתוג, טקסטים ועוד. בלי מפתחות וסודות."), h("div", { class: "row" },
        btn("⬇️ ייצוא", async () => { const data = await api("/api/admin/settings/export"); const a = h("a", { href: URL.createObjectURL(new Blob([JSON.stringify(data, null, 1)], { type: "application/json" })), download: "hub-settings.json" }); document.body.append(a); a.click(); a.remove(); }, false)),
        d.owner ? h("div", {}, file, btn("⬆️ ייבוא", async () => {
          const f = file.files[0]; if (!f) return toast("בחר קובץ");
          let data; try { data = JSON.parse(await f.text()); } catch { return toast("הקובץ לא תקין"); }
          if (!(await uxConfirm("לייבא? ההגדרות הנוכחיות יוחלפו.", "ייבוא"))) return;
          const r = await api("/api/admin/settings/import", { method: "POST", body: { data } }); toast(`יובאו ${fmt(r.meta)} הגדרות`); loadAdmin();
        })) : null));
    }
    if (d.on.restore_from_panel && d.owner) {
      const file = h("input", { type: "file", accept: ".db", class: "field", "aria-label": "קובץ גיבוי" });
      out.push(sec("♻️ שחזור מגיבוי", empty("קובץ .db שהבוט שלח לך. כל הנתונים הנוכחיים יוחלפו (מפתחות ה-.env לא נוגעים)."), file, h("div", { class: "row", style: "margin-top:6px" },
        btn("שחזור", async () => {
          const f = file.files[0]; if (!f) return toast("בחר קובץ גיבוי");
          if (!(await uxConfirm(`לשחזר מ-${f.name}? כל הנתונים הנוכחיים יוחלפו.`, "שחזור"))) return;
          const data = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = rej; r.readAsDataURL(f); });
          await api("/api/admin/restore", { method: "POST", body: { data } }); toast("✅ שוחזר"); loadAdmin();
        }, false),
        btn("💾 גיבוי עכשיו לטלגרם", async () => { const r = await api("/api/admin/backup", { method: "POST" }); toast((r && r.message) || "💾 הגיבוי מתחיל — הוא יגיע אליך בטלגרם"); }))));
    }
    if (d.on.db_browser && d.owner) {
      const box = h("div", {});
      const open = async (t, off = 0, q = "") => {
        const r = await api(`/api/admin/db/${encodeURIComponent(t)}?offset=${off}&q=${encodeURIComponent(q)}`);
        const qi = input("חיפוש בטבלה", q);
        qi.addEventListener("change", () => open(t, 0, qi.value));
        box.replaceChildren(h("div", { class: "row between" }, h("b", { dir: "ltr" }, t), btn("→ טבלאות", () => tables())), qi,
          h("div", { style: "overflow:auto;max-height:420px;margin-top:6px;border:1px solid var(--line);border-radius:10px" },
            h("table", { dir: "ltr", style: "border-collapse:collapse;font-size:11px;min-width:100%" },
              h("tr", {}, r.columns.map((c) => h("th", { style: "position:sticky;top:0;background:var(--surface);padding:4px 6px;text-align:left;border-bottom:1px solid var(--line)" }, c))),
              r.rows.map((row) => h("tr", {}, r.columns.map((c) => h("td", { style: "padding:3px 6px;border-bottom:1px solid var(--line);max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap", title: row[c] ?? "" }, row[c] ?? "∅")))))),
          h("div", { class: "row", style: "margin-top:6px" }, off ? btn("→ הקודמים", () => open(t, Math.max(0, off - 50), q)) : null, r.rows.length === 50 ? btn("הבאים ←", () => open(t, off + 50, q)) : null));
      };
      const tables = async () => { const r = await api("/api/admin/db"); box.replaceChildren(list(r.tables.map((t) => h("button", { class: "card row between", style: "font:inherit;color:inherit;cursor:pointer", onclick: () => open(t.name) },
        h("span", { dir: "ltr" }, t.name), h("span", { class: "hint" }, fmt(t.rows)))))); };
      out.push(sec("🗃️ צפייה במסד הנתונים (קריאה בלבד)", btn("פתיחה", tables), box));
    }
    if (d.on.restart_button && d.owner) out.push(sec("🔁 הפעלה מחדש", btn("להפעיל את הבוט מחדש", async () => {
      if (!(await uxConfirm("להפעיל מחדש? הבוט יחזור תוך כחצי דקה.", "הפעלה מחדש"))) return;
      await api("/api/admin/restart", { method: "POST" }); toast("מתחיל מחדש…");
    }, false)));
    return out.length ? h("div", {}, ...out) : empty("כלי המערכת כבויים, או שהם רק לבעלים.");
  }

  /* ------------------------------------------------------------ wave 7 C: home cards, quick actions */
  const LVL = { ok: "var(--line)", warn: "#D97706", bad: "#E5484D" };
  function homeCards() {
    const host = h("div", { style: "margin-bottom:12px" });
    if (!(window.Features && Features.on("admin_home_cards"))) return host;
    api("/api/admin/home").then((r) => host.replaceChildren(h("div", { class: "cards" }, r.cards.map((c) =>
      h("button", { class: "card", style: `text-align:start;font:inherit;color:inherit;cursor:pointer;border-color:${LVL[c.level] || "var(--line)"}`,
        onclick: () => { state.adminTab = "tools"; state.toolsTab = c.go === "jobs" ? "ops" : c.go; loadAdmin(); } },
        h("div", { class: "hint" }, `${c.icon} ${c.title}`), h("div", { class: "big" }, typeof c.value === "number" ? fmt(c.value) : c.value)))))).catch(() => host.remove());
    return host;
  }
  window.adminHomeCards = homeCards;
  function quickBar() {
    if (!mon("admin_quick_actions") || !M().quick) return null;
    return sec("⚡ פעולות מהירות", h("div", { class: "row" }, Object.entries(M().quick).map(([k, l]) => btn(l, async () => {
      if (!(await uxConfirm(`${l}?`, "ביצוע"))) return;
      const r = await api("/api/admin/quick/" + k, { method: "POST" }); toast(r.message);
    }))));
  }

  /* ------------------------------------------------------------ 📝 to-do queue */
  async function todo() {
    if (!mon("admin_todo_queue")) return empty("תור הבדיקה כבוי (admin_todo_queue).");
    const r = await api("/api/admin/todo");
    if (!r.items.length) return empty("אין כלום שממתין 🎉");
    return h("div", {}, h("p", { class: "hint" }, `${fmt(r.items.length)} דברים ממתינים. "טופל" מוריד מהרשימה (הבקשה עצמה לא נמחקת).`),
      list(r.items.map((x) => { const el = h("div", { class: "card" }, h("div", { class: "row between" }, h("b", {}, x.label), h("span", { class: "hint" }, x.ts ? ago(x.ts) : "")),
        x.link ? h("a", { href: x.link, target: "_blank", style: "color:inherit;overflow-wrap:anywhere" }, x.title) : h("div", { style: "overflow-wrap:anywhere" }, x.title),
        x.sub ? h("div", { class: "hint" }, x.sub) : null,
        h("div", { class: "row", style: "margin-top:4px" }, btn("✓ טופל", async () => { await api("/api/admin/todo/done", { method: "POST", body: { kind: x.kind, ref: x.ref } }); el.remove(); })));
        return el; })));
  }

  /* ------------------------------------------------------------ ⚙️ jobs, scans, catalog diff, links */
  async function ops() {
    const out = [];
    if (mon("jobs_board")) {
      const box = h("div", {});
      const load = async () => {
        if (!box.isConnected && box.dataset.s) return; box.dataset.s = "1";
        const r = await api("/api/admin/jobs");
        box.replaceChildren(r.items.length ? list(r.items.map((j) => h("div", { class: "card" },
          h("div", { class: "row between" }, h("b", {}, `${j.name} · ${j.label}`), h("span", { class: "hint" }, { queued: "⏳ בתור", running: "▶️ רצה", done: "✅ הסתיימה", failed: "❌ נכשלה", cancelled: "⏹ נעצרה" }[j.status] || j.status)),
          j.progress != null ? h("div", { style: "height:6px;border-radius:4px;background:var(--line);margin:6px 0;overflow:hidden" }, h("div", { style: `height:100%;width:${Math.round(j.progress * 100)}%;background:var(--primary)` })) : null,
          h("div", { class: "hint", style: "overflow-wrap:anywhere" }, `${j.detail || (j.result || "").split("\n")[0] || ""}`),
          h("div", { class: "row between" }, h("span", { class: "hint" }, `${j.user} · ${Math.round(j.elapsed / 60)} דק'${j.eta ? " · עוד ~" + Math.max(1, Math.round(j.eta / 60)) + " דק'" : ""}`),
            j.status === "running" || j.status === "queued" ? btn("⏹ עצירה", async () => { if (!(await uxConfirm("לעצור את המשימה?", "עצירה"))) return; await api(`/api/admin/jobs/${j.id}/cancel`, { method: "POST" }); load(); }) : null)))) : empty("אין משימות."));
        if (r.items.some((j) => j.status === "running" || j.status === "queued")) setTimeout(load, 3000);
      };
      load();
      out.push(sec("⚙️ משימות רקע", box));
    }
    if (mon("scan_history")) {
      const r = await api("/api/admin/scans");
      out.push(sec("🕓 היסטוריית סריקות", r.items.length ? list(r.items.slice(0, 50).map((x) => h("details", { class: "card" },
        h("summary", { style: "cursor:pointer" }, `${x.ok === 0 && x.ended ? "❌" : x.ended ? "✅" : "⏳"} ${x.title || x.chat_id || "סריקה"} · ${ago(x.started)}${x.dry ? " · 🧪" : ""}`),
        h("div", { class: "hint" }, `נמצאו ${fmt(x.found)} · נוספו ${fmt(x.added)} · נדחו ${fmt(x.rejected)}${x.ended ? " · " + Math.max(1, Math.round((x.ended - x.started) / 60)) + " דק'" : ""}`),
        Object.keys(x.reasons || {}).length ? h("div", { class: "hint" }, Object.entries(x.reasons).map(([k, v]) => `${k}: ${fmt(v)}`).join(" · ")) : null,
        x.error ? h("div", { class: "hint", style: "color:#E5484D" }, x.error) : null))) : empty("עוד אין סריקות שנרשמו.")));
    }
    if (mon("catalog_diff")) {
      const r = await api("/api/admin/catalog/diffs");
      const t = (arr) => arr.map((m) => h("a", { href: `movies.html#m=${m.id}`, target: "_blank", style: "color:inherit;display:block" }, m.title));
      out.push(sec("🔀 מה השתנה בקטלוג", r.items.length ? list(r.items.map((x) => h("details", { class: "card" },
        h("summary", { style: "cursor:pointer" }, `${ago(x.ts)} · ➕ ${fmt(x.added_n)} · ➖ ${fmt(x.removed_n)}`),
        x.added.length ? h("div", {}, h("b", {}, "נוספו"), ...t(x.added)) : null, x.removed.length ? h("div", {}, h("b", {}, "ירדו / הוסתרו"), ...t(x.removed)) : null))) : empty("עוד לא היה עדכון מאז שהמתג הודלק.")));
    }
    if (mon("link_health_scan")) {
      const box = h("div", {});
      const show = (st) => {
        const kinds = { movie: "פוסטר / רקע", song: "עטיפת שיר", apk: "קובץ APK" };
        box.replaceChildren(st.running ? h("p", { class: "hint" }, `בודק… ${fmt(st.done)} מתוך ${fmt(st.total)}`) : st.ts ?
          h("div", {}, h("p", { class: "hint" }, `נבדקו ${fmt(st.total)} קישורים ${ago(st.ts)} · ${fmt((st.broken || []).length)} שבורים`),
            (st.broken || []).length ? list(st.broken.slice(0, 60).map((b) => h("div", { class: "hint", style: "overflow-wrap:anywhere" },
              `${b.code} · ${kinds[b.kind] || b.kind} `, b.kind === "movie" ? h("a", { href: `movies.html#m=${b.ref}`, target: "_blank" }, "#" + b.ref) : "#" + b.ref, " · ", h("span", { dir: "ltr" }, b.url)))) : null) : empty("עוד לא נבדק."));
        if (st.running) setTimeout(async () => { if (box.isConnected) show(await api("/api/admin/links")); }, 3000);
      };
      api("/api/admin/links").then(show);
      out.push(sec("🔗 בדיקת קישורים", btn("בדיקה עכשיו", async () => show(await api("/api/admin/links/scan", { method: "POST" })), false), box));
    }
    return out.length ? h("div", {}, ...out) : empty("כלי המשימות כבויים.");
  }

  /* ------------------------------------------------------------ 📊 wave 7 D: statistics */
  async function insights() {
    const want = ["top_watched", "peak_hours", "retention_chart", "join_source", "top_searches", "wanted_no_file", "send_success_rate", "cost_per_user", "weekly_trends", "monthly_report_export"];
    if (!want.some(mon)) return [];
    let r; try { r = await api("/api/admin/insights"); } catch (e) { return [empty(e.message)]; }
    const out = [];
    const rows = (arr, f) => list(arr.map(f));
    if (r.weekly) out.push(sec("📈 השבוע מול שבוע שעבר", h("div", { class: "cards" }, r.weekly.map((m) => card(m.label, fmt(m.cur),
      `${m.delta > 0 ? "▲" : m.delta < 0 ? "▼" : "•"} ${m.pct == null ? (m.delta ? fmt(Math.abs(m.delta)) : "ללא שינוי") : Math.abs(m.pct) + "%"} (היה ${fmt(m.prev)})`)))));
    if (r.top_watched) {
      const tw = (arr) => arr.length ? rows(arr, (m, i) => h("div", { class: "row between" }, h("a", { href: `movies.html#m=${m.id}`, target: "_blank", style: "color:inherit" }, `${i + 1}. ${m.title}`), h("span", { class: "hint" }, `${fmt(m.c)} · ${fmt(m.users)} צופים`))) : empty("עוד אין.");
      out.push(sec("🎬 הכי נצפה", h("details", { class: "card", open: true }, h("summary", { style: "cursor:pointer;font-weight:700" }, "השבוע"), tw(r.top_watched.week)),
        h("details", { class: "card" }, h("summary", { style: "cursor:pointer;font-weight:700" }, "החודש"), tw(r.top_watched.month))));
    }
    if (r.peak_hours) { const mx = Math.max(1, ...r.peak_hours);
      out.push(sec("🕒 שעות שיא (30 יום)", h("div", { class: "card" }, h("div", { style: "display:flex;align-items:flex-end;gap:2px;height:80px;direction:ltr", role: "img", "aria-label": "פעילות לפי שעה" },
        r.peak_hours.map((v, i) => h("div", { title: `${i}:00 · ${v}`, style: `flex:1;border-radius:3px 3px 0 0;background:var(--primary);height:${Math.max(2, Math.round(v / mx * 100))}%;opacity:${v ? 1 : .25}` }))),
        h("div", { style: "display:flex;justify-content:space-between;direction:ltr", class: "hint" }, ["0", "6", "12", "18", "23"].map((x) => h("span", {}, x)))))); }
    if (r.retention) { const R = r.retention;
      out.push(sec("🔁 שימור משתמשים (90 יום)", h("div", { class: "cards" }, ["1", "7", "30"].map((d) => card(`חזרו אחרי ${d === "1" ? "יום" : d === "7" ? "שבוע" : "חודש"}`, R[d].pct == null ? "—" : R[d].pct + "%", `${fmt(R[d].back)} מתוך ${fmt(R[d].base)}`))),
        h("div", { class: "card", style: "margin-top:6px" }, h("div", { class: "hint" }, "לפי שבוע הצטרפות: כמה חזרו אחרי שבוע"),
          rows(R.cohorts, (c) => h("div", { style: "display:grid;grid-template-columns:52px 1fr 64px;gap:8px;align-items:center" }, h("span", { class: "hint" }, c.week),
            h("div", { style: "height:10px;border-radius:6px;background:var(--line);overflow:hidden" }, h("div", { style: `height:100%;width:${c.pct || 0}%;background:var(--primary)` })),
            h("span", { class: "hint" }, c.pct == null ? `${fmt(c.joined)} · מוקדם` : `${c.pct}% מ-${fmt(c.joined)}`)))))); }
    if (r.join_source) out.push(sec("🚪 מאיפה הגיעו (90 יום)", r.join_source.length ? rows(r.join_source, (x) => h("div", { class: "row between" }, h("span", {}, x.label), h("b", {}, fmt(x.n)))) : empty("עוד אין.")));
    if (r.top_searches) out.push(sec("🔎 חיפושים נפוצים (30 יום)", r.top_searches.length ? rows(r.top_searches, (x) => h("div", { class: "row between" }, h("span", {}, x.q), h("span", { class: "hint" }, `${fmt(x.c)} · ${fmt(x.users)} משתמשים${x.zero ? " · " + fmt(x.zero) + " בלי תוצאות" : ""}`))) : empty("עוד אין.")));
    if (r.wanted) out.push(sec("🙋 מבוקשים בלי קובץ", r.wanted.length ? rows(r.wanted, (x) => h("div", { class: "row between" }, h("span", {}, x.q), h("span", { class: "hint" }, `${fmt(x.searches)} חיפושים${x.requests ? " · " + fmt(x.requests) + " בקשות" : ""}`))) : empty("אין 🎉")));
    if (r.send_rate) { const S = r.send_rate;
      out.push(sec("📤 הצלחת שליחה (30 יום)", h("div", { class: "cards" }, card("הצליחו", S.rate == null ? "—" : S.rate + "%", `${fmt(S.ok)} מתוך ${fmt(S.total)}`)),
        S.reasons.length ? rows(S.reasons, (x) => h("div", { class: "row between" }, h("span", {}, x.reason), h("b", {}, fmt(x.n)))) : null)); }
    if (r.cost_per_user) { const C = r.cost_per_user;
      out.push(sec("💵 עלות AI למשתמש (החודש)", h("div", { class: "cards" }, card("לכל משתמש פעיל", "$" + C.per_active.toFixed(3), `${fmt(C.active)} פעילים`), card("לכל מי שדיבר עם העוזר", "$" + C.per_ai_user.toFixed(3), `${fmt(C.ai_users)} משתמשים`)))); }
    if (mon("monthly_report_export")) {
      const mi = h("input", { class: "field", type: "month", value: new Date().toISOString().slice(0, 7), "aria-label": "חודש" });
      out.push(sec("📄 דוח חודשי", h("div", { class: "row" }, mi, btn("⬇️ הורדה (CSV)", async () => {
        const res = await fetch(BASE + "/api/admin/insights/month.csv?month=" + mi.value, { headers: authHeaders() });
        if (!res.ok) return toast("לא הצליח");
        const a = h("a", { href: URL.createObjectURL(await res.blob()), download: `report-${mi.value}.csv` }); document.body.append(a); a.click(); a.remove();
      }, false)), empty("נפתח ב-Excel וב-Google Sheets.")));
    }
    return out;
  }
  function authHeaders() {
    const hd = {};
    if (typeof tg !== "undefined" && tg && tg.initData) hd["X-Init-Data"] = tg.initData; else if (state.token) hd.Authorization = "Bearer " + state.token;
    return hd;
  }
  async function download(path, name) {
    const res = await fetch(BASE + path, { headers: authHeaders() });
    if (!res.ok) return toast("לא הצליח");
    const a = h("a", { href: URL.createObjectURL(await res.blob()), download: name }); document.body.append(a); a.click(); a.remove();
  }

  /* ------------------------------------------------------------ 🧠 wave 8 A: AI tools for the catalog, models */
  async function aitab() {
    let d; try { d = await api("/api/admin/ai"); } catch (e) { return empty(e.message); }
    const out = [], O = d.on;
    const runs = [["ai_name_fixer", "name", "🔤 תיקון שמות חשודים"], ["ai_genre_fixer", "genre", "🏷️ השלמת ז'אנרים"], ["ai_kids_classify", "kids", "🧸 סיווג לילדים"],
      ["ai_song_fixer", "song", "🎵 תיקון שמות שירים"], ["ai_mood_tags", "mood", "🎭 תיוג מצבי רוח"]].filter(([k]) => O[k]);
    if (runs.length) out.push(sec("🧠 כלי AI לקטלוג", empty("כל הרצה מטפלת ב-25 פריטים. ההצעות מחכות לאישור שלך (חוץ ממצבי רוח)."),
      h("div", { class: "row" }, runs.map(([, k, l]) => btn(l, async () => { toast("🧠 עובד…"); const r = await api("/api/admin/ai/run/" + k, { method: "POST" }); toast(`✅ ${fmt(r.added)} חדשים`); loadAdmin(); })))));
    const S = d.suggestions || [];
    if (S.length || runs.length) {
      const KL = { name: "🔤 שם", genre: "🏷️ ז'אנר", kids: "🧸 גיל מינימלי", song: "🎵 שיר" };
      out.push(sec(`📋 הצעות לאישור (${fmt(S.length)})`, S.length ? list(S.map((x) => { const el = h("div", { class: "card" },
        h("div", { class: "hint" }, `${KL[x.kind] || x.kind} · ביטחון ${Math.round((x.conf || 0) * 100)}%`),
        x.kind === "song" || x.kind === "song" ? null : h("a", { href: `movies.html#m=${x.ref}`, target: "_blank", style: "color:inherit" }, `#${x.ref}`),
        x.old && x.kind !== "genre" ? h("div", { class: "hint", style: "text-decoration:line-through" }, x.old) : null,
        h("b", {}, x.kind === "genre" ? x.old : x.kind === "song" ? (() => { try { const v = JSON.parse(x.value); return `${v.artist} · ${v.title}`; } catch { return x.value; } })() : x.kind === "kids" ? `${x.value}+` : x.value),
        h("div", { class: "row", style: "margin-top:4px" }, btn("✅ אישור", async () => { await api(`/api/admin/ai/suggest/${x.id}/ok`, { method: "POST" }); el.remove(); }, false),
          btn("❌ דחייה", async () => { await api(`/api/admin/ai/suggest/${x.id}/no`, { method: "POST" }); el.remove(); })));
        return el; })) : empty("אין הצעות שממתינות.")));
    }
    const pick = (key, cur) => {
      const [pid, model] = (cur || ":").split(":");
      const sel = h("select", { class: "field", "aria-label": "ספק" }, h("option", { value: "" }, "אוטומטי"), (d.providers || []).map((p) => h("option", { value: p.id, selected: String(p.id) === pid }, `${p.name} · ${p.model}`)));
      const m = input("מודל (ריק = ברירת המחדל של הספק)", pid ? model : "", { dir: "ltr" });
      return h("div", { class: "card" }, h("b", {}, key.label), sel, m, h("div", { class: "row", style: "margin-top:4px" }, btn("שמירה", async () => {
        const p = (d.providers || []).find((x) => String(x.id) === sel.value);
        await api("/api/admin/ai/model", { method: "POST", body: { key: key.key, provider_id: sel.value ? Number(sel.value) : null, model: m.value.trim() || (p ? p.model : "") } }); toast("נשמר");
      }, false)));
    };
    if (O.ai_model_per_role && d.role_models) out.push(sec("👔 מודל לפי תפקיד", empty("המודל שכל אחד מקבל כשהוא לא בחר מודל בעצמו."),
      list([pick({ key: "user", label: "👤 משתמשים" }, d.role_models.user), pick({ key: "admin", label: "👑 מנהלים" }, d.role_models.admin)])));
    if (O.ai_task_router && d.tasks) out.push(sec("🧭 מודל לפי משימה", empty("כשאין מודל שנבחר: משימה פשוטה הולכת למודל זול, וכן הלאה."),
      list(Object.entries(d.tasks).map(([k, l]) => pick({ key: k, label: l }, (d.task_models || {})[k])))));
    if (O.ai_daily_tip) { const t = area("טיפים נוספים, אחד בכל שורה", d.tips || "", 4);
      out.push(sec("💡 טיפ יומי", t, h("div", { class: "row", style: "margin-top:6px" }, btn("שמירה", async () => { await api("/api/admin/ai/tips", { method: "POST", body: { q: t.value } }); toast("נשמר"); }, false)))); }
    if (O.ai_rate_limit_user) out.push(sec("🔢 מכסת שאלות יומית", empty(`כרגע ${fmt(d.daily_limit)} שאלות ביום למשתמש (מנהלים בלי הגבלה). משנים בלשונית 🧩 תכונות ← ai_rate_limit_user.`)));
    return out.length ? h("div", {}, ...out) : empty("כלי ה-AI כבויים (גל 8).");
  }

  /* ------------------------------------------------------------ ⚡ wave 8 B: the server */
  async function perf() {
    let d; try { d = await api("/api/admin/perf"); } catch (e) { return empty(e.message); }
    const O = d.on, out = [];
    const up = d.uptime >= 86400 ? `${Math.floor(d.uptime / 86400)} ימים` : `${Math.floor(d.uptime / 3600)} שעות`;
    out.push(h("div", { class: "cards" }, card("פועל", up, d.lite ? "🐢 מצב קל פעיל" : ""), card("זיכרון פנוי", d.mem_free_mb != null ? fmt(d.mem_free_mb) + " MB" : "—", ""),
      card("דיסק פנוי", d.disk_free_gb != null ? d.disk_free_gb + " GB" : "—", d.disk_free_pct != null ? d.disk_free_pct + "%" : ""),
      d.latency ? card("זמן תגובה ממוצע", d.latency.avg != null ? d.latency.avg + " ms" : "—", `${fmt(d.latency.requests)} בקשות`) : null,
      d.cache ? card("מטמון תשובות", fmt(d.cache.items), `${fmt(d.cache.hits)} פגיעות · ${fmt(d.cache.misses)} החטאות`) : null,
      d.files ? card("קבצים שנבדקו", fmt(d.files.checked || 0), `${fmt(d.files.dead_now || 0)} מסומנים כנמחקו`) : null));
    if (d.latency && d.latency.paths.length) out.push(sec("⏱️ האיטיים ביותר", list(d.latency.paths.slice(0, 12).map((p) => h("div", { class: "row between" },
      h("span", { dir: "ltr", style: "font-size:12px;overflow-wrap:anywhere" }, p.path), h("span", { class: "hint" }, `${p.avg} ms · p95 ${p.p95} · ${fmt(p.n)}`))))));
    if (d.slow) out.push(sec("🐌 שאילתות איטיות", d.slow.length ? list(d.slow.map((q) => h("div", { class: "card" }, h("div", { class: "hint" }, `${ago(q.ts)} · ${fmt(q.ms)} ms`),
      h("div", { dir: "ltr", style: "font-size:11px;overflow-wrap:anywhere;text-align:left" }, q.sql)))) : empty("אין 🎉")));
    const acts = [];
    if (O.sqlite_wal || O.index_review || O.fts_incremental) acts.push(btn("🗃️ כיוון המסד עכשיו", async () => { const r = await api("/api/admin/perf/tune", { method: "POST" }); toast(`בוצע: ${r.done.length} פעולות`); }));
    if (O.cache_prune) acts.push(btn("🧹 ניקוי מטמון תמונות", async () => { const r = await api("/api/admin/perf/prune", { method: "POST" }); toast(`נמחקו ${fmt(r.removed)} קבצים (${r.freed_mb} MB). נשאר ${r.left_mb} MB`); }));
    if (O.dead_file_check || O.sampled_file_check) acts.push(btn("🔎 בדיקת 50 קבצים עכשיו", async () => { const r = await api("/api/admin/perf/check-files", { method: "POST" }); toast(`נבדקו ${fmt(r.checked)}, ${fmt(r.dead)} נמחקו`); loadAdmin(); }));
    if (O.api_response_cache) acts.push(btn("♻️ ריקון מטמון התשובות", async () => { await api("/api/admin/perf/cache/clear", { method: "POST" }); toast("נוקה"); loadAdmin(); }));
    if (acts.length) out.push(sec("🛠 תחזוקה", h("div", { class: "row" }, acts)));
    if (O.deps_check) {
      const box = h("div", {});
      out.push(sec("📦 גרסת פייתון ותלויות", btn("בדיקה (עד דקה)", async () => {
        box.replaceChildren(empty("בודק…"));
        const r = await api("/api/admin/perf/deps");
        box.replaceChildren(h("p", {}, `${r.python_ok ? "✅" : "⚠️"} פייתון ${r.python}`), r.error ? h("p", { class: "hint" }, r.error) : null,
          r.outdated.length ? list(r.outdated.map((x) => h("div", { class: "row between" }, h("span", { dir: "ltr" }, x.name), h("span", { class: "hint", dir: "ltr" }, `${x.have} → ${x.latest}`)))) : empty("הכל מעודכן ✅"));
      }, false), box));
    }
    const offs = Object.entries(O).filter(([, v]) => !v).length;
    out.push(h("p", { class: "hint", style: "margin-top:10px" }, `${Object.keys(O).length - offs} מתוך ${Object.keys(O).length} שיפורי הביצועים פעילים (מדליקים בלשונית 🧩 תכונות).`));
    return h("div", {}, ...out);
  }

  /* ------------------------------------------------------------ 🧪 wave 8 D: development tools */
  async function devtab() {
    let d; try { d = await api("/api/admin/dev"); } catch (e) { return empty(e.message); }
    const O = d.on, I = d.info, out = [];
    out.push(h("div", { class: "cards" }, card("גרסה", I.version, `פייתון ${I.python}`), card("תכונות פעילות", `${fmt(I.features_on)}/${fmt(I.features_total)}`, ""),
      card("מסד הנתונים", `${I.db_size_mb} MB`, "")));
    out.push(sec("📦 חבילות", list(Object.entries(I.modules).map(([k, v]) => h("div", { class: "row between" }, h("span", { dir: "ltr" }, k), h("span", { class: "hint", dir: "ltr" }, v || "לא מותקן"))))));
    if (d.config) out.push(sec("⚙️ בדיקת ההגדרות", d.config.length ? list(d.config.map((c) => h("div", { class: "row between" }, h("span", {}, `${c.level === "bad" ? "🔴" : "🟡"} ${c.name}`), h("span", { class: "hint" }, c.detail)))) : empty("כל ההגדרות תקינות ✅")));
    if (d.diff) out.push(sec("🔀 מה שונה מברירת המחדל",
      d.diff.settings.length ? list(d.diff.settings.map((x) => h("div", { class: "row between" }, h("span", { dir: "ltr" }, x.name), h("span", { class: "hint", dir: "ltr", style: "overflow-wrap:anywhere" }, `${JSON.stringify(x.value)} (ברירת מחדל ${JSON.stringify(x.default)})`)))) : empty("כל ההגדרות בברירת המחדל."),
      h("details", { class: "card", style: "margin-top:6px" }, h("summary", { style: "cursor:pointer;font-weight:700" }, `🧩 מתגים ששונו (${fmt(d.diff.switches.length)})`),
        list(d.diff.switches.map((x) => h("div", { class: "row between" }, h("span", {}, x.name || x.key), h("span", { class: "hint", dir: "ltr" }, `${x.state} (${x.default})`)))))));
    if (d.tests !== undefined) { const box = h("div", {});
      const show = (t) => { box.replaceChildren(t.running ? empty("⏳ רץ… (עד כמה דקות)") : t.summary ? h("div", {}, h("p", {}, `${t.ok ? "✅" : "❌"} ${t.summary}`), !t.ok && t.tail ? h("pre", { dir: "ltr", style: "max-height:240px;overflow:auto;font-size:11px;white-space:pre-wrap;text-align:left" }, t.tail) : null) : empty("עוד לא הורץ."));
        if (t.running) setTimeout(async () => { if (box.isConnected) show(await api("/api/admin/dev/tests")); }, 4000); };
      show(d.tests || {});
      out.push(sec("🧪 הבדיקות של הבוט", btn("▶️ הרצת הבדיקות", async () => show(await api("/api/admin/dev/tests", { method: "POST" })), false), box)); }
    if (d.metrics_url) out.push(sec("📈 מדדים (Prometheus)", h("div", { class: "card", dir: "ltr", style: "overflow-wrap:anywhere;font-size:12px" }, d.metrics_url),
      btn("📋 העתקה", async () => { await navigator.clipboard.writeText(d.metrics_url); toast("הועתק"); })));
    if (O.debug_mode && d.debug_token) out.push(sec("🐞 מצב debug", empty("בקשה עם הכותרת X-Debug והקוד הזה מקבלת את פרטי השגיאה המלאים (רק בעלים)."),
      h("div", { class: "card", dir: "ltr" }, d.debug_token), btn("קוד חדש", async () => { await api("/api/admin/dev/debug-token", { method: "POST" }); loadAdmin(); })));
    if (d.migrations) out.push(sec("🗃️ שדרוגי מסד", d.migrations.length ? list(d.migrations.map((m) => h("div", { class: "hint" }, `#${m.version} · ${m.name} · ${ago(m.applied)}`))) : empty("לא הורצו.")));
    if (O.api_docs_page) { const box = h("div", {});
      out.push(sec("📘 כל ה-API", btn("הצגה", async () => { const r = await api("/api/admin/dev/routes");
        box.replaceChildren(list(r.items.map((x) => h("div", { class: "row between", style: "align-items:flex-start" }, h("span", { dir: "ltr", style: "font-size:12px" }, `${x.methods.join(",")} ${x.path}`),
          h("span", { class: "hint", style: "font-size:12px" }, (x.admin ? "👑 " : x.public ? "🌐 " : "") + (x.doc || "")))))); }), box)); }
    if (O.auto_changelog) out.push(sec("📝 רשימת שינויים", btn("⬇️ הורדה (10 גרסאות אחרונות)", () => download("/api/admin/dev/changelog?n=10", "CHANGELOG.md"), false)));
    if (O.docs_link_check) { const box = h("div", {});
      const run = async (web) => { box.replaceChildren(empty("בודק…")); const r = await api("/api/admin/dev/links?web=" + (web ? 1 : 0));
        box.replaceChildren(r.broken.length ? list(r.broken.map((x) => h("div", { class: "hint", style: "overflow-wrap:anywhere" }, `❌ ${x.file}: `, h("span", { dir: "ltr" }, x.link), x.code ? ` (${x.code})` : ""))) : empty(`✅ ${fmt(r.items.length)} קישורים, אין שבורים`)); };
      out.push(sec("🔗 קישורים במדריכים", h("div", { class: "row" }, btn("קבצים", () => run(false)), btn("גם אתרים", () => run(true))), box)); }
    if (d.examples) out.push(sec("🧩 תוספים לדוגמה", empty("להתקנה: שלחו את הקובץ לבוט עם הכיתוב /addcode שם."), list(d.examples.map((x) => h("div", { class: "row between" },
      h("span", {}, `${x.name} · ${x.doc}`), btn("⬇️", () => download(`/api/admin/dev/example/${x.name}`, x.name + ".py")))))));
    if (d.docs) out.push(sec("📚 המדריכים", empty("בבוט: /docs"), list(d.docs.map((x) => h("div", { class: "hint" }, `${x.title} · ${x.name} · ${x.kb}KB`)))));
    return h("div", {}, ...out);
  }

  const VIEWS = { dash, todo, users, content, msgs, ops, reports, aitab, perf, security, system, devtab };
  window.viewTools = async function () {
    const [d, m] = await Promise.all([api("/api/admin/x"), api("/api/admin/more").catch(() => ({ on: {} }))]);
    state.toolsData = d; state.moreData = m;
    state.toolsTab = state.toolsTab || "dash";
    const bar = h("div", { class: "seg", role: "tablist", "aria-label": "כלים" }, SUB.map(([id, l]) =>
      h("button", { class: "seg-b", role: "tab", "aria-selected": String(state.toolsTab === id), onclick: () => { state.toolsTab = id; loadAdmin(); } }, l)));
    let ver = null;                                                // version_everywhere (wave 8)
    try { const v = await api("/api/app/version"); if (v.show) ver = h("p", { class: "hint", style: "text-align:center;margin:2px 0 8px" }, "גרסה " + v.version); } catch {}
    const nav = window.prevNext ? prevNext(SUB, state.toolsTab, (id) => { state.toolsTab = id; loadAdmin(); }, "מעבר בין מסכי הכלים") : null;
    return h("div", {}, ver, bar, await VIEWS[state.toolsTab](d), nav);
  };
})();
