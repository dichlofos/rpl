import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../../lrpl/results_map.py", import.meta.url), "utf8")
  .split('r"""')[1].split('"""')[0];
const handlers = {};
const toggles = [];
let mounts = 0;
let stored = JSON.stringify({ path: "/", stack: "group", top: 80, y: 900 });
const scrolls = [];
const details = {
  open: false,
  dataset: { similarity: "stack-group" },
  addEventListener: (name, callback) => toggles.push(callback),
  querySelector: () => ({ append: () => mounts++ }),
};
const row = { dataset: { stackId: "group" }, getBoundingClientRect: () => ({ top: 400 }) };
const document = {
  querySelectorAll: selector => selector.startsWith("details") ? [details] : [row],
  querySelector: () => null, // Exercise review even if Leaflet is unavailable.
  getElementById: () => ({ content: { cloneNode: () => ({}) } }),
  addEventListener: (name, callback) => handlers[name] = callback,
  createElement: () => ({}),
};
vm.runInNewContext(source, {
  document, URL, URLSearchParams,
  location: { pathname: "/", search: "?page=2" },
  window: { scrollY: 200, requestAnimationFrame: cb => cb(), scrollTo: (x, y) => scrolls.push(y) },
  sessionStorage: {
    getItem: () => stored,
    removeItem: () => stored = null,
    setItem: (key, value) => stored = value,
  },
});
assert.deepEqual(scrolls, [520]); // Restore relative to the surviving representative.
assert.equal(mounts, 0);
toggles[0]();
assert.equal(mounts, 0);
details.open = true;
toggles[0]();
toggles[0]();
assert.equal(mounts, 1);
let input;
handlers.submit({ target: {
  action: "http://127.0.0.1:8123/choose-similar",
  elements: { stack_id: { value: "group" } },
  closest: () => row,
  append: value => input = value,
} });
assert.equal(input.name, "return_page");
assert.equal(input.value, "2");
assert.deepEqual(JSON.parse(stored), { path: "/", y: 200, stack: "group", top: 400 });
console.log("LRPL review: lazy stacks, page and scroll restoration passed.");

// Confirming a day reuses the existing page field and anchors the photo row.
const pageInput = { value: "2" };
handlers.submit({ target: {
  action: "http://127.0.0.1:8123/set-day",
  elements: { photo_id: { value: "photo-one" }, return_page: pageInput },
  closest: selector => {
    assert.equal(selector, "[data-photo-row]");
    return row;
  },
  append: value => assert.equal(value, pageInput),
} });
assert.deepEqual(JSON.parse(stored), { path: "/", y: 200, photo: "photo-one", top: 400 });

// Restore the same viewport offset even if content above the photo changes.
row.dataset.photoId = "photo-one";
scrolls.length = 0;
vm.runInNewContext(source, {
  document, URL, URLSearchParams,
  location: { pathname: "/", search: "?page=2" },
  window: { scrollY: 0, requestAnimationFrame: cb => cb(), scrollTo: (x, y) => scrolls.push(y) },
  sessionStorage: { getItem: () => stored, removeItem: () => stored = null,
    setItem: (key, value) => stored = value },
});
assert.deepEqual(scrolls, [0]);
console.log("LRPL day confirmation: page field and photo position restoration passed.");

let submitted = false;
handlers.submit({ target: {
  action: "http://127.0.0.1:8123/set-inclusion",
  elements: { photo_id: { value: "photo-one" }, return_page: pageInput },
  closest: () => row,
  append: () => {},
} });
assert.equal(JSON.parse(stored).photo, "photo-one");
console.log("LRPL report inclusion: button submission and position preservation passed.");

const matchButton = { disabled: false, textContent: "Привязать фотографии" };
let prevented = 0;
const matchEvent = {
  target: { action: "http://127.0.0.1:8123/match", querySelector: () => matchButton },
  preventDefault: () => prevented++,
};
handlers.submit(matchEvent);
assert.equal(matchButton.disabled, true);
assert.equal(matchButton.textContent, "Пересчитываем привязку…");
handlers.submit(matchEvent);
assert.equal(prevented, 1);
console.log("LRPL matching: progress label and duplicate submission prevention passed.");

const openButton = { disabled: false };
handlers.submit({ target: {
  action: "http://127.0.0.1:8123/select-report",
  querySelector: () => openButton,
} });
assert.equal(openButton.disabled, true);
assert.equal(openButton.textContent, "Открываем путешествие…");
console.log("LRPL report opening: visible loading state passed.");

const normalButton = { disabled: false, formAction: "http://127.0.0.1:8123/", getAttribute: () => null };
handlers.submit({ target: { action: "http://127.0.0.1:8123/match" }, submitter: normalButton });
assert.equal(normalButton.disabled, true);
console.log("LRPL matching: submitter without action override passed.");

const progressBar = { max: 1, value: 0 };
const progressMessage = {};
const progressElapsed = {};
const progressPanel = { querySelector: selector => ({
  progress: progressBar,
  "[data-match-message]": progressMessage,
  "[data-match-elapsed]": progressElapsed,
})[selector] };
const polls = [];
let refreshRemoved = false;
let reloaded = false;
let statusCalls = 0;
vm.runInNewContext(source, {
  document: {
    querySelector: selector => selector === '[data-match-progress="running"]' ? progressPanel
      : selector === 'meta[http-equiv="refresh"]' ? { remove: () => refreshRemoved = true } : null,
    querySelectorAll: () => [], addEventListener: () => {},
  },
  URL, URLSearchParams,
  location: { pathname: "/", reload: () => reloaded = true },
  sessionStorage: { getItem: () => null, removeItem: () => {} },
  window: { setTimeout: (callback, delay) => polls.push({ callback, delay }) },
  fetch: async url => {
    assert.equal(url, "/match-status");
    statusCalls++;
    return { ok: true, json: async () => statusCalls === 1
      ? { status: "running", step: 1, current: 200, total: 1000, message: "Проверяем: 200 из 1000", elapsed_seconds: 2 }
      : { status: "complete" } };
  },
});
await new Promise(setImmediate);
assert.equal(refreshRemoved, true);
assert.equal(progressBar.max, 1000);
assert.equal(progressBar.value, 200);
assert.equal(progressMessage.textContent, "Проверяем: 200 из 1000");
assert.equal(polls[0].delay, 1000);
await polls[0].callback();
assert.equal(reloaded, true);
console.log("LRPL live progress: photo counts, one-second polling and completion passed.");

const confirmButton = { disabled: false };
const confirmEvent = {
  target: { action: "http://127.0.0.1:8123/confirm-days", querySelector: () => confirmButton },
  preventDefault: () => prevented++,
};
handlers.submit(confirmEvent);
assert.equal(confirmButton.disabled, true);
assert.equal(confirmButton.textContent, "Подтверждаем дни…");
const preventedBefore = prevented;
handlers.submit(confirmEvent);
assert.equal(prevented, preventedBefore + 1);
console.log("LRPL day confirmation: busy label and duplicate prevention passed.");

// The visibility checkbox submits immediately; later actions preserve the filter and day.
vm.runInNewContext(source, {
  document, URL, URLSearchParams,
  location: { pathname: "/", search: "?page=2&show_hidden=1" },
  window: { scrollY: 200, requestAnimationFrame: cb => cb(), scrollTo: () => {} },
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
});
submitted = false;
handlers.change({ target: {
  matches: selector => selector === '[data-show-hidden]',
  form: { requestSubmit: () => submitted = true },
} });
assert.equal(submitted, true);
for (const action of ["set-hidden", "set-day", "set-inclusion", "choose-similar"]) {
  const fields = [];
  handlers.submit({ target: {
    action: `http://127.0.0.1:8123/${action}`,
    elements: { photo_id: { value: "photo-one" }, stack_id: { value: "group" } },
    closest: () => row,
    append: field => fields.push(field),
  } });
  assert.equal(fields.find(field => field.name === "show_hidden").value, "1");
  assert.equal(fields.find(field => field.name === "return_page").value, "2");
}
console.log("LRPL hidden photos: checkbox submission and filter/day preservation passed.");
vm.runInNewContext(source, {
  document, URL, URLSearchParams,
  location: { pathname: "/", search: "?page=2&show_frozen=1&show_hidden=1" },
  window: { scrollY: 200, requestAnimationFrame: cb => cb(), scrollTo: () => {} },
  sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
});
const frozenFields = [];
handlers.submit({ target: {
  action: "http://127.0.0.1:8123/set-frozen",
  elements: { photo_id: { value: "photo-one" } },
  closest: () => row,
  append: field => frozenFields.push(field),
} });
assert.equal(frozenFields.find(field => field.name === "show_frozen").value, "1");
assert.equal(frozenFields.find(field => field.name === "show_hidden").value, "1");
assert.equal(frozenFields.find(field => field.name === "return_page").value, "2");
console.log("LRPL freeze: both filters and selected day survive toggle passed.");
