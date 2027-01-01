"""Cancellation tests against generated public modules and an instrumented Fetch."""

from pathlib import Path
import json
import subprocess
import tempfile


TRANSPORT = """import { HttpClient } from trb/platform/typescript/browser
import trb/std/result

def read(path: String, timeout: Integer = 5000): String
 client := HttpClient.new("https://example.test")
 case client.request(path, timeout_milliseconds: timeout)
 when Result::Ok(response)
  return response.text().body
 when Result::Err(_error)
  return "recovered"
 end
end
"""

APP = """import { read } from transport

def twice(path: String): String
 first := read(path)
 second := fn(): String
  return read(path)
 end
 return first + second()
end

def with_default(path: String, body: String = read(path)): String
 return body + read(path)
end
"""

HOST = """
import assert from "node:assert/strict";
import { getEventListeners } from "node:events";
import { runWithSignal as run } from "./dist/trb/runtime/cancellation.ts";
import { twice, with_default } from "./dist/main.ts";
import { read } from "./dist/transport.ts";

function track() {
  const controller = new AbortController();
  const s = controller.signal;
  let adds = 0, removes = 0;
  const add = s.addEventListener.bind(s), remove = s.removeEventListener.bind(s);
  s.addEventListener = (...args) => { ++adds; add(...args); };
  s.removeEventListener = (...args) => { ++removes; remove(...args); };
  return {s, abort: r => controller.abort(r), clean() {
    assert.equal(getEventListeners(s, "abort").length, 0);
    assert.equal(adds, removes);
  }};
}
const reason = { stop: 1 };
const stopped = track();
stopped.abort(reason);
let calls = 0;
await assert.rejects(run(stopped.s, () => ++calls), e => e === reason);
assert.equal(calls, 0);
stopped.clean();
const active = track();
await assert.rejects(run(active.s, () => { throw reason; }), e => e === reason);
await assert.rejects(run(active.s, () => Promise.reject(reason)), e => e === reason);
active.clean();

// The replacement calls the real implementation synchronously. Hold either
// Fetch or its response body open and observe the actual transport signal.
for (const body of [false, true]) {
  const owner = track();
  let started, done, next = 0;
  const ready = new Promise(resolve => { started = resolve; });
  const aborted = new Promise(resolve => { done = resolve; });
  globalThis.fetch = async (url, {signal}) => {
    ++next;
    const hold = () => new Promise(() => {
      signal.addEventListener('abort', () => done(signal.reason), {once:true});
      started();
    });
    return body ? {headers:new Headers(), arrayBuffer:hold} : hold();
  };
  const task = run(owner.s, twice, "a");
  await ready;
  owner.abort(reason);
  assert.equal(await aborted, reason);
  await assert.rejects(task, e => e === reason);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(next, 1);
  owner.clean();
}
globalThis.fetch = () => new Promise(() => {});
assert.equal(await run(active.s, read, "deadline", 5), "recovered");
active.clean();

// Vary microtask and task boundaries. Every second request runs after a
// suspension. Re-enter with a different scope while the first is active.
let seed = 1049;
function random(n) {
  seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
  return (seed >>> 8) % n;
}
const tick = () => random(2) ? Promise.resolve() : new Promise(r => setImmediate(r));
for (let i=0; i<64; ++i) {
  const owners = Array.from({length:4}, track);
  const victim = random(4);
  const count = [0,0,0,0];
  let nested;
  globalThis.fetch = async (url, {signal}) => {
    const name = new URL(url).pathname.slice(1);
    const k = Number(name);
    if (k === 0 && !nested) nested = run(owners[3].s, twice, "3");
    if (++count[k] === 2 && k === victim) owners[k].abort(reason);
    await tick();
    return new Response(name);
  };
  const jobs = [0,1,2].map(k => run(owners[k].s, random(2) ? twice : with_default, String(k)));
  jobs.push(nested);
  const outcomes = await Promise.allSettled(jobs);
  await tick();
  for (const [k, result] of outcomes.entries()) {
    assert.equal(count[k], 2);
    if (k === victim) {
      assert.equal(result.status, "rejected");
      assert.equal(result.reason, reason);
    } else assert.deepEqual(result, {status:"fulfilled", value:String(k).repeat(2)});
    owners[k].clean();
  }
}
assert.ok(globalThis.replacements > 100);
"""


def cancellation(compiler):
    with tempfile.TemporaryDirectory(prefix="browser-cancel-") as tmp:
        root = Path(tmp)
        (root / "src").mkdir()
        (root / "trbconfig.jsonc").write_text(json.dumps({
            "name": "probe", "mode": "typescript", "sourceDir": "src", "outDir": "dist",
            "packageManagement": "external", "typescript": {"runtime": "browser", "moduleType": "module"}}))
        (root / "src/transport.trb").write_text(TRANSPORT)
        (root / "src/main.trb").write_text(APP)
        subprocess.run([compiler, "build"], cwd=root, check=True, timeout=45)
        (root / "consumer.ts").write_text("""
import { runWithSignal } from "./dist/trb/runtime/cancellation.ts";
import { twice, with_default } from "./dist/main.ts";
const signal = new AbortController().signal;
const a: Promise<string> = runWithSignal(signal, twice, "one");
const b: Promise<string> = runWithSignal(signal, with_default, "two");
""")
        subprocess.run(["tsc", "--ignoreConfig", "--strict", "--noEmit", "--target", "es2023",
                        "--module", "esnext", "--allowImportingTsExtensions", "consumer.ts"],
                       cwd=root, check=True, timeout=45)
        transport = root / "dist/transport.ts"
        transport.rename(root / "dist/real.ts")
        transport.write_text("""
import { read as actual } from "./real.ts";
export * from "./real.ts";
globalThis.replacements = 0;
export function read(...args) {
  ++globalThis.replacements;
  return actual(...args);
}
""")
        (root / "probe.mjs").write_text(HOST)
        subprocess.run(["node", "probe.mjs"], cwd=root, check=True, timeout=45)
