/* 2.36.0: the movie screens open at once from what this phone saw last time (like METFLIX), and the fresh copy from
   the server replaces it when it arrives (only if something changed).
     MCache.get(key)        -> the kept value, or null (never waits more than ~1.5 seconds)
     MCache.put(key, value) -> kept for next time (the oldest go when there are more than MAX)
   Kept in IndexedDB. A phone whose storage does not answer (some Android WebViews) is remembered for a week and the
   screens just go to the server, as before. Kept per signed-in user, so two accounts on one phone never mix. */
(function () {
  const DBN = "mv-cache", ST = "kv", MAX = 160, OFF = "mv-cache-off";
  let dbp = null;
  const within = (p, ms) => Promise.race([p, new Promise((ok) => setTimeout(() => ok(null), ms))]);
  const who = () => { try { return (localStorage.getItem("hub_token") || "").slice(-12); } catch { return ""; } };

  function db() {
    if (dbp) return dbp;
    let off = false;
    try { off = Date.now() - Number(localStorage.getItem(OFF) || 0) < 7 * 86400e3; } catch {}
    if (off || !window.indexedDB) return (dbp = Promise.resolve(null));
    let answered = false;
    dbp = within(new Promise((ok) => {
      try {
        const r = indexedDB.open(DBN, 1);
        r.onupgradeneeded = () => r.result.createObjectStore(ST);
        r.onsuccess = () => { answered = true; ok(r.result); };
        r.onerror = r.onblocked = () => { answered = true; ok(null); };
      } catch { answered = true; ok(null); }
    }), 1500).then((d) => { if (!answered) try { localStorage.setItem(OFF, String(Date.now())); } catch {} return d; });
    return dbp;
  }
  async function raw(k) {
    const d = await db(); if (!d) return null;
    return within(new Promise((ok) => {
      try { const q = d.transaction(ST).objectStore(ST).get(k); q.onsuccess = () => ok(q.result || null); q.onerror = () => ok(null); }
      catch { ok(null); }
    }), 1500);
  }
  async function write(k, v) {
    const d = await db(); if (!d) return;
    try { d.transaction(ST, "readwrite").objectStore(ST).put(v, k); } catch {}
  }
  async function del(k) {
    const d = await db(); if (!d) return;
    try { d.transaction(ST, "readwrite").objectStore(ST).delete(k); } catch {}
  }
  let index = null;                       // key -> last use, to let the oldest go
  async function idx() { if (!index) index = (await raw("__index")) || {}; return index; }

  async function get(key) {
    try {
      const v = await raw(who() + "|" + key);
      if (!v || typeof v.t !== "number") return null;
      return v.d;
    } catch { return null; }
  }
  async function put(key, value) {
    try {
      const k = who() + "|" + key, ix = await idx();
      ix[k] = Date.now();
      const keys = Object.keys(ix);
      if (keys.length > MAX) {
        keys.sort((a, b) => ix[a] - ix[b]).slice(0, keys.length - MAX).forEach((old) => { delete ix[old]; del(old); });
      }
      await write(k, { t: Date.now(), d: value });
      write("__index", ix);
    } catch {}
  }
  window.MCache = { get, put };
})();
