import { distanceMeters } from "./track-distance.mjs";

const heightChange = (a, b) => Number.isFinite(a[2]) && Number.isFinite(b[2]) ? b[2] - a[2] : null;

export const defaults = {
  startDistance: 100, startHeight: 50, speed: 4, climb: 2, minDistance: 30, minHeight: 25, maxSeconds: 30,
};

export function compareStart(previous, point, limits = defaults) {
  const distance = distanceMeters(previous, point);
  const height = heightChange(previous, point);
  const matches = distance <= limits.startDistance
    && (height === null || Math.abs(height) <= limits.startHeight);
  return { distance, height, matches };
}

// Only look near the start. A return to camp later in the day is not a trim target.
export function firstMatchingStart(points, times, previous, limits = defaults) {
  if (!Number.isFinite(times[0])) return -1;
  for (let i = 0; i < points.length; i++) {
    if (!Number.isFinite(times[i]) || times[i] < times[0] || times[i] - times[0] > 900000) break;
    if (compareStart(previous, points[i], limits).matches) return i;
  }
  return -1;
}

// Times and result indices refer to the current, flattened editor geometry.
export function findAnomalies(segments, times, previous, limits = defaults) {
  const issues = [];
  let index = 0;
  let checked = 0;
  for (const segment of segments) {
    for (let i = 0; i < segment.length; i++, index++) {
      const point = segment[i];
      if (!index && previous) {
        const { distance, height, matches } = compareStart(previous, point, limits);
        if (!matches) {
          issues.push({ index, distance, height, start: true });
        }
      }
      if (!i || !Number.isFinite(times[index]) || !Number.isFinite(times[index - 1])) continue;
      const seconds = (times[index] - times[index - 1]) / 1000;
      if (seconds <= 0 || seconds > limits.maxSeconds) continue;
      checked++;
      const distance = distanceMeters(segment[i - 1], point);
      const height = heightChange(segment[i - 1], point);
      const fast = distance > Math.max(limits.minDistance, limits.speed * seconds);
      const steep = Math.abs(height) > Math.max(limits.minHeight, limits.climb * seconds);
      if (fast || steep) issues.push({ index, seconds, distance, height, fast, steep });
    }
  }
  return { issues, checked };
}
