#!/usr/bin/env python3
"""Verify range values, Unicode slices, and file-based routes in generated Go."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

native = Path(sys.argv[1]).resolve()
reference = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
fixtures = Path(__file__).resolve().parents[1] / "compiler/conformance/valid"


def run(root, *args, status=0, env=None):
    proc = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=120, env=env)
    assert proc.returncode == status, (args, proc.returncode, proc.stdout, proc.stderr)
    return proc.stdout


def project(root):
    (root / "src").mkdir(parents=True)
    (root / "trbconfig.jsonc").write_text(json.dumps({
        "name": "reports", "mode": "go", "sourceDir": "src", "outDir": "generated",
        "go": {"module": "example.com/reports"},
    }))


def conformance(root):
    project(root)
    for name in ("range-values", "range-carriers", "range-effects", "range-extrema",
                 "range-materialization-mir", "slice-range-mir", "slice-effects-mir",
                 "string-slice-mir", "string-slice-optional", "string-slice-order",
                 "string-slice-range-values", "array-copy-mir", "managed-bytes-values"):
        (root / "src/main.trb").write_bytes((fixtures / (name + ".trb")).read_bytes())
        assert run(root, native, "run") == (fixtures / (name + ".out")).read_text(), name

    (root / "src/bounds.trb").write_text("DEFAULT_WINDOW: Range<Integer> := 1...3\n")
    (root / "src/main.trb").write_text(
        'import { DEFAULT_WINDOW } from bounds\ndef main()\n puts("A日本🌱".slice(DEFAULT_WINDOW))\nend\n')
    for compiler in filter(None, (native, reference)):
        assert run(root, compiler, "run") == "日本\n"


def library(root, compiler):
    project(root)
    (root / "src/spans.trb").write_text('''import trb/std/string_builder
def window(): Range<Integer>
 return 1...3
end
def select_text(text: String, bounds: Range<Integer>): String
 return text.slice(bounds)
end
def select_items(items: Array<Integer>, bounds: Range<Integer>): Array<Integer>
 return items.slice(bounds)
end
def apply(bounds: Range<Integer>, block: (Range<Integer>) -> Integer): Integer
 return block(bounds)
end
def decode(input: Bytes): String
 return input.to_s()
end
def buffer(text: String): StringBuilder
 return StringBuilder.from_string(text)
end
def add_point(mut buffer: StringBuilder, point: Integer): String
 buffer.append_codepoint(point)
 return buffer.to_s()
end
''')
    run(root, compiler, "build")
    consumer = root / "consumer"
    consumer.mkdir()
    (consumer / "go.mod").write_text("module example.com/client\n\ngo 1.27\n\n"
                                     "require example.com/reports v0.0.0\nreplace example.com/reports => ../generated\n")
    (consumer / "spans_test.go").write_text('''package client

import (
 "strings"
 "testing"
 r "example.com/reports/trb/application"
)

func TestSpans(t *testing.T) {
 bounds := r.Window()
 if bounds != [3]int{1,3,1} || r.SelectText("A日本🌱",bounds) != "日本" { t.Fatal(bounds) }
 if r.Apply(bounds, func(b [3]int) int { return b[1]-b[0] }) != 2 { t.Fatal("callback") }
 items := []int{1,2,3}; part := r.SelectItems(&items,bounds); (*part)[0] = 9
 if items[1] != 2 || len(*part) != 2 { t.Fatal(items,part) }
 var b *strings.Builder = r.Buffer("A")
 saved := r.AddPoint(b,0x1f331); b.Reset()
 if saved != "A🌱" { t.Fatal(saved) }
 for _, sample := range []struct{input, want string}{
  {"\\xe1\\x80A","�A"}, {"\\xf0\\x90\\x80","�"}, {"\\xe0\\x80","��"}, {"\\xff\\x80","��"}, {"\\xc3\\xa9","é"},
 } {
  if got := r.Decode([]byte(sample.input)); got != sample.want { t.Fatalf("%x: got %q, want %q",sample.input,got,sample.want) }
 }
}

func TestFailures(t *testing.T) {
 for _, tc := range []struct{name, want string; f func()}{
  {"negative","String slice range is out of bounds",func(){r.SelectText("abc",[3]int{-1,2,1})}},
  {"past end","String slice range is out of bounds",func(){r.SelectText("é",[3]int{0,1,0})}},
  {"reversed","Array slice range is out of bounds",func(){r.SelectItems(&[]int{1,2},[3]int{2,0,1})}},
  {"large end","Array slice range is out of bounds",func(){r.SelectItems(&[]int{},[3]int{0,9007199254740991,0})}},
  {"surrogate","invalid Unicode code point",func(){r.AddPoint(new(strings.Builder),0xd800)}},
 } {
  t.Run(tc.name,func(t *testing.T){defer func(){if got:=recover(); got!=tc.want {t.Fatalf("got %v, want %s",got,tc.want)}}();tc.f()})
 }
}
''')
    run(consumer, "go", "test", "-mod=mod", "./...")


def routes(root):
    project(root)
    directory = root / "src/routes/reports"
    directory.mkdir(parents=True)
    (directory / "[id].trb").write_text('''import { Context, Response } from trb/web
def get(context: Context): Response
 id := context.path_value("id")
 if id == "missing"
  return Response.empty(404)
 elsif id == "fail"
  empty: Array<String> := []
  return Response.text(empty.first())
 end
 return Response.text(id)
end
''')
    (root / "src/routes/reports.trb").write_text('''import trb/std/json
import { Context, Response } from trb/web
record Sample
 ms: Float
end
def post(context: Context): Response
 value := JSON.parse(context.request.body.to_s()) catch |_error|
  return Response.empty(400)
 end
 field := JSON.field(value, "ms") catch |_error|
  return Response.empty(422)
 end
 ms := JSON.as_float(field) catch |_error|
  return Response.empty(422)
 end
 return Response.json(Sample.new(ms: ms), 202)
end
''')
    typed = root / "src/routes/typed"
    typed.mkdir()
    (typed / "[id].trb").write_text("""import { Context, Response } from trb/web
record ReportParams
 id: Integer
end
record Input
 params: ReportParams
end
def get(context: Context): Response
 input := context.bind<Input>() catch |_error|
  return Response.empty(400)
 end
 return Response.json(input.params)
end
""")
    (root / "src/routes_test.trb").write_text('''import { Body, Headers, HttpMethod } from trb/http
import { Request, Response } from trb/web
import { dispatch } from trb/web/testing
import { describe, expect, test } from trb/std/test

def send(method: String, path: String, body: String = ""): Response
 return dispatch(Request.new(method: HttpMethod.new(method), path: path, query_string: "", headers: Headers.new([]), body: Body.new(body.to_bytes())))
end

describe("Report routes") do
 test("decodes one UTF-8 segment and preserves HEAD semantics") do
  response := send("GET", "/reports/%E7%8C%AB")
  expect(response.status).to_equal(200)
  expect(response.body.to_s()).to_equal("猫")
  head := send("HEAD", "/reports/猫")
  expect(head.status).to_equal(200)
  expect(head.body.size()).to_equal(0)
 end
 test("validates the path and matches the method") do
  expect(send("GET", "/reports/%2F").status).to_equal(400)
  expect(send("GET", "/reports/%FF").status).to_equal(400)
  expect(send("GET", "/other").status).to_equal(404)
  expect(send("GET", "/reports/missing").status).to_equal(404)
  denied := send("POST", "/reports/1")
  expect(denied.status).to_equal(405)
  expect(denied.header_values("allow")).to_equal(["GET, HEAD, OPTIONS"])
 end
 test("binds a typed path parameter") do
  expect(send("GET", "/typed/42").body.to_s()).to_equal("{\\"id\\":42}")
  expect(send("GET", "/typed/invalid").status).to_equal(400)
 end
 test("recovers a failed handler and serves the next request") do
  expect(send("GET", "/reports/fail").status).to_equal(500)
  expect(send("GET", "/reports/next").body.to_s()).to_equal("next")
 end
 test("reads and writes a JSON report over the Web dispatch boundary") do
  accepted := send("POST", "/reports", "{\\"ms\\":2.25}")
  expect(accepted.status).to_equal(202)
  expect(accepted.body.to_s()).to_equal("{\\"ms\\":2.25}")
  expect(send("POST", "/reports", "{").status).to_equal(400)
  expect(send("POST", "/reports", "{}").status).to_equal(422)
 end
end
''')
    selected = ["test", "--reporter", "json", "src/routes_test.trb"]
    for compiler in filter(None, (native, reference)):
        events = [json.loads(line) for line in run(root, compiler, *selected).splitlines()]
        assert events[-1] == {"type": "test_summary", "total": 5, "failed": 0}, events
    binary = root / "report-route-tests"
    run(root, native, "test", "--compile", "--debug", "--outfile", binary)
    compiled = run(root.parent, binary, env=dict(os.environ, TRB_TEST_REPORTER="json"))
    assert [json.loads(line) for line in compiled.splitlines()][-1] == {
        "type": "test_summary", "total": 5, "failed": 0}
    (root / "src/range_test.trb").write_text('''import { describe, expect, test } from trb/std/test
describe("Ranges") do
 test("displays both endpoints and exclusivity") do
  expect([1...3]).to_equal([1..3])
 end
end
''')
    selected[-1] = "src/range_test.trb"
    for compiler in filter(None, (native, reference)):
        events = [json.loads(line) for line in run(root, compiler, *selected, status=1).splitlines()]
        assert [e["message"] for e in events if e["type"] == "test_failed"] == [
            "expected [1...3] to equal [1..3]"], events


with tempfile.TemporaryDirectory(prefix="go report routes ") as temp:
    base = Path(temp).resolve()
    conformance(base / "application")
    library(base / "native", native)
    if reference:
        library(base / "reference", reference)
    routes(base / "web")

print("Go range conformance, external package and Web route tests passed")
