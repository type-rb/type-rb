#!/usr/bin/env python3
"""Call the published TypeRB API from a separate, offline Go module."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


native = Path(sys.argv[1]).resolve()
reference = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
module = "example.com/metrics"
api_source = """record Entry
 value: Integer
end

def wrap_number(value: Integer): Entry
 return Entry.new(value: value)
end

def add_value(mut values: Array<Integer>, value: Integer): Array<Integer>
 values.push(value)
 return values
end

def count_for(counts: Hash<String, Integer>, key: String): Integer
 return counts[key]
end

def maybe(value: Integer?): Integer?
 return value
end

def lookup(table: Hash<String, Any>, key: String): Any
 return table[key]
end

def copy_entries(items: Array<Entry>): Array<Entry>
 return items.dup()
end

def unpack(entry: Entry): Integer
 return entry.value
end

def source_nil(): Any
 return nil
end

def ready?(): Boolean
 return true
end

def _private_number(): Integer
 return 41
end

record Token
 number: Integer
end
def mark(): Token
 return Token.new(number: 1)
end

def public_number(): Integer
 return _private_number() + 1
end
"""
relay_source = """def relay(value: Any): Any
 return value
end

def marker(label: String, value: Any)
 return
end

record Token
 label: String
end
def mark(): Token
 return Token.new(label: "relay")
end

def choose(value: Any = "fallback"): Any
 return value
end

def labeled(first: Integer, second: Integer = first + 1, *, meta: Any, last: Integer = second + 1): Integer
 return first + second + last
end

def through(value: Any, visit: (Any) -> Any): Any
 return visit(value)
end

def boxed_number(value: Integer): Any
 return relay(value)
end
"""
consumer = """package main

import (
 "fmt"
 api "example.com/metrics/trb/application"
)

func main() {
 row := &struct{ n int }{37}
 var empty *int
 api.Marker("row", row)
 defer func() {
  if p := recover(); p != "missing named argument meta" { panic(fmt.Sprintf("unexpected panic: %v", p)) }
 }()
 fmt.Println(api.Choose() == "fallback", api.Choose(nil) == nil, api.Choose(row) == row)
 fmt.Println(api.Labeled(10, nil, map[string]any{"meta": nil}),
  api.Labeled(1, []any{4}, map[string]any{"meta": row, "last": 7}))
 var one api.NUMBER_TOKEN = api.NUMBER_MARK()
 var two api.RELAY_TOKEN = api.RELAY_MARK()
 fmt.Println(one.Number, two.Label, api.Through(row, func(v any) any { return v }) == row)
 list := []int{37}
 p := api.AddValue(&list, 42)
 counts := map[string]int{"one": 1}
 n := api.PublicNumber()
 fmt.Println(api.Relay(row) == row, api.Relay(nil) == nil, api.Relay(empty) == empty)
 fmt.Println(api.BoxedNumber(19).(int), p == &list, list, api.CountFor(counts, "one"))
 var made api.Entry = api.WrapNumber(n)
 host := api.Entry{Value: 17}
 rows := []api.Entry{host}
 copied := api.CopyEntries(&rows)
 (*copied)[0].Value = 5
 fmt.Println(api.Unpack(rows[0]), api.Unpack((*copied)[0]), copied != &rows,
  api.Lookup(map[string]any{"item": row}, "item") == row, api.SourceNil() == nil)
 fmt.Println(made.Value, api.Maybe(nil) == nil, api.Maybe(&n) == &n, api.TrbQuestion_72656164793f())
 api.Labeled(1, nil, nil)
}
"""
# Distinct source modules can declare the same record and function.
for prefix, owner in [("NUMBER", "numbers"), ("RELAY", "nested/relay")]:
    record_id = hashlib.sha256((owner + "\0record\0Token").encode()).hexdigest()[:16]
    function_id = (owner + "\0mark\0mark").encode().hex()
    consumer = consumer.replace(prefix + "_TOKEN", "TrbType" + record_id)
    consumer = consumer.replace(prefix + "_MARK", "TrbFunction_" + function_id)
expected = "true true true\n33 12\n1 relay true\ntrue true true\n19 true [37 42] 1\n17 5 true true true\n42 true true true\n"


def run(args, directory, *, ok=True):
    proc = subprocess.run(args, cwd=directory, env=dict(os.environ, GOWORK="off", GOPROXY="off"),
                          capture_output=True, text=True, timeout=90)
    if ok:
        assert proc.returncode == 0, (args, proc.stdout, proc.stderr)
    return proc


def exercise(root, compiler):
    src = root / "src"
    (src / "nested").mkdir(parents=True)
    (src / "numbers.trb").write_text(api_source)
    (src / "nested" / "relay.trb").write_text(relay_source)
    config = {"name": "metrics", "mode": "go", "sourceDir": "src", "outDir": "out",
              "go": {"module": module}}
    (root / "trbconfig.jsonc").write_text(json.dumps(config))
    out = root / "out"
    external = root / "consumer"
    external.mkdir()
    (external / "main.go").write_text(consumer)
    (external / "go.mod").write_text(
        f"module example.com/consumer\n\ngo 1.27\n\nrequire {module} v0.0.0\n"
        f"replace {module} => {json.dumps(str(out))}\n"
    )
    for application in (False, True):
        if application:
            (src / "main.trb").write_text(
                'import { boxed_number } from nested/relay\nimport { public_number } from numbers\ndef main()\n puts(boxed_number(public_number()))\nend\n')
        run([compiler, "check"], root)
        run([compiler, "build"], root)
        assert run(["go", "run", "-mod=mod", "."], external).stdout == expected
        assert module + "/trb/application" in run(["go", "list", "./..."], out).stdout.splitlines()
        # Code outside this package cannot call a file-private helper.
        hidden = external / "hidden.go"
        hidden.write_text('package main\nimport api "example.com/metrics/trb/application"\nvar _ = api.PrivateNumber\n')
        denied = run(["go", "build", "."], external, ok=False)
        assert denied.returncode != 0 and "undefined: api.PrivateNumber" in denied.stderr, denied
        hidden.unlink()
        if application:
            assert run([compiler, "run"], root).stdout == "42\n"
    if compiler == native:
        assert run(["go", "run", "./trb"], out).stdout == "42\n"
        main = out / "trb/main.go"
        nested_module = out / "trb/go.mod"
        manifest = out / "go.mod"
        generated = out / "trb/application/application.go"
        launcher = main.read_bytes()
        package = generated.read_bytes()
        old_manifest = 'module "example.com/older"\n\ngo 1.27\n'
        nested_module.write_text(old_manifest)
        # An unrelated nested module blocks the build even if its go.mod looks generated.
        assert run([compiler, "build"], root, ok=False).returncode != 0
        assert main.read_bytes() == launcher and nested_module.read_text() == old_manifest
        main.write_text('package main\nimport "fmt"\nvar _ = fmt.Println\n'
                        'const typeRBIntegerLimit int64 = 9007199254740991\n'
                        'func main() { function0() }\nfunc function0() { fmt.Println(42) }\n')
        (out / "notes.txt").write_text("preserve")
        # Builders serialize the inspection, migration and replacement of the project tree.
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda _: run([compiler, "build"], root), range(3)))
        assert not nested_module.exists()
        assert main.read_bytes() == launcher and generated.read_bytes() == package
        assert (out / "notes.txt").read_text() == "preserve"
        saved_manifest = manifest.read_bytes()
        manifest.write_bytes(saved_manifest + b"\nreplace example.org/tool => ../tool\n")
        modified = manifest.read_bytes()
        run([compiler, "build"], root)
        assert manifest.read_bytes() == modified
        manifest.write_text("module unrelated.example/keep\n\ngo 1.27\n")
        assert run([compiler, "build"], root, ok=False).returncode != 0
        assert "unrelated.example/keep" in manifest.read_text()
        assert main.read_bytes() == launcher and generated.read_bytes() == package
        manifest.write_bytes(saved_manifest)
        # Refuse a non-regular output before replacing any other artifact.
        generated.unlink()
        generated.symlink_to(out / "notes.txt")
        assert run([compiler, "build"], root, ok=False).returncode != 0
        assert generated.is_symlink() and (out / "notes.txt").read_text() == "preserve"
        generated.unlink()
        run([compiler, "build"], root)
        (src / "main.trb").unlink()
        run([compiler, "build"], root)
        assert run(["go", "run", "-mod=mod", "."], external).stdout == expected
        assert not main.exists()
        assert run(["go", "run", "./trb"], out, ok=False).returncode != 0
        # An entryless library initializes even the modules with no importers.
        (src / "state.trb").write_text(
            "mut counter := 41\n"
            "def advance(): Integer\n counter += 1\n return counter\nend\n"
        )
        run([compiler, "build"], root)
        (external / "state_test.go").write_text("""package main
import (
 "testing"
 api "example.com/metrics/trb/application"
)
func TestImportedState(t *testing.T) {
 if a, b := api.Advance(), api.Advance(); a != 42 || b != 43 { t.Fatal(a, b) }
}
""")
        run(["go", "test", "-mod=mod", "."], external)
        before = (out / "trb/application/application.go").read_bytes()
        (src / "invalid.trb").write_text("def unfinished(\n")
        assert run([compiler, "build"], root, ok=False).returncode != 0
        assert (out / "trb/application/application.go").read_bytes() == before


with tempfile.TemporaryDirectory(prefix="go package ") as directory:
    for label, tool in [("reference", reference), ("native", native)]:
        if tool is not None:
            exercise(Path(directory) / label, tool)
            print(f"{label} external library and application passed")
