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
