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
    if (event.target.matches('.inclusion-form input[type="checkbox"]')) {
      event.target.form.requestSubmit();
    }
  });
  document.addEventListener("submit", event => {
    const form = event.target;
    const action = new URL(event.submitter?.getAttribute("formaction") || form.action, form.action).pathname;
    if (["/match", "/select-report", "/confirm-days"].includes(action)) {
      const button = event.submitter || form.querySelector('button[type="submit"]');
      if (button.disabled) { event.preventDefault(); return; }
      button.disabled = true;
      button.textContent = action === "/confirm-days" ? "Подтверждаем дни…"
        : action === "/select-report" ? "Открываем путешествие…" : "Пересчитываем привязку…";
      return;
    }
    if (!["/set-day", "/set-inclusion", "/choose-similar", "/keep-similar"].includes(action)) return;
    const page = new URLSearchParams(location.search).get("page") || "1";
    const input = form.elements.return_page || document.createElement("input");
    input.type = "hidden";
    input.name = "return_page";
    input.value = page;
    form.append(input);
    try {
      const photoRow = form.closest("[data-photo-row]");
      const day = action === "/set-day" || (action === "/set-inclusion" && photoRow);
      const anchor = day ? photoRow : form.closest(".similarity-row");
      sessionStorage.setItem(storageKey, JSON.stringify({
        path: location.pathname, y: window.scrollY,
        ...(day ? { photo: form.elements.photo_id.value } : { stack: anchor.dataset.stackId }),
        top: anchor.getBoundingClientRect().top,
      }));
    } catch (_) { /* Selection still works without browser storage. */ }
  });
  const dialog = document.querySelector("#photo-preview-dialog");
  if (dialog) {
    const image = dialog.querySelector("img");
    const caption = dialog.querySelector("#photo-preview-caption");
    let opener = null;
    document.addEventListener("click", event => {
      const link = event.target.closest("[data-photo-preview]");
      if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      opener = link;
      image.src = link.href;
      image.alt = link.dataset.filename;
      caption.textContent = link.dataset.filename;
      dialog.showModal();
      document.body.classList.add("preview-open");
    });
    dialog.querySelector("button").addEventListener("click", () => dialog.close());
    dialog.addEventListener("close", () => {
      document.body.classList.remove("preview-open");
      image.removeAttribute("src");
      opener?.focus({ preventScroll: true });
    });
  }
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
  let selected = null;
  let scheduled = false;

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
    let count = 0;
    for (const row of rows) {
      if (!visible.has(row)) continue;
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
      const popup = document.createElement("div");
      const name = document.createElement("strong");
      name.textContent = row.dataset.filename || "Фотография";
      const time = document.createElement("div");
      time.textContent = row.dataset.localTime || "";
      popup.append(name, time);
      marker.bindPopup(popup).addTo(layer);
      const label = document.createElement("span");
      label.textContent = row.dataset.photoKey || row.dataset.filename;
      marker.bindTooltip(label, { permanent: true, direction: "right", offset: [10, 0] });
      marker.on("click", () => {
        select(row);
        row.focus({ preventScroll: true });
      });
      markers.set(row, marker);
      bounds.extend(point);
      count += 1;
    }
    if (selected) select(selected);
    message.hidden = count > 0;
    message.textContent = "У видимых строк нет вычисленных координат.";
    if (count === 1) map.setView(bounds.getCenter(), 17, { animate: false });
    else if (count > 1) map.fitBounds(bounds, { padding: [28, 28], maxZoom: 17, animate: false });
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
  rows.forEach(row => observer.observe(row));
  window.addEventListener("resize", () => map.invalidateSize());
  setTimeout(() => map.invalidateSize(), 0);
})();
"""
