import { thresholdInputs, readLimits, issueLabel } from "./anomaly-panel.mjs?v=batch-1";
import { findAnomalies } from "./track-anomalies.mjs";
import { routeSegments } from "./track-geometry.mjs";
import { retainedPointIndices } from "./track-simplify.mjs";
import { buildElevationProfile } from "./track-elevation.mjs?v=5";

export function previewTrack(data, limits, windowSize, distance) {
  const segments = routeSegments(data.geometry);
  const { checked, issues } = findAnomalies(segments, data.times, data.previous?.coordinate, limits);
  const indices = retainedPointIndices(segments, windowSize, distance);
  const keep = new Set(indices);
  let index = 0;
  const reduced = segments.map(segment => segment.filter(() => keep.has(index++)));
  return {
    checked, issues, times: data.times, count: index,
    plan: { version: data.version, indices },
    before: buildElevationProfile(segments).distance,
    after: buildElevationProfile(reduced).distance,
  };
}

const km = meters => (meters / 1000).toFixed(2);
const pair = (a, b) => a === b ? a : `${a} → ${b}`;
const cell = (row, value) => {
  const td = row.insertCell();
  if (value !== undefined) td.textContent = value;
  return td;
};

function setup(panel) {
  const get = name => panel.querySelector(`[data-${name}]`);
  const body = panel.querySelector("tbody");
  const footer = panel.querySelector("tfoot");
  const controls = panel.querySelector("fieldset");
  const progress = get("progress");
  const all = get("all");
  const only = get("only");
  const save = get("save");
  const windowInput = get("window");
  const distanceInput = get("distance");
  const tracks = [...document.querySelectorAll("[data-batch-url]")];
  const inputs = thresholdInputs(get("limits"), reset);
  let rows = [];

  function reset() {
    rows = [];
    progress.textContent = "";
    get("error").textContent = "";
    get("results").hidden = true;
    body.replaceChildren();
    footer.replaceChildren();
  }

  async function submit(items, saveChanges) {
    const response = await fetch(panel.dataset.url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": panel.querySelector("[name=csrfmiddlewaretoken]").value },
      body: JSON.stringify({ tracks: Object.fromEntries(items.map(item => [item.id, item.plan])), save: saveChanges }),
    });
    if (response.redirected) throw new Error("Войдите в систему заново.");
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Ошибка обработки треков.");
    return result;
  }

  function selected() {
    return rows.filter(r => !r.row.hidden && r.box.checked && !r.box.disabled);
  }

  function refresh() {
    for (const r of rows) r.row.hidden = only.checked && !r.error && !r.issues.length;
    const visible = rows.filter(r => !r.row.hidden && !r.box.disabled);
    const chosen = selected();
    all.disabled = visible.length === 0;
    all.checked = chosen.length > 0 && chosen.length === visible.length;
    all.indeterminate = chosen.length > 0 && !all.checked;
    save.disabled = !chosen.length;
    save.textContent = `Сохранить сглаживание (${chosen.length})`;
    footer.replaceChildren();
    const total = footer.insertRow();
    const items = chosen.length ? chosen : rows.filter(r => !r.error && !r.row.hidden);
    const sum = fn => items.reduce((n, item) => n + fn(item), 0);
    cell(total);
    cell(total, `${chosen.length ? "Выбрано" : "Итого"}: ${items.length}`);
    cell(total, sum(r => r.issues.length));
    cell(total, pair(sum(r => r.count), sum(r => r.plan.indices.length)));
    for (const fn of [r => r, r => r.lengths]) {
      cell(total, pair(km(sum(r => fn(r).before)), km(sum(r => fn(r).after))));
    }
  }

  function render(item, limits) {
    const row = item.row = body.insertRow();
    const box = item.box = document.createElement("input");
    box.type = "checkbox";
    box.disabled = !!item.error || item.plan.indices.length === item.count;
    box.setAttribute("aria-label", item.link.textContent);
    box.onchange = refresh;
    cell(row).append(box);
    const link = item.link.cloneNode(true);
    link.target = "_blank";
    cell(row).append(link);
    const status = cell(row);
    if (item.error) {
      status.colSpan = 4;
      status.textContent = "Не удалось проверить трек";
      status.className = "text-danger";
      return;
    }
    if (item.issues.length) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.className = "fw-semibold text-danger";
      summary.textContent = `Найдено: ${item.issues.length}`;
      details.append(summary);
      for (const issue of item.issues) {
        const a = document.createElement("a");
        a.className = "d-block small my-1";
        a.target = "_blank";
        const url = new URL(link.href);
        url.search = new URLSearchParams({ anomaly: issue.index, ...limits });
        a.href = url.href;
        a.textContent = issueLabel(issue, item.times);
        details.append(a);
      }
      status.append(details);
    } else status.textContent = item.checked ? "Нет" : "Нет пар для проверки";
    cell(row, pair(item.count, item.plan.indices.length));
    cell(row, pair(km(item.before), km(item.after)));
    cell(row, pair(km(item.lengths.before), km(item.lengths.after)));
  }

  windowInput.oninput = distanceInput.oninput = reset;
  only.onchange = refresh;
  all.onchange = () => {
    for (const r of rows) if (!r.row.hidden && !r.box.disabled) r.box.checked = all.checked;
    refresh();
  };
  get("preview").onclick = async () => {
    reset();
    const limits = readLimits(inputs);
    if (!limits || !windowInput.reportValidity() || !distanceInput.reportValidity()) return;
    controls.disabled = true;
    try {
      let completed = 0;
      const queue = tracks.values();
      const worker = async () => {
        for (const track of queue) {
          const item = { id: track.dataset.groupTrack, link: track.querySelector("a") };
          rows.push(item);
          try {
            const response = await fetch(track.dataset.batchUrl, { cache: "no-store" });
            if (!response.ok) throw new Error();
            Object.assign(item, previewTrack(await response.json(), limits, windowInput.valueAsNumber, distanceInput.valueAsNumber));
          } catch {
            item.error = true;
          }
          progress.textContent = `Проверка: ${++completed} из ${tracks.length}`;
        }
      };
      await Promise.all([worker(), worker(), worker()]);
      const valid = rows.filter(r => !r.error);
      if (!valid.length) throw new Error(tracks.length ? "Не удалось получить данные треков." : "В группе нет треков с точками.");
      const lengths = await submit(valid, false);
      for (const item of valid) item.lengths = lengths[item.id];
      const flagged = valid.filter(r => r.issues.length);
      const count = flagged.reduce((n, r) => n + r.issues.length, 0);
      progress.textContent = `Проверено: ${valid.length} из ${tracks.length}. С предупреждениями: ${flagged.length}. Всего предупреждений: ${count}.`;
      for (const item of rows) render(item, limits);
      get("results").hidden = false;
      refresh();
    } catch (error) {
      progress.textContent = error.message;
    } finally {
      controls.disabled = false;
    }
  };
  save.onclick = async () => {
    const items = selected();
    if (!items.length || !confirm(`Заменить рабочие версии треков (${items.length}) сглаженными? Архивные оригиналы сохранятся. Промежуточные правки отдельно не архивируются.`)) return;
    controls.disabled = true;
    get("error").textContent = "Сохранение…";
    try {
      await submit(items, true);
      location.reload();
    } catch (error) {
      get("error").textContent = error.message;
      controls.disabled = false;
    }
  };
}

if (typeof document !== "undefined") {
  const panel = document.querySelector("[data-batch]");
  if (panel) setup(panel);
}
