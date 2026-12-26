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
