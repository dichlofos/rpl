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
assert.equal(svg.children[0].children.length, 2); // Backdrop and two auto lines, even without a caption.
assert.deepEqual(svg.children[0].children[1].children.map(n => n.textContent), ["19.07.2026", "05:44"]);
assert.equal(JSON.stringify(doc), original);
const withText = { ...doc, caption: { ...caption, text: "Склон перевала и ледник" } };
const g = renderPhotoCaption(new Node("svg"), withText, display);
assert.ok(g.width > 0 && g.height > geometry.height);
const long = renderPhotoCaption(new Node("svg"), { ...doc, caption: { ...caption, text: "очень длинная подпись ".repeat(90) } }, display);
assert.ok(long.width <= canvas.width && long.height <= canvas.height);
delete globalThis.document;
console.log("LRPL photo caption: corner docking, snapping, wrapping, auto time and single source passed.");
