import { renderAnnotations, insertNode, pruneEmptyLabels, isShortArrow, annotationSignature } from "/assets/annotation-geometry.mjs?v=slash-lines-1";
import { captionId, defaultCaption, hasCaption, renderPhotoCaption, snapCaption } from "/assets/photo-caption.mjs?v=3";

const dialog = document.querySelector("#photo-preview-dialog");
const q = selector => dialog.querySelector(selector);
const viewport = q(".editor-viewport"), stage = q(".editor-stage"), svg = q("svg"), image = q("img");
const textInput = q("[data-editor-text]"), status = q("[data-editor-status]");
const autosave = q("[data-editor-autosave]");
const autosaveKey = "lrpl-editor-autosave";
try { autosave.checked = localStorage.getItem(autosaveKey) === "1"; }
catch (_) { /* Keep the preference for this page if storage is unavailable. */ }
function updateSaveControls() {
  q("[data-editor-save]").hidden = autosave.checked;
  q("[data-editor-cancel]").hidden = autosave.checked;
}
autosave.addEventListener("change", () => {
  updateSaveControls();
  try { localStorage.setItem(autosaveKey, autosave.checked ? "1" : "0"); }
  catch (_) { /* Storage is optional. */ }
});
updateSaveControls();
const csrf = dialog.dataset.csrf;
const latestDocs = new Map();
let doc, source, revision, photoId, opener, captionContext, saved = "", selected = null, nodeIndex = null;
let tool = "select", history = [], future = [], zoom = 1, scale = 1, gesture = null;
let busy = false, loading = false, sourceChanged = false, pan = false, space = false, generation = 0, lastTap = null;
const clone = value => JSON.parse(JSON.stringify(value));
const selectedElement = () => selected === captionId ? doc?.caption : doc?.elements.find(e => e.id === selected);
const dirty = () => !!doc && annotationSignature(doc) !== saved;
function checkpoint(before = doc) {
  history.push(clone(before));
  if (history.length > 100) history.shift();
  future = [];
}
function chooseTool(value) {
  tool = value; pan = false;
  q("[data-editor-pan]").setAttribute("aria-pressed", "false");
  dialog.querySelectorAll("[data-editor-tool]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.editorTool === tool)));
}
function properties() {
  const element = selectedElement();
  textInput.disabled = !element || element.type !== "label";
  textInput.value = element?.type === "label" ? element.text : "";
  q("[data-editor-size]").disabled = !!element && element.type !== "label";
  q("[data-editor-line]").disabled = !element || element.type !== "arrow";
  if (element) {
    q("[data-editor-style]").value = ["light-label", "white-arrow"].includes(element.style) ? "light" : "dark";
    if (element.type === "label") { q("[data-editor-size]").value = element.size; q("[data-editor-anchor]").value = element.anchor; }
    else if (selected !== captionId) q("[data-editor-line]").value = element.line_type;
    if (selected === captionId) q("[data-editor-size]").value = element.size;
  }
}
function draw(updateProperties = true) {
  if (!doc) return;
  pruneEmptyLabels(doc, selected);
  renderAnnotations(svg, doc, { selected, nodeIndex, scale, editing: true });
  renderPhotoCaption(svg, doc, captionContext, { selected, scale });
  q("[data-editor-undo]").disabled = !history.length || busy || loading;
  q("[data-editor-redo]").disabled = !future.length || busy || loading;
  q("[data-editor-delete]").disabled = !selected || selected === captionId || busy || loading;
  q("[data-editor-save]").disabled = busy || loading;
  if (updateProperties) {
    properties();
    q("[data-photo-caption]").value = doc.caption.text;
    q("[data-caption-dock]").value = doc.caption.dock;
  }
  q("[data-photo-caption]").disabled = busy || loading;
  q("[data-caption-dock]").disabled = busy || loading;
  const element = selectedElement();
  textInput.disabled = busy || loading || element?.type !== "label";
  q("[data-editor-style]").disabled = busy || loading;
  q("[data-editor-size]").disabled = busy || loading || (!!element && element.type !== "label" && selected !== captionId);
  q("[data-editor-line]").disabled = busy || loading || element?.type !== "arrow";
  q("[data-editor-anchor]").disabled = busy || loading || element?.type !== "label";
  dialog.querySelectorAll("[data-editor-order]").forEach(button => button.disabled = busy || loading || !element || selected === captionId);
}
function resize(center = null) {
  if (!doc) return;
  const fit = Math.min((viewport.clientWidth - 8) / doc.canvas.width, (viewport.clientHeight - 8) / doc.canvas.height);
  scale = Math.max(.001, fit) * zoom;
  stage.style.width = `${doc.canvas.width * scale}px`;
  stage.style.height = `${doc.canvas.height * scale}px`;
  stage.style.margin = "0 auto";
  q("[data-editor-scale]").textContent = `${Math.round(zoom * 100)}%`;
  if (center) {
    viewport.scrollLeft = center[0] * scale - viewport.clientWidth / 2;
    viewport.scrollTop = center[1] * scale - viewport.clientHeight / 2;
  }
  draw(false);
}
function setZoom(value) {
  const center = [(viewport.scrollLeft + viewport.clientWidth / 2) / scale, (viewport.scrollTop + viewport.clientHeight / 2) / scale];
  zoom = Math.max(1, Math.min(12, value));
  resize(center);
}
function point(event) {
  const rect = svg.getBoundingClientRect();
  return [Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
    Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height))];
}
async function closeEditor() {
  if (busy) return;
  if (autosave.checked) {
    endGesture();
    if (dirty() && !(await saveEditor())) return;
  } else if (dirty() && !window.confirm("Отбросить несохранённые изменения?")) {
    return;
  }
  dialog.close();
}
async function openEditor(link) {
  if (dialog.open) return;
  opener = link;
  photoId = new URL(link.href).pathname.split("/").at(-1);
  const attempt = ++generation;
  doc = null; saved = ""; history = []; future = []; selected = null; nodeIndex = null;
  loading = true; busy = false; gesture = null; space = false; pan = false;
  q("[data-editor-pan]").setAttribute("aria-pressed", "false");
  q("#photo-editor-caption").textContent = link.dataset.filename || "Фото";
  status.textContent = "Открываем фотографию…";
  q("[data-editor-save]").disabled = true;
  image.removeAttribute("src"); svg.replaceChildren();
  dialog.showModal(); document.body.classList.add("preview-open");
  chooseTool("select");
  try {
    const response = await fetch(`/annotations/${photoId}`, { cache: "no-store" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Не удалось прочитать аннотации");
    if (attempt !== generation || !dialog.open) return;
    doc = data.document; doc.caption ||= defaultCaption(); captionContext = data.display; revision = data.revision; source = data.source; sourceChanged = data.source_changed;
    if (sourceChanged) {
      status.textContent = "Фото изменилось. Проверьте расположение подписей перед сохранением.";
      doc = { ...doc, ...source };
    } else status.textContent = "";
    saved = annotationSignature(doc);
    image.src = `/editor-image/${photoId}`; image.alt = link.dataset.filename || "";
    zoom = 1; viewport.scrollLeft = 0; viewport.scrollTop = 0;
    loading = false; resize(); draw();
    viewport.focus();
  } catch (error) {
    if (attempt !== generation) return;
    loading = false; status.textContent = error.message;
  }
}
document.addEventListener("click", event => {
  const link = event.target.closest("[data-photo-preview]");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault(); openEditor(link);
});
dialog.addEventListener("cancel", event => { event.preventDefault(); closeEditor(); });
dialog.addEventListener("close", () => {
  if (dialog.open) return; // A queued close event must not cancel a newly opened photo.
  generation++; doc = null; gesture = null; space = false;
  document.body.classList.remove("preview-open"); image.removeAttribute("src");
  opener?.focus({ preventScroll: true });
});
function hitBackdrop(event) {
  const bounds = dialog.getBoundingClientRect();
  return event.target === dialog && (event.clientX < bounds.left || event.clientX >= bounds.right ||
    event.clientY < bounds.top || event.clientY >= bounds.bottom);
}
let backdropPressed = false;
dialog.addEventListener("pointerdown", event => { backdropPressed = hitBackdrop(event); });
dialog.addEventListener("pointercancel", () => { backdropPressed = false; });
dialog.addEventListener("click", event => {
  if (autosave.checked && backdropPressed && hitBackdrop(event)) closeEditor();
  backdropPressed = false;
});
q("[data-editor-close]").addEventListener("click", closeEditor);
q("[data-editor-cancel]").addEventListener("click", closeEditor);
dialog.querySelectorAll("[data-editor-tool]").forEach(button => button.addEventListener("click", () => chooseTool(button.dataset.editorTool)));
dialog.querySelectorAll("[data-editor-zoom]").forEach(button => button.addEventListener("click", () => {
  if (!doc) return;
  const action = button.dataset.editorZoom;
  if (action === "fit") { zoom = 1; resize(); viewport.scrollLeft = viewport.scrollTop = 0; }
  else setZoom(zoom * (action === "in" ? 1.4 : 1 / 1.4));
}));
q("[data-editor-pan]").addEventListener("click", () => {
  pan = !pan; q("[data-editor-pan]").setAttribute("aria-pressed", String(pan));
});
viewport.addEventListener("wheel", event => {
  if (!doc || event.ctrlKey || event.metaKey) return;
  event.preventDefault(); setZoom(zoom * (event.deltaY < 0 ? 1.15 : 1 / 1.15));
}, { passive: false });
new ResizeObserver(() => { if (dialog.open && doc) resize(); }).observe(viewport);
svg.addEventListener("pointerdown", event => {
  if (!doc || busy || loading || event.button > 1) return;
  const start = point(event);
  if (pan || space || event.button === 1) {
    gesture = { pan: true, x: event.clientX, y: event.clientY, left: viewport.scrollLeft, top: viewport.scrollTop };
  } else {
    const hit = event.target.closest("[data-element]");
    const target = hit?.dataset.element === captionId ? doc.caption : doc.elements.find(e => e.id === hit?.dataset.element);
    if (target && tool === "select") {
      const targetId = hit.dataset.element;
      const now = performance.now();
      const double = lastTap && lastTap.id === targetId && now - lastTap.time < 450
        && Math.hypot(event.clientX - lastTap.x, event.clientY - lastTap.y) < 8;
      lastTap = { id: targetId, time: now, x: event.clientX, y: event.clientY };
      if (double && !event.target.hasAttribute("data-node")) {
        lastTap = null; selected = targetId;
        if (targetId === captionId) { draw(); q("[data-photo-caption]").focus(); q("[data-photo-caption]").select(); }
        else if (target.type === "label") { draw(); textInput.focus(); textInput.select(); }
        else if (target.points.length < 64) { checkpoint(); nodeIndex = insertNode(target, start, doc.canvas); draw(); }
        event.preventDefault(); return;
      }
      selected = targetId;
      nodeIndex = event.target.hasAttribute("data-node") ? Number(event.target.dataset.node) : null;
      gesture = { before: clone(doc), start, selected, nodeIndex };
      if (selected === captionId) {
        const block = svg.querySelector("[data-caption-block]").dataset;
        gesture.captionBox = { x: Number(block.x), y: Number(block.y), width: Number(block.width), height: Number(block.height) };
      }
      chooseTool("select");
    } else if (tool === "text") {
      if (doc.elements.length >= 200) { status.textContent = "Допускается не более 200 элементов."; return; }
      checkpoint();
      const element = { id: crypto.randomUUID(), type: "label", position: start, text: "", anchor: "start",
        style: q("[data-editor-style]").value === "light" ? "light-label" : "dark-label", size: Number(q("[data-editor-size]").value) || .04 };
      doc.elements.push(element); selected = element.id; nodeIndex = null; chooseTool("select");
      event.preventDefault(); // Keep the pointer's default focus action from taking focus back.
      draw();
      textInput.focus();
      return;
    } else if (["straight", "polyline", "smooth"].includes(tool)) {
      if (doc.elements.length >= 200) { status.textContent = "Допускается не более 200 элементов."; return; }
      const before = clone(doc);
      const element = { id: crypto.randomUUID(), type: "arrow", points: [start, start.slice()], line_type: tool,
        style: q("[data-editor-style]").value === "light" ? "white-arrow" : "dark-arrow", width: .004 };
      doc.elements.push(element); selected = element.id; nodeIndex = 1;
      gesture = { before, start, selected, nodeIndex: 1, creating: true };
    } else { selected = null; nodeIndex = null; draw(); return; }
  }
  event.preventDefault(); svg.setPointerCapture(event.pointerId); draw();
});
svg.addEventListener("pointermove", event => {
  if (!gesture || !doc) return;
  if (lastTap && Math.hypot(event.clientX - lastTap.x, event.clientY - lastTap.y) > 4) lastTap = null;
  if (gesture.pan) {
    viewport.scrollLeft = gesture.left - event.clientX + gesture.x;
    viewport.scrollTop = gesture.top - event.clientY + gesture.y; return;
  }
  const p = point(event), element = selectedElement();
  if (!element) return;
  if (selected === captionId) {
    const box = gesture.captionBox;
    const dimensions = [box.width / doc.canvas.width, box.height / doc.canvas.height];
    element.position = [box.x / doc.canvas.width, box.y / doc.canvas.height].map((v, k) => Math.max(0, Math.min(1 - dimensions[k], v + p[k] - gesture.start[k])));
    element.dock = snapCaption(element.position, dimensions);
    q("[data-caption-dock]").value = element.dock;
    status.textContent = element.dock === "free" ? "Свободное положение подписи" : "Подпись привязана к углу фотографии";
  } else if (gesture.nodeIndex !== null) element.points[gesture.nodeIndex] = p;
  else {
    const original = gesture.before.elements.find(e => e.id === selected);
    const originalPoints = original.type === "label" ? [original.position] : original.points;
    const delta = p.map((v, k) => Math.max(-Math.min(...originalPoints.map(n => n[k])),
      Math.min(1 - Math.max(...originalPoints.map(n => n[k])), v - gesture.start[k])));
    const moved = originalPoints.map(n => n.map((v, k) => v + delta[k]));
    if (element.type === "label") element.position = moved[0]; else element.points = moved;
  }
  draw(false);
});
function endGesture(cancel = false) {
  if (!gesture) return;
  const old = gesture; gesture = null;
  if (old.pan || !doc) return;
  const element = selectedElement();
  const tiny = old.creating && isShortArrow(element, doc.canvas, scale);
  if (cancel || tiny) { doc = old.before; selected = null; nodeIndex = null; }
  else if (JSON.stringify(doc) !== JSON.stringify(old.before)) { checkpoint(old.before); if (old.creating) chooseTool("select"); }
  draw();
}
svg.addEventListener("pointerup", () => endGesture());
svg.addEventListener("pointercancel", () => endGesture(true));
function undo(redo = false) {
  if (!doc || busy) return;
  const from = redo ? future : history, to = redo ? history : future;
  if (!from.length) return;
  to.push(clone(doc)); doc = from.pop(); selected = doc.elements.find(e => e.type === "label" && !e.text.trim())?.id || null; nodeIndex = null; draw();
}
q("[data-editor-undo]").addEventListener("click", () => undo());
q("[data-editor-redo]").addEventListener("click", () => undo(true));
function removeSelected() {
  const element = selectedElement(); if (!element || busy || selected === captionId) return;
  checkpoint();
  if (nodeIndex !== null && element.type === "arrow" && element.points.length > 2) {
    element.points.splice(nodeIndex, 1); nodeIndex = null;
  } else { doc.elements = doc.elements.filter(e => e.id !== selected); selected = null; nodeIndex = null; }
  draw();
}
q("[data-editor-delete]").addEventListener("click", removeSelected);
dialog.querySelectorAll("[data-editor-order]").forEach(button => button.addEventListener("click", () => {
  if (!selected || busy || !doc) return;
  const index = doc.elements.findIndex(e => e.id === selected);
  const next = index + (button.dataset.editorOrder === "front" ? 1 : -1);
  if (next < 0 || next >= doc.elements.length) return;
  checkpoint(); [doc.elements[index], doc.elements[next]] = [doc.elements[next], doc.elements[index]]; draw(false);
}));
textInput.addEventListener("beforeinput", () => { if (selectedElement()) checkpoint(); });
textInput.addEventListener("input", () => {
  const element = selectedElement(); if (element?.type !== "label") return;
  element.text = textInput.value; draw(false);
});
for (const [selector, update] of [
  ["[data-editor-style]", (e, value) => e.style = (e.type === "label" || selected === captionId) ? `${value}-label` : value === "light" ? "white-arrow" : "dark-arrow"],
  ["[data-editor-anchor]", (e, value) => { if (e.type === "label") e.anchor = value; }],
  ["[data-editor-size]", (e, value) => { if (e.type === "label" || selected === captionId) e.size = Number(value); }],
  ["[data-editor-line]", (e, value) => { if (e.type === "arrow") { e.line_type = value; if (value === "straight") e.points = [e.points[0], e.points.at(-1)]; } }],
]) q(selector).addEventListener("change", event => { const element = selectedElement(); if (!element) return; checkpoint(); update(element, event.target.value); nodeIndex = null; draw(); });
q("[data-caption-select]").addEventListener("click", () => { if (!doc || busy) return; selected = captionId; nodeIndex = null; chooseTool("select"); draw(); });
q("[data-photo-caption]").addEventListener("beforeinput", () => { if (doc && !busy) checkpoint(); });
q("[data-photo-caption]").addEventListener("input", event => {
  if (!doc || busy) return;
  doc.caption.text = event.target.value; selected = captionId; nodeIndex = null; chooseTool("select"); properties(); draw(false);
});
q("[data-caption-dock]").addEventListener("change", event => {
  if (!doc || busy) return;
  checkpoint(); doc.caption.dock = event.target.value;
  if (doc.caption.dock === "free") {
    const block = svg.querySelector("[data-caption-block]").dataset;
    doc.caption.position = [Number(block.x) / doc.canvas.width, Number(block.y) / doc.canvas.height];
  }
  selected = captionId; nodeIndex = null; chooseTool("select"); draw();
});
dialog.addEventListener("keydown", event => {
  if (event.key === "Escape") return;
  if (event.target.closest("input,textarea,select,[contenteditable=true]")) return;
  if (event.ctrlKey || event.metaKey) {
    if (event.code === "KeyZ") { event.preventDefault(); undo(event.shiftKey); }
    return;
  }
  if (event.altKey || !doc || busy || loading) return;
  const tools = { KeyT: "text", KeyA: "straight", KeyC: "smooth", KeyV: "select" };
  if (tools[event.code]) { event.preventDefault(); chooseTool(tools[event.code]); }
  if (["Delete", "Backspace"].includes(event.key)) { event.preventDefault(); removeSelected(); }
  if (event.code === "Space" && !event.target.closest("button")) { event.preventDefault(); space = true; }
});
dialog.addEventListener("keyup", event => { if (event.code === "Space") space = false; });
window.addEventListener("blur", () => { space = false; endGesture(true); });
window.addEventListener("beforeunload", event => { if (dialog.open && dirty()) { event.preventDefault(); event.returnValue = ""; } });
function updateThumbnails(id, document, display) {
  latestDocs.set(id, clone(document));
  for (const art of documentRoot.querySelectorAll(".photo-art[data-annotation-photo]")) {
    if (art.dataset.annotationPhoto !== id) continue;
    art.dataset.annotationDoc = JSON.stringify(document);
    if (display) art.dataset.annotationContext = JSON.stringify(display);
    paintArt(art);
  }
  for (const warning of documentRoot.querySelectorAll("[data-annotation-warning]")) {
    if (warning.dataset.annotationWarning === id) warning.hidden = hasCaption(document);
  }
  for (const row of documentRoot.querySelectorAll("[data-photo-row]")) {
    if (row.dataset.photoId !== id) continue;
    row.dataset.caption = document.caption.text;
    const title = row.querySelector("[data-photo-title]");
    if (title) title.textContent = document.caption.text;
  }
  documentRoot.dispatchEvent(new CustomEvent("lrpl:caption-saved", { detail: { photoId: id, text: document.caption.text } }));
}
const documentRoot = document;
documentRoot.addEventListener("submit", event => {
  const form = event.target;
  if (!form.matches('form[action="/set-hidden"]') || form.elements.hidden.value !== "1") return;

  const photoId = form.elements.photo_id.value;
  const art = form.closest(".member, [data-photo-row]")?.querySelector("[data-annotation-doc]");
  const annotations = latestDocs.get(photoId) || (art && JSON.parse(art.dataset.annotationDoc));
  if (annotations && (hasCaption(annotations) || annotations.elements.length > 0) &&
      !window.confirm("На фото есть аннотации. Скрыть фото?")) {
    event.preventDefault();
    event.stopPropagation();
  }
}, { capture: true });

async function saveEditor() {
  if (!doc || busy || loading) return false;
  endGesture(); pruneEmptyLabels(doc); if (!selectedElement()) selected = null; busy = true; draw(false); status.textContent = "Сохраняем локально…";
  try {
    const response = await fetch(`/annotations/${photoId}`, { method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
      body: JSON.stringify({ revision, document: doc }) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Не удалось сохранить");
    doc = data.document; captionContext = data.display; revision = data.revision; sourceChanged = false; saved = annotationSignature(doc);
    updateThumbnails(photoId, doc, captionContext); status.textContent = "Сохранено локально";
    return true;
  } catch (error) {
    status.textContent = `${error.message} Правки остаются в окне редактора.`;
    return false;
  } finally { busy = false; draw(false); }
}
q("[data-editor-save]").addEventListener("click", saveEditor);
function paintArt(art) {
  const image = art.querySelector("img");
  if (!image.complete || !image.naturalWidth) {
    if (!art.dataset.captionLoadBound) { art.dataset.captionLoadBound = "true"; image.addEventListener("load", () => paintArt(art), { once: true }); }
    return;
  }
  try {
    let document = latestDocs.get(art.dataset.annotationPhoto) || JSON.parse(art.dataset.annotationDoc);
    if (document.canvas.width === 1 && document.canvas.height === 1) document = { ...document, canvas: { width: image.naturalWidth, height: image.naturalHeight } };
    const overlay = art.querySelector("svg");
    renderAnnotations(overlay, document, { arrowWeight: 2 });
    renderPhotoCaption(overlay, document, JSON.parse(art.dataset.annotationContext));
  } catch (_) { /* A missing annotation must not hide a photo. */ }
}
function paintThumbnails(root) {
  if (root.matches?.(".photo-art[data-annotation-doc]")) paintArt(root);
  for (const art of root.querySelectorAll(".photo-art[data-annotation-doc]")) paintArt(art);
}
paintThumbnails(documentRoot);
new MutationObserver(records => {
  for (const record of records) for (const node of record.addedNodes) if (node.nodeType === 1) paintThumbnails(node);
}).observe(documentRoot.body, { childList: true, subtree: true });
dialog.dataset.editorReady = "true";

// Font loading can change glyph metrics after the first SVG measurement.
document.fonts.addEventListener("loadingdone", () => {
  if (dialog.open && doc) draw(false);
  paintThumbnails(documentRoot);
});
