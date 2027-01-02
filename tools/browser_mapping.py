"""Exercise structured transforms using generated modules and a replaceable transport."""

import json
from pathlib import Path
import subprocess
import tempfile

from browser_cancellation import TRANSPORT


SOURCE = """import { read } from transport
import trb/std/result

def pages(ids: Array<Integer>, cap: Integer): Array<String>
 return ids.concurrent_map(limit: cap) do |id|
  read("/" + id.to_s())
 end
end

def nested(ids: Array<Integer>, cap: Integer): Array<Array<String>>
 return ids.concurrent_map(limit: cap) do |id|
  pages([id, id + 1, id + 2], 8)
 end
end

def inline_groups(ids: Array<Integer>, cap: Integer): Array<Array<String>>
 return ids.concurrent_map(limit: cap) do |id|
  group := [id, id + 1, id + 2]
  group.concurrent_map(limit: 2) do |sub|
   value := read("/" + sub.to_s())
   sub > 0 ? value : "negative"
  end
 end
end

def defaults(ids: Array<Integer>): Array<String>
 return ids.concurrent_map do |id|
  read("/" + id.to_s())
 end
end

def plain(ids: Array<Integer>): Array<Result<Integer, String>>
 return ids.concurrent_map do |id|
  id < 0 ? Result<Integer, String>::Err("negative") : Result<Integer, String>::Ok(id + 1)
 end
end
"""

HOST = """
import { pages, nested, inline_groups, defaults, plain } from "./dist/main.ts";
import { runWithSignal as run } from "./dist/trb/runtime/cancellation.ts";
import assert from "node:assert/strict";
import { getEventListeners } from "node:events";
import { setImmediate as tick } from "node:timers/promises";

const ids = [5, 4, 3, 2, 1];
await assert.rejects(pages([], 0), /limit/);
await assert.rejects(pages(ids, -1), /limit/);
assert.deepEqual(await pages([], 1), []);
assert.deepEqual(await plain([0, -1, 2]), [
  {kind:"Ok", value:1}, {kind:"Err", error:"negative"}, {kind:"Ok", value:3}
]);

let active = 0, peak = 0;
globalThis.fetch = async url => {
  ++active;
  peak = Math.max(peak, active);
  const value = new URL(url).pathname.slice(1);
  await tick();
  if (Number(value) % 2) await tick();
  --active;
  return new Response(value);
};
const maps = [pages, nested, inline_groups];
const owner = new AbortController();
for (const fn of maps) {
  for (const cap of [1, 2, 4]) {
    peak = 0;
    const rows = await run(owner.signal, fn, ids, cap);
    assert.equal(peak, cap);
    assert.equal(active, 0);
    assert.deepEqual(rows, ids.map(id => fn === pages ? String(id) : [id, id+1, id+2].map(String)));
    assert.equal(getEventListeners(owner.signal, "abort").length, 0);
  }
}
peak = 0;
await defaults([...ids, ...ids]);
assert.equal(peak, 8);

// An inner cap still limits one parent even when more group permits exist.
peak = 0;
assert.deepEqual(await inline_groups([1], 6), [["1", "2", "3"]]);
assert.equal(peak, 2);

const why = {reason:"finished"};
for (const fn of maps) {
  const ctl = new AbortController();
  let started = 0, released = 0;
  globalThis.fetch = (url, {signal}) => new Promise((resolve, reject) => {
    ++started;
    signal.addEventListener("abort", () => { ++released; reject(signal.reason); }, {once:true});
    if (started === 2) queueMicrotask(() => ctl.abort(why));
  });
  await assert.rejects(run(ctl.signal, fn, ids, 2), e => e === why);
  assert.equal(started, 2);
  assert.equal(released, 2);
  assert.equal(getEventListeners(ctl.signal, "abort").length, 0);
}

// A substituted host function may finish late even after cancellation.
// Do not admit the rest or expose completion before both children return.
for (const abort of [true, false]) {
  const ctl = new AbortController();
  const started = [];
  let settled = false;
  globalThis.replacement = () => new Promise((resolve, reject) => started.push({resolve, reject}));
  const pending = run(ctl.signal, pages, ids, 2).finally(() => { settled = true; });
  const check = assert.rejects(pending, e => e === why);
  await tick();
  assert.equal(started.length, 2);
  if (abort) ctl.abort(why);
  started[0].reject(why);
  await tick();
  assert.equal(settled, false);
  started[1].resolve("late");
  await check;
  assert.equal(started.length, 2);
}
// Separate invocations can share an AbortSignal without joining one
// another. A slow host in one group cannot delay the other group's exit.
const ctl = new AbortController();
const gates = [];
globalThis.replacement = () => new Promise(resolve => gates.push(resolve));
let finished = 0;
const calls = [0, 1].map(() => assert.rejects(run(ctl.signal, pages, ids, 1), e => e === why)
  .then(() => { ++finished; }));
await tick();
assert.equal(gates.length, 2);
ctl.abort(why);
gates[0]("done");
await tick();
assert.equal(finished, 1);
gates[1]("done");
await Promise.all(calls);
assert.equal(finished, 2);
assert.equal(gates.length, 2);
"""


def mapping(compiler):
    with tempfile.TemporaryDirectory(prefix="browser-map-") as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "trbconfig.jsonc").write_text(json.dumps({
            "name": "mapping", "mode": "typescript", "sourceDir": "src", "outDir": "dist",
            "packageManagement": "external", "typescript": {"runtime": "browser", "moduleType": "module"}}))
        (root / "src/transport.trb").write_text(TRANSPORT)
        (root / "src/main.trb").write_text(SOURCE)
        subprocess.run([compiler, "build"], cwd=root, check=True, timeout=45)
        subprocess.run(["tsc", "--ignoreConfig", "--strict", "--noEmit", "--target", "es2023",
                        "--module", "esnext", "--allowImportingTsExtensions", "dist/main.ts"],
                       cwd=root, check=True, timeout=45)
        transport = root / "dist/transport.ts"
        transport.rename(root / "dist/real.ts")
        transport.write_text("""
import { read as actual } from "./real.ts";
export * from "./real.ts";
export function read(...args) {
  return (globalThis.replacement ?? actual)(...args);
}
""")
        (root / "probe.mjs").write_text(HOST)
        subprocess.run(["node", "probe.mjs"], cwd=root, check=True, timeout=45)
