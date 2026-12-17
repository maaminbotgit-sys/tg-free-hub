/* 2.34.0 phone_catalog (section 16): the catalog's copy on the phone.
     MovieIndex.sync(api)                 -> fetches only what changed (/api/movies/index?since=), kept in IndexedDB
     MovieIndex.search(q, { type, genre, genres }) -> cards, at once and without a network
     MovieIndex.ready()                   -> true once there is a copy
   The server leaves out whatever this viewer may not see; a change in that (a restriction, a hidden genre) changes
   the epoch, and the phone takes everything again. Without IndexedDB (private mode) the copy lives in memory only. */
(function () {
  const DBN = "mv-index", ST = "kv";
  let items = new Map(), meta = { t: 0, epoch: "", genres: {} }, loaded = false, syncing = null;

  function idb() {
    return new Promise((ok) => {
      try {
        const r = indexedDB.open(DBN, 1);
        r.onupgradeneeded = () => r.result.createObjectStore(ST);
        r.onsuccess = () => ok(r.result);
        r.onerror = () => ok(null);
      } catch { ok(null); }
    });
  }
  async function get(k) {
    const db = await idb(); if (!db) return null;
    return new Promise((ok) => { try { const q = db.transaction(ST).objectStore(ST).get(k); q.onsuccess = () => ok(q.result || null); q.onerror = () => ok(null); } catch { ok(null); } });
  }
  async function put(k, v) {
    const db = await idb(); if (!db) return;
    await new Promise((ok) => { try { const t = db.transaction(ST, "readwrite"); t.objectStore(ST).put(v, k); t.oncomplete = ok; t.onerror = ok; } catch { ok(); } });
  }
  async function load() {
    if (loaded) return;
    loaded = true;
    const m = await get("meta"), all = await get("items");
    if (m && all) { meta = m; items = new Map(all.map((x) => [x[0], x])); }
  }
  async function sync(api) {
    if (syncing) return syncing;
    syncing = (async () => {
      await load();
      try {
        const d = await api(`/api/movies/index?since=${meta.t || 0}&epoch=${encodeURIComponent(meta.epoch || "")}`);
        if (d.full) items = new Map();
        for (const it of d.items) items.set(it[0], it);
        for (const id of d.gone || []) items.delete(id);
        meta = { t: d.t, epoch: d.epoch, genres: { ...(d.full ? {} : meta.genres), ...(d.genres || {}) } };
        await put("items", [...items.values()]); await put("meta", meta);
      } catch { /* offline: the copy we have */ }
      return items.size;
    })();
    try { return await syncing; } finally { syncing = null; }
  }
  const norm = (s) => String(s || "").toLowerCase().replace(/[\u0591-\u05C7'"׳״`]/g, "").replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  function card(x) {
    return { id: x[0], type: x[1] === "s" ? "series" : "movie", title: x[2], title_en: x[3] || x[2], year: x[4], rating: x[5],
      genres: (x[6] || []).slice(0, 3).map((g) => meta.genres[g]).filter(Boolean), poster: x[7], backdrop: "", thumb: "",
      quality: x[8], added: x[9], count: x[10], local: true };
  }
  function search(q, o = {}) {
    const toks = norm(q).split(" ").filter(Boolean);
    const want = (o.genres ? String(o.genres).split(",") : []).concat(o.genre ? [o.genre] : []).map(Number).filter(Boolean);
    const out = [];
    for (const x of items.values()) {
      if (o.type && (o.type === "series") !== (x[1] === "s")) continue;
      if (want.length && !want.every((g) => (x[6] || []).includes(g))) continue;
      if (toks.length) {
        const hay = " " + norm(x[2] + " " + (x[3] || "")) + " ";
        if (!toks.every((t) => hay.includes(" " + t) || (t.length > 2 && hay.includes(t)))) continue;
      }
      out.push(x);
    }
    out.sort((a, b) => (o.sort === "rating" ? b[5] - a[5] : o.sort === "year" ? b[4] - a[4] : o.sort === "az" ? String(a[2]).localeCompare(b[2], "he") : b[9] - a[9]));
    return out.slice(0, o.limit || 60).map(card);
  }
  window.MovieIndex = { sync, search, load, ready: () => items.size > 0, size: () => items.size };
})();
