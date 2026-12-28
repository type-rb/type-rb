const { JSDOM } = require("jsdom");
const assert = require("node:assert/strict");
const dom = new JSDOM('<div id="root"></div>', { url: "https://example.org/" });
const { window } = dom;
globalThis.window = window;
globalThis.document = window.document;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const { act } = require("react");
const warnings = [];
console.error = (...args) => warnings.push(args.join(" "));
const get = id => document.getElementById(id);
const text = id => get(id).textContent;
async function render() {
  await act(async () => { require("./app.cjs"); });
  assert.equal(text("left"), "1:2");
  assert.equal(text("right"), "1:3");
  const cards = document.querySelectorAll("aside.card");
  assert.deepEqual(Array.from(cards, card => card.textContent), ["Panel:onetwo7", "empty"]);
  assert.equal(cards[0].dataset.hint, "tip");
  assert.equal(cards[1].hasAttribute("data-hint"), false);
  const counts = () => ["first", "second", "third"].map(text);
  assert.deepEqual(counts(), ["3", "10", "2"]);
  await act(async () => get("first").click());
  assert.deepEqual(counts(), ["4", "10", "2"]);
  await act(async () => get("second").click());
  assert.deepEqual(counts(), ["4", "11", "2"]);
  const input = get("input");
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set.call(input, "typed");
    input.dispatchEvent(new window.Event("input", { bubbles: true }));
    input.dispatchEvent(new window.KeyboardEvent("keydown", { bubbles: true, key: "a", code: "KeyA" }));
  });
  assert.equal(text("text"), "typed");
  assert.equal(text("key"), "aKeyA");
  const submit = new window.Event("submit", { bubbles: true, cancelable: true });
  let bubbled = false;
  document.addEventListener("submit", () => { bubbled = true; });
  await act(async () => get("editor").dispatchEvent(submit));
  assert.equal(submit.defaultPrevented, true);
  assert.equal(bubbled, false);
  assert.equal(text("key"), "editor");
  assert.deepEqual(warnings, []);
  window.close();
}
render().catch(error => {
  process.stderr.write(error.stack + "\n" + warnings.join("\n"));
  process.exitCode = 1;
});
