#!/usr/bin/env python3
"""Check browser requests against a controlled Fetch transport and real TS types."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

SOURCE = '''import { HttpClient, RequestBody, RequestError, RequestErrorKind } from trb/platform/typescript/browser
import { Header, Headers, HttpMethod } from trb/http
import trb/std/result
import trb/std/url

record Item
 id: Integer
 title: String
end

def load(client: HttpClient): Result<String, RequestError>
 raw := try client.request("items?limit=1", method: HttpMethod.post(),
  query: [URL::QueryParameter.new(name: "q", value: "a b")],
  headers: Headers.new([Header.new(name: "x-test", value: "ok")]),
  body: RequestBody::Text("input"), timeout_milliseconds: 500)
 response := try raw.json<Array<Item>>()
 return Result<String, RequestError>::Ok(response.status.to_s() + ":" + response.body[0].title)
end

def main()
 client := HttpClient.new("https://shop.example/base")
 case load(client)
 when Result::Ok(text)
  puts(text)
 when Result::Err(error)
  case error.kind
  when RequestErrorKind::Timeout
   puts("timeout")
  when RequestErrorKind::Abort
   puts("abort")
  when RequestErrorKind::Network
   puts("network")
  when RequestErrorKind::Contract
   if error.response != nil
    puts("contract")
   end
  end
 end
end
'''

HOST = """
import assert from 'node:assert/strict';
const mode = process.argv[2];
let requests = 0;
globalThis.fetch = async (url, options) => {
  requests++;
  assert.equal(url, 'https://shop.example/base/items?limit=1&q=a%20b');
  assert.equal(options.method, 'POST');
  assert.equal(options.headers.get('x-test'), 'ok');
  assert.equal(options.headers.get('content-type'), 'text/plain; charset=utf-8');
  assert.equal(options.body, 'input');
  if (mode === 'network') throw new Error('network');
  if (mode === 'abort') throw new DOMException('abort', 'AbortError');
  if (mode === 'timeout') {
    return new Promise((_, reject) => options.signal.addEventListener('abort', () => reject(options.signal.reason)));
  }
  const data = {ok:'[{"id":1,"title":"read"}]', invalid:'[', missing:'[{"id":1}]',
    bytes:new Uint8Array([255]), unsafe:'[{"id":9007199254740992,"title":"x"}]',
    wrong:'[{"id":false,"title":"x"}]'};
  return new Response(data[mode], {status: 404, headers:{'x-response':'one'}});
};
const mod = await import('./dist/main.ts');
await mod.__trb_start();
assert.equal(requests, 1);
"""


def run(root, *command):
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, (command, result.stdout, result.stderr)
    return result.stdout


def exercise(root, binary, source):
    (root / "src/main.trb").write_text(source)
    run(root, binary, "check")
    run(root, binary, "build")
    run(root, "tsc", "--ignoreConfig", "--strict", "--noEmit", "--target", "es2023",
        "--module", "esnext", "--allowImportingTsExtensions", "dist/main.ts")
    for case in ("ok", "missing", "bytes", "invalid", "unsafe", "wrong", "network", "abort", "timeout"):
        expected = {"ok": "404:read", "network": "network", "abort": "abort", "timeout": "timeout"}
        output = run(root, "bun", "driver.mjs", case)
        assert output.strip() == expected.get(case, "contract"), (case, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="browser-app-") as temp:
        root = Path(temp)
        (root / "src").mkdir()
        (root / "trbconfig.jsonc").write_text(json.dumps({
            "name": "browser-app", "mode": "typescript", "sourceDir": "src", "outDir": "dist",
            "packageManagement": "external", "typescript": {"runtime": "browser", "moduleType": "module"}}))
        (root / "driver.mjs").write_text(HOST)
        exercise(root, args.binary.resolve(), SOURCE)
        indirect = SOURCE.replace("case load(client)", """read := fn(): Result<String, RequestError>
  return load(client)
 end
 case read()""")
        exercise(root, args.binary.resolve(), indirect)
        if args.reference:
            exercise(root, args.reference.resolve(), SOURCE)
        print("Browser request and typed JSON checks passed")
