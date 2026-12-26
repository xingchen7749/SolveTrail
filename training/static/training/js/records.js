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
