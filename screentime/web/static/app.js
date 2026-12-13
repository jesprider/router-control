// Live countdowns and small form helpers. The server is the authority on time:
// we only measure the offset to the server clock and re-sync periodically.
(function () {
  "use strict";

  function fmt(s) {
    s = Math.max(0, Math.floor(s));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return h ? `${h}:${pad(m)}:${pad(sec)}` : `${pad(m)}:${pad(sec)}`;
  }

  // Countdown on a running session.
  const cd = document.querySelector(".countdown[data-ends-at]");
  const remainingEl = document.querySelector("[data-remaining][data-live]");
  if (cd) {
    let endsAt = Number(cd.dataset.endsAt);
    let offset = Number(cd.dataset.now) - Date.now() / 1000; // server - local
    const kid = remainingEl && remainingEl.dataset.kid;
    const tick = () => {
      const left = endsAt - (Date.now() / 1000 + offset);
      cd.textContent = fmt(left);
      if (left <= 0) setTimeout(() => location.reload(), 1500);
    };
    tick();
    setInterval(tick, 1000);
    if (kid) {
      setInterval(async () => {
        try {
          const r = await fetch(`/api/kid/${kid}/status`, { cache: "no-store" });
          if (!r.ok) return;
          const s = await r.json();
          offset = s.now - Date.now() / 1000;
          if (!s.session) { location.reload(); return; }
          endsAt = s.session.ends_at;
          remainingEl.textContent = `${Math.floor(s.remaining_s / 60)} min`;
        } catch (e) { /* offline: keep counting */ }
      }, 10000);
    }
  }

  // Admin "Now" page: count down every [data-until] and refresh now and then.
  const untils = document.querySelectorAll("[data-until]");
  if (untils.length) {
    const now0 = Number(document.body.dataset.now || Date.now() / 1000);
    const offset = now0 - Date.now() / 1000;
    const upd = () => untils.forEach((el) => {
      el.textContent = fmt(Number(el.dataset.until) - (Date.now() / 1000 + offset));
    });
    upd();
    setInterval(upd, 1000);
  }
  // Refresh now and then, but never while someone is typing or has a menu open.
  if (document.body.dataset.autorefresh) {
    const every = Number(document.body.dataset.autorefresh) * 1000;
    const busy = () => document.querySelector("details.pop[open]") ||
      (document.activeElement && /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName));
    const later = () => setTimeout(() => (busy() ? later() : location.reload()), every);
    later();
  }

  // Pop-up menus (<details class="pop">): one open at a time, close on outside tap or Escape.
  const pops = document.querySelectorAll("details.pop");
  pops.forEach((d) => d.addEventListener("toggle", () => {
    if (!d.open) return;
    pops.forEach((o) => { if (o !== d) o.open = false; });
    const first = d.querySelector("input:not([type=hidden])");
    if (first && window.matchMedia("(pointer: fine)").matches) first.focus();
  }));
  document.addEventListener("click", (e) => {
    pops.forEach((d) => { if (d.open && !d.contains(e.target)) d.open = false; });
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") pops.forEach((d) => { d.open = false; });
  });

  // Schedule mode switcher on the kid edit form.
  document.querySelectorAll("[data-mode-switch]").forEach((group) => {
    const form = group.closest("form");
    const show = () => {
      const mode = form.querySelector("input[name=mode]:checked").value;
      form.querySelectorAll(".mode-fields").forEach((f) => { f.hidden = f.dataset.mode !== mode; });
    };
    group.addEventListener("change", show);
    show();
  });

  // Confirm dangerous actions.
  document.querySelectorAll("form[data-confirm]").forEach((f) => {
    f.addEventListener("submit", (e) => { if (!confirm(f.dataset.confirm)) e.preventDefault(); });
  });
})();
