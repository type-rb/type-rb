#!/usr/bin/env python3
"""Run binary64 conformance and call a generated report package from Go."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

native = Path(sys.argv[1]).resolve()
reference = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
fixtures = Path(__file__).resolve().parents[1] / "compiler/conformance/valid"


def run(project, *args, status=0):
    proc = subprocess.run(args, cwd=project, env=dict(os.environ, GOWORK="off", GOPROXY="off"),
                          text=True, capture_output=True, timeout=90)
    assert proc.returncode == status, (args, proc.returncode, proc.stdout, proc.stderr)
    return proc.stdout


def config(root):
    (root / "src").mkdir(parents=True)
    (root / "trbconfig.jsonc").write_text(json.dumps({
        "name": "report", "mode": "go", "sourceDir": "src", "outDir": "build",
        "go": {"module": "example.com/report"},
    }))


def application(root):
    config(root)
    main = root / "src/main.trb"
    for name in ("float-scalars", "float-order-optional", "float-arrays", "float-managed-calls",
                 "float-absolute-special", "float-classification", "float-rounding-boundaries",
                 "float-contraction", "math-sqrt-edges", "array-mutation-mir"):
        main.write_bytes((fixtures / (name + ".trb")).read_bytes())
        assert run(root, native, "run") == (fixtures / (name + ".out")).read_text(), name
    cases = json.loads(Path(__file__).with_name("native-language-cases.json").read_text())["cases"]
    case = next(item for item in cases if item["id"] == "math-trigonometry-alias")
    main.write_text(case["declarations"] + "\ndef main()\n" + case["body"] + "\nend\n")
    assert run(root, native, "run") == case["native"]["execute"]["stdout"]
    main.write_text('''def show(value: Float?)
 puts(value)
end
def main()
 show(nil)
 show(3.0)
 puts(-0.0)
 puts(1.0 / -0.0)
 puts(0.0 / 0.0)
 puts(0.0000001)
 puts(2 ** -1.0)
 puts(9.0 ** 0.5)
 puts((-2.0) ** 3)
end
''')
    expected = "nil\n3.0\n0.0\n-Infinity\nNaN\n0.0000001\n0.5\n3.0\n-8.0\n"
    streamed = root / "streamed.go"
    streamed.write_text(run(root, native, "build", "--stdout"))
    assert run(root, "go", "run", streamed) == expected
    binary = root / "report"
    run(root, native, "build", "--compile", "--debug", "--outfile", binary)
    assert run(root.parent, binary) == expected
    if reference:
        # The pinned reference predates the portable nil spelling.
        assert run(root, reference, "run") == "<nil>" + expected[3:]
    # Exercise the official JSON and Web package bodies together.
    main.write_text('''import trb/std/json
import { Response, ResponseCookie } from trb/web
RESPONSE_MS: Float := 2.25

def sample(value: JSON::Value): String
 field := JSON.field(value, "ms") catch |error|
  return error.path
 end
 ms := JSON.as_float(field) catch |error|
  return error.message
 end
 return ms.to_s()
end
def main()
 number := sample(JSON::Value::Object({"ms": JSON::Value::Float(RESPONSE_MS)}))
 response := Response.empty(202).set_cookie(ResponseCookie.new(name: "ms", value: number))
 puts(response.status)
 puts(response.header_values("set-cookie")[0])
 puts(sample(JSON::Value::Object({})))
 puts(sample(JSON::Value::Object({"ms": JSON::Value::String("pending")})))
end
''')
    for compiler in filter(None, (native, reference)):
        assert run(root, compiler, "run") == "202\nms=2.25\n/ms\nJSON value is not Float\n"
    test = root / "src/samples_test.trb"
    test.write_text('''import { describe, test, expect } from trb/std/test
import { Response, ResponseCookie } from trb/web
describe("Samples") do
 test("computes a ratio") do
  expect([0.25, 1.0]).to_equal([1.0 / 4, 1.0])
 end
 test("reports the observed values") do
  expect([-0.0, 1.0 / 0.0, 0.0000001]).to_equal([0.0, 2.0, 3.0])
 end
 test("rejects duplicate report cookies") do
  cookie := ResponseCookie.new(name: "ms", value: "2.25")
  Response.empty().set_cookie(cookie).set_cookie(cookie)
 end
end
''')
    for compiler in filter(None, (native, reference)):
        events = [json.loads(line) for line in run(root, compiler, "test", "--reporter", "json",
                                                   "src/samples_test.trb", status=1).splitlines()]
        assert events[-1] == {"type": "test_summary", "total": 3, "failed": 2}, events
        assert [e["message"] for e in events if e["type"] == "test_failed"] == [
            "expected [-0, Infinity, 0.0000001] to equal [0, 2, 3]",
            "trb/web response contains duplicate cookie name",
        ], events


def external(root, compiler):
    config(root)
    (root / "src/report.trb").write_text('''record Summary
 total: Float
 mean: Float
end

def summarize(samples: Array<Float>, scale: (Float) -> Float): Summary
 mut total := 0.0
 samples.each do |sample|
  total += scale(sample)
 end
 return Summary.new(total: total, mean: total / samples.size())
end

def readings(first: String, second: String): String
 left := first.try_to_f() catch |error|
  return error.input + ": " + error.message
 end
 right := second.try_to_f() catch |error|
  return error.input + ": " + error.message
 end
 return left.to_s() + "/" + right.to_s()
end

def oldest(mut samples: Array<Float>): Float
 return samples.shift()
end

def first(samples: Array<Float>): Float
 return samples.first()
end

def reading(samples: Hash<String, Float>, name: String): Float
 return samples.fetch(name)
end

def coerce(raw: String): Float
 return raw.to_f()
end

def whole(value: Float): Integer
 return value.to_i()
end

def optional(value: Float?): Float?
 return value
end

def box(value: Float): Any
 return value
end
''')
    run(root, compiler, "build")
    host = root / "host"
    host.mkdir()
    (host / "go.mod").write_text("module example.com/consumer\n\ngo 1.27\n\n"
                                 "require example.com/report v0.0.0\nreplace example.com/report => ../build\n")
    (host / "report_test.go").write_text('''package consumer

import (
 "encoding/json"
 "math"
 "testing"

 report "example.com/report/trb/application"
)

func TestSamples(t *testing.T) {
 samples := []float64{1.25, 2.75}
 result := report.Summarize(&samples, func(n float64) float64 { return n * 2 })
 body, err := json.Marshal(result)
 if err != nil || string(body) != "{\\"total\\":8,\\"mean\\":4}" { t.Fatal(string(body), err) }
 if report.First(&samples) != 1.25 || report.Oldest(&samples) != 1.25 || len(samples) != 1 { t.Fatal(samples) }
 if report.Reading(map[string]float64{"ms": 1.25}, "ms") != 1.25 { t.Fatal("reading") }
 zero := report.Coerce("-1e-999")
 if !math.Signbit(zero) || zero != 0 || !math.Signbit(report.Box(zero).(float64)) { t.Fatal(zero) }
 if report.Optional(nil) != nil || report.Optional(&zero) != &zero { t.Fatal("nullable identity") }
 if math.Float64bits(report.Coerce("4.9406564584124654e-324")) != 1 { t.Fatal("subnormal") }
 for _, sample := range []struct{ a, b, want string }{
  {"+.5", "1.e2", "0.5/100.0"}, {"-0", "-.25", "0.0/-0.25"},
  {"1", "1e309", "1e309: Float is outside the portable range"},
  {"1e999x", "2", "1e999x: invalid Float"}, {" 2", "3", " 2: invalid Float"},
  {"NaN", "1", "NaN: invalid Float"}, {"1", "0x1p1", "0x1p1: invalid Float"},
  {"1_2", "2", "1_2: invalid Float"},
 } {
  if got := report.Readings(sample.a, sample.b); got != sample.want { t.Errorf("%q != %q", got, sample.want) }
 }
 if report.Whole(-2.75) != -2 || report.Whole(9007199254740991) != 9007199254740991 { t.Fatal("truncation") }
}

func TestErrors(t *testing.T) {
 for _, tc := range []struct { name, message string; action func() }{
  {"empty sample", "Array is empty", func(){ report.First(&[]float64{}) }},
  {"empty shift", "Array is empty", func(){ report.Oldest(&[]float64{}) }},
  {"missing reading", "Hash key is missing", func(){ report.Reading(nil, "ms") }},
  {"syntax", "invalid Float", func(){ report.Coerce("1e+") }},
  {"range", "Float is outside the portable range", func(){ report.Coerce("-9e999") }},
  {"integer range", "Integer is outside the portable range", func(){ report.Whole(9007199254740992) }},
  {"infinity", "Float cannot be converted to Integer", func(){ report.Whole(math.Inf(-1)) }},
  {"nan", "Float cannot be converted to Integer", func(){ report.Whole(math.NaN()) }},
 } {
  t.Run(tc.name, func(t *testing.T){
   defer func(){ if got := recover(); got != tc.message { t.Errorf("panic = %v, want %q", got, tc.message) } }()
   tc.action()
  })
 }
}
''')
    run(host, "go", "test", "-mod=mod", "./...")


with tempfile.TemporaryDirectory(prefix="float reports ") as work:
    root = Path(work).resolve()
    application(root / "application")
    external(root / "native", native)
    if reference:
        external(root / "reference", reference)

print("Go Float conformance, debug executable, assertion display and external report package passed")
