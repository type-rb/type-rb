#!/usr/bin/env python3
"""Check browser requests against a controlled Fetch transport and real TS types."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from browser_cancellation import cancellation
from browser_deadlines import deadlines
from browser_mapping import mapping

SOURCE = '''import { HttpClient, RequestBody, RequestError, RequestErrorKind } from trb/platform/typescript/browser
import { Header, Headers, HttpMethod } from trb/http
import trb/std/result
import trb/std/url

record Item
 id: Integer
 title: String
 amount: Float?
end

def load(client: HttpClient): Result<String, RequestError>
 raw := try client.request("items?limit=1", method: HttpMethod.post(),
  query: [URL::QueryParameter.new(name: "q", value: "a b")],
  headers: Headers.new([Header.new(name: "x-test", value: "ok")]),
  body: RequestBody::Text("input"), timeout_milliseconds: 500)
 response := try raw.json<Array<Item>>()
 amount := response.body[0].amount
 if amount != nil && amount == 100000000000000000000.0
  return Result<String, RequestError>::Ok("large Float")
 end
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
    if error.message == "/0/10: JSON number is not finite"
     puts(error.message)
    else
     puts("contract")
    end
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
    large:'[{"id":1,"title":"x","amount":1e20}]',
    unknown:'[{"id":1,"title":"x","amount":1e20,"extra":1e20}]',
    overflow:'[{"id":1,"title":"x","amount":1e400}]',
    multi:'[{"2":1e400,"10":1e400}]',
    wrong:'[{"id":false,"title":"x"}]'};
  return new Response(data[mode], {status: 404, headers:{'x-response':'one'}});
};
const mod = await import('./dist/main.ts');
await mod.__trb_start();
assert.equal(requests, 1);
"""


BODIES = '''import { HttpClient, json_body } from trb/platform/typescript/browser
import { HttpMethod } from trb/http
import trb/std/result

record Message
 title: String
 counts: Array<Integer>
 groups: Array<Hash<String, Integer>>
end

def main()
 client := HttpClient.new("https://example.com")
 case json_body(Message.new(title: "晴れ", counts: [1, 2], groups: [{"2" => 2, "10" => 10, "～" => 3, "😀" => 4}]))
 when Result::Ok(payload)
  case client.request("/save", method: HttpMethod.post(), body: payload)
  when Result::Ok(raw)
   puts(raw.text().body)
   puts(raw.bytes().body.size())
   case raw.no_body()
   when Result::Ok(empty)
    puts(empty.status)
   when Result::Err(problem)
    puts(problem.message)
   end
  when Result::Err(problem)
   puts(problem.message)
  end
 when Result::Err(problem)
  puts(problem.message)
 end
end
'''

BODY_HOST = """
import assert from 'node:assert/strict';
globalThis.fetch = async (url, {method, body, headers}) => {
  assert.equal(method, 'POST');
  assert.equal(headers.get('content-type'), 'application/json');
  assert.equal(body, '{"counts":[1,2],"groups":[{"10":10,"2":2,"😀":4,"～":3}],"title":"晴れ"}');
  return process.argv[2] === 'empty' ? new Response(null, {status:204})
    : new Response(new Uint8Array([65,255]));
};
const mod = await import('./dist/main.ts');
await mod.__trb_start();
"""


def run(root, *command):
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, (command, result.stdout, result.stderr)
    return result.stdout


def compile_app(root, binary, source):
    (root / "src/main.trb").write_text(source)
    run(root, binary, "check")
    run(root, binary, "build")
    run(root, "tsc", "--ignoreConfig", "--strict", "--noEmit", "--target", "es2023",
        "--module", "esnext", "--allowImportingTsExtensions", "dist/main.ts")


def bodies(root, binary):
    compile_app(root, binary, BODIES)
    (root / "body.mjs").write_text(BODY_HOST)
    assert run(root, "bun", "body.mjs", "empty") == "\n0\n204\n"
    assert run(root, "bun", "body.mjs", "bytes") == "A�\n2\nexpected an empty response body\n"


def exercise(root, binary, source):
    compile_app(root, binary, source)
    for case in ("ok", "missing", "bytes", "invalid", "unsafe", "large", "unknown", "overflow", "multi", "wrong", "network", "abort", "timeout"):
        expected = {"multi": "/0/10: JSON number is not finite", "ok": "404:read", "large": "large Float", "network": "network", "abort": "abort", "timeout": "timeout"}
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
        compile_app(root, args.binary.resolve(), SOURCE.replace(
            "import { HttpClient,", "import { File, HttpClient,") + """
def download(file: File, content: String = upload(file), title: String = content + "!"): String
 return title
end
def upload(file: File): String
 client := HttpClient.new("https://example.test")
 case client.request("/upload", method: HttpMethod.post(), body: RequestBody::File(file))
 when Result::Ok(response)
  return response.text().body
 when Result::Err(error)
  return error.message
 end
end
""")
        for module in ("http", "platform/typescript/browser", "std/url", "std/result"):
            assert (root / "dist/trb" / module / "index.ts").is_file(), module
        (root / "upload.mjs").write_text("""
import assert from 'node:assert/strict';
import {upload, download} from './dist/main.ts';
import {Headers as HeaderList} from './dist/trb/http/index.ts';
assert.equal(new HeaderList().first("x"), null);
const headers = new HeaderList([{name:"X", value:"one"},{name:"x", value:"two"}]);
assert.equal(headers.first("x"), "one");
let calls = 0;
const file = new File(['hello'], 'example.txt');
globalThis.fetch = async (_, {body}) => {
  ++calls;
  assert.equal(body, file);
  return new Response(await body.text());
};
assert.equal(await upload(file), 'hello');
assert.equal(await download(file), 'hello!');
assert.equal(await download(file, ''), '!');
assert.equal(calls, 2);
""")
        run(root, "bun", "upload.mjs")
        cancellation(args.binary.resolve())
        mapping(args.binary.resolve())
        deadlines(args.binary.resolve())
        bodies(root, args.binary.resolve())
        exercise(root, args.binary.resolve(), SOURCE)
        indirect = SOURCE.replace("case load(client)", """read := fn(): Result<String, RequestError>
  return load(client)
 end
 case read()""")
        exercise(root, args.binary.resolve(), indirect)
        if args.reference:
            bodies(root, args.reference.resolve())
            exercise(root, args.reference.resolve(), SOURCE)
        print("Browser request and typed JSON checks passed")
