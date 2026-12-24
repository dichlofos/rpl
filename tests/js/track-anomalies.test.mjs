import assert from "node:assert/strict";
import { findAnomalies, defaults, firstMatchingStart, compareStart } from "../../static/js/track-anomalies.mjs";

const a = [71, 39, 2700];
const b = [71, 39, 2760];
const c = [71.001, 39];
const segments = [[a, b], [c, a]];
const before = structuredClone(segments);
const { issues, checked } = findAnomalies(segments, [0, 10000, 11000, 12000], [71, 39, 3762]);
assert.deepEqual(issues.map(i => i.index), [0, 1, 3]);
assert.equal(checked, 2);
assert.equal(issues[0].height, -1062);
assert.equal(issues[1].steep, true);
assert.equal(issues[2].fast, true);
assert.equal(issues[2].height, null);
assert.deepEqual(segments, before);
assert.equal(findAnomalies([[a]], [null], [71.01, 39]).issues[0].start, true);
assert.deepEqual(findAnomalies([], [], a).issues, []);
for (const times of [[0, null], [null, 1000], [1000, 1], [1, 1], [0, 30001]]) {
  assert.equal(findAnomalies([[a, c]], times).checked, 0);
}
assert.equal(findAnomalies([[a, b]], [0, 30000]).issues.length, 0);
assert.equal(findAnomalies([[a, b]], [0, 30000], null, { ...defaults, climb: 1 }).issues.length, 1);
assert.equal(findAnomalies([[a, [71.0001, 39, 2725]]], [0, 100]).issues.length, 0);
console.log("Track anomalies: start, speed, thresholds, missing data and segments passed.");

const camp = [71, 39, 3200];
const far = [71.01, 39, 3200];
const high = [71, 39, 4000];
const near = [71, 39.0001, 3202];
assert.equal(firstMatchingStart([high, far, near], [0, 1000, 2000], camp), 2);
assert.equal(firstMatchingStart([far, near], [0, 900001], camp), -1);
assert.equal(firstMatchingStart([far, near], [0, null], camp), -1);
assert.equal(firstMatchingStart([near], [0], camp), 0);
assert.equal(compareStart(camp, near, { ...defaults, startHeight: 1 }).matches, false);
assert.equal(compareStart(camp, near, { ...defaults, startDistance: 1 }).matches, false);
assert.equal(compareStart(camp, [71, 39]).height, null);
assert.equal(compareStart(camp, near).height, 2);
