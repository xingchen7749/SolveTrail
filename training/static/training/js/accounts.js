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
