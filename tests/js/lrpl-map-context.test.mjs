import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
const source = readFileSync(new URL("../../lrpl/results_map.py", import.meta.url), "utf8").split('r"""')[1].split('"""')[0];
let observation, controls, fits = 0, centers = 0;
const map = { setView() { centers++; return this; }, fitBounds() { fits++; }, invalidateSize() {}, on() {} };
const layers = [], labels = [], handlers = {};
let photoMarker;
const row = { dataset: { photoId: "photo-1", latitude: "55", longitude: "37", caption: "Название фотографии", photoKey: "12345678", filename: "photo.jpg" },
  addEventListener() {}, classList: { toggle() {} }, focus() {} };
const bounds = valid => ({ isValid: () => valid, extend() { valid = true; }, getCenter: () => [0, 0] });
const marker = () => ({ bindTooltip(label, options) { labels.push({ label, options }); return this; }, bindPopup() { return this; } });
const overview = { disabled: false, addEventListener(name, callback) { this.click = callback; } };
const message = {};
const feature = (kind, name, geometry) => ({ type: "Feature", properties: { kind, name, position: 0, description: "description" }, geometry });
const data = { type: "FeatureCollection", features: [feature("track", "Маршрут", { type: "LineString", coordinates: [[37, 55], [38, 56]] }),
  feature("waypoint", "Перевал <script>", { type: "Point", coordinates: [37.8, 55.8] })] };
vm.runInNewContext(source, {
  document: {
    querySelector: selector => ({ "#results-map": {}, "#results-map-message": message, "#map-overview": overview })[selector] || null,
    querySelectorAll: selector => selector === "[data-photo-row]" ? [row] : [], addEventListener(name, callback) { handlers[name] = callback; },
    createElement: () => ({ textContent: "", style: {}, append() {} }),
  },
  L: {
    map: () => map, tileLayer: () => ({ addTo() {} }),
    layerGroup: () => ({ addTo() { return this; }, clearLayers() {} }),
    latLngBounds: () => bounds(false), circleMarker: () => {
      photoMarker = { ...marker(), addTo() { return this; }, on() { return this; },
        getTooltip() { return null; }, setTooltipContent(node) { this.caption = node.textContent; }, setPopupContent(node) { this.popup = node; } };
      return photoMarker;
    },
    geoJSON: (_, options) => {
      const layer = { features: [], addTo() { return this; }, getBounds() { return bounds(this.features.length > 0); },
        addData(collection) { this.features.push(...collection.features); collection.features.forEach(f => options.onEachFeature(f, marker())); } };
      layers.push(layer); return layer;
    },
    control: { layers: (_, overlays) => { controls = overlays; return { addTo() {} }; } },
  },
  fetch: async url => { assert.equal(url, "/map-context"); return { ok: true, json: async () => data }; },
  window: { requestAnimationFrame: callback => callback(), addEventListener() {} },
  sessionStorage: { getItem: () => null, removeItem() {} },
  location: { pathname: "/" },
  IntersectionObserver: class { constructor(callback) { observation = callback; } observe() {} },
  setTimeout: callback => callback(),
});
await new Promise(setImmediate);
assert.equal(layers[0].features[0].properties.kind, "track");
assert.equal(layers[1].features[0].properties.kind, "waypoint");
assert.equal(labels[1].label.textContent, "Перевал <script>");
assert.equal(labels[1].options.permanent, true);
assert.deepEqual(Object.keys(controls), ["Фотографии", "Треки", "Путевые точки"]);
assert.equal(overview.disabled, false);
observation([{ target: row, isIntersecting: true }]);
assert.equal(labels.at(-1).label.textContent, "Название фотографии");
assert.equal(labels.at(-1).label.style.maxWidth, "660px");
assert.equal(labels.at(-1).label.style.width, "max-content");
handlers["lrpl:caption-saved"]({ detail: { photoId: "photo-1", text: "Новое название <script>" } });
assert.equal(photoMarker.caption, "Новое название <script>");
assert.equal(row.dataset.caption, "Новое название <script>");
handlers["lrpl:caption-saved"]({ detail: { photoId: "photo-1", text: "" } });
assert.equal(photoMarker.caption, "12345678");
overview.click();
assert.ok(fits >= 1);
observation([]);
assert.equal(layers[0].features.length, 1);
assert.equal(layers[1].features.length, 1);
console.log("LRPL map: independent track/waypoint layers, safe permanent names and overview passed.");
row.dataset.frozenMap = "";
const labelCount = labels.length;
const previousCenters = centers, previousFits = fits;
observation([{ target: row, isIntersecting: false }]);
assert.equal(centers, previousCenters);
assert.equal(fits, previousFits);
assert.ok(labels.length > labelCount); // Frozen markers survive even with no visible table row.
assert.equal(labels.at(-1).label.textContent, "12345678");
console.log("LRPL frozen photos: marker remains on the map outside visible rows passed.");
