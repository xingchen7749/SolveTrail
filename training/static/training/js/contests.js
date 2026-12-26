const contestCenter = document.querySelector("[data-center-url]");

if (contestCenter) {
  const results = contestCenter.querySelector("[data-center-results]");
  const filter = contestCenter.querySelector("[data-center-filter]");
  const error = contestCenter.querySelector("[data-center-error]");
  let active = contestCenter.dataset.centerActive === "true";
  let signature;
  let revision = 0;
  let searchTimer;
  let filtering = false;

  function updateCountdowns() {
    const current = Date.now() / 1000;
    for (const clock of results.querySelectorAll("[data-contest-countdown]")) {
      const seconds = Number(clock.dataset.contestCountdown) - current;
      const upcoming = clock.dataset.contestPhase === "upcoming";
      if (seconds <= 0) {
        clock.dataset.contestExpired = "";
        clock.textContent = upcoming ? "已开赛" : "已结束";
        continue;
      }
      const minutes = Math.ceil(seconds / 60);
      const parts = [Math.floor(minutes / 1440), Math.floor(minutes / 60) % 24, minutes % 60];
      const units = ["天", "小时", "分钟"];
      const duration = parts.map((value, index) => value ? value + " " + units[index] : "").join("");
      clock.textContent = upcoming ? duration + "后开始" : "剩余 " + duration;
    }
  }

  function expandedIds() {
    return [...results.querySelectorAll("[data-participation][open]")].map(node => node.dataset.participation);
  }

  function restoreExpanded(container, ids) {
    for (const node of container.querySelectorAll("[data-participation]")) {
      node.open = ids.includes(node.dataset.participation);
    }
  }

  // A POST follows the ordinary Django redirect, including its flash message.
  contestCenter.addEventListener("submit", event => {
    if (event.target.method === "post") {
      try { sessionStorage.setItem("centerExpanded", JSON.stringify(expandedIds())); } catch {}
    }
  });
  try {
    restoreExpanded(results, JSON.parse(sessionStorage.getItem("centerExpanded") || "[]"));
    sessionStorage.removeItem("centerExpanded");
  } catch {}

  async function refreshView(url, version, fromFilter) {
    const response = await fetch(url, { headers: { "X-SolveTrail-Fragment": "1" }, cache: "no-store" });
    if (response.redirected) throw new Error("登录已过期，请重新登录。");
    if (!response.ok) throw new Error("赛事结果读取失败，请重试。");
    const doc = new DOMParser().parseFromString(await response.text(), "text/html");
    if (version !== revision) return false;
    const fresh = doc.querySelector("[data-center-url]");
    const incoming = fresh.querySelector("[data-center-results]");
    const focused = document.activeElement;
    const participation = focused.closest("[data-participation]");
    const keepFocus = !fromFilter && results.contains(focused);
    const matrixScroll = results.querySelector(".center-matrix")?.scrollLeft || 0;
    restoreExpanded(incoming, expandedIds());
    results.replaceChildren(...incoming.childNodes);
    const matrix = results.querySelector(".center-matrix");
    if (matrix && !fromFilter) matrix.scrollLeft = matrixScroll;
    if (keepFocus) {
      const scope = participation
        ? results.querySelector('[data-participation="' + participation.dataset.participation + '"]')
        : results;
      const target = focused.href ? [...(scope?.querySelectorAll("a") || [])].find(link => link.href === focused.href)
        : scope?.querySelector(focused.matches("summary") ? "summary" : ".center-matrix");
      target?.focus({ preventScroll: true });
    }
    for (const selector of ["[data-center-summary]", ".center-series", '[aria-label="赛程状态"]', "[data-center-status]"]) {
      const current = contestCenter.querySelector(selector);
      if (current) current.replaceChildren(...fresh.querySelector(selector).childNodes);
    }
    for (const form of contestCenter.querySelectorAll('form[method="post"]')) {
      const name = form.querySelector("[name=action]").value;
      const source = fresh.querySelector('button[value="' + name + '"]').form;
      form.setAttribute("action", source.getAttribute("action"));
      for (const field of source.querySelectorAll("input[type=hidden]")) {
        form.elements[field.name].value = field.value;
      }
      for (const button of form.querySelectorAll("button")) {
        const next = source.querySelector('button[value="' + button.value + '"]');
        button.disabled = next.disabled;
        button.textContent = next.textContent;
      }
    }
    active = fresh.dataset.centerActive === "true";
    updateCountdowns();
    return true;
  }

  async function applyFilters() {
    clearTimeout(searchTimer);
    const version = ++revision;
    filtering = true;
    const url = new URL(location.pathname, location.origin);
    for (const [name, value] of new FormData(filter)) {
      if (value) url.searchParams.set(name, value);
    }
    try {
      if (await refreshView(url, version, true)) {
        if (url.href !== location.href) history.pushState(null, "", url);
        error.textContent = "";
      }
    } catch (failure) {
      if (version === revision) error.textContent = failure.message;
    } finally {
      if (version === revision) filtering = false;
    }
  }

  filter.addEventListener("submit", event => { event.preventDefault(); applyFilters(); });
  filter.addEventListener("change", event => { if (event.target.matches("select")) applyFilters(); });
  function queueSearch(event) {
    if (event.isComposing) return;
    ++revision;
    filtering = true;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(applyFilters, 250);
  }
  filter.elements.q.addEventListener("input", queueSearch);
  filter.elements.q.addEventListener("compositionend", queueSearch);
  window.addEventListener("popstate", () => location.reload());

  async function pollCenter() {
    const version = revision;
    if (!document.hidden && !filtering) {
      try {
        const response = await fetch(contestCenter.dataset.centerUrl, { cache: "no-store" });
        if (response.redirected) throw new Error("登录已过期，请重新登录。");
        if (!response.ok) throw new Error("暂时无法更新赛事状态，稍后会自动重试。");
        const data = await response.json();
        if (version === revision) {
          const current = JSON.stringify(data);
          const expired = results.querySelector("[data-contest-expired]");
          if ((signature !== current || expired) && await refreshView(location.href, version, false)) {
            signature = current;
            error.textContent = "";
          }
          active = data.active;
        }
      } catch (failure) {
        if (version === revision) error.textContent = failure.message;
      }
    }
    window.setTimeout(pollCenter, active ? 4000 : 30000);
  }

  updateCountdowns();
  window.setInterval(updateCountdowns, 15000);
  window.setTimeout(pollCenter, active ? 1200 : 8000);
}
