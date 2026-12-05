import { svgNode } from "./annotation-geometry.mjs?v=clean-baseline-1";
export const captionId = "__caption__";
export const defaultCaption = () => ({ text: "", dock: "bottom-left", position: [0, 0], style: "light-label", size: .04 });
export const hasCaption = doc => !!doc.caption?.text.trim();
export function captionPosition(caption, canvas, width, height) {
  const right = caption.dock.endsWith("right"), bottom = caption.dock.startsWith("bottom");
  if (caption.dock !== "free") return [right ? canvas.width - width : 0, bottom ? canvas.height - height : 0];
  return [Math.max(0, Math.min(canvas.width - width, caption.position[0] * canvas.width)),
    Math.max(0, Math.min(canvas.height - height, caption.position[1] * canvas.height))];
}
export function snapCaption(position, dimensions, threshold = .025) {
  const [x, y] = position, [w, h] = dimensions;
  if (x <= threshold && y <= threshold) return "top-left";
  if (x >= 1 - w - threshold && y <= threshold) return "top-right";
  if (x <= threshold && y >= 1 - h - threshold) return "bottom-left";
  if (x >= 1 - w - threshold && y >= 1 - h - threshold) return "bottom-right";
  return "free";
}
export function roundedCaptionPath(width, height, radius, dock) {
  const tl = dock === "free" || dock === "bottom-right" ? radius : 0;
  const tr = dock === "free" || dock === "bottom-left" ? radius : 0;
  const br = dock === "free" || dock === "top-left" ? radius : 0;
  const bl = dock === "free" || dock === "top-right" ? radius : 0;
  return `M ${tl} 0 H ${width - tr} Q ${width} 0 ${width} ${tr} V ${height - br} Q ${width} ${height} ${width - br} ${height} H ${bl} Q 0 ${height} 0 ${height - bl} V ${tl} Q 0 0 ${tl} 0 Z`;
}
export function wrapCaption(text, maxWidth, measure) {
  const lines = [];
  for (const paragraph of text.split("\n")) {
    let line = "";
    for (let word of paragraph.split(/\s+/).filter(Boolean)) {
      if (line && measure(`${line} ${word}`) > maxWidth) { lines.push(line); line = ""; }
      while (measure(word) > maxWidth && Array.from(word).length > 1) {
        const chars = Array.from(word); let low = 1, high = chars.length;
        while (low < high) { const mid = Math.ceil((low + high) / 2); if (measure(chars.slice(0, mid).join("")) <= maxWidth) low = mid; else high = mid - 1; }
        lines.push(chars.slice(0, low).join("")); word = chars.slice(low).join("");
      }
      line = line ? `${line} ${word}` : word;
    }
    lines.push(line);
  }
  return lines;
}
export function renderPhotoCaption(svg, doc, display, { selected = null, scale = 1 } = {}) {
  const caption = doc.caption || defaultCaption(), canvas = doc.canvas;
  const group = svgNode("g", { "data-element": captionId, "data-caption-block": "" });
  svg.append(group);
  const probe = svgNode("text", { "font-family": "LRPLAnnotations" }); group.append(probe);
  const measure = text => { probe.textContent = text; return probe.getComputedTextLength(); };
  let size = Math.min(canvas.width, canvas.height) * caption.size;
  let lines, width, height, padding, small, dateWidth, textWidth, bodyHeight, dateHeight, gap;
  const hasText = !!caption.text.trim();
  for (let attempt = 0; attempt < 80; attempt++) {
    padding = size * .2; small = size * (hasText ? .48 : .6); gap = hasText ? size * .35 : 0;
    probe.setAttribute("font-size", small);
    dateWidth = hasText ? Math.max(measure(display.date), measure(display.time)) : measure(`${display.date} ${display.time}`);
    dateHeight = small * (hasText ? 2.3 : 1.15);
    probe.setAttribute("font-size", size);
    lines = hasText ? wrapCaption(caption.text, Math.max(size, canvas.width - 2 * padding - dateWidth - gap), measure) : [];
    textWidth = Math.max(0, ...lines.map(measure)); bodyHeight = lines.length * size * 1.2;
    width = dateWidth + gap + textWidth + 2 * padding;
    height = 2 * padding + Math.max(bodyHeight, dateHeight);
    if (height <= canvas.height * .95 && width <= canvas.width) break;
    size *= .9;
  }
  group.replaceChildren();
  const [x, y] = captionPosition(caption, canvas, width, height);
  group.setAttribute("transform", `translate(${x} ${y})`);
  for (const [k, v] of Object.entries({ x, y, width, height })) group.dataset[k] = v;
  group.append(svgNode("path", { d: roundedCaptionPath(width, height, size * .16, caption.dock), fill: "#707070", "fill-opacity": .55 }));
  const light = caption.style === "light-label", color = light ? "white" : "#101010", outline = light ? "#101010" : "white";
  const contentHeight = Math.max(bodyHeight, dateHeight), textX = padding + dateWidth + gap;
  const text = svgNode("text", { x: textX, y: padding + (contentHeight - bodyHeight) / 2 + size, "font-family": "LRPLAnnotations", "font-size": size,
    fill: color, stroke: outline, "stroke-width": size * .09, "paint-order": "stroke fill", "stroke-linejoin": "round" });
  lines.forEach((line, i) => text.append(svgNode("tspan", { x: textX, dy: i ? size * 1.2 : 0 }, line)));
  if (lines.length) group.append(text);
  const dates = svgNode("text", { x: padding, y: padding + (contentHeight - dateHeight) / 2 + small,
    "font-family": "LRPLAnnotations", "font-size": small, fill: color, stroke: outline, "stroke-width": small * .08, "paint-order": "stroke fill" });
  if (hasText) dates.append(svgNode("tspan", { x: padding }, display.date), svgNode("tspan", { x: padding, dy: small * 1.15 }, display.time));
  else dates.append(svgNode("tspan", { x: padding }, `${display.date} ${display.time}`));
  group.append(dates);
  if (selected === captionId) group.append(svgNode("rect", { x: 1 / scale, y: 1 / scale,
    width: Math.max(0, width - 2 / scale), height: Math.max(0, height - 2 / scale), fill: "none", stroke: "#1769d2", "stroke-width": 2 / scale, "pointer-events": "none" }));
  return { x, y, width, height };
}
