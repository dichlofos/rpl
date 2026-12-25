import { defaults, findAnomalies, compareStart, firstMatchingStart } from "./track-anomalies.mjs?v=start-guide-1";

const fields = {
  startDistance: "Старт, м по карте", startHeight: "Старт, м по высоте",
  speed: "Скорость, м/с", climb: "По вертикали, м/с",
  minDistance: "Смещение, м", minHeight: "Перепад, м", maxSeconds: "Макс. интервал, с",
};
const clock = ms => Number.isFinite(ms) ? new Date(ms).toISOString().slice(11, 19) : "без времени";
const delta = h => h === null ? "" : ` · Δh ${h > 0 ? "+" : ""}${Math.round(h)} м`;

export function anomalyPanel(panel, { markers, segments, focus, remove, cut, showFinish }) {
  const get = name => panel.querySelector(`[data-${name}]`);
  const status = get("scan-status");
  const list = get("issues");
  const scan = get("scan");
  const inputs = thresholdInputs(get("thresholds"), reset);
  let selected = -1;
  let times = [];
  let generation = 0;
  let data;
  let startMode = false;
  const guide = get("start-guide");
  const comparison = get("comparison");
  const candidate = get("candidate");
  function displayFinish() {
    showFinish(startMode && panel.open ? data.previous.coordinate : null, inputs.startDistance.valueAsNumber);
  }
  panel.addEventListener("toggle", displayFinish);
  function reset() {
    startMode = false;
    guide.hidden = true;
    displayFinish();
    generation++;
    scan.disabled = false;
    list.replaceChildren();
    status.textContent = "";
    get("inspect").classList.add("d-none");
    selected = -1;
  }
  function inspect(index, reference, moveMap = true) {
    const points = markers();
    if (!points[index]) return;
    selected = index;
    const [lon, lat, h] = points[index].options.coordinate;
    get("point-info").textContent = `Точка №${index + 1} · ${clock(times[index])} · ${lat.toFixed(5)}, ${lon.toFixed(5)}`
      + (Number.isFinite(h) ? ` · ${Math.round(h)} м` : "");
    get("prev").disabled = index === 0;
    get("next").disabled = index === points.length - 1;
    get("remove").disabled = points.length < 2;
    get("cut").disabled = index === 0;
    get("inspect").classList.remove("d-none");
    comparison.textContent = "";
    if (startMode) {
      reference = data.previous.coordinate;
      const { distance, height, matches } = compareStart(reference, points[index].options.coordinate, readLimits(inputs));
      comparison.className = "small mb-2 fw-semibold " + (matches ? "text-success" : "text-danger");
      comparison.textContent = `От предыдущего финиша: ${Math.round(distance)} м${delta(height)}`
        + (height === null ? " · нет данных о перепаде" : "")
        + (matches ? " · в пределах порогов" : " · превышен порог")
        + (index ? `. При обрезке останутся точка №${index + 1} и все последующие.` : "");
    }
    if (moveMap) focus(points[index], reference);
  }

  function inspectStart(index) {
    list.querySelector(".active")?.classList.remove("active");
    startMode = true;
    displayFinish();
    inspect(index);
  }

  function prepareGuide(previous, limits) {
    guide.hidden = false;
    const points = markers().map(marker => marker.options.coordinate);
    const index = firstMatchingStart(points, times, previous, limits);
    const [lon, lat, height] = previous;
    const description = "Предыдущий финиш: " + lat.toFixed(5) + ", " + lon.toFixed(5)
      + (Number.isFinite(height) ? " · " + Math.round(height) + " м" : "");
    const note = index < 0 && !compareStart(previous, points[0], limits).matches
      ? ". В начале трека не найдено точки в пределах порогов. Проверьте оригинал перед дальнейшей обрезкой."
      : "";
    get("start-note").textContent = description + note;
    get("show-start").onclick = () => inspectStart(0);
    candidate.hidden = index <= 0;
    if (index > 0) {
      candidate.textContent = "Первая точка в допуске · №" + (index + 1) + " · " + clock(times[index]);
      candidate.onclick = () => inspectStart(index);
    }
  }

  async function loadData() {
    if (data) return data;
    const response = await fetch(panel.dataset.url, { cache: "no-store" });
    if (!response.ok || response.redirected) throw new Error("Не удалось получить время точек.");
    return response.json();
  }

  async function search(target) {
    reset();
    const limits = readLimits(inputs);
    if (!limits) return;
    const token = generation;
    scan.disabled = true;
    status.textContent = "Проверяем трек…";
    try {
      const payload = await loadData();
      if (token !== generation) return;
      data = payload;
      times = markers().map(marker => marker.options.changedTime ?? data.times[marker.options.originalIndex]);
      const previous = data.previous?.coordinate;
      if (previous) prepareGuide(previous, limits);
      const { issues, checked } = findAnomalies(segments(), times, previous, limits);
      status.textContent = `Проверено переходов: ${checked}. Найдено: ${issues.length}. `
        + (previous ? `Старт сравнили с финишем «${data.previous.name}».` : "Нет предыдущего трека для сравнения старта.");
      for (const issue of issues) {
        const { index, start } = issue;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "list-group-item list-group-item-action py-1 small";
        button.textContent = issueLabel(issue, times);
        button.dataset.index = index;
        button.addEventListener("click", () => {
          list.querySelector(".active")?.classList.remove("active");
          button.classList.add("active");
          startMode = !!start;
          displayFinish();
          inspect(index, start ? previous : markers()[index - 1].options.coordinate);
        });
        list.append(button);
      }
      if (!target && issues[0]?.start) list.firstElementChild.click();
      if (target) {
        const match = Array.from(list.children).find(button => button.dataset.index === target);
        if (match) {
          match.click();
          match.scrollIntoView({ block: "nearest" });
        } else status.textContent += " Эта точка больше не отмечена.";
      }
    } catch (error) {
      if (token === generation) status.textContent = error.message;
    } finally {
      if (token === generation) scan.disabled = false;
    }
  }
  scan.onclick = () => search();
  get("prev").onclick = () => inspect(selected - 1);
  get("next").onclick = () => inspect(selected + 1);
  get("remove").onclick = () => { if (selected >= 0) remove(markers()[selected]); };
  get("cut").onclick = () => { if (selected > 0) cut(markers()[selected]); };
  return {
    reset, loadData,
    open(query) {
      panel.open = true;
      for (const [key, input] of Object.entries(inputs)) {
        if (query.has(key)) input.value = query.get(key);
      }
      search(query.get("anomaly"));
    },
    selectOnMap(marker) {
      if (selected < 0) return;
      list.querySelector(".active")?.classList.remove("active");
      inspect(markers().indexOf(marker), null, false);
    },
    toggle(active) {
      data = null;
      reset();
      panel.classList.toggle("d-none", !active);
    },
  };
}

export function thresholdInputs(container, reset) {
  const inputs = {};
  for (const [key, title] of Object.entries(fields)) {
    const label = document.createElement("label");
    label.className = "small";
    label.textContent = title;
    const input = document.createElement("input");
    Object.assign(input, { type: "number", min: "0", step: "any", required: true,
      value: defaults[key], className: "form-control form-control-sm" });
    input.style.width = "7rem";
    input.addEventListener("input", reset);
    inputs[key] = input;
    label.append(input);
    container.append(label);
  }

  return inputs;
}

export function readLimits(inputs) {
  const limits = {};
  for (const [key, input] of Object.entries(inputs)) {
    if (!input.reportValidity()) return null;
    limits[key] = input.valueAsNumber;
  }
  return limits;
}

export function issueLabel(issue, times) {
  const { index, start, distance, height, seconds } = issue;
  const reason = start ? "Старт" : [
    issue.fast && `по карте ${(distance / seconds).toFixed(1)} м/с`,
    issue.steep && `по высоте ${(height / seconds).toFixed(1)} м/с`,
  ].filter(Boolean).join(", ");
  return `№${index + 1} · ${clock(times[index])} · ${reason} · ${Math.round(distance)} м`
    + delta(height) + (start ? "" : ` за ${seconds} с`);
}
