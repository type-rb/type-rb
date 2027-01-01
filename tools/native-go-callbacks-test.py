#!/usr/bin/env python3
"""Run a callback-based transaction service through the ordinary Go CLI."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

native = Path(sys.argv[1]).resolve()
reference = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
fixtures = Path(__file__).resolve().parents[1] / "compiler/conformance/valid"


def run(args, cwd, env=None):
    result = subprocess.run(args, cwd=cwd, env=env, text=True, capture_output=True, timeout=90)
    assert result.returncode == 0, (args, result)
    return result.stdout


with tempfile.TemporaryDirectory(prefix="invoice callbacks ") as temp:
    root = Path(temp).resolve()
    src = root / "src"
    src.mkdir()
    (root / "trbconfig.jsonc").write_text(json.dumps({
        "name": "invoice", "mode": "go", "sourceDir": "src", "outDir": "generated",
        "go": {"module": "example.com/invoice"},
    }))
    (src / "ledger.trb").write_text('''import trb/std/result
record Transaction
 balance: Integer
end
record Receipt
 total: Integer
 label: String
end
alias Operation = (Transaction) -> Result<Receipt, String>

def post(balance: Integer, operation: Operation): Result<Receipt, String>
 return operation(Transaction.new(balance: balance))
end

def adjustment(amount: Integer, label: String): Operation
 return fn(tx: Transaction): Result<Receipt, String>
  total := tx.balance + amount
  if total < 0
   return Result<Receipt, String>::Err("overdrawn")
  end
  return Result<Receipt, String>::Ok(Receipt.new(total: total, label: label))
 end
end

def settle(amount: Integer): String
 status := post(40, adjustment(amount, "posted"))
 case status
 when Result::Ok(receipt)
  return receipt.label + ":" + receipt.total.to_s()
 when Result::Err(error)
  return error
 end
end

alias Next = () -> Integer
record Counters
 add: () -> Integer
 read: () -> Integer
 reset: () -> Void
end

def counters(): Counters
 mut sequence := 40
 add := fn(): Integer
  sequence += 1
  return sequence
 end
 read := fn(): Integer
  return sequence
 end
 reset := fn()
  sequence = 0
 end
 return Counters.new(add: add, read: read, reset: reset)
end

def readers(): Array<Next>
 mut result: Array<Next> := []
 [3, 7].each do |amount|
  result.push(fn(): Integer
   return amount
  end)
 end
 return result
end
''')
    main = src / "main.trb"
    main.write_text('''import { settle, counters, readers } from ledger
def main()
 puts(settle(2))
 puts(settle(-41))
 first := counters()
 other := counters()
 puts(first.add())
 puts(first.add())
 puts(first.read())
 first.reset()
 puts(first.read())
 puts(other.read())
 values := readers()
 puts(values[0]())
 puts(values[1]())
end
''')
    expected = "posted:42\noverdrawn\n41\n42\n42\n0\n40\n3\n7\n"
    run([native, "check"], root)
    assert run([native, "run"], root) == expected
    streamed = run([native, "build", "--stdout"], root)
    (root / "streamed.go").write_text(streamed)
    assert run(["go", "run", root / "streamed.go"], root) == expected
    binary = root / "invoice"
    run([native, "build", "--compile", "--debug", "--outfile", binary], root)
    assert run([binary], root.parent) == expected
    if reference:
        assert run([reference, "run"], root) == expected

    (src / "ledger_test.trb").write_text('''import { settle, counters } from ledger
import { describe, expect, test } from trb/std/test
describe("Invoice transaction") do
 test("commits or returns the callback error") do
  expect(settle(2)).to_equal("posted:42")
  expect(settle(-41)).to_equal("overdrawn")
 end
 test("shares a captured sequence only within its factory call") do
  counter := counters()
  expect(counter.add()).to_equal(41)
  expect(counter.read()).to_equal(41)
  counter.reset()
  expect(counter.read()).to_equal(0)
  other := counters()
  expect(other.read()).to_equal(40)
 end
end
''')
    selected = ["test", "--reporter", "json", "src/ledger_test.trb"]
    events = [json.loads(s) for s in run([native, *selected], root).splitlines()]
    assert events[-1] == {"type": "test_summary", "failed": 0, "total": 2}
    tests = root / "invoice-tests"
    run([native, "test", "--compile", "--outfile", tests], root)
    compiled = run([tests], root.parent, dict(os.environ, TRB_TEST_REPORTER="json"))
    assert [json.loads(s) for s in compiled.splitlines()] == events
    if reference:
        assert [json.loads(s) for s in run([reference, *selected], root).splitlines()] == events

    for case in ("named-function-values", "nominal-interface-callable", "singleton-callable-effects"):
        main.write_bytes((fixtures / (case + ".trb")).read_bytes())
        expected = (fixtures / (case + ".out")).read_text()
        assert run([native, "run"], root) == expected, case
        if reference:
            assert run([reference, "run"], root) == expected, case

    # Alternatives that Go can tell apart at runtime cross a callback untagged.
    main.write_text('''def label(value: Integer | String | Array<Integer>): String
 case value
 when Integer(number)
  return "code " + number.to_s()
 when String(text)
  return "name " + text
 else
  return "list"
 end
end
def apply(callback: (Integer | String | Array<Integer>) -> String, value: Integer | String | Array<Integer>): String
 return callback(value)
end
def lookup(code: Integer): () -> Integer | String
 return fn(): Integer | String
  if code > 0
   return code
  end
  return "missing"
 end
end
def main()
 items := [1, 2]
 puts(apply(label, 7))
 puts(apply(label, "seven"))
 puts(apply(label, items))
 puts(lookup(4)())
 puts(lookup(0)())
end
''')
    expected = "code 7\nname seven\nlist\n4\nmissing\n"
    assert run([native, "run"], root) == expected
    if reference:
        assert run([reference, "run"], root) == expected

    binary.write_bytes(b"prior executable")
    for signature in ("(Hash<String, Integer> | Integer) -> Integer", "() -> Hash<String, Integer> | Integer"):
        main.write_text(f"def accepts(callback: {signature})\nend\ndef main()\nend\n")
        run([native, "check"], root)
        failed = subprocess.run([native, "build", "--compile", "--outfile", binary],
                                cwd=root, capture_output=True, text=True, timeout=90)
        assert failed.returncode != 0 and not failed.stdout, failed
        message = f"Go source output does not support parameter type {signature}"
        assert f"main.trb:1: error[TRBN4004]: {message}" in failed.stderr, failed
        assert binary.read_bytes() == b"prior executable"

print("Go callback transactions, capture lifetimes, generated source and compiled tests passed")
