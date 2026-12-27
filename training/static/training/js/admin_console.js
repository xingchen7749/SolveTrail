(() => {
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

(() => {
  const panel = document.getElementById("update-status-panel");
  if (!panel) return;
  const field = name => panel.querySelector(`[data-${name}]`);
  function render(state) {
    field("connection").textContent = state.connected ? "宿主机已连接" : "宿主机未连接";
    field("current").textContent = state.current || "尚未建立基线";
    field("android-current").textContent = state.android?.current || "尚未发布";
    field("android-latest").textContent = state.android?.latest || "尚未检查";
    field("android-status").textContent = state.android?.message || "等待宿主机检查。";
    field("android-sync").hidden = !state.android_protocol || state.recovery;
    field("latest").textContent = state.latest || "尚未检查";
    field("checked").textContent = state.checked || "尚未检查";
    field("message").textContent = state.message || "请在部署主机上安装并启动升级程序。";
    field("result-label").hidden = field("result").hidden = !state.last_result;
    field("result").textContent = state.last_result || "";
    field("recovery").hidden = !state.recovery;
    field("controls").hidden = !state.connected;
    const apply = field("apply");
    apply.hidden = !state.latest || state.latest === state.current || state.recovery || state.stale_check;
    apply.elements.revision.value = state.latest || "";
    const routes = state.routes?.length ? state.routes : [{name: "GitHub Git 直连"}, {name: "GitHub API 直连"}];
    field("routes").replaceChildren(...routes.map(route => {
      const item = document.createElement("li");
      let status = "尚未检测";
      if (route.ok === true) status = `可用 · ${route.seconds} 秒`;
      if (route.ok === false) status = "暂不可用";
      item.textContent = `${route.name}：${status}`;
      return item;
    }));
  }

  field("check").addEventListener("submit", () => {
    field("message").textContent = "等待宿主机检查。";
    field("routes").replaceChildren();
    field("latest").textContent = field("checked").textContent = "等待本次检查";
    field("apply").hidden = true;
  });
  async function refresh() {
    try {
      const response = await fetch(panel.dataset.statusUrl, {cache: "no-store"});
      if (response.ok) render(await response.json());
    } catch {
      // Keep the last snapshot during a restart.
    } finally {
      window.setTimeout(refresh, 5000);
    }
  }
  window.setTimeout(refresh, 5000);
})();

document.querySelectorAll(".schedule-times").forEach(editor => {
  const rows = editor.querySelector("[data-time-rows]");
  const add = editor.querySelector('[value="add"]');
  editor.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    event.preventDefault();
    if (button === add) {
      rows.append(editor.querySelector("template").content.cloneNode(true));
      rows.lastElementChild.querySelector("input").focus();
    } else {
      const row = button.closest(".schedule-time-row");
      const neighbor = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      (neighbor?.querySelector("input") || add).focus();
    }
    [...rows.children].forEach((row, index) => {
      row.querySelector("button").value = `remove:${index}`;
    });
  });
});
