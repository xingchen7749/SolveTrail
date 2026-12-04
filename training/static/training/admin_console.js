(() => {
  const domains = document.querySelector("[data-domain-status]");
  if (domains) {
    let editing = false;
    document.querySelector(".workbench-panel").addEventListener("input", () => { editing = true; });
    async function checkDomains() {
      if (document.hidden || editing) return;
      try {
        const reply = await fetch(domains.dataset.domainStatus, {cache: "no-store"});
        if (!reply.ok || reply.redirected) return;
        const state = await reply.json();
        const changed = String(state.revision ?? "") !== domains.dataset.revision
          || (state.connected ? "1" : "0") !== domains.dataset.connected;
        if (changed && !editing) location.reload();
      } catch {
        // The manual refresh link also works if the host or browser goes offline.
      }
    }
    setInterval(checkDomains, 5000);
    return;
  }
  const opener = document.querySelector("[data-console-open]");
  const dialog = document.querySelector(".console-dialog");
  if (!opener || !dialog?.showModal) return;

  const list = dialog.querySelector(".console-master");
  const detail = dialog.querySelector("[data-detail]");
  const columns = dialog.querySelector(".console-columns");
  const status = dialog.querySelector(".console-status");
  const back = dialog.querySelector(".console-return");
  let listUrl = opener.href;
  let selectedUrl = "";
  let dirty = false;
  let busy = false;

  const mayLeave = () => !dirty || window.confirm("放弃尚未保存的修改？");

  async function fragment(url, options = {}) {
    const response = await fetch(url, {
      ...options, headers: {"X-SolveTrail-Dialog": "1"}, cache: "no-store",
    });
    const doc = new DOMParser().parseFromString(await response.text(), "text/html");
    const wrapper = doc.querySelector("[data-console-fragment]");
    const pane = wrapper?.querySelector("[data-console-pane]");
    if (!pane || (!response.ok && response.status !== 409)) {
      throw new Error(response.status === 403 ? "当前账号无权操作，请重新登录确认。" : "页面加载失败，请刷新后重试。");
    }
    const username = document.querySelector(".rail-footer .username");
    username.textContent = username.title = wrapper.dataset.username;
    const avatar = document.querySelector(".rail-footer .avatar");
    avatar.title = username.title;
    avatar.textContent = Array.from(username.title)[0]?.toUpperCase() || "";
    return {pane, url: response.url, redirected: response.redirected,
            notice: doc.querySelector("[data-notice]")?.textContent || ""};
  }

  async function run(task) {
    if (busy) return;
    busy = true;
    columns.inert = true;
    dialog.setAttribute("aria-busy", "true");
    status.textContent = "";
    let focusTarget;
    try {
      focusTarget = await task();
    } catch (error) {
      status.textContent = error.message || "请求未完成，请刷新后确认结果。";
    } finally {
      busy = false;
      columns.inert = false;
      dialog.removeAttribute("aria-busy");
      focusTarget?.focus();
    }
  }

  function markSelection() {
    for (const link of list.querySelectorAll("[data-select]")) {
      if (link.href === selectedUrl) link.setAttribute("aria-current", "true");
      else link.removeAttribute("aria-current");
    }
  }

  function showList(result) {
    listUrl = result.url;
    list.replaceChildren(result.pane);
    document.querySelector("[data-count]").textContent = result.pane.dataset.total;
    markSelection();
  }

  function clearDetail() {
    selectedUrl = "";
    dirty = false;
    dialog.classList.remove("show-detail");
    const hint = document.createElement("p");
    hint.className = "empty";
    hint.textContent = "选择左侧条目查看或编辑。";
    detail.replaceChildren(hint);
    markSelection();
  }

  function showDetail(result, selected) {
    selectedUrl = selected;
    detail.replaceChildren(result.pane);
    dialog.classList.add("show-detail");
    markSelection();
    const heading = detail.querySelector("h1");
    heading.tabIndex = -1;
    return heading;
  }

  function close() {
    if (busy || !mayLeave()) return;
    dirty = false;
    dialog.close();
    opener.focus();
  }

  opener.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    dialog.querySelector("h2").textContent = opener.dataset.consoleOpen;
    list.replaceChildren();
    clearDetail();
    dialog.showModal();
    run(async () => {
      showList(await fragment(opener.href));
      return list.querySelector("input[type=search]");
    });
  });
  dialog.querySelector("[data-close]").addEventListener("click", close);
  dialog.addEventListener("cancel", event => { event.preventDefault(); close(); });
  back.addEventListener("click", () => {
    if (!mayLeave()) return;
    const link = list.querySelector("[aria-current]") || list.querySelector("input");
    clearDetail();
    link?.focus();
  });

  list.addEventListener("submit", event => {
    event.preventDefault();
    const url = new URL(opener.href);
    const query = new FormData(event.target).get("q").trim();
    if (query) url.searchParams.set("q", query);
    run(async () => {
      showList(await fragment(url));
      return list.querySelector("input[type=search]");
    });
  });
  dialog.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (link.closest(".pagination")) {
      const url = new URL(link.getAttribute("href"), listUrl);
      run(async () => {
        showList(await fragment(url));
        return list.querySelector("[data-select]");
      });
    } else if (mayLeave()) {
      run(async () => {
        const result = await fragment(link.href);
        dirty = false;
        return showDetail(result, list.contains(link) ? link.href : selectedUrl);
      });
    }
  });

  detail.addEventListener("input", () => { dirty = true; });
  detail.addEventListener("change", () => { dirty = true; });
  detail.addEventListener("submit", event => {
    event.preventDefault();
    const form = event.target;
    const body = new FormData(form);
    run(async () => {
      const result = await fragment(form.action, {method: "POST", body});
      if (!result.redirected) {
        const heading = showDetail(result, selectedUrl);
        return detail.querySelector("[aria-invalid=true]") || heading;
      }

      dirty = false;
      let focus;
      if (result.pane.dataset.consolePane === "list") {
        clearDetail();
      } else {
        focus = showDetail(result, result.url);
      }
      status.textContent = result.notice || "已保存。";
      showList(await fragment(listUrl));
      return focus || list.querySelector("input[type=search]");
    });
  });
  window.addEventListener("beforeunload", event => {
    if (dialog.open && dirty) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
})();
