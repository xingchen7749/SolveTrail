const editor = document.querySelector("[data-avatar-editor]");
const form = editor.closest("form");
const { avatar, crop_zoom: zoom, crop_x: horizontal, crop_y: vertical } = form.elements;
const preview = editor.querySelector(".avatar-preview");
const canvas = preview.querySelector("canvas");
const context = canvas.getContext("2d");
const statusText = form.querySelector("[data-avatar-status]");
let photo;
let drag;

function cropSide() {
  return Math.max(1, Math.min(photo.naturalWidth, photo.naturalHeight) * 100 / zoom.valueAsNumber);
}

function draw() {
  if (!photo) return;
  const side = cropSide();
  const left = (photo.naturalWidth - side) * horizontal.valueAsNumber / 100;
  const top = (photo.naturalHeight - side) * vertical.valueAsNumber / 100;
  context.clearRect(0, 0, canvas.width, canvas.height);
  context.drawImage(photo, left, top, side, side, 0, 0, canvas.width, canvas.height);
}

function loadPhoto() {
  const file = avatar.files[0];
  photo = drag = null;
  preview.hidden = true;
  editor.hidden = !file;
  statusText.hidden = true;
  zoom.value = 100;
  horizontal.value = vertical.value = 50;
  avatar.setCustomValidity("");
  if (!file) return;
  if (file.size > 5 * 1024 * 1024) {
    avatar.setCustomValidity("头像文件不能超过 5 MB。");
    avatar.reportValidity();
    editor.hidden = true;
    return;
  }
  const image = new Image();
  const url = URL.createObjectURL(file);
  image.onload = () => {
    URL.revokeObjectURL(url);
    if (avatar.files[0] !== file) return;
    if (image.naturalWidth * image.naturalHeight > 16000000) {
      avatar.setCustomValidity("头像不能超过 1600 万像素。");
      avatar.reportValidity();
      editor.hidden = true;
      return;
    }
    photo = image;
    preview.hidden = false;
    draw();
  };
  image.onerror = () => {
    URL.revokeObjectURL(url);
    if (avatar.files[0] !== file) return;
    statusText.textContent = "浏览器无法预览此图片，仍可使用滑块设置裁剪范围。";
    statusText.hidden = false;
  };
  image.src = url;
}

avatar.addEventListener("change", loadPhoto);
editor.addEventListener("input", draw);
canvas.addEventListener("pointerdown", event => {
  if (!photo || event.button !== 0 || drag) return;
  canvas.setPointerCapture(event.pointerId);
  drag = { id: event.pointerId, x: event.clientX, y: event.clientY,
    horizontal: horizontal.valueAsNumber, vertical: vertical.valueAsNumber };
});
canvas.addEventListener("pointermove", event => {
  if (!drag || drag.id !== event.pointerId) return;
  const side = cropSide();
  const scale = side / canvas.getBoundingClientRect().width;
  if (photo.naturalWidth > side) {
    horizontal.value = drag.horizontal - (event.clientX - drag.x) * scale * 100 / (photo.naturalWidth - side);
  }
  if (photo.naturalHeight > side) {
    vertical.value = drag.vertical - (event.clientY - drag.y) * scale * 100 / (photo.naturalHeight - side);
  }
  draw();
});
canvas.addEventListener("lostpointercapture", () => { drag = null; });
if (!editor.querySelector(".errorlist")) loadPhoto();
