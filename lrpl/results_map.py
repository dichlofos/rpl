RESULTS_MAP_JS = r"""
(() => {
  const matchProgress = document.querySelector('[data-match-progress="running"]');
  if (matchProgress) {
    // Keep a full-page refresh as a fallback when JavaScript is unavailable.
    document.querySelector('meta[http-equiv="refresh"]')?.remove();
    const pollMatch = async () => {
      try {
        const response = await fetch("/match-status", { cache: "no-store" });
        if (!response.ok) throw new Error("Status unavailable");
        const job = await response.json();
        if (job.status !== "running") { location.reload(); return; }
        const bar = matchProgress.querySelector("progress");
        if (job.total > 0) {
          bar.max = job.total;
          bar.value = job.current;
        } else {
          bar.removeAttribute("value");
        }
        matchProgress.querySelector("[data-match-message]").textContent = job.message;
        matchProgress.querySelector("[data-match-elapsed]").textContent =
          `Этап ${job.step} из 5 · прошло ${job.elapsed_seconds} с`;
      } catch (_) {
        matchProgress.querySelector("[data-match-elapsed]").textContent =
          "Не удалось обновить статус. Повторяем…";
      }
      window.setTimeout(pollMatch, 1000);
    };
    pollMatch();
  }
  // Mount a stack only when requested; one shared template per stack keeps
  // large batches from duplicating every thumbnail for every member row.
  document.querySelectorAll("details[data-similarity]").forEach(details => {
    details.addEventListener("toggle", () => {
      if (!details.open || details.dataset.loaded) return;
      const template = document.getElementById(details.dataset.similarity);
      details.querySelector(".inline-stack").append(template.content.cloneNode(true));
      details.dataset.loaded = "true";
    });
  });
  const storageKey = "lrpl-similarity-return";
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    sessionStorage.removeItem(storageKey);
    if (saved && saved.path === location.pathname) {
      window.requestAnimationFrame(() => {
        const selector = saved.photo ? "[data-photo-row]" : "[data-stack-id]";
        const anchor = [...document.querySelectorAll(selector)]
          .find(row => saved.photo ? row.dataset.photoId === saved.photo : row.dataset.stackId === saved.stack);
        const y = anchor ? window.scrollY + anchor.getBoundingClientRect().top - saved.top : saved.y;
        window.scrollTo(0, y);
      });
    }
  } catch (_) { /* Storage may be disabled in the browser. */ }
  document.addEventListener("change", event => {
    if (event.target.matches('[data-show-hidden]')) {
      event.target.form.requestSubmit();
      return;
    }
  });
  document.addEventListener("submit", event => {
    const form = event.target;
    const action = new URL(event.submitter?.getAttribute("formaction") || form.action, form.action).pathname;
    if (["/set-frozen", "/set-hidden", "/set-day", "/set-inclusion", "/choose-similar", "/keep-similar", "/confirm-days"].includes(action)
        && new URLSearchParams(location.search).get("show_hidden") === "1") {
      const field = form.elements.show_hidden || document.createElement("input");
      field.type = "hidden"; field.name = "show_hidden"; field.value = "1"; form.append(field);
    }
    if (new URLSearchParams(location.search).get("show_frozen") === "1" && action !== "/") {
      const field = form.elements.show_frozen || document.createElement("input");
      field.type = "hidden"; field.name = "show_frozen"; field.value = "1"; form.append(field);
    }
    if (["/match", "/select-report", "/confirm-days"].includes(action)) {
      const button = event.submitter || form.querySelector('button[type="submit"]');
      if (button.disabled) { event.preventDefault(); return; }
      button.disabled = true;
      button.textContent = action === "/confirm-days" ? "Подтверждаем дни…"
        : action === "/select-report" ? "Открываем путешествие…" : "Пересчитываем привязку…";
      return;
    }
    if (!["/set-frozen", "/set-hidden", "/set-day", "/set-inclusion", "/choose-similar", "/keep-similar"].includes(action)) return;
    const page = new URLSearchParams(location.search).get("page") || "1";
    const input = form.elements.return_page || document.createElement("input");
    input.type = "hidden";
    input.name = "return_page";
    input.value = page;
    form.append(input);
    try {
      const photoRow = form.closest("[data-photo-row]");
      const day = action === "/set-frozen" || action === "/set-hidden" || action === "/set-day" || (action === "/set-inclusion" && photoRow);
      const anchor = day ? photoRow : form.closest(".similarity-row");
      sessionStorage.setItem(storageKey, JSON.stringify({
        path: location.pathname, y: window.scrollY,
        ...(day ? { photo: form.elements.photo_id.value } : { stack: anchor.dataset.stackId }),
        top: anchor.getBoundingClientRect().top,
      }));
    } catch (_) { /* Selection still works without browser storage. */ }
  });
  const element = document.querySelector("#results-map");
  if (!element) return;
  const message = document.querySelector("#results-map-message");
  if (typeof L === "undefined") {
    message.textContent = "Не удалось загрузить Leaflet.";
    message.hidden = false;
    return;
  }

  const map = L.map(element, { preferCanvas: true }).setView([55.75, 37.62], 5);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: "© OpenStreetMap contributors",
    maxZoom: 19,
  }).addTo(map);

  const rows = [...document.querySelectorAll("[data-photo-row]")];
  const visible = new Set();
  const layer = L.layerGroup().addTo(map);
  const markers = new Map();
  const trackLayer = L.geoJSON(null, {
    style: feature => ({ color: ["#1769d2", "#8b4db8", "#16856a", "#cd6519"][feature.properties.position % 4], weight: 3, opacity: .8 }),
    pointToLayer: (feature, point) => L.circleMarker(point, { radius: 4, color: "#1769d2", fillOpacity: 1 }),
    onEachFeature: (feature, line) => {
      const name = document.createElement("span"); name.textContent = feature.properties.name;
      line.bindTooltip(name);
    },
  }).addTo(map);
  const waypointLayer = L.geoJSON(null, {
    pointToLayer: (feature, point) => L.circleMarker(point, { radius: 5, color: "#875100", weight: 2, fillColor: "#ffd36a", fillOpacity: 1 }),
    onEachFeature: (feature, marker) => {
      const name = document.createElement("span"); name.textContent = feature.properties.name;
      marker.bindTooltip(name, { permanent: true, direction: "right", offset: [7, 0] });
      const popup = document.createElement("div");
      const title = document.createElement("strong"); title.textContent = feature.properties.name;
      const description = document.createElement("div"); description.textContent = feature.properties.description;
      popup.append(title, description); marker.bindPopup(popup);
    },
  }).addTo(map);
  L.control.layers(null, { "Фотографии": layer, "Треки": trackLayer, "Путевые точки": waypointLayer }, { collapsed: false }).addTo(map);
  let contextBounds = null;
  let overviewScrollY = null;
  const overview = document.querySelector("#map-overview");
  overview.disabled = true;
  overview.addEventListener("click", () => {
    if (contextBounds?.isValid()) {
      overviewScrollY = window.scrollY;
      map.fitBounds(contextBounds, { padding: [28, 28], maxZoom: 16 });
    }
  });
  fetch("/map-context", { cache: "no-store" }).then(response => {
    if (!response.ok) throw new Error("map context unavailable");
    return response.json();
  }).then(data => {
    trackLayer.addData({ type: "FeatureCollection", features: data.features.filter(feature => feature.properties.kind === "track") });
    waypointLayer.addData({ type: "FeatureCollection", features: data.features.filter(feature => feature.properties.kind === "waypoint") });
    contextBounds = L.latLngBounds([]);
    if (trackLayer.getBounds().isValid()) contextBounds.extend(trackLayer.getBounds());
    if (waypointLayer.getBounds().isValid()) contextBounds.extend(waypointLayer.getBounds());
    overview.disabled = !contextBounds.isValid();
    if (contextBounds.isValid() && ![...visible].some(row => markers.has(row))) map.fitBounds(contextBounds, { padding: [28, 28], maxZoom: 16 });
  }).catch(() => {
    overview.textContent = "Не удалось загрузить треки и точки";
  });
  let selected = null;
  let scheduled = false;

  const photoLabel = row => {
    const label = document.createElement("span");
    label.textContent = row.dataset.caption?.trim() || row.dataset.photoKey || row.dataset.filename;
    label.style.whiteSpace = "normal"; label.style.width = "max-content"; label.style.maxWidth = "660px"; label.style.display = "block";
    return label;
  };
  const positionPhotoLabel = marker => {
    const tooltip = marker.getTooltip(), element = tooltip?.getElement();
    if (!element) return;
    const point = map.latLngToContainerPoint(marker.getLatLng()), viewport = map.getSize();
    if (point.x < 0 || point.x > viewport.x || point.y < 0 || point.y > viewport.y) return;
    element.querySelector("span").style.maxWidth = `${Math.min(660, Math.max(1, viewport.x - 32))}px`;
    const width = element.offsetWidth, height = element.offsetHeight;
    let direction = "right", offset = [10, 0];
    if (point.x + width + 16 > viewport.x) {
      if (point.x - width - 16 >= 0) { direction = "left"; offset = [-10, 0]; }
      else {
        direction = "center";
        const center = Math.min(viewport.x - width / 2 - 8, Math.max(width / 2 + 8, point.x));
        offset = [center - point.x, (point.y < height + 20 ? 1 : -1) * (height / 2 + 12)];
      }
    }
    tooltip.options.direction = direction; tooltip.options.offset = L.point(offset); tooltip.update();
  };
  map.on("moveend overlayadd", () => markers.forEach(positionPhotoLabel));
  const photoPopup = row => {
    const popup = document.createElement("div");
    const name = document.createElement("strong"); name.textContent = row.dataset.caption?.trim() || row.dataset.filename || "Фотография";
    const file = document.createElement("div"); file.textContent = row.dataset.filename || "";
    const time = document.createElement("div"); time.textContent = row.dataset.localTime || "";
    if (row.dataset.caption?.trim()) popup.append(name, file, time);
    else popup.append(name, time);
    return popup;
  };
  document.addEventListener("lrpl:caption-saved", event => {
    for (const row of rows) {
      if (row.dataset.photoId !== event.detail.photoId) continue;
      row.dataset.caption = event.detail.text;
      const marker = markers.get(row);
      if (marker) { marker.setTooltipContent(photoLabel(row)); marker.setPopupContent(photoPopup(row)); positionPhotoLabel(marker); }
    }
  });

  const select = row => {
    selected = row;
    rows.forEach(candidate => candidate.classList.toggle("selected-photo", candidate === row));
    for (const [candidate, marker] of markers) {
      const active = candidate === row;
      marker.setRadius(active ? 11 : 7);
      marker.setStyle({ fillColor: active ? "#1769d2" : "#d62929", weight: active ? 3 : 2 });
      const label = marker.getTooltip()?.getElement();
      if (label) {
        label.style.zIndex = active ? "1000" : "0";
        label.classList.toggle("selected-photo-label", active);
      }
      if (active) marker.bringToFront();
    }
  };
  rows.forEach(row => {
    row.addEventListener("click", () => {
      select(row);
    });
    row.addEventListener("keydown", event => {
      if (event.target !== row || !["Enter", " "].includes(event.key)) return;
      event.preventDefault();
      select(row);
    });
  });

  const update = () => {
    scheduled = false;
    layer.clearLayers();
    markers.clear();
    const bounds = L.latLngBounds([]);
    let visibleCount = 0;
    for (const row of rows) {
      if (!visible.has(row) && !("frozenMap" in row.dataset)) continue;
      const latitude = Number(row.dataset.latitude);
      const longitude = Number(row.dataset.longitude);
      if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) continue;
      const point = [latitude, longitude];
      const marker = L.circleMarker(point, {
        radius: 7,
        color: "#fff",
        weight: 2,
        fillColor: "#d62929",
        fillOpacity: 0.95,
      });
      marker.bindPopup(photoPopup(row)).addTo(layer);
      marker.bindTooltip(photoLabel(row), { permanent: true, direction: "right", offset: [10, 0] });
      marker.on("click", () => {
        select(row);
        row.focus({ preventScroll: true });
      });
      markers.set(row, marker);
      positionPhotoLabel(marker);
      if (visible.has(row)) {
        bounds.extend(point);
        visibleCount += 1;
      }
    }
    if (selected) select(selected);
    message.hidden = markers.size > 0;
    message.textContent = "У видимых строк нет вычисленных координат.";
    if (overviewScrollY === null || Math.abs(window.scrollY - overviewScrollY) > 2) {
      overviewScrollY = null;
      if (visibleCount === 1) map.setView(bounds.getCenter(), 17, { animate: false });
      else if (visibleCount > 1) map.fitBounds(bounds, { padding: [28, 28], maxZoom: 17, animate: false });
    }
  };

  const scheduleUpdate = () => {
    if (scheduled) return;
    scheduled = true;
    window.requestAnimationFrame(update);
  };
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (entry.isIntersecting) visible.add(entry.target);
      else visible.delete(entry.target);
    }
    scheduleUpdate();
  }, { threshold: 0.05 });
  rows.forEach(row => { if (!row.hidden) observer.observe(row); });
  scheduleUpdate();
  window.addEventListener("resize", () => map.invalidateSize());
  setTimeout(() => map.invalidateSize(), 0);
})();
"""
