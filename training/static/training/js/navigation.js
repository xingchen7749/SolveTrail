const rail = document.getElementById("site-rail");
if (rail) {
  const open = document.getElementById("menu-open");
  const first = rail.querySelector("nav a");
  const backdrop = document.querySelector(".rail-backdrop");
  const main = document.getElementById("main");
  document.documentElement.classList.add("nav-ready");

  function updateGlass() {
    document.body.classList.toggle("nav-scrolled", window.scrollY > 80);
  }
  window.addEventListener("scroll", updateGlass, { passive: true });
  updateGlass();

  const dockedQuery = matchMedia("(min-width: 900px)");
  const preference = "solvetrail.rail.collapsed";
  function readPreference() {
    try { return localStorage.getItem(preference) !== "true"; } catch { return false; }
  }
  function writePreference(openNow) {
    try { localStorage.setItem(preference, String(!openNow)); } catch {}
  }
  let expanded = false;

  function applyMode() {
    const docked = dockedQuery.matches;
    backdrop.hidden = !expanded || docked;
    document.body.classList.toggle("drawer-open", expanded);
    open.setAttribute("aria-expanded", String(expanded));
    open.setAttribute("aria-label", expanded ? "收起导航" : "打开导航");
    const modal = expanded && !docked;
    main.inert = modal;
  }

  function setDrawer(next) {
    if (next === expanded) return;
    expanded = next;
    if (dockedQuery.matches) writePreference(expanded);
    applyMode();
    if (expanded) {
      first.focus();
    } else {
      open.focus({ preventScroll: true });
    }
  }

  open.addEventListener("click", () => setDrawer(!expanded));
  document.addEventListener("keydown", event => {
    if (!expanded || document.querySelector("dialog[open]")) return;
    if (event.key === "Escape") {
      event.preventDefault();
      setDrawer(false);
    } else if (event.key === "Tab" && !dockedQuery.matches) {
      const last = rail.querySelector("button[type=submit]");
      if (event.shiftKey && document.activeElement === open) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        open.focus({ preventScroll: true });
      }
    }
  });
  dockedQuery.addEventListener("change", () => {
    if (!expanded) return;
    applyMode();
    if (!dockedQuery.matches && !rail.contains(document.activeElement)) first.focus();
  });
  if (dockedQuery.matches) {
    expanded = readPreference();
    applyMode();
  }
  window.addEventListener("pageshow", () => {
    updateGlass();
    if (dockedQuery.matches) {
      const remembered = readPreference();
      if (remembered !== expanded) {
        expanded = remembered;
        applyMode();
      }
    } else {
      setDrawer(false);
    }
  });
}
