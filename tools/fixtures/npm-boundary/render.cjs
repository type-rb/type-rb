const assert = require("node:assert/strict");
const { JSDOM } = require("jsdom");
require("@tanstack/react-query");
const {window} = new JSDOM('<div id="root"></div>', {url:"https://example.test/"});
const counts = {};
Object.assign(globalThis, {
  window, document: window.document, counts,
  count(key) { counts[key] = (counts[key] ?? 0) + 1; },
  fetch: async () => new Response("ok", {status:201}),
});
const text = selector => document.querySelector(selector)?.textContent;
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
async function expectText(selector, value) {
  for (let i = 0; i < 200 && text(selector) !== value; i++) await wait(10);
  assert.equal(text(selector), value);
}
async function run() {
  await require("./view.cjs").__trb_start?.();
  if (process.argv[2] === "formats") {
    await expectText("output", "true/undefined/null/null");
    return;
  }
  await expectText("#grid", "Saturn");
  await expectText("#chips", "North,West");
  await expectText("#badge", "Comet/2.5/sm/true");
  await expectText("b", "opaque");
  await expectText("em", "same");
  await expectText("strong", "4/entry/11000");
  await expectText("code", "Comet/Comet,Moon/Star,Moon/east,south");
  for (let n = 1; n <= 2; n++) {
    document.querySelector("#tick").click();
    await expectText("#tick", String(n));
  }
  document.querySelector("#request").click();
  await expectText("i", "201");
  document.querySelector("#close").click();
  await expectText("i", "closed");
  await wait(60);
  assert.deepEqual(counts, {memo:1, labels:1, card:1, callback:1, data:1, roundtrip:1});
  console.log(JSON.stringify(counts));
}
run().then(() => process.exit(0), error => { console.error(error, counts); process.exit(1); });
