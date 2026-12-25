import { intervalStats, interpolatedTimes, stopCoordinate } from "./track-interval.mjs";

const stamp = ms => Number.isFinite(ms) ? new Date(ms).toISOString().slice(11, 23) : "без времени";
export function intervalPanel(editor, { markers, selected, loadData, highlight, apply }) {
  const get = name => editor.querySelector(`[data-${name}]`);
  const panel = get("interval");
  const info = get("interval-info");
  const from = get("from");
  const to = get("to");
  const retime = get("retime");
  const collapse = get("collapse");
  let first, last, range, data;
  let generation = 0;
  const time = marker => marker.options.changedTime ?? data?.times[marker.options.originalIndex];

  function selection() {
    const point = selected();
    from.disabled = to.disabled = !point;
    const label = marker => marker ? " №" + (markers().indexOf(marker) + 1) : "";
    from.textContent = "Начало" + label(first);
    to.textContent = "Конец" + label(last);
  }
  function reset() {
    generation++;
    first = last = range = null;
    retime.disabled = collapse.disabled = true;
    highlight([]);
    info.textContent = "";
    selection();
    panel.classList.toggle("d-none", markers().length < 2);
  }
  async function preview() {
    const token = ++generation;
    range = null;
    retime.disabled = collapse.disabled = true;
    selection();
    highlight(first && last ? [] : [first, last].filter(Boolean));
    if (!first || !last) {
      info.textContent = first ? "Выберите конец интервала." : "Выберите начало интервала.";
      return;
    }
    const all = markers();
    const a = all.indexOf(first);
    const b = all.indexOf(last);
    if (a < 0 || b <= a || first.options.segmentIndex !== last.options.segmentIndex) {
      info.textContent = "Конец должен быть после начала в том же сегменте GPX.";
      return;
    }
    const slice = all.slice(a, b + 1);
    highlight(slice);
    info.textContent = "Загружаем время точек…";
    try {
      const loaded = await loadData();
      if (token !== generation) return;
      data = loaded;
      const coords = slice.map(m => m.options.coordinate);
      const times = slice.map(time);
      const { start, end, length } = intervalStats(coords, times);
      range = { slice, coords, times };
      info.textContent = `${stamp(start)} – ${stamp(end)} UTC · ${slice.length} точек · ${Math.round(length)} м · ${(length * 1000 / (end - start)).toFixed(2)} м/с`;
      collapse.disabled = false;
      retime.disabled = slice.length < 3 || !length || end - start < slice.length - 1;
    } catch (error) {
      if (token === generation) info.textContent = error.message;
    }
  }
  from.onclick = () => { first = selected(); preview(); };
  to.onclick = () => { last = selected(); preview(); };
  get("clear-range").onclick = reset;
  retime.onclick = () => {
    const { slice, coords, times } = range;
    const updated = interpolatedTimes(coords, times);
    for (let i = 1; i < slice.length - 1; i++) slice[i].options.changedTime = updated[i];
    apply([]);
    info.textContent = "Время перераспределено. Координаты и высоты сохранены. Изменения пока не записаны.";
  };
  collapse.onclick = () => {
    const { slice, coords } = range;
    const center = stopCoordinate(coords);
    for (const marker of [slice[0], slice.at(-1)]) {
      const { coordinate } = marker.options;
      coordinate.splice(0, coordinate.length, ...center);
      marker.setLatLng([center[1], center[0]]);
      if (center.length > 2) marker.options.changedHeight = center[2];
    }
    apply(slice.slice(1, -1));
    info.textContent = "Привал свёрнут. Время прихода и ухода сохранено. Изменения пока не записаны.";
  };
  return {
    selection, reset,
    toggle(active) {
      data = null;
      reset();
      panel.classList.toggle("d-none", !active);
    },
    area(points) {
      reset();
      panel.open = true;
      if (points.length < 2 || markers().indexOf(points.at(-1)) - markers().indexOf(points[0]) + 1 !== points.length) {
        info.textContent = "Выделите один непрерывный участок трека из двух или более точек.";
        return;
      }
      first = points[0];
      last = points.at(-1);
      preview();
    },
  };
}
