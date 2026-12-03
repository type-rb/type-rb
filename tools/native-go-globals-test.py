#!/usr/bin/env python3
"""Run an initialized, stateful Go application and its ordinary test runner."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

native = Path(sys.argv[1]).resolve()
reference = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None


def run(args, directory, *, env=None, status=0):
    result = subprocess.run(args, cwd=directory, env=env, capture_output=True, text=True, timeout=90)
    assert result.returncode == status, (args, result)
    return result


def cases(result):
    return [json.loads(line) for line in result.stdout.splitlines()]


with tempfile.TemporaryDirectory(prefix="go global state ") as temporary:
    root = Path(temporary).resolve()
    src = root / "src"
    src.mkdir()
    (root / "trbconfig.jsonc").write_text(json.dumps({
        "name": "ledger", "mode": "go", "sourceDir": "src", "outDir": "generated",
        "go": {"module": "example.com/ledger"},
    }))
    (src / "catalog.trb").write_text('''mut sequence := 0
mut entries: Array<String> := []
mut last: String? := nil

def allocate(name: String): Integer
 sequence += 1
 entries.push(name)
 last = name
 return sequence
end

def recent(): String
 if last != nil
  return last
 end
 return "none"
end

def entry_count(): Integer
 return entries.size()
end

def base_price(): Integer
 return 39 + allocate("opening")
end

UNIT_PRICE := base_price()
''')
    (src / "ledger.trb").write_text('''import { UNIT_PRICE, allocate } from catalog

record Policy
 unit: Integer
end

POLICY := Policy.new(unit: UNIT_PRICE)
mut sequence := 100

def issue(name: String): Integer
 sequence += 1
 return POLICY.unit + allocate(name)
end

def invoice_number(): Integer
 return sequence
end
''')
    entry = src / "main.trb"
    entry.write_text('''import { issue, invoice_number } from ledger
import { entry_count, recent } from catalog

def main()
 puts(issue("invoice"))
 puts(invoice_number())
 puts(entry_count())
 puts(recent())
end
''')
    # The source loader checks every module. Only entry dependencies initialize.
    (src / "unused.trb").write_text('def mark(): Integer\n puts("unrelated")\n return 0\nend\nUNUSED := mark()\n')
    expected = "42\n101\n2\ninvoice\n"
    run([native, "check"], root)
    assert run([native, "run"], root).stdout == expected
    streamed = run([native, "build", "--stdout"], root).stdout
    assert not (root / "generated").exists()
    (root / "streamed.go").write_text(streamed)
    assert run(["go", "run", root / "streamed.go"], root).stdout == expected
    run([native, "build"], root)
    assert run(["go", "run", "."], root / "generated/trb").stdout == expected
    debug = root / "ledger-debug"
    run([native, "build", "--compile", "--debug", "--outfile", debug], root)
    assert run([debug], root.parent).stdout == expected
    symbols = run(["go", "tool", "objdump", "-s", "main.function[0-9]+", debug], root).stdout
    assert "catalog.trb:" in symbols and "ledger.trb:" in symbols
    if reference:
        assert run([reference, "run"], root).stdout == expected

    (src / "ledger_test.trb").write_text('''import { describe, expect, test } from trb/std/test
import { issue, invoice_number } from ledger
import { entry_count, recent } from catalog

describe("Invoices") do
 test("uses the initialized catalog") do
  expect(issue("first")).to_equal(42)
  expect(recent()).to_equal("first")
 end
 test("shares the ledger within one process") do
  expect(issue("second")).to_equal(43)
  expect(invoice_number()).to_equal(102)
  expect(entry_count()).to_equal(3)
 end
end
''')
    selected = ["test", "--reporter", "json", "src/ledger_test.trb"]
    events = cases(run([native, *selected], root))
    assert events[-1] == {"type": "test_summary", "total": 2, "failed": 0}, events
    tests = root / "ledger-tests"
    run([native, "test", "--compile", "--debug", "--outfile", tests], root)
    assert cases(run([tests], root.parent, env=dict(os.environ, TRB_TEST_REPORTER="json"))) == events
    if reference:
        assert cases(run([reference, *selected], root)) == events

    # Imports through two different modules must initialize the shared value once.
    for name, text in {
        "shared": 'def mark(label: String): Integer\n puts(label)\n return 1\nend\nBASE := mark("shared")\n',
        "first": 'import { mark, BASE } from shared\nFIRST := mark("first") + BASE\n',
        "second": 'import { mark } from shared\nimport { FIRST } from first\nSECOND := mark("second") + FIRST\n',
        "main": 'import { SECOND } from second\nimport { FIRST } from first\ndef main()\n puts(SECOND + FIRST)\nend\n',
    }.items():
        (src / (name + ".trb")).write_text(text)
    ordered = "shared\nfirst\nsecond\n5\n"
    assert run([native, "run"], root).stdout == ordered
    if reference:
        assert run([reference, "run"], root).stdout == ordered

    entry.write_text('''def increment(value: Integer): Integer
 return value + 1
end
LIMIT := increment(9007199254740991)
def main()
 puts("entered main")
 puts(LIMIT)
end
''')
    failed = subprocess.run([native, "run"], cwd=root, capture_output=True, text=True, timeout=90)
    assert failed.returncode != 0 and "Integer is outside the portable range" in failed.stderr, failed
    assert "entered main" not in failed.stdout, failed

    (src / "queues.trb").write_text('''interface Queue
 submit(*, priority: Integer, copies: Integer): Integer
 clear()
end

class Counted implements Queue
 @count: Integer
 def initialize(count: Integer)
  @count = count
 end
 def submit(*, copies: Integer, priority: Integer): Integer
  @count = @count + copies
  return @count * 10 + priority
 end
 def clear()
  @count = 0
 end
end

class Ignore implements Queue
 def submit(*, priority: Integer, copies: Integer): Integer
  return -1
 end
 def clear()
 end
end

DEFAULT: Queue := Counted.new(3)
mut active: Queue := Counted.new(3)

def enqueue(): Integer
 return active.submit(priority: 2, copies: 1)
end

def replace()
 active = Ignore.new()
end
''')
    entry.write_text('''import { DEFAULT, enqueue, replace } from queues
def main()
 puts(enqueue())
 replace()
 puts(enqueue())
 DEFAULT.clear()
 puts(DEFAULT.submit(priority: 7, copies: 2))
end
''')
    assert run([native, "run"], root).stdout == "42\n-1\n27\n"
    (src / "queues_test.trb").write_text('''import { DEFAULT, enqueue, replace } from queues
import { describe, expect, test } from trb/std/test
describe("Queue adapter") do
 test("dispatches through the configured adapter") do
  expect(enqueue()).to_equal(42)
  replace()
  expect(enqueue()).to_equal(-1)
  DEFAULT.clear()
  expect(DEFAULT.submit(priority: 7, copies: 2)).to_equal(27)
 end
end
''')
    selected = ["test", "--reporter", "json", "src/queues_test.trb"]
    events = cases(run([native, *selected], root))
    assert events[-1] == {"type": "test_summary", "total": 1, "failed": 0}, events
    if reference:
        assert run([reference, "run"], root).stdout == "42\n-1\n27\n"
        assert cases(run([reference, *selected], root)) == events

    fixtures = Path(__file__).resolve().parents[1] / "compiler/conformance/valid"
    for name in ("object-class-generic-interface", "object-class-inherited-interface", "object-class-interface-array"):
        entry.write_bytes((fixtures / (name + ".trb")).read_bytes())
        expected = (fixtures / (name + ".out")).read_text()
        assert run([native, "run"], root).stdout == expected, name
        if reference:
            assert run([reference, "run"], root).stdout == expected, name

print("Go project globals passed initialization, mutation, interface dispatch, source, debug and runner checks")
