import assert from "node:assert/strict";
import { arrowGeometry, insertNode, hasLabels } from "../../lrpl/assets/annotation-geometry.mjs";
const canvas = { width: 1200, height: 800 };
const arrow = { line_type: "smooth", points: [[.1, .8], [.4, .3], [.8, .1]], width: .004 };
const geometry = arrowGeometry(arrow, canvas);
assert.ok(geometry.path.startsWith("M 120 640 C "));
assert.equal(geometry.path.split(" C ").length, 3);
assert.equal(geometry.path.includes("480 240"), true);
const centroid = head => {
  // Translate first to avoid cancellation at large canvas coordinates.
  const local = head.map(p => p.map((v, k) => v - head[0][k]));
  let area = 0, x = 0, y = 0;
  for (let i = 0; i < local.length; i++) {
    const a = local[i], b = local[(i + 1) % local.length], cross = a[0] * b[1] - b[0] * a[1];
    area += cross; x += (a[0] + b[0]) * cross; y += (a[1] + b[1]) * cross;
  }
  return [head[0][0] + x / (3 * area), head[0][1] + y / (3 * area)];
};
centroid(geometry.head).forEach((value, k) => assert.ok(Math.abs(value - [960, 80][k]) < 1e-8));
assert.ok(!/NaN|Infinity/.test(geometry.path));
const numbers = path => path.match(/-?\d+(?:\.\d+)?(?:e[+-]?\d+)?/g).map(Number);
const scaled = arrowGeometry(arrow, { width: 2400, height: 1600 });
const a = numbers(geometry.path), b = numbers(scaled.path);
a.forEach((value, i) => assert.ok(Math.abs(value * 2 - b[i]) < 1e-8));
const repeated = arrowGeometry({ ...arrow, points: [[.1, .8], [.1, .8], [.4, .3], [.8, .1], [.8, .1]] }, canvas);
assert.equal(repeated.path, geometry.path);
assert.equal(arrowGeometry({ ...arrow, points: [[.1, .1], [.1, .1]] }, canvas).path, "");
assert.ok(!arrowGeometry({ ...arrow, points: [[0, 0], [1, 1]] }, canvas).path.includes(" C "));
const line = { ...arrow, line_type: "straight", points: [[0, 0], [1, 1]] };
assert.equal(insertNode(line, [.5, .5], canvas), 1);
assert.equal(line.line_type, "polyline");
assert.deepEqual(line.points, [[0, 0], [.5, .5], [1, 1]]);
assert.equal(hasLabels({ elements: [{ type: "arrow" }] }), false);
assert.equal(hasLabels({ elements: [{ type: "label", text: " \n " }] }), false);
assert.equal(hasLabels({ elements: [{ type: "label", text: "Перевал" }] }), true);
console.log("LRPL annotations: spline nodes, scale, degenerate points and labels passed.");

// Thumbnail emphasis changes only the rendered weight and head, never stored geometry.
const { renderAnnotations } = await import("../../lrpl/assets/annotation-geometry.mjs");
class Node {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.children = []; }
  setAttribute(key, value) { this.attrs[key] = value; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren() { this.children = []; }
  prepend(node) { this.children.unshift(node); }
  querySelector(tag) { return this.children.find(node => node.tag === tag); }
  getBBox() { return { x: Number(this.attrs.x), y: Number(this.attrs.y) - 20, width: 120, height: 20 }; }
}
globalThis.document = { createElementNS: (_, tag) => new Node(tag) };
const doc = { canvas, elements: [{ ...arrow, id: "arrow", type: "arrow", style: "white-arrow" }] };
const original = JSON.stringify(doc);
const normal = new Node("svg"), thumb = new Node("svg");
renderAnnotations(normal, doc);
renderAnnotations(thumb, doc, { arrowWeight: 2 });
const normalParts = normal.children[0].children, thumbParts = thumb.children[0].children;
assert.equal(thumbParts[0].attrs.d, normalParts[0].attrs.d);
assert.equal(thumbParts[1].attrs.d, normalParts[1].attrs.d);
assert.equal(thumbParts[0].attrs["stroke-width"], 2 * normalParts[0].attrs["stroke-width"]);
assert.equal(thumbParts[1].attrs["stroke-width"], 2 * normalParts[1].attrs["stroke-width"]);
assert.notEqual(thumbParts[2].attrs.points, normalParts[2].attrs.points);
assert.equal(JSON.stringify(doc), original);
delete globalThis.document;
console.log("LRPL thumbnails: doubled arrow weight without modifying geometry or saved annotations passed.");

globalThis.document = { createElementNS: (_, tag) => new Node(tag) };
const labelDoc = { canvas, elements: [{ id: "label", type: "label", text: "Перевал\nЛедник",
  position: [.2, .3], anchor: "start", style: "light-label", size: .04 }] };
const labelBefore = JSON.stringify(labelDoc), labelSvg = new Node("svg");
renderAnnotations(labelSvg, labelDoc);
const [background, text] = labelSvg.children[0].children;
assert.equal(background.tag, "rect");
assert.equal(text.tag, "text");
assert.equal(background.attrs.fill, "#707070");
assert.equal(background.attrs["fill-opacity"], .55);
assert.ok(background.attrs.rx > 0);
assert.ok(background.attrs.width > text.getBBox().width);
assert.ok(background.attrs.height > text.getBBox().height);
assert.equal(text.children.length, 2);
assert.equal(JSON.stringify(labelDoc), labelBefore);
labelDoc.elements[0].text = "Перевал/Ледник\nСтоянка";
const slashBefore = JSON.stringify(labelDoc);
for (const options of [{}, { editing: true }, { arrowWeight: 2 }]) {
  renderAnnotations(labelSvg, labelDoc, options);
  const lines = labelSvg.children[0].children.find(node => node.tag === "text").children;
  assert.deepEqual(lines.map(node => node.textContent), ["Перевал", "Ледник", "Стоянка"]);
  assert.equal(JSON.stringify(labelDoc), slashBefore);
}
labelDoc.elements[0].text = " ";
renderAnnotations(labelSvg, labelDoc);
assert.equal(labelSvg.children[0].children.length, 1);
delete globalThis.document;
console.log("LRPL labels: padded rounded translucent backdrop, multiline text and empty labels passed.");

// Every arrow type/direction covers the round cap, including emphasized thumbnails.
const inside = (p, polygon) => {
  let result = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
    const a = polygon[i], b = polygon[j];
    if ((a[1] > p[1]) !== (b[1] > p[1]) && p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]) result = !result;
  }
  return result;
};
for (const line_type of ["straight", "polyline", "smooth"]) {
  for (const end of [[.8, .5], [.2, .5], [.5, .2], [.5, .8], [.8, .8]]) {
    for (const weight of [1, 2]) {
      const sample = { ...arrow, line_type, points: [[.4, .4], [.5, .5], end], width: arrow.width * weight };
      if (line_type === "straight") sample.points = [sample.points[0], end];
      const head = arrowGeometry(sample, canvas).head, endpoint = [end[0] * canvas.width, end[1] * canvas.height];
      centroid(head).forEach((value, k) => assert.ok(Math.abs(value - endpoint[k]) < 1e-8));
      const radius = Math.min(canvas.width, canvas.height) * sample.width * .85;
      for (let i = 0; i < 16; i++) {
        const angle = 2 * Math.PI * i / 16;
        assert.ok(inside([endpoint[0] + radius * Math.cos(angle), endpoint[1] + radius * Math.sin(angle)], head));
      }
    }
  }
}
console.log("LRPL arrowheads: centered over endpoints and cover round caps for all line types and thumbnail weights passed.");

assert.equal(geometry.head.length, 4);
const turns = geometry.head.map((p, i, all) => {
  const a = all[(i + 1) % all.length], b = all[(i + 2) % all.length];
  return (a[0] - p[0]) * (b[1] - a[1]) - (a[1] - p[1]) * (b[0] - a[0]);
});
assert.ok(turns.some(v => v < 0) && turns.some(v => v > 0));
console.log("LRPL arrowheads: concave four-point dart with rear V-notch passed.");

const { pruneEmptyLabels } = await import("../../lrpl/assets/annotation-geometry.mjs");
const emptyDoc = { caption: { text: "" }, elements: [
  { id: "blank", type: "label", text: " \n\t " },
  { id: "editing", type: "label", text: "" },
  { id: "text", type: "label", text: "Перевал" },
  { id: "arrow", type: "arrow" },
] };
pruneEmptyLabels(emptyDoc, "editing");
assert.deepEqual(emptyDoc.elements.map(e => e.id), ["editing", "text", "arrow"]);
pruneEmptyLabels(emptyDoc);
assert.deepEqual(emptyDoc.elements.map(e => e.id), ["text", "arrow"]);
assert.deepEqual(emptyDoc.caption, { text: "" });
console.log("LRPL empty labels: selected draft survives; deselection/save remove blanks without touching photo caption passed.");

const { isShortArrow } = await import("../../lrpl/assets/annotation-geometry.mjs");
const almostClick = { points: [[0, 0], [7 / canvas.width, 0]] };
assert.equal(isShortArrow(almostClick, canvas, 1), true);
assert.equal(isShortArrow(almostClick, canvas, 2), false);
assert.equal(isShortArrow({ points: [[0, 0], [8 / canvas.width, 0]] }, canvas, 1), false);
assert.equal(isShortArrow({ points: [[.5, .5], [.5, .5]] }, canvas, 12), true);
console.log("LRPL arrow creation: sub-8-screen-pixel gestures ignored consistently across zoom levels passed.");

const { annotationSignature } = await import("../../lrpl/assets/annotation-geometry.mjs");
const legacyDoc = { elements: [{ id: "old-empty", type: "label", text: " \n " }], caption: { text: "" } };
const initialSignature = annotationSignature(legacyDoc);
const editorDoc = JSON.parse(JSON.stringify(legacyDoc));
pruneEmptyLabels(editorDoc);
assert.equal(annotationSignature(editorDoc), initialSignature);
editorDoc.elements.push({ id: "new-draft", type: "label", text: "" });
assert.equal(annotationSignature(editorDoc), initialSignature);
editorDoc.caption.text = "Настоящая правка";
assert.notEqual(annotationSignature(editorDoc), initialSignature);
assert.equal(legacyDoc.elements.length, 1);
console.log("LRPL dirty state: initial cleanup and empty drafts are clean; real edits are dirty passed.");
