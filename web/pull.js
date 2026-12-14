/* Pull to refresh, shared by the movies, music and main pages.
   Pull the page down from the very top and let go: the current screen loads again with fresh data.
   Coming back to the app after two minutes or more also refreshes it, without asking. */
(function () {
  "use strict";
  const PULL = 70;          // px (after resistance) that count as "refresh"
  const MAX = 112;
  const css = `
.ptr{position:fixed;top:calc(env(safe-area-inset-top,0px) + 6px);left:50%;z-index:80;width:40px;height:40px;border-radius:50%;
  display:grid;place-items:center;background:var(--surface,#151922);color:var(--primary,#5CCBB8);border:1px solid var(--line-2,rgba(255,255,255,.17));
  box-shadow:0 6px 18px rgba(0,0,0,.28);opacity:0;transform:translate(-50%,-52px);pointer-events:none;will-change:transform,opacity}
.ptr.back{transition:transform .22s cubic-bezier(.2,.8,.2,1),opacity .22s}
.ptr svg{width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2.2;stroke-linecap:round;stroke-linejoin:round}
.ptr.spin svg{animation:ptr-spin .75s linear infinite}
@keyframes ptr-spin{to{transform:rotate(360deg)}}
@media (prefers-reduced-motion:reduce){.ptr.spin svg{animation:none}.ptr.back{transition:none}}`;

  window.PullRefresh = function (opts) {
    const onRefresh = opts.onRefresh;
    const blocked = opts.blocked || (() => false);
    const scroller = opts.scroller || null;            // an inner scrolling element (the main page), else the window
    const st = document.createElement("style");
    st.textContent = css;
    document.head.appendChild(st);
    const ind = document.createElement("div");
    ind.className = "ptr";
    ind.setAttribute("aria-hidden", "true");
    ind.innerHTML = '<svg viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.64-6.36L21 8"/><path d="M21 3v5h-5"/></svg>';
    document.body.appendChild(ind);
    const svg = ind.firstChild;
    const atTop = () => (scroller ? scroller.scrollTop : (document.scrollingElement || document.documentElement).scrollTop) <= 0;
    let y0 = null, x0 = 0, pulled = 0, busy = false;

    function show(px, animate) {
      ind.classList.toggle("back", !!animate);
      ind.style.transform = `translate(-50%, ${px - 52}px)`;
      ind.style.opacity = px > 4 ? String(Math.min(1, px / PULL)) : "0";
      if (!busy) svg.style.transform = `rotate(${Math.round(px * 3.2)}deg)`;
    }
    async function run() {
      if (busy) return;
      busy = true;
      svg.style.transform = "";
      ind.classList.add("spin");
      show(58, true);
      try { await onRefresh(); } catch (_) { /* the page shows its own error */ }
      finally {
        busy = false;
        ind.classList.remove("spin");
        show(0, true);
      }
    }
    addEventListener("touchstart", (e) => {
      y0 = null;
      if (busy || e.touches.length !== 1 || !atTop() || blocked()) return;
      y0 = e.touches[0].clientY; x0 = e.touches[0].clientX; pulled = 0;
    }, { passive: true });
    addEventListener("touchmove", (e) => {
      if (y0 == null) return;
      const dy = e.touches[0].clientY - y0, dx = Math.abs(e.touches[0].clientX - x0);
      if (dx > Math.abs(dy) && pulled < 8) { y0 = null; show(0, true); return; }   // a sideways swipe (a rail)
      pulled = dy > 0 ? Math.min(MAX, dy * 0.5) : 0;
      show(pulled, false);
    }, { passive: true });
    addEventListener("touchend", () => {
      if (y0 == null) return;
      y0 = null;
      if (pulled >= PULL) {
        try { const tg = window.Telegram && Telegram.WebApp; tg && tg.HapticFeedback && tg.HapticFeedback.impactOccurred("light"); } catch (_) {}
        run();
      } else show(0, true);
    });
    let away = 0;
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) { away = Date.now(); return; }
      if (away && Date.now() - away > 120000 && !blocked()) run();
      away = 0;
    });
    return { refresh: run };
  };
})();
