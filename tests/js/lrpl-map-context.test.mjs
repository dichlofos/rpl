import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
const source = readFileSync(new URL("../../lrpl/results_map.py", import.meta.url), "utf8").split('r"""')[1].split('"""')[0];
let observation, controls, fits = 0;
const map = { setView() { return this; }, fitBounds() { fits++; }, invalidateSize() {} };
const layers = [], labels = [];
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
    querySelectorAll: () => [], addEventListener() {},
    createElement: () => ({ textContent: "", append() {} }),
  },
  L: {
    map: () => map, tileLayer: () => ({ addTo() {} }),
    layerGroup: () => ({ addTo() { return this; }, clearLayers() {} }),
    latLngBounds: () => bounds(false), circleMarker: marker,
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
overview.click();
assert.ok(fits >= 1);
observation([]);
assert.equal(layers[0].features.length, 1);
assert.equal(layers[1].features.length, 1);
console.log("LRPL map: independent track/waypoint layers, safe permanent names and overview passed.");
