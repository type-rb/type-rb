"""Check generated TypeScript timeout scopes, including their interaction with maps."""

import json
from pathlib import Path
import subprocess
import tempfile

from browser_cancellation import TRANSPORT


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/projects/native-web-deadlines.json"
CASES = {"fast", "slow", "zero", "negative", "nested-inner", "nested-parent",
         "sequential-scopes", "repeated-scopes", "managed-map", "managed-concurrent-map",
         "handler-failure"}

APP = """import { Body, Headers, HttpMethod } from trb/http
import { Context, Next, Request, Response } from trb/web
import { Timeout, TimeoutOptions } from trb/web/middleware/timeout
import { read } from transport

class Batch implements Next
 def call(_context: Context): Response
  items := [1, 2, 3, 4].concurrent_map(limit: 2) do |id|
   read("/" + id.to_s())
  end
  return Response.text(items[0])
 end
end

class Nested implements Next
 @inner: Integer
 def initialize(inner: Integer)
  @inner = inner
 end
 def call(context: Context): Response
  inner := Timeout.call(context, Batch.new(), TimeoutOptions.new(milliseconds: @inner))
  return Response.text("inner:" + inner.status.to_s())
 end
end

def batch(outer: Integer, inner: Integer): String
 request := Request.new(method: HttpMethod.get(), path: "/", query_string: "", headers: Headers.new([]), body: Body.empty())
 context := Context.new(request: request, path_parameters: {})
 response := Timeout.call(context, Nested.new(inner), TimeoutOptions.new(milliseconds: outer))
 return response.status.to_s() + ":" + response.body.to_s()
end

def batches(ids: Array<Integer>, capacity: Integer): Array<String>
 return ids.concurrent_map(limit: capacity) do |id|
  result := batch(10 * id, 1000)
  result + read("/receipt/" + id.to_s())
 end
end
"""


HOST = """
import { batch, batches } from "./dist/main.ts";
import { runWithSignal as run } from "./dist/trb/runtime/cancellation.ts";
import assert from "node:assert/strict";
import { getEventListeners } from "node:events";
import { setImmediate as tick } from "node:timers/promises";

const timers = new Map();
let now = 0;
Object.defineProperty(globalThis, "performance", {value: {now: () => now}});
globalThis.setTimeout = (fn, delay) => {
  assert.ok(delay > 0 && delay <= 2147483647);
  const handle = {};
  timers.set(handle, {fn, at: now + delay});
  return handle;
};
globalThis.clearTimeout = handle => assert.ok(timers.delete(handle), "timer already cleared");
function advance(ms) {
  now += ms;
  for (const {fn, at} of [...timers.values()]) if (at <= now) fn();
}

const normal = new AbortController();
globalThis.fetch = async () => new Response("done");
assert.equal(await run(normal.signal, batch, 5000000000, 6000000000), "200:inner:200");
assert.equal(timers.size, 0);
assert.equal(getEventListeners(normal.signal, "abort").length, 0);
const gateway = '504:{"error":"gateway_timeout"}';
for (const [outer, inner, expected] of [[10, 40, gateway], [10, 10, gateway], [40, 10, "200:inner:504"]]) {
  const signals = [];
  globalThis.fetch = async (url, {signal}) => {
    signals.push(signal);
    return new Promise((resolve, reject) =>
      signal.addEventListener("abort", () => reject(signal.reason), {once:true}));
  };
  const pending = batch(outer, inner);
  await tick();
  assert.equal(signals.length, 2);
  advance(10);
  assert.equal(await pending, expected);
  assert.equal(signals.length, 2);
  assert.ok(signals.every(s => s.aborted));
  assert.equal(timers.size, 0);
}

// Stagger deadlines so peers are still using the pool when a handler
// times out. Its caller needs a permit again before fetching a receipt.
for (const capacity of [1, 2, 3]) {
  const ids = Array.from({length: capacity * 3}, (_, i) => i + 1);
  const receipts = [];
  let active = 0, peak = 0, finished = false;
  globalThis.fetch = async (url, {signal}) => {
    const path = new URL(url).pathname;
    peak = Math.max(peak, ++active);
    try {
      if (path.startsWith("/receipt/")) {
        await new Promise(resolve => receipts.push(resolve));
        return new Response(path);
      }
      return await new Promise((_, reject) =>
        signal.addEventListener("abort", () => reject(signal.reason), {once:true}));
    } finally {
      --active;
    }
  };
  const result = batches(ids, capacity).finally(() => { finished = true; });
  const budget = ids.reduce((steps, id) => steps + id + 2, 0);
  for (let step = 0; !finished && step < budget; ++step) {
    await tick();
    for (const resume of receipts.splice(0)) resume();
    advance(10);
  }
  assert.ok(peak <= capacity, `peak ${peak} exceeds capacity ${capacity}`);
  assert.ok(finished, `stalled at capacity ${capacity}`);
  assert.deepEqual(await result, ids.map(id => gateway + "/receipt/" + id));
  assert.equal(active, 0);
  assert.equal(timers.size, 0);
}

// Even host functions that ignore cancellation must be collected.
for (const cancel of [true, false]) {
  const gates = [];
  const owner = new AbortController();
  const reason = new Error("parent");
  globalThis.replacement = () => new Promise(resolve => gates.push(resolve));
  let settled = false;
  const pending = run(owner.signal, batch, 50, 20).finally(() => { settled = true; });
  const result = cancel ? assert.rejects(pending, err => err === reason) : pending;
  await tick();
  assert.equal(gates.length, 2);
  if (cancel) owner.abort(reason);
  else advance(20);
  gates[0]("late");
  await tick();
  assert.equal(settled, false);
  gates[1]("late");
  if (cancel) await result;
  else assert.equal(await result, "200:inner:504");
  assert.equal(gates.length, 2);
  assert.equal(getEventListeners(owner.signal, "abort").length, 0);
  assert.equal(timers.size, 0);
}
// Concurrent invocations have different deadlines and separate join sets.
const waiting = [];
globalThis.replacement = () => new Promise(resolve => waiting.push(resolve));
const first = batch(10, 100);
await tick();
const second = batch(40, 100);
await tick();
assert.equal(waiting.length, 4);
advance(10);
waiting[0]("late");
waiting[1]("late");
assert.equal(await first, gateway);
waiting[2]("in time");
waiting[3]("in time");
await tick();
assert.equal(waiting.length, 6);
waiting[4]("in time");
waiting[5]("in time");
assert.equal(await second, "200:inner:200");
assert.equal(timers.size, 0);

const failure = new DOMException("handler failed", "TimeoutError");
globalThis.replacement = async () => { throw failure; };
await assert.rejects(batch(50, 10), e => e === failure);
assert.equal(timers.size, 0);
"""


def deadlines(compiler):
    with tempfile.TemporaryDirectory(prefix="browser-deadline-") as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "trbconfig.jsonc").write_text(json.dumps({
            "name": "deadlines", "mode": "typescript", "sourceDir": "src", "outDir": "dist",
            "packageManagement": "external", "typescript": {"runtime": "browser", "moduleType": "module"}}))
        seen = set()
        for case in json.loads(FIXTURES.read_text())["cases"]:
            if case["id"] not in CASES:
                continue
            (root / "src/main.trb").write_text(case["files"]["main.trb"])
            subprocess.run([compiler, "build"], cwd=root, check=True, timeout=45)
            run = subprocess.run(["node", "dist/trb/entry/application/main.ts"], cwd=root,
                                 capture_output=True, text=True, timeout=20)
            expected = case["expected"]
            assert (run.returncode == 0) == (expected["exit"] == "zero"), (case["id"], run)
            assert run.stdout == expected.get("stdout", ""), (case["id"], run)
            if expected.get("mustNotProduceTimeoutResponse"):
                assert "division by zero" in run.stderr, run
            if "stderrContains" in expected:
                assert expected["stderrContains"] in run.stderr, run
            seen.add(case["id"])
        assert seen == CASES, CASES - seen
        (root / "src/main.trb").write_text(APP)
        (root / "src/transport.trb").write_text(TRANSPORT)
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
