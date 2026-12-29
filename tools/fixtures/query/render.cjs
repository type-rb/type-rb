const assert = require("node:assert/strict");
const { JSDOM } = require(process.env.TEST_DOM);
// Load the client before creating a browser so errors do not schedule retries.
require("@tanstack/react-query");
const dom = new JSDOM('<div id="root"></div>', { url: "https://example.test/" });
Object.assign(globalThis, { document: dom.window.document, window: dom.window, framesSeen: [] });

const pending = [];
globalThis.fetch = () => new Promise(resolve => pending.push(resolve));
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(test) {
  for (let i = 0; i < 300 && !test(); i++) await delay(10);
  assert.ok(test(), JSON.stringify(framesSeen));
}
const label = () => document.querySelector("p")?.textContent;
async function send(items, expected, click = true) {
  if (click) document.querySelector("button").click();
  await until(() => pending.length === 1);
  pending.shift()(new Response(items ? JSON.stringify({ id: 1, title: "Colors", items }) : "{}"));
  if (click) await globalThis.reload;
  await until(() => label() === expected);
  await delay(60);
  assert.deepEqual(Array.from(document.querySelectorAll("li"), li => li.textContent), items || ["Try again"]);
  assert.equal(pending.length, 0);
}
async function run() {
  await require("./view.cjs").__trb_start?.();
  await until(() => label() === "Loading");
  await send(["Red", "Blue"], "Colors", false);
  const before = framesSeen.length;
  await send(["Red", "Blue"], "Colors");
  const unchanged = framesSeen.length - before;
  await send(["Gold"], "Colors");
  await send(null, "Failed");
  await send(["Green"], "Colors");
  console.log(JSON.stringify({framesSeen, unchanged}));
}
run().then(() => process.exit(0), e => { console.error(e, framesSeen); process.exit(1); });
