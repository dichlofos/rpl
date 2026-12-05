import assert from "node:assert/strict";
import { defaultCaption, hasCaption, captionPosition, snapCaption, roundedCaptionPath, wrapCaption, renderPhotoCaption } from "../../lrpl/assets/photo-caption.mjs";
const canvas = { width: 1200, height: 800 };
const caption = defaultCaption();
assert.deepEqual(captionPosition(caption, canvas, 300, 100), [0, 700]);
for (const [dock, position] of [["top-left", [0, 0]], ["top-right", [900, 0]], ["bottom-right", [900, 700]]]) {
  assert.deepEqual(captionPosition({ ...caption, dock }, canvas, 300, 100), position);
}
assert.deepEqual(captionPosition({ ...caption, dock: "free", position: [.99, .99] }, canvas, 300, 100), [900, 700]);
assert.equal(snapCaption([.01, .01], [.25, .125]), "top-left");
assert.equal(snapCaption([.75, .875], [.25, .125]), "bottom-right");
assert.equal(snapCaption([.3, .4], [.25, .125]), "free");
assert.ok(roundedCaptionPath(300, 100, 8, "top-left").startsWith("M 0 0"));
assert.ok(roundedCaptionPath(300, 100, 8, "free").startsWith("M 8 0"));
assert.deepEqual(wrapCaption("one two three", 7, text => text.length), ["one two", "three"]);
assert.ok(wrapCaption("длинноесловобезпробелов", 5, text => text.length).every(line => line.length <= 5));
assert.equal(hasCaption({ caption }), false);
assert.equal(hasCaption({ caption: { ...caption, text: "Перевал" } }), true);
class Node {
  constructor(tag) { this.tag = tag; this.attrs = {}; this.children = []; this.dataset = {}; this.textContent = ""; }
  setAttribute(key, value) { this.attrs[key] = value; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren() { this.children = []; }
  getComputedTextLength() { return Array.from(this.textContent).length * Number(this.attrs["font-size"]) * .6; }
}
globalThis.document = { createElementNS: (_, tag) => new Node(tag) };
const svg = new Node("svg"), doc = { canvas, caption, elements: [] };
const original = JSON.stringify(doc);
const display = { date: "19.07.2026", time: "05:44" };
const geometry = renderPhotoCaption(svg, doc, display);
assert.equal(geometry.x, 0);
assert.equal(geometry.y + geometry.height, 800);
assert.equal(svg.children[0].children.length, 2); // Backdrop and compact timestamp, even without a caption.
assert.deepEqual(svg.children[0].children[1].children.map(n => n.textContent), ["19.07.2026 05:44"]);
assert.equal(JSON.stringify(doc), original);
const withText = { ...doc, caption: { ...caption, text: "Склон перевала и ледник" } };
const g = renderPhotoCaption(new Node("svg"), withText, display);
assert.ok(g.width > 0 && g.height > geometry.height);
const long = renderPhotoCaption(new Node("svg"), { ...doc, caption: { ...caption, text: "очень длинная подпись ".repeat(90) } }, display);
assert.ok(long.width <= canvas.width && long.height <= canvas.height);
console.log("LRPL photo caption: corner docking, snapping, wrapping, auto time and single source passed.");

const compact = new Node("svg");
const shortCaption = { ...doc, caption: { ...caption, text: "Перевал" } };
const compactGeometry = renderPhotoCaption(compact, shortCaption, display);
const [, mainText, dateText] = compact.children[0].children;
assert.equal(dateText.children.length, 2);
assert.ok(Number(dateText.attrs["font-size"]) < Number(mainText.attrs["font-size"]) / 2);
assert.ok(Number(dateText.attrs.x) < Number(mainText.attrs.x));
assert.ok(compactGeometry.height < 2 * 800 * caption.size);
assert.equal(roundedCaptionPath(300, 100, 8, "bottom-left"),
  "M 0 0 H 292 Q 300 0 300 8 V 100 Q 300 100 300 100 H 0 Q 0 100 0 100 V 0 Q 0 0 0 0 Z");
assert.ok(roundedCaptionPath(300, 100, 8, "bottom-right").startsWith("M 8 0 H 300"));
assert.ok(roundedCaptionPath(300, 100, 8, "top-left").includes("V 92 Q 300 100 292 100"));
assert.ok(roundedCaptionPath(300, 100, 8, "top-right").includes("H 8 Q 0 100 0 92"));
console.log("LRPL compact caption: timestamp beside title and only inward corner rounded passed.");

const wideSvg = new Node("svg");
const wide = renderPhotoCaption(wideSvg, { ...doc, caption: { ...caption, text: "Название длинного перевала и окружающих гор" } }, display);
assert.ok(wide.width > canvas.width * .55);
assert.ok(wide.width <= canvas.width);
assert.equal(wideSvg.children[0].children[1].children.length, 1);
const ultraWide = renderPhotoCaption(new Node("svg"), { ...doc, caption: { ...caption, text: "Название ".repeat(100) } }, display);
assert.ok(ultraWide.width <= canvas.width);
assert.ok(ultraWide.height <= canvas.height);
console.log("LRPL caption width: long landscape title uses full available width before wrapping passed.");
delete globalThis.document;
