(() => {
  const form = document.querySelector("#appearance-form");
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");

  const reset = form.querySelector("[data-reset]");

  function preview() {
    const mode = form.elements.mode.value || "system";
    root.dataset.mode = mode;
    const active = mode === "system" ? (system.matches ? "dark" : "light") : mode;
    reset.dataset.schemeTarget = active;
    reset.textContent = active === "light" ? "恢复浅色默认配色" : "恢复深色默认配色";
    for (const group of form.querySelectorAll("[data-scheme]")) {
      const scheme = group.dataset.scheme;
      group.hidden = scheme !== active && !group.querySelector("input:invalid");
      for (const input of group.querySelectorAll("[data-color]")) {
        const name = input.dataset.color;
        if (input.validity.valid) {
          const color = input.value || input.placeholder;
          input.previousElementSibling.value = color;
          const property = `--${scheme}-${name}`;
          if (name === "heatmap" && !input.value) root.style.removeProperty(property);
          else root.style.setProperty(property, color);
        }
      }
    }
  }

  for (const picker of form.querySelectorAll('[type="color"]')) {
    picker.hidden = false;
    picker.addEventListener("input", () => { picker.nextElementSibling.value = picker.value; });
  }
  reset.hidden = false;
  reset.addEventListener("click", () => {
    const group = form.querySelector(`[data-scheme="${reset.dataset.schemeTarget}"]`);
    for (const input of group.querySelectorAll("[data-color]")) input.value = "";
    preview();
  });
  form.addEventListener("input", preview);
  system.addEventListener("change", preview);
  preview();
})();
