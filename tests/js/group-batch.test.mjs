import assert from "node:assert/strict";
import { previewTrack } from "../../static/js/group-batch.mjs";
import { defaults } from "../../static/js/track-anomalies.mjs";

const data = {
  geometry: { type: "MultiLineString", coordinates: [
    [[71, 39, 3700], [71.001, 39, 3300], [71, 39, 2700]],
    [[72, 39, 2730], [72.001, 39, 2700]],
  ] },
  previous: { coordinate: [71, 39, 2700] }, version: "v1",
  times: [0, 10000, 20000, 21000, 61000],
};
const original = structuredClone(data);
const result = previewTrack(data, defaults, 3, 5);
assert.deepEqual(result.plan, { version: "v1", indices: [0, 2, 3, 4] });
assert.deepEqual(result.issues.map(i => i.index), [0, 1, 2]);
assert.equal(result.checked, 2);
assert.ok(result.after > 85 && result.after < 87);
assert.ok(Math.abs(result.before - 3 * result.after) < 0.001);
assert.deepEqual(data, original);
console.log("Group preview: original anomalies, retained indices, distance and gaps passed.");
