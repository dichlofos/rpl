// All geometry uses the oriented canvas in pixels, never the squared normalized plane.
export function arrowGeometry(element, canvas) {
  const points = element.points.map(([x, y]) => [x * canvas.width, y * canvas.height])
    .filter((p, i, all) => !i || Math.hypot(p[0] - all[i - 1][0], p[1] - all[i - 1][1]) > 1e-6);
  if (points.length < 2) return { path: "", head: [] };
  let path = `M ${points[0].join(" ")}`;
  let tangent;
  if (element.line_type !== "smooth" || points.length === 2) {
    path += points.slice(1).map(p => ` L ${p.join(" ")}`).join("");
    tangent = subtract(points.at(-1), points.at(-2));
  } else {
    const reflected = (p, q) => [2 * p[0] - q[0], 2 * p[1] - q[1]];
    for (let i = 0; i < points.length - 1; i++) {
      const p1 = points[i], p2 = points[i + 1];
      const p0 = points[i - 1] || reflected(p1, p2);
      const p3 = points[i + 2] || reflected(p2, p1);
      const d01 = Math.sqrt(Math.hypot(...subtract(p1, p0)));
      const d12 = Math.sqrt(Math.hypot(...subtract(p2, p1)));
      const d23 = Math.sqrt(Math.hypot(...subtract(p3, p2)));
      const derivative = (a, b, c, da, db) => a.map((v, k) =>
        d12 * ((b[k] - v) / da - (c[k] - v) / (da + db) + (c[k] - b[k]) / db));
      const m1 = derivative(p0, p1, p2, d01, d12);
      const m2 = derivative(p1, p2, p3, d12, d23);
      const c1 = p1.map((v, k) => v + m1[k] / 3);
      const c2 = p2.map((v, k) => v - m2[k] / 3);
      path += ` C ${c1.join(" ")} ${c2.join(" ")} ${p2.join(" ")}`;
      tangent = m2;
    }
  }
  const end = points.at(-1);
  let length = Math.hypot(...tangent);
  if (length < 1e-8) { tangent = subtract(end, points.at(-2)); length = Math.hypot(...tangent); }
  const unit = tangent.map(v => v / length);
  const size = Math.min(canvas.width, canvas.height) * element.width * 4;
  // Concave dart: tip, two wings and a rear V-notch. Its area centroid
  // is 1/60 ahead of the local origin; recenter it over the line's round cap.
  const outline = [[.85, 0], [-.55, .5], [-.25, 0], [-.55, -.5]];
  const head = outline.map(([along, across]) => [
    end[0] + size * ((along - 1 / 60) * unit[0] - across * unit[1]),
    end[1] + size * ((along - 1 / 60) * unit[1] + across * unit[0]),
  ]);
  return { path, head };
}
function subtract(a, b) { return a.map((v, i) => v - b[i]); }
export function insertNode(element, point, canvas) {
  // Insert between the nearest pair of nodes. No Bezier handles are exposed.
  const p = [point[0] * canvas.width, point[1] * canvas.height];
  let best = Infinity, at = 1;
  for (let i = 1; i < element.points.length; i++) {
    const a = element.points[i - 1].map((v, k) => v * (k ? canvas.height : canvas.width));
    const b = element.points[i].map((v, k) => v * (k ? canvas.height : canvas.width));
    const d = subtract(b, a), delta = subtract(p, a), squared = d[0] ** 2 + d[1] ** 2;
    const t = squared ? Math.max(0, Math.min(1, (delta[0] * d[0] + delta[1] * d[1]) / squared)) : 0;
    const distance = Math.hypot(p[0] - a[0] - t * d[0], p[1] - a[1] - t * d[1]);
    if (distance < best) { best = distance; at = i; }
  }
  element.points.splice(at, 0, point);
  if (element.line_type === "straight") element.line_type = "polyline";
  return at;
}
export function isShortArrow(element, canvas, scale, minimumPixels = 8) {
  const start = element.points[0], end = element.points.at(-1);
  return Math.hypot((end[0] - start[0]) * canvas.width, (end[1] - start[1]) * canvas.height) * scale < minimumPixels;
}
export function pruneEmptyLabels(doc, selected = null) {
  doc.elements = doc.elements.filter(element => element.type !== "label" || element.id === selected || element.text.trim());
}
export function annotationSignature(doc) {
  const comparison = { ...doc };
  pruneEmptyLabels(comparison);
  return JSON.stringify(comparison);
}
export function hasLabels(doc) {
  return doc.elements.some(e => e.type === "label" && e.text.trim());
}
export function svgNode(tag, attrs = {}, text = null) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text !== null) node.textContent = text;
  return node;
}
export function renderAnnotations(svg, doc, { selected = null, nodeIndex = null, scale = 1, editing = false, arrowWeight = 1 } = {}) {
  svg.replaceChildren();
  svg.setAttribute("viewBox", `0 0 ${doc.canvas.width} ${doc.canvas.height}`);
  const minimum = Math.min(doc.canvas.width, doc.canvas.height);
  for (const element of doc.elements) {
    const group = svgNode("g", { "data-element": element.id });
    const light = ["light-label", "white-arrow"].includes(element.style);
    const color = light ? "white" : "#101010", outline = light ? "#101010" : "white";
    if (element.type === "label") {
      const size = minimum * element.size;
      const text = svgNode("text", { x: element.position[0] * doc.canvas.width, y: element.position[1] * doc.canvas.height,
        "font-family": "LRPLAnnotations", "font-size": size, "text-anchor": element.anchor,
        fill: color, stroke: outline, "stroke-width": size * .09, "stroke-linejoin": "round", "paint-order": "stroke fill" });
      element.text.split(/[\n/]/).forEach((line, i) => text.append(svgNode("tspan", { x: element.position[0] * doc.canvas.width,
        dy: i ? size * 1.2 : 0 }, line)));
      group.append(text);
    } else {
      const displayArrow = { ...element, width: element.width * arrowWeight };
      const { path, head } = arrowGeometry(displayArrow, doc.canvas);
      const width = minimum * displayArrow.width;
      for (const [stroke, thickness] of [[outline, width * 1.7], [color, width]]) {
        group.append(svgNode("path", { d: path, fill: "none", stroke, "stroke-width": thickness,
          "stroke-linecap": "round", "stroke-linejoin": "round" }));
      }
      if (head.length) group.append(svgNode("polygon", { points: head.map(p => p.join(",")).join(" "),
        fill: color, stroke: outline, "stroke-width": width * .35, "stroke-linejoin": "round" }));
      if (editing) group.append(svgNode("path", { d: path, fill: "none", stroke: "transparent",
        "stroke-width": Math.max(width * 3, 14 / scale), "pointer-events": "stroke" }));
    }
    svg.append(group);
    if (element.type === "label" && element.text.trim()) {
      // Measure the actual SVG text, including alignment and explicit line breaks.
      const box = group.querySelector("text").getBBox();
      const size = minimum * element.size, padX = size * .18, padY = size * .12;
      if (box.width > 0 && box.height > 0) group.prepend(svgNode("rect", {
        x: box.x - padX, y: box.y - padY, width: box.width + 2 * padX, height: box.height + 2 * padY,
        rx: size * .12, fill: "#707070", "fill-opacity": .55,
      }));
    }
    if (editing && selected === element.id) {
      if (element.type === "arrow") element.points.forEach((p, i) => {
        const circle = svgNode("circle", { cx: p[0] * doc.canvas.width, cy: p[1] * doc.canvas.height,
          r: 6 / scale, fill: i === nodeIndex ? "#ffbd38" : "white", stroke: "#1769d2",
          "stroke-width": 2 / scale, "data-element": element.id, "data-node": i });
        svg.append(circle);
      });
      else {
        const p = element.position;
        svg.append(svgNode("circle", { cx: p[0] * doc.canvas.width, cy: p[1] * doc.canvas.height,
          r: 5 / scale, fill: "#1769d2", "data-element": element.id }));
      }
    }
  }
}
