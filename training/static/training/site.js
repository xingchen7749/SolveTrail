const rail = document.getElementById("site-rail");
if (rail) {
  const mobile = matchMedia("(width < 900px)");
  const toggle = document.getElementById("rail-toggle");
  const open = document.getElementById("menu-open");
  const close = document.getElementById("menu-close");
  const backdrop = document.querySelector(".rail-backdrop");
  const bar = document.querySelector(".mobile-bar");
  const main = document.getElementById("main");
  const preference = "solvetrail.rail.collapsed";
  let collapsed = true;
  try { collapsed = localStorage.getItem(preference) !== "false"; } catch {}
  document.documentElement.classList.add("nav-ready");

  function updateRail() {
    document.body.classList.toggle("rail-compact", collapsed);
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.title = collapsed ? "展开导航" : "折叠导航";
    toggle.setAttribute("aria-label", toggle.title);
  }

  function updateGlass() {
    document.body.classList.toggle("nav-scrolled", window.scrollY > 8);
  }
  window.addEventListener("scroll", updateGlass, { passive: true });
  updateGlass();

  function setDrawer(expanded) {
    const returnFocus = !backdrop.hidden && !expanded;
    backdrop.hidden = !expanded;
    document.body.classList.toggle("drawer-open", expanded);
    open.setAttribute("aria-expanded", String(expanded));
    main.inert = bar.inert = expanded;
    if (expanded) {
      rail.setAttribute("role", "dialog");
      rail.setAttribute("aria-modal", "true");
      close.focus();
    } else {
      rail.removeAttribute("role");
      rail.removeAttribute("aria-modal");
      if (returnFocus) (mobile.matches ? open : rail.querySelector(".brand")).focus({ preventScroll: true });
    }
  }

  toggle.addEventListener("click", () => {
    collapsed = !collapsed;
    updateRail();
    try { localStorage.setItem(preference, String(collapsed)); } catch {}
  });
  open.addEventListener("click", () => setDrawer(true));
  close.addEventListener("click", () => setDrawer(false));
  backdrop.addEventListener("click", () => setDrawer(false));
  rail.addEventListener("keydown", event => {
    if (backdrop.hidden) return;
    if (event.key === "Escape") {
      event.preventDefault();
      setDrawer(false);
    } else if (event.key === "Tab") {
      const first = rail.querySelector(".brand");
      const last = rail.querySelector("button[type=submit]");
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  });
  mobile.addEventListener("change", () => {
    setDrawer(false);
    updateRail();
  });
  window.addEventListener("pageshow", () => {
    updateGlass();
    try { collapsed = localStorage.getItem(preference) !== "false"; } catch {}
    setDrawer(false);
    updateRail();
  });
  updateRail();
}

const syncCards = document.querySelectorAll("[data-sync-url]");

document.addEventListener("pointerdown", event => {
  if (event.pointerType !== "mouse" || event.button !== 0 || event.target.closest("a, button")) return;
  const table = event.target.closest(".submission-table");
  const scroll = table?.closest(".submission-scroll");
  if (!scroll || scroll.scrollWidth <= scroll.clientWidth) return;

  const { pointerId, clientX: startX } = event;
  const startScroll = scroll.scrollLeft;
  const listeners = new AbortController();
  const options = { signal: listeners.signal };
  let dragging = false;

  function finish() {
    listeners.abort();
    scroll.classList.remove("is-dragging");
    if (scroll.hasPointerCapture(pointerId)) scroll.releasePointerCapture(pointerId);
  }

  event.preventDefault();
  scroll.setPointerCapture(pointerId);
  scroll.addEventListener("pointermove", move => {
    if (move.pointerId !== pointerId) return;
    const delta = move.clientX - startX;
    if (!dragging && Math.abs(delta) <= 5) return;
    dragging = true;
    scroll.classList.add("is-dragging");
    scroll.scrollLeft = startScroll - delta;
  }, options);
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    scroll.addEventListener(type, end => {
      if (end.pointerId === pointerId) finish();
    }, options);
  }
  window.addEventListener("blur", finish, options);
});

const recordSearch = document.querySelector("[data-record-search]");
if (recordSearch) {
  const results = document.querySelector("#record-results");
  const keyword = recordSearch.elements.q;
  let timer;
  let pending;

  function cancelSearch() {
    clearTimeout(timer);
    pending?.abort();
    results.removeAttribute("aria-busy");
  }

  async function updateRecords() {
    cancelSearch();
    const url = new URL(recordSearch.action);
    for (const [key, value] of new FormData(recordSearch)) {
      if (value.trim()) url.searchParams.set(key, value.trim());
    }
    const request = new AbortController();
    pending = request;
    results.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(url, { headers: { "X-SolveTrail-Fragment": "1" }, signal: request.signal, cache: "no-store" });
      if (!response.ok || response.redirected) throw new Error();
      const doc = new DOMParser().parseFromString(await response.text(), "text/html");
      if (request.signal.aborted) return;
      const content = doc.querySelector("#record-results");
      if (!content) throw new Error();
      results.replaceChildren(...content.children);
      if (url.href !== location.href) history.pushState(null, "", url);
    } catch {
      if (!request.signal.aborted) location.assign(url);
    } finally {
      if (pending === request) {
        results.removeAttribute("aria-busy");
        pending = null;
      }
    }
  }

  function queueSearch(event) {
    cancelSearch();
    if (!event.isComposing) timer = setTimeout(updateRecords, 250);
  }
  keyword.addEventListener("compositionstart", cancelSearch);
  keyword.addEventListener("compositionend", queueSearch);
  keyword.addEventListener("input", queueSearch);
  recordSearch.addEventListener("change", event => {
    if (event.target.matches("select")) updateRecords();
  });
  recordSearch.addEventListener("submit", event => {
    event.preventDefault();
    updateRecords();
  });
  window.addEventListener("popstate", () => {
    cancelSearch();
    location.reload();
  });
  recordSearch.querySelector("button[type=submit]").hidden = true;
}

const syncWatchers = new WeakMap();

function watchSyncCard(card) {
  const label = card.querySelector("[data-sync-label]");
  const count = card.querySelector("[data-sync-count]");
  const skipped = card.querySelector("[data-sync-skipped]");
  const error = card.querySelector("[data-sync-error]");
  const button = card.querySelector("[data-sync-button]");
  const full = card.querySelector("[data-sync-full]");
  const retry = card.querySelector("[data-sync-retry]");
  const sources = card.querySelector("[data-sync-sources]");
  const refresh = card.querySelector("[data-sync-refresh]");
  let timer = 0;
  let busy = false;

  async function poll() {
    if (timer) {
      window.clearTimeout(timer);
      timer = 0;
    }
    if (busy) return;
    busy = true;
    try {
      const response = await fetch(card.dataset.syncUrl, { cache: "no-store" });
      if (response.redirected) {
        label.textContent = "登录已过期";
        refresh.hidden = false;
        return;
      }
      if (!response.ok) {
        throw new Error("同步状态读取失败");
      }
      const job = await response.json();
      label.textContent = job.label;
      if (skipped) {
        skipped.hidden = !job.skipped;
        skipped.textContent = job.skipped ? `跳过 ${job.skipped}` : "";
      }
      if (count) {
        count.textContent = job.status === "idle" ? "" : `已读取 ${job.fetched} · 新增 ${job.imported}`;
        if (job.skipped) count.textContent += ` · 跳过 ${job.skipped}`;
      }
      error.textContent = job.error || "";
      if (button) {
        button.disabled = job.active || !job.available;
        button.textContent = job.status === "failed" ? "继续同步" : "同步";
      }
      if (full) full.disabled = job.active || !job.available;
      retry.hidden = !job.next_attempt_at;
      retry.textContent = job.next_attempt_at
        ? `下次重试 ${new Date(job.next_attempt_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" })}` : "";
      const results = job.sources || [];
      sources.hidden = !results.length;
      sources.replaceChildren(...results.map(source => {
        const item = document.createElement("li");
        item.textContent = [source.label, source.status, `新增 ${source.imported}`, source.error]
          .filter(Boolean).join(" · ");
        return item;
      }));
      const badge = card.querySelector("[data-account-state]");
      if (badge) badge.textContent = job.active ? job.label : job.status === "failed" ? "待重试" : "已登记";
      if (!job.active) {
        if (job.stats_html) card.querySelector("[data-account-stats]").innerHTML = job.stats_html;
        const finished = card.querySelector("[data-sync-finished]");
        if (finished && job.finished_at) {
          finished.hidden = false;
          finished.dateTime = job.finished_at;
          finished.textContent = "同步结束于 " + new Date(job.finished_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai" });
        }
        refresh.hidden = job.status !== "success" && !job.imported;
        return;
      }
    } catch {
      error.textContent = "暂时无法刷新状态，稍后重试。";
    } finally {
      busy = false;
    }
    timer = window.setTimeout(poll, 2500);
  }

  syncWatchers.set(card, poll);
  timer = window.setTimeout(poll, 500);
}

for (const card of syncCards) {
  watchSyncCard(card);
}

for (const form of document.querySelectorAll(".sync-card form[data-sync-form]")) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const card = form.closest(".sync-card");
    const button = form.querySelector("[data-sync-button]");
    const full = form.querySelector("[data-sync-full]");
    const label = card.querySelector("[data-sync-label]");
    const error = card.querySelector("[data-sync-error]");
    if (button.disabled) return;
    button.disabled = true;
    if (full) full.disabled = true;
    const data = new FormData(form);
    if (event.submitter?.name) data.set(event.submitter.name, event.submitter.value);
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: data,
        cache: "no-store",
        headers: { "X-Requested-With": "fetch" },
      });
      if (response.redirected) throw new Error("登录已过期，请刷新页面后重新登录。");
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload) {
        throw new Error(payload?.error
          || (response.status === 403 ? "页面已过期，请刷新后重试。" : "同步请求失败，请稍后重试。"));
      }
      label.textContent = payload.message;
      error.textContent = "";
      card.dataset.syncUrl = form.dataset.statusUrl;
      const poll = syncWatchers.get(card);
      if (poll) poll();
      else watchSyncCard(card);
    } catch (failure) {
      error.textContent = failure.message;
      button.disabled = false;
      if (full) full.disabled = false;
    }
  });
}

const syncAllForm = document.querySelector("form[data-sync-all]");

if (syncAllForm) {
  const status = document.querySelector("[data-sync-all-status]");
  const submit = syncAllForm.querySelector("[data-sync-all-button]");

  syncAllForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const label = submit.textContent;
    submit.disabled = true;
    submit.textContent = "同步中…";
    status.hidden = false;
    status.textContent = "正在发起同步…";
    try {
      const response = await fetch(syncAllForm.action, {
        method: "POST",
        body: new FormData(syncAllForm),
        cache: "no-store",
        headers: { "X-Requested-With": "fetch" },
      });
      if (response.redirected) throw new Error("登录已过期，请刷新页面后重新登录。");
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload) {
        throw new Error(payload?.error
          || (response.status === 403 ? "页面已过期，请刷新后重试。" : "同步请求失败，请稍后重试。"));
      }
      const failures = payload.errors || [];
      status.textContent = [payload.message, ...failures.map(item => `${item.account} · ${item.error}`)].join("；");
      for (const card of document.querySelectorAll(".sync-card")) {
        const form = card.querySelector("form[data-sync-form]");
        if (!form) continue;
        const button = form.querySelector("[data-sync-button]");
        if (button) button.disabled = true;
        card.dataset.syncUrl = form.dataset.statusUrl;
        const poll = syncWatchers.get(card);
        if (poll) poll();
        else watchSyncCard(card);
      }
    } catch (failure) {
      status.textContent = failure.message;
    } finally {
      submit.disabled = false;
      submit.textContent = label;
    }
  });
}

const activity = document.querySelector("[data-activity]");

if (activity) {
  const ranges = activity.querySelector("[data-activity-ranges]");
  const controls = [...ranges.querySelectorAll("button")];
  const scroll = activity.querySelector("[data-activity-scroll]");
  const calendar = scroll.querySelector(".activity-calendar");
  const weekdayLabels = calendar.querySelector(".activity-weekdays");
  const weeks = [...calendar.querySelectorAll(".activity-week")];
  const dateCells = [...calendar.querySelectorAll("[data-activity-date]")];
  const summaryLabel = activity.querySelector("[data-activity-label]");
  const summarySolved = activity.querySelector("[data-activity-solved]");
  const summaryArchived = activity.querySelector("[data-activity-archived]");
  const tooltip = activity.querySelector("[data-activity-tooltip]");
  const dayRecords = document.querySelector("#day-records");
  const dayError = dayRecords.querySelector("[data-day-records-error]");
  const retry = dayError.querySelector("[data-day-records-retry]");
  let activeDate = null;
  let hovered = false;
  let tabStop = calendar.querySelector('[tabindex="0"]');
  let selectedRange;
  let dayRequest = null;
  let retryUrl;

  function hideActivityTooltip() {
    activeDate = null;
    tooltip.hidden = true;
  }

  function placeActivityTooltip() {
    if (!activeDate) return;
    const margin = 8;
    const width = document.documentElement.clientWidth;
    const height = document.documentElement.clientHeight;
    const cell = activeDate.getBoundingClientRect();
    const grid = scroll.getBoundingClientRect();
    if (cell.right <= Math.max(0, grid.left) || cell.left >= Math.min(width, grid.right) ||
        cell.bottom <= 0 || cell.top >= height) {
      hideActivityTooltip();
      return;
    }
    const box = tooltip.getBoundingClientRect();
    const card = activity.getBoundingClientRect();
    const cardLeft = Math.max(0, card.left);
    const cardRight = Math.min(width, card.right);
    const fitsCard = box.width + 2 * margin <= cardRight - cardLeft;
    const leftEdge = (fitsCard ? cardLeft : 0) + margin;
    const rightEdge = (fitsCard ? cardRight : width) - margin;
    const left = Math.max(leftEdge, Math.min((cell.left + cell.right - box.width) / 2, rightEdge - box.width));
    const above = cell.top - box.height - margin;
    const top = above >= margin ? above : Math.min(cell.bottom + margin, height - box.height - margin);
    tooltip.style.left = `${left}px`;
    tooltip.style.top = `${top}px`;
  }

  document.addEventListener("pointerdown", event => {
    if (activeDate && !activeDate.contains(event.target)) hideActivityTooltip();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && activeDate) hideActivityTooltip();
  });
  window.addEventListener("scroll", placeActivityTooltip, true);
  window.addEventListener("resize", placeActivityTooltip);

  function updateDayPaginationRange() {
    for (const link of dayRecords.querySelectorAll(".pagination a")) {
      const url = new URL(link.href);
      url.searchParams.set("range", selectedRange);
      link.href = url;
    }
  }

  function showActivityRange(control) {
    hideActivityTooltip();
    for (const button of controls) {
      button.setAttribute("aria-pressed", String(button === control));
    }
    const { range, start, weeks: weekCount, firstMonth, solved, archived } = control.dataset;
    const firstWeek = weeks.length - Number(weekCount);
    selectedRange = range;
    scroll.elements.range.value = range;
    summaryLabel.textContent = control.textContent.trim();
    summarySolved.textContent = solved;
    summaryArchived.textContent = archived;
    calendar.style.setProperty("--weeks", weekCount);

    for (const [index, week] of weeks.entries()) {
      week.hidden = index < firstWeek;
      const label = week.firstElementChild;
      const month = index === firstWeek ? firstMonth : label.dataset.month;
      label.textContent = month ? `${month}月` : "";
    }
    for (const cell of dateCells) {
      cell.disabled = cell.value < start;
    }
    const selected = calendar.querySelector('[aria-pressed="true"]:not(:disabled)');
    setTabStop(selected ?? dateCells.at(-1));
    scroll.scrollLeft = scroll.scrollWidth;
    if (selected) {
      const left = selected.getBoundingClientRect().left - scroll.getBoundingClientRect().left;
      if (left < weekdayLabels.offsetWidth) scroll.scrollLeft += left - scroll.clientWidth / 2;
    }
    updateDayPaginationRange();
  }

  async function loadDayRecords(url) {
    dayRequest?.abort();
    const request = new AbortController();
    dayRequest = request;
    dayError.hidden = true;
    dayRecords.setAttribute("aria-busy", "true");
    hideActivityTooltip();

    url.searchParams.set("range", selectedRange);
    const fragment = new URL(url);
    fragment.hash = "";
    fragment.searchParams.set("fragment", "day-records");
    try {
      const response = await fetch(fragment, { cache: "no-store", signal: request.signal });
      if (dayRequest !== request) return;
      if (response.redirected) {
        window.location.assign(url);
        return;
      }
      if (!response.ok) throw new Error("当天记录加载失败");
      const html = await response.text();
      if (dayRequest !== request) return;

      const template = document.createElement("template");
      template.innerHTML = html;
      const content = template.content.querySelector("[data-day-records-content]");
      if (!content) throw new Error("当天记录加载失败");
      dayRecords.querySelector("[data-day-records-content]").replaceWith(content);
      for (const cell of dateCells) {
        cell.setAttribute("aria-pressed", String(cell.dataset.activityDate === content.dataset.dayRecordsContent));
      }
      updateDayPaginationRange();
      content.querySelector("#day-records-title").focus({ preventScroll: true });
    } catch {
      if (dayRequest !== request) return;
      retryUrl = url;
      dayError.hidden = false;
      retry.focus({ preventScroll: true });
    } finally {
      if (dayRequest === request) {
        dayRequest = null;
        dayRecords.removeAttribute("aria-busy");
      }
    }
  }

  for (const control of controls) {
    control.addEventListener("click", () => showActivityRange(control));
  }
  ranges.hidden = false;
  showActivityRange(controls.find(control => control.getAttribute("aria-pressed") === "true"));

  dayRecords.addEventListener("click", event => {
    const link = event.target.closest(".pagination a");
    if (!link || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    loadDayRecords(new URL(link.href));
  });
  retry.addEventListener("click", () => loadDayRecords(retryUrl));

  function setTabStop(cell) {
    if (cell === tabStop) return;
    tabStop.tabIndex = -1;
    cell.tabIndex = 0;
    tabStop = cell;
  }

  function showActivityDate(event) {
    const cell = event.target.closest("[data-activity-date]");
    if (!cell || cell.disabled || (event.type === "pointerover" && event.pointerType === "touch")) return;
    activeDate = cell;
    hovered = event.type === "pointerover";
    tooltip.textContent = cell.getAttribute("aria-label");
    tooltip.hidden = false;
    placeActivityTooltip();
    if (event.type === "focusin") setTabStop(cell);
  }

  scroll.addEventListener("pointerover", showActivityDate);
  scroll.addEventListener("focusin", showActivityDate);
  scroll.addEventListener("submit", event => {
    const cell = event.submitter;
    if (!cell?.matches("[data-activity-date]")) return;
    event.preventDefault();
    const url = new URL(scroll.action);
    url.searchParams.set("date", cell.value);
    loadDayRecords(url);
  });
  scroll.addEventListener("pointerout", event => {
    if (hovered && event.target === activeDate && event.pointerType !== "touch") hideActivityTooltip();
  });
  scroll.addEventListener("focusout", event => {
    if (event.target === activeDate) hideActivityTooltip();
  });
  scroll.addEventListener("keydown", event => {
    const cell = event.target.closest("[data-activity-date]");
    if (!cell || !event.key.startsWith("Arrow")) return;
    const week = cell.parentElement;
    const row = [...week.children].indexOf(cell);
    const neighbor = {
      ArrowLeft: week.previousElementSibling?.children[row],
      ArrowRight: week.nextElementSibling?.children[row],
      ArrowUp: week.children[row - 1],
      ArrowDown: week.children[row + 1],
    }[event.key];
    event.preventDefault();
    if (neighbor?.matches("[data-activity-date]") && !neighbor.disabled) {
      neighbor.scrollIntoView({ block: "nearest", inline: "nearest" });
      neighbor.focus({ preventScroll: true });
    }
  });
}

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

/* 平台账号弹窗：添加账号 & 修改账号 */
for (const toggle of document.querySelectorAll(".account-guide-toggle")) {
  const guide = document.getElementById(toggle.getAttribute("aria-controls"));
  toggle.addEventListener("click", () => {
    guide.hidden = !guide.hidden;
    toggle.setAttribute("aria-expanded", String(!guide.hidden));
  });
}
for (const dialog of document.querySelectorAll("dialog.account-dialog, dialog.account-edit-dialog")) {
  const platform = dialog.dataset.platform;
  const account = dialog.dataset.account;
  const opener = platform
    ? document.querySelector(`[data-add-account="${platform}"]`)
    : document.querySelector(`[data-edit-account="${account}"]`);
  if (opener) {
    opener.addEventListener("click", () => {
      if (dialog.open) dialog.close();
      dialog.showModal();
      dialog.querySelector("input[name=handle]")?.focus();
    });
  }
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
  const close = dialog.querySelector("[data-close]");
  if (close) close.addEventListener("click", () => dialog.close());
  const remove = dialog.querySelector("[data-delete-account]");
  if (remove) {
    remove.addEventListener("click", () => document.getElementById(remove.getAttribute("aria-controls")).showModal());
  }
}
for (const dialog of document.querySelectorAll("dialog[data-open]")) {
  if (dialog.open) dialog.close();
  dialog.showModal();
  dialog.querySelector("input[name=handle]")?.focus();
}
