const assert = require("node:assert/strict");
const { JSDOM } = require("jsdom");
const {window} = new JSDOM('<div id="root"></div>');
Object.assign(globalThis, {window, document: window.document, mounts: 0});
const get = key => document.querySelector(key);
async function check(text) {
  for (let i = 0; i < 200 && get("output")?.textContent !== text; i++)
    await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(get("output")?.textContent, text);
}
async function run() {
  await require("./view.cjs").__trb_start?.();
  await check("ready");
  assert.equal(get("i").textContent, "absent");
  assert.equal(get("b").textContent, "emptysky");
  assert.equal(get("#pick").textContent, "bright");
  assert.equal(get("aside").textContent, "neutral");
  assert.equal(get("strong").textContent, "sky:blue");
  assert.equal(get("code").textContent, "bca");
  assert.equal(get("#pick").getAttribute("aria-label"), "orbit");
  for (const [selector, event, result] of [
    ["#pick", "click", "pick0"], ["#send", "submit", "send"],
  ]) {
    const action = new window.MouseEvent(event, {bubbles: true, cancelable: true});
    assert.equal(get(selector).dispatchEvent(action), false);
    await check(result);
  }
  assert.equal(get("em").textContent, "day");
  assert.equal(get("small").textContent, "echo");
  get("#clear").click();
  await check("clear");
  get("#file").click();
  await check("sky.txt3same");
  assert.equal(globalThis.mounts, 1);
  console.log(get("section").outerHTML);
}
run().catch(error => { console.error(error); process.exit(1); });
