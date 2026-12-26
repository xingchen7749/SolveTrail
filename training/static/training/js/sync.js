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

for (const card of document.querySelectorAll("[data-sync-url]")) {
  watchSyncCard(card);
}

async function requestSync(form) {
  const response = await fetch(form.action, {
    method: "POST",
    body: new FormData(form),
    cache: "no-store",
    headers: { "X-Requested-With": "fetch" },
  });
  if (response.redirected) throw new Error("登录已过期，请刷新页面后重新登录。");
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload) {
    throw new Error(payload?.error
      || (response.status === 403 ? "页面已过期，请刷新后重试。" : "同步请求失败，请稍后重试。"));
  }
  return payload;
}

function refreshSyncCard(form) {
  const card = form.closest(".sync-card");
  card.dataset.syncUrl = form.dataset.statusUrl;
  const poll = syncWatchers.get(card);
  if (poll) poll();
  else watchSyncCard(card);
}

// Account dialogs keep their native POST, including the full rescan button.
const dashboardForms = document.querySelectorAll(".sync-card form[data-sync-form]");
for (const form of dashboardForms) {
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("[data-sync-button]");
    if (button.disabled) return;
    button.disabled = true;
    const card = form.closest(".sync-card");
    const error = card.querySelector("[data-sync-error]");
    try {
      const payload = await requestSync(form);
      card.querySelector("[data-sync-label]").textContent = payload.message;
      error.textContent = "";
      refreshSyncCard(form);
    } catch (failure) {
      error.textContent = failure.message;
      button.disabled = false;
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
      const payload = await requestSync(syncAllForm);
      const failures = payload.errors || [];
      status.textContent = [payload.message, ...failures.map(item => `${item.account} · ${item.error}`)].join("；");
      for (const form of dashboardForms) {
        form.querySelector("[data-sync-button]").disabled = true;
        refreshSyncCard(form);
      }
    } catch (failure) {
      status.textContent = failure.message;
    } finally {
      submit.disabled = false;
      submit.textContent = label;
    }
  });
}
