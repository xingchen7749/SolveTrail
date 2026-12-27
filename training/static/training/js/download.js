(() => {
  const ipad = navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1;

  async function showRelease(card) {
    const info = card.querySelector("[data-release]");
    if (!info) return;
    if (ipad) {
      card.querySelector("[data-android]").hidden = true;
      card.querySelector("[data-ios]").hidden = false;
      return;
    }
    const status = card.querySelector(".download-status");
    const apk = card.querySelector(".download-apk");
    status.textContent = "正在检查安装包…";
    status.hidden = false;
    try {
      const [response, file] = await Promise.all([
        fetch(info.dataset.release, { cache: "no-store" }),
        fetch(apk.href, { method: "HEAD", cache: "no-store" }),
      ]);
      if (!response.ok || !file.ok) throw new Error();
      const { version, label, size, android, notes, sha256, date } = await response.json();
      if (!version || !android || !date || !/^[0-9a-f]{64}$/i.test(sha256) ||
          !Number.isSafeInteger(size) || size <= 0 || Number(file.headers.get("Content-Length")) !== size) {
        throw new Error();
      }
      const fileSize = size < 1048576 ? Math.round(size / 1024) + " KB" : (size / 1048576).toFixed(1) + " MB";
      info.querySelector("[data-version]").textContent = `v${label || version} · ${fileSize} · Android ${android}+`;
      if (info.querySelector("[data-hash]")) {
        info.querySelector("[data-notes]").textContent = `${date}　${notes || ""}`;
        info.querySelector("[data-hash]").textContent = sha256;
      }
      status.hidden = true;
      apk.hidden = info.hidden = false;
    } catch {
      status.textContent = "安装包暂不可用，请稍后重试。";
    }
  }

  const card = document.querySelector(".download-page .download-card");
  if (card) showRelease(card);
  const link = document.querySelector(".download-link");
  const template = document.getElementById("download-template");
  if (!link || !template || ipad || !window.HTMLDialogElement?.prototype.showModal) return;
  link.setAttribute("aria-haspopup", "dialog");
  link.addEventListener("click", event => {
    if (event.ctrlKey || event.shiftKey || event.altKey || event.metaKey || event.button) return;
    event.preventDefault();
    const dialog = template.content.querySelector("dialog").cloneNode(true);
    document.body.append(dialog);
    dialog.querySelector(".download-close").addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", e => {
      if (e.target === dialog) dialog.close();
    });
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    dialog.showModal();
    showRelease(dialog);
  });
})();
