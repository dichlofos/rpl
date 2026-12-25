const key = "rpl-elevation-filter";
const toggle = document.querySelector("[data-elevation-filter]");

export function displayElevations() {
  for (const element of document.querySelectorAll("[data-gpxpy]")) {
    element.textContent = toggle.checked ? element.dataset.filtered : element.dataset.gpxpy;
  }
}

if (toggle) {
  const restore = () => {
    try {
      toggle.checked = localStorage.getItem(key) !== "off";
    } catch {
      toggle.checked = true;
    }
    displayElevations();
  };
  toggle.addEventListener("change", () => {
    displayElevations();
    try {
      localStorage.setItem(key, toggle.checked ? "on" : "off");
    } catch {
      // The switch still works when browser storage is disabled.
    }
  });
  restore();
  window.addEventListener("pageshow", restore);
}
