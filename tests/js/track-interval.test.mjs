import assert from "node:assert/strict";
import { interpolatedTimes, stopCoordinate } from "../../static/js/track-interval.mjs";

const points = [[0, 0, 1000], [1, 0, 2000], [3, 0, 1000]];
assert.deepEqual(interpolatedTimes(points, [10, null, 310]), [10, 110, 310]);
assert.deepEqual(interpolatedTimes([[0, 0], [0, 0], [1, 0], [1, 0]], [0, 0, 9, 9]), [0, 1, 8, 9]);
assert.throws(() => interpolatedTimes(points, [1, 2, 1]));
assert.throws(() => interpolatedTimes(points, [1, 2, 2]));
assert.throws(() => interpolatedTimes(points, [null, 2, 3]));
assert.throws(() => interpolatedTimes(Array(3).fill(points[0]), [1, 2, 3]));
assert.deepEqual(stopCoordinate(points), [1, 0, 1000]);
assert.deepEqual(stopCoordinate([[1, 2], [3, 4]]), [2, 3]);
assert.deepEqual(stopCoordinate([[1, 2, null], [2, 3, 4], [3, 1, 7]]), [2, 2, 5.5]);
