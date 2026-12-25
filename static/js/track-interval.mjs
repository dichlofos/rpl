import { distanceMeters } from "./track-distance.mjs";

export function intervalStats(points, times) {
  const start = times[0];
  const end = times.at(-1);
  if (points.length < 2 || points.length !== times.length ||
      !Number.isSafeInteger(start) || !Number.isSafeInteger(end) || end <= start) {
    throw new Error("Нужны две границы с возрастающими отметками времени.");
  }
  const distances = [0];
  for (let i = 1; i < points.length; i++) {
    distances.push(distances[i - 1] + distanceMeters(points[i - 1], points[i]));
  }
  return { start, end, distances, length: distances.at(-1) };
}

export function interpolatedTimes(points, times) {
  const { start, end, distances, length } = intervalStats(points, times);
  if (points.length < 3 || !length || end - start < points.length - 1) {
    throw new Error("Нужны промежуточные точки, ненулевая длина и хотя бы 1 мс на шаг.");
  }
  const result = [start];
  for (let i = 1; i < points.length - 1; i++) {
    const time = start + Math.round((end - start) * distances[i] / length);
    // Keep timestamps strictly increasing even for coincident coordinates.
    result.push(Math.max(result.at(-1) + 1, Math.min(time, end - (points.length - 1 - i))));
  }
  result.push(end);
  return result;
}

function median(values) {
  values.sort((a, b) => a - b);
  const mid = Math.floor(values.length / 2);
  return values.length % 2 ? values[mid] : (values[mid - 1] + values[mid]) / 2;
}

export function stopCoordinate(points) {
  const elevations = points.map(p => p[2]).filter(Number.isFinite);
  const result = [median(points.map(p => p[0])), median(points.map(p => p[1]))];
  if (elevations.length) result.push(median(elevations));
  return result;
}
