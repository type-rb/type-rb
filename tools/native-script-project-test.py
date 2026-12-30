#!/usr/bin/env python3
"""Exercise the Native Ruby and TypeScript application entry and test runner."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from source_project_files import probe_project_files
from source_test_values import probe_structures, probe_value_assertions, value_fixtures

native = Path(sys.argv[1]).resolve()
fixtures = Path(__file__).resolve().parents[1] / "fixtures/projects/test-positional-duplicate-names/app"
reference = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None

corpus = json.loads(Path(__file__).with_name("native-language-cases.json").read_text())
by_id = {case["id"]: case for case in corpus["cases"]}
corpus_cases = [by_id[name] for name in (
    "string-trimming-unicode-white-space", "string-trimming-non-white-space",
    "string-trimming-interior-and-nul", "string-trimming-invalid-bytes",
    "string-query-unicode", "string-query-boundaries", "string-transform-replace-literal",
    "string-slice-success", "string-slice-range-values", "string-slice-transfer",
    *(f"string-transform-split-{name}" for name in (
        "empty", "missing", "edges", "overlap", "wide-pattern", "unicode", "combining", "literal", "space", "nul")),
    "power-integer", "power-float", "union-scalar-cases", "union-optional", "union-record-field", "literal-union",
    "puts-array-union-elements", "puts-array-any-elements", "puts-array-nullable-floats",
    "puts-newtype-values", "output-float-array-portable", "array-any-output", "nullable-any-presence",
    "nullable-any-union", "nullable-any-nominal",
    "range-iteration", "range-max-endpoint", "builtin-number-i", "math-trigonometry-alias",
)]


def run(command, project, status=0, env=None):
    result = subprocess.run(command, cwd=project, text=True, capture_output=True,
                            timeout=60, env=env)
    assert result.returncode == status, (command, result)
    return result


def events(compiler, project, args, status):
    result = run([compiler, "test", "--reporter", "json", *args], project, status)
    assert not result.stderr, result
    return [json.loads(line) for line in result.stdout.splitlines()]


def adapters(root, compiler, runtime):
    root.mkdir()
    src = root / "src"
    src.mkdir()
    mode = "ruby" if runtime == "ruby" else "typescript"
    config = {"name": "notices", "sourceDir": "src", "outDir": "dist", "mode": mode}
    if mode == "ruby":
        config["ruby"] = {"loader": "require_relative", "version": (Path(__file__).resolve().parents[1] / ".ruby-version").read_text().strip()}
    else:
        config["typescript"] = {"runtime": runtime, "moduleType": "module"}
    (root / "trbconfig.jsonc").write_text(json.dumps(config))
    (src / "unused.trb").write_text('def ping(): Integer\n puts("inactive")\n return 0\nend\nNOISE := ping()\n'
                                    'def current(): Integer\n return NOISE\nend\n')
    (src / "limits.trb").write_text('''mut count := 0
def allocate(): Integer
 count += 1
 return count + 2
end
INITIAL := allocate()
''')
    (src / "notices.trb").write_text('''import { INITIAL, allocate } from limits
interface Sender
 submit(*, priority: Integer, copies: Integer): Integer
 clear()
end
class Outbox implements Sender
 @sent: Integer
 def initialize(sent: Integer)
  @sent = sent
 end
 def submit(*, copies: Integer, priority: Integer): Integer
  @sent = @sent + copies
  return @sent * 10 + priority
 end
 def clear()
  @sent = 0
 end
end
class Disabled implements Sender
 def submit(*, priority: Integer, copies: Integer): Integer
  return -1
 end
 def clear()
 end
end
mut sender: Sender := Outbox.new(INITIAL)
mut latest: Integer? := nil
alias Send = (Integer) -> Integer

def deliveries(): Array<Send>
 mut callbacks: Array<Send> := []
 [1, 2].each do |copies|
  callbacks.push(fn(priority: Integer): Integer
   return sender.submit(priority: priority, copies: copies)
  end)
 end
 return callbacks
end

def process(): Integer
 if latest != nil
  return -2
 end
 batch := deliveries()
 first := batch[0](2)
 sender.clear()
 second := batch[1](7)
 sender = Disabled.new()
 latest = second
 return first + second + batch[0](9) + allocate()
end
''')
    (src / "main.trb").write_text("import { process } from notices\ndef main()\n puts(process())\n puts(process())\nend\n")
    (src / "notices_test.trb").write_text('''import { process } from notices
import { describe, expect, test } from trb/std/test
describe("Delivery") do
 test("initializes the adapter and binds each callback separately") do
  expect(process()).to_equal(72)
  expect(process()).to_equal(-2)
 end
end
''')
    run([compiler, "check"], root)
    run([compiler, "build"], root)
    suffix = "rb" if runtime == "ruby" else "ts"
    entry = root / "dist/trb/entry/application" / ("main." + suffix)
    if runtime != "ruby":
        run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext", entry], root)
    else:
        run(["ruby", "-c", entry], root)
    if runtime != "browser":
        for cmd in ([runtime, entry], [compiler, "run"]):
            assert run(cmd, root).stdout == "72\n-2\n"
        load = ('require_relative "dist/unused"; puts current()' if runtime == "ruby" else
                'import { current } from "./dist/unused.ts"; console.log(current())')
        assert run([runtime, "-e", load], root).stdout == "inactive\n0\n"
        result = run([compiler, "test", "src/notices_test.trb"], root)
        assert "1 test(s), 0 failure(s)" in result.stdout



def json_round_trip(project, runtime, entry):
    main = project / "src/main.trb"
    main.write_text(r'''import trb/std/json
def report(input: String)
 value := JSON.parse(input) catch |error|
  puts(error.message)
  return
 end
 output := JSON.stringify(value) catch |error|
  puts(error.message)
  return
 end
 puts(output)
end
def number(input: String)
 value := input.try_to_f() catch |error|
  puts(error.message)
  return
 end
 puts(value.to_s())
end
def main()
 report("[{\"2\":2,\"10\":10,\"～\":1,\"\\ud83d\\ude00\":\"a\\n晴れ<>&\"}]")
 report("[\"\ufeffx\",\"\\u0000\",0.25]")
 report("1e999")
 number(".25")
 number("1e999")
 number("invalid")
end
''')
    run([native, "build"], project)
    if runtime == "node":
        run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext", entry], project)
    result = run([runtime, entry], project)
    expected = ('[{"10":10,"2":2,"😀":"a\\n晴れ<>&","～":1}]\n'
                '["\ufeffx","\\u0000",0.25]\nJSON number is not finite\n'
                '0.25\nFloat is outside the portable range\ninvalid Float\n')
    assert result.stdout == expected, (runtime, result.stdout, expected)


def checksum_compatibility(root):
    # Use the portable package algorithm on raw octets. Its String adapter
    # requires the compiler's own bootstrap context to read non-ASCII bytes.
    compiler = Path(__file__).resolve().parents[1] / "compiler"
    root.mkdir()
    for source in ("cli/cli_checksum", "src/project/package_checksum",
                   "src/support/compiler_bytes", "src/support/literals"):
        path = root / (source.split("/", 1)[1] + ".trb")
        path.parent.mkdir(exist_ok=True)
        shutil.copyfile(compiler / (source + ".trb"), path)
    main = root / "main.trb"
    main.write_text("""import { cli_checksum } from cli_checksum
import { package_checksum_bytes } from project/package_checksum

def compare(text: String)
 data := text.to_bytes()
 mut octets: Array<Integer> := []
 mut i := 0
 while i < data.size()
  octets.push(data.at(i))
  i += 1
 end
 puts(package_checksum_bytes(octets))
 puts(cli_checksum(text))
end

def main()
 compare("")
 mut text := ""
 while text.size() < 65
  text += "a"
  if [55, 56, 63, 64, 65].include?(text.size())
   compare(text)
  end
 end
 compare("雨🌱")
 mut large := "ab"
 while large.size() < 2097152
  large += large
 end
 compare(large)
end
""")
    inputs = [b"a" * size for size in (0, 55, 56, 63, 64, 65)] + ["雨🌱".encode(), b"ab" * 1048576]
    expected = ["sha256:" + hashlib.sha256(data).hexdigest() for data in inputs for _ in range(2)]
    assert run([native, "run", main], root).stdout.splitlines() == expected


def forwarding(project, entry):
    main = project / "src/main.trb"
    sizes = []
    for count in (20, 40, 80):
        lines = ["def score(seed: Integer): Integer"]
        lines.extend(f" part{i} := seed + {i}" for i in range(count))
        lines.append(" mut total := 0")
        for i in range(count):
            lines.extend([f" if part{i} > {i}", f"  total += part{i}", " end"])
        lines.extend([" return total", "end", "def main()", " puts(score(3))",
                      " puts(score(0))", "end", ""])
        main.write_text("\n".join(lines))
        run([native, "build"], project)
        sizes.append((project / "dist/main.ts").stat().st_size)
        assert run(["node", entry], project).stdout == f"{count * (count + 5) // 2}\n0\n"
    # Doubling locals and branches used to quadruple the declarations and
    # parallel copies. Allow for wider IDs without timing the host.
    assert all(2 * large < 5 * small for small, large in zip(sizes, sizes[1:])), sizes
    run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext", entry], project)

    main.write_text("""def rotate(turns: Integer, first: Integer, second: Integer): Integer
 mut left := first
 mut right := second
 mut step := 0
 mut history: Array<Integer> := []
 while step < turns
  old := left
  left = right
  right = old
  if left > right
   history.push(left)
  else
   history.push(right)
  end
  step += 1
 end
 if turns > 0
  saved := history[0]
  get := fn(): Integer
   return saved + first
  end
  puts(get())
 end
 puts(history.size())
 return left * 10 + right
end
def main()
 puts(rotate(0, 2, 3))
 puts(rotate(1, 2, 3))
 puts(rotate(4, 2, 3))
end
""")
    run([native, "build"], project)
    run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext", entry], project)
    expected = "0\n23\n5\n1\n32\n5\n4\n23\n"
    assert run(["node", entry], project).stdout == expected
    if reference:
        assert run([reference, "run"], project).stdout == expected


def browser_values(project, runtime):
    src = project / "src"
    (src / "leaf.trb").write_text("record Leaf\n id: Integer\nend\n")
    (src / "branch.trb").write_text("""import leaf
record Branch
 ok: Boolean
 tip: Leaf?
end

def sample(): Branch
 return Branch.new(ok: true, tip: Leaf.new(id: 12))
end
""")
    main = src / "main.trb"
    main.write_text("""import leaf
import { sample, Branch } from branch

def inspect_tip(b: Branch): Integer
 return 0 if !b.ok || b.tip == nil
 read := fn(): Integer
  return b.tip.id
 end
 return read()
end

def main()
 b := sample()
 if b.ok && b.tip != nil
  puts(b.tip.id)
 end
 puts(inspect_tip(b))
 puts(b.ok && b.tip != nil ? b.tip.id : 0)
 if !b.ok
  puts(0)
 elsif !(!b.ok || b.tip == nil)
  puts(b.tip.id)
 end
 f := "-2.75".to_f()
 puts(f.to_i())
 puts(f.round())
 puts(f.floor())
 puts(f.ceil())
 text := "a🌱"
 puts(text.reverse())
 puts(text.chars()[1])
 puts(text.codepoints()[1])
 mut a := [2, 3]
 other := a.reverse()
 a.unshift(1)
 puts(a.shift())
 puts(other[0])
 mut h := {"z" => 4, "a" => 7}
 copy := h.dup()
 h.delete("z")
 puts(h.size())
 puts(copy.values().size())
 copy.each do |key, value|
  puts(key + value.to_s())
 end
end
""")
    expected = "12\n" * 4 + "-2\n-3\n-3\n-2\n🌱a\n🌱\n127793\n1\n3\n1\n2\nz4\na7\n"
    for compiler in [native] + ([reference] if reference else []):
        output = run([compiler, "run"], project).stdout
        assert output == expected, (runtime, compiler, output)
    run([native, "build"], project)
    if runtime != "ruby":
        run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext",
             "dist/trb/entry/application/main.ts"], project)
    for body in (
        "b = sample()\n  puts(b.tip.id)",
        "read := fn(): Integer\n   return b.tip.id\n  end\n  puts(read())",
    ):
        main.write_text(f"""import {{ sample }} from branch
def main()
 mut b := sample()
 if b.ok && b.tip != nil
  {body}
 end
end
""")
        error = run([native, "check"], project, 1).stderr
        assert "field access" in error, error
    main.write_text("""import leaf
import { sample } from branch
def main()
 b := sample()
 puts(b.ok)
end
""")
    assert "unused import Leaf" in run([native, "check"], project, 1).stderr
    main.write_text("""import { sample } from branch
def main()
 b := sample()
 if b.ok || b.tip != nil
  puts(b.tip.id)
 end
end
""")
    assert "field access" in run([native, "check"], project, 1).stderr
    main.write_text("""def main()
 i := 3
 x := 2.5
 puts(x * 2.0)
 puts(x * i)
 puts(i * x)
 mut y := x
 y *= 2.0
 puts(y)
 puts(x ** 2.0)
 puts(i ** 2)
 puts(2.0 ** i)
 puts(4.0 ** 0.5)
 huge := "1.0e300".to_f()
 puts(huge * huge)
 puts((-1.0) ** 0.5)
 puts((0.0 / 0.0) * x)
 puts(1.0 / (-0.0 * x))
 puts(1.0 / ((-0.0) ** i))
 puts(x * 0.1 + 0.2)
 puts((-1) ** 9007199254740991)
 puts(2 ** 52)
 puts(i.clamp(0, 2))
 puts(i.clamp(4, 5))
 a := [1, 2, 3]
 mut part := a.slice(0..1)
 part[0] = 9
 puts(a[0])
 puts(part.size())
 puts(a.slice(1...3)[1])
 puts(a.slice(3...3).size())
 a.each_slice(2) do |chunk|
  puts(chunk[0])
  puts(chunk.size())
 end
 mut h := {"green" => 1}
 merged := h.merge({"green" => 2, "blue" => 3})
 puts(h["green"])
 puts(merged["green"])
 h.update(merged)
 puts(h["blue"])
 bytes := "a".to_bytes()
 joined := bytes.concat("🌱".to_bytes())
 puts(joined.to_s())
 puts(bytes.size())
end
""")
    expected = ("5.0\n7.5\n7.5\n5.0\n6.25\n9\n8.0\n2.0\nInfinity\nNaN\nNaN\n-Infinity\n-Infinity\n"
                "0.45\n-1\n4503599627370496\n2\n4\n1\n2\n3\n0\n1\n2\n3\n1\n1\n2\n3\na🌱\n1\n")
    for compiler in [native] + ([reference] if reference else []):
        actual = run([compiler, "run"], project).stdout
        assert actual == expected, (runtime, compiler, actual)
    if runtime != "ruby":
        run([native, "build"], project)
        run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext",
             "dist/trb/entry/application/main.ts"], project)
    main.write_text("""def show(value: Any)
  puts(value)
end
def main()
  show([3])
  show(8.0)
  show(0.00001)
  show(nil)
end
""")
    # TypeScript erases Integer and Float to number at an Any boundary.
    number = "8.0" if runtime == "ruby" else "8"
    assert run([native, "run"], project).stdout == f"[3]\n{number}\n0.00001\nnil\n"
    for value in ['Point.new(x: 2)', '{"a" => 1}']:
        main.write_text('record Point\n x: Integer\nend\ndef main()\n'
                        f' item: Any := {value}\n values: Array<Any> := [1, item]\n puts(values)\nend\n')
        run([native, "build"], project)
        entry = project / "dist/trb/entry/application" / ("main.rb" if runtime == "ruby" else "main.ts")
        result = subprocess.run([runtime, entry], cwd=project, capture_output=True, text=True, timeout=30)
        assert result.returncode and not result.stdout and "Any value cannot be printed" in result.stderr, result
    for statement, reason in [
        ("i := 2\n puts(i ** -1)", "negative Integer exponent"),
        ("puts(2 ** 53)", "Integer is outside the portable range"),
        ("puts(9007199254740991 * 2)", "Integer is outside the portable range"),
        ("puts(2.clamp(3, 1))", "clamp minimum exceeds maximum"),
        ("n := 0\n [1].each_slice(n) { |chunk| puts(chunk.size()) }", "each_slice size must be greater than zero"),
        ("puts([1, 2].slice(-1...1).size())", "Array slice range is out of bounds"),
        ("puts([1, 2].slice(2...1).size())", "Array slice range is out of bounds"),
        ("puts([1, 2].slice(0..2).size())", "Array slice range is out of bounds"),
    ]:
        main.write_text(f"def main()\n {statement}\nend\n")
        run([native, "build"], project)
        entry = project / "dist/trb/entry/application" / ("main.rb" if runtime == "ruby" else "main.ts")
        result = subprocess.run([runtime, entry], cwd=project, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0 and reason in result.stderr, (runtime, statement, result)
    (src / "leaf.trb").unlink()
    (src / "branch.trb").unlink()


def public_shapes(project):
    """TypeScript callers can supply values directly, including falsy values."""
    src = project / "src"
    src.mkdir(parents=True)
    config = {"name": "shapes", "sourceDir": "src", "outDir": "dist", "mode": "typescript",
              "typescript": {"runtime": "node", "moduleType": "module", "packageManager": "npm"}}
    (project / "trbconfig.jsonc").write_text(json.dumps(config))
    source = src / "shapes.trb"
    source.write_text("""newtype Id = Integer
alias Maybe = String?
def greet(name: String, times: Integer = 2, label: String = name + times.to_s()): String
 return label
end
class Scale
 @base: Integer
 def initialize(x: Integer = 4, y: Integer = x + 1)
  @base = y
 end
 def add(n: Integer = @base): Integer
  return @base + n
 end
 def self.offset(n: Integer = 3): Integer
  return n + 1
 end
end
class Base
 def title(): String
  return "base"
 end
end
class Child < Base
end
enum Color
 Red
 Green
end
enum State
 Ready = "READY"
 Done = "DONE"
end
enum Mark
 Dot
 Box(width: Integer, label: String)
end
record Item
 code: Id
 note: String?
 choice: String | Boolean
end
def pass(item: Item): Item
 return item
end
def maybe(x: Maybe?): Maybe?
 return x
end
def store(x: Id | Integer): Id | Integer
 return x
end
def color(): Color
 return Color::Red
end
def state(): State
 return State::Done
end
def boxed(): Mark
 return Mark::Box(2, "ok")
end
def width(mark: Mark): Integer
 case mark
 when Mark::Dot
  return 0
 when Mark::Box(w, _)
  return w
 end
end
""")
    run([native, "build"], project)
    (project / "consumer.ts").write_text("""import {Base, Child, Mark, State, color, state, store,
  boxed, width, pass, maybe, greet, Scale, type Item} from "./dist/shapes.ts";
if (greet("a") !== "a2" || greet("b", 0) !== "b0" || greet("c", 2, "") !== "")
  throw Error("function defaults");
if (new Scale().add() !== 10 || new Scale(7).add(0) !== 8 || Scale.offset() !== 4)
  throw Error("class defaults");
const child = new Child();
if (!(child instanceof Base) || child.title() !== "base") throw Error("inheritance");
const item: Item = {code:0, note:null, choice:false};
if (pass(item) !== item || maybe(null) !== null || maybe("") !== "" || store(0) !== 0)
  throw Error("representation");
if (state() !== "DONE" || State.Ready !== "READY" || color() !== "Red")
  throw Error("enum");
const box = boxed();
if (box.kind !== "Box" || box.width !== 2 || box.label !== "ok" ||
    width({kind:"Dot"}) !== 0 || width(Mark.Box(3, "x")) !== 3)
  throw Error("payload");
""")
    run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext",
         "--module", "esnext", "consumer.ts"], project)
    run(["node", "consumer.ts"], project)
    source.write_text("""newtype Id = Integer
def number(x: Id | Integer): Integer
 case x
 when Integer(i)
  return i
 else
  return 0
 end
end
""")
    assert "cannot distinguish" in run([native, "build"], project, 1).stderr


def module_cycle(project):
    """An import cycle can call across the cycle after initialization."""
    src = project / "src"
    src.mkdir(parents=True)
    config = {"name": "cycle", "sourceDir": "src", "outDir": "dist", "mode": "typescript",
              "typescript": {"runtime": "node", "moduleType": "module", "packageManager": "npm"}}
    (project / "trbconfig.jsonc").write_text(json.dumps(config))
    (src / "seed.trb").write_text("""mut counter := 0
def stamp(): Integer
 counter += 1
 return counter
end
""")
    (src / "left.trb").write_text("""import { right } from right
import { stamp } from seed
LEFT := stamp()
def left(n: Integer): Integer
 if n == 0
  return LEFT
 end
 return right(n - 1)
end
""")
    (src / "right.trb").write_text("""import { left } from left
import { stamp } from seed
RIGHT := stamp()
def right(n: Integer): Integer
 if n == 0
  return RIGHT
 end
 return left(n - 1)
end
""")
    (src / "main.trb").write_text("""import { left } from left
import { right } from right
import { stamp } from seed
def main()
 puts(left(1))
 puts(right(1))
 puts(stamp())
end
""")
    observations = []
    for compiler in [native] + ([reference] if reference else []):
        dist = project / "dist"
        if dist.exists():
            shutil.rmtree(dist)
        run([compiler, "build"], project)
        entry = dist / "trb/entry/application/main.ts"
        result = run(["node", entry], project).stdout
        assert sorted(result.splitlines()) == ["1", "2", "3"], result
        observations.append(result)
    assert len(set(observations)) == 1, observations



with tempfile.TemporaryDirectory(prefix="script projects ") as temporary:
    root = Path(temporary).resolve()
    probe_project_files(root / "project files", native, reference)
    public_shapes(root / "shapes")
    module_cycle(root / "cycle")
    checksum_compatibility(root / "checksums")
    for flags in (["--mode", "ruby"], ["--mode", "typescript", "--runtime=node"]):
        assert "run requires FILE.trb" in run([native, "run", *flags], root, 1).stderr
    for runtime in ("ruby", "node", "bun", "browser"):
        adapters(root / ("adapters-" + runtime), native, runtime)
        project = root / runtime
        shutil.copytree(fixtures, project)
        src = project / "src"
        main = src / "main.trb"
        main.write_text("import { total } from totals\n"
                        "def main()\n puts(total(39, 3))\nend\n")
        (src / "totals.trb").write_text(
            "def total(left: Integer, right: Integer): Integer\n"
            " mut value := left\n mut index := 0\n while index < right\n"
            "  value += 1\n  index += 1\n end\n return value\nend\n")
        mode = "ruby" if runtime == "ruby" else "typescript"
        config = {"name": "sample", "mode": mode, "sourceDir": "src", "outDir": "dist"}
        if runtime != "ruby":
            config["typescript"] = {"runtime": runtime}
        else:
            config["ruby"] = {"version": (Path(__file__).resolve().parents[1] / ".ruby-version").read_text().strip(),
                              "loader": "require_relative"}
        (project / "trbconfig.jsonc").write_text(json.dumps(config))
        run([native, "check"], project)
        run([native, "build"], project)
        ext = "rb" if runtime == "ruby" else "ts"
        entry = project / "dist/trb/entry/application" / ("main." + ext)
        if runtime != "ruby":
            run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext", entry], project)
        if runtime == "browser":
            # Execute transpiled browser code in a realm with a console and no
            # process global. The Native CLI itself has no browser runner.
            js = project / "transpiled"
            run(["tsc", "--target", "esnext", "--module", "esnext", "--rewriteRelativeImportExtensions", "--outDir", js, entry], project)
            smoke = """const fs = require('node:fs'), vm = require('node:vm'), path = require('node:path');
const context = vm.createContext({console});
const modules = new Map();
function load(file) {
  if (!modules.has(file)) modules.set(file, new vm.SourceTextModule(fs.readFileSync(file, 'utf8'), {context, identifier:file}));
  return modules.get(file);
}
const root = load(process.argv[1]);
root.link((dep, ref) => load(path.resolve(path.dirname(ref.identifier),dep))).then(() => root.evaluate());"""
            assert run(["node", "--experimental-vm-modules", "-e", smoke, js / "trb/entry/application/main.js"], project).stdout == "42\n"
            assert "browser application entrypoint" in run([native, "run"], project, 1).stderr
            assert "browser test execution" in run([native, "test", "missing.trb"], project, 1).stderr
        else:
            expected = "42\n"
            assert run([runtime, entry], project).stdout == expected
            assert run([native, "run"], src).stdout == expected
            for args, status, failed in [
                    (["src/first_test.trb"], 0, 0),
                    (["src/second_test.trb"], 1, 1),
                    ([], 1, 1), (["src"], 1, 1)]:
                rows = events(native, project, args, status)
                total = 1 if args and args[0].endswith(".trb") else 2
                assert rows[-1] == {"type": "test_summary", "failed": failed, "total": total}, rows
                assert len(rows) == 2 * total + 1, rows
                if failed:
                    error = next(row for row in rows if row["type"] == "test_failed")
                    assert (Path(error["file"]), error["line"], error["column"], error["message"]) == (
                        src / "second_test.trb", 5, 3, "expected 1 to equal 2"), error
                if reference:
                    assert rows == events(reference, project, args, status)
            probe_value_assertions(native, project)
            enum_tests = (src / "first_test.trb").read_text()
            probe_structures(native, project)
            observed = value_fixtures(native, fixtures.parents[1], root / runtime / "native", config)
            if reference:
                expected = value_fixtures(reference, fixtures.parents[1], root / runtime / "reference", config)
                assert observed == expected
            assert "missing_test.trb" in run([native, "test", "src/missing_test.trb"], project, 1).stderr
            assert runtime in run([native, "run"], project, 1, dict(os.environ, PATH=str(root / "empty"))).stderr
            # Exercise a tool that starts and then fails, including child status
            # and deletion of the exact generated file handed to that tool.
            tools = project / "fake runtime"
            tools.mkdir()
            receipt = project / "runtime input"
            generated_tests = project / ("tests." + ext)
            program = tools / runtime
            program.write_text('#!/bin/sh\n[ "$1" != run ] || shift\n'
                               'test -s "$1" || exit 2\n/bin/cp "$1" "$GENERATED_TESTS" || exit 2\nprintf "%s" "$1" > "$RECEIPT"\nexit 17\n')
            program.chmod(0o755)
            tool_env = dict(os.environ, PATH=str(tools), RECEIPT=str(receipt), GENERATED_TESTS=str(generated_tests))
            selected = src / "first_test.trb"
            for authored in (selected.read_text(), enum_tests):
                selected.write_text(authored)
                run([native, "test", "src/first_test.trb"], project, 17, tool_env)
                assert not Path(receipt.read_text()).parent.exists()
                if runtime == "ruby":
                    run(["ruby", "-c", generated_tests], project)
                else:
                    run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext", generated_tests], project)

        assert "supported only for mode go" in run([native, "test", "--compile"], project, 1).stderr
        assert "supported only for mode go" in run([native, "build", "--compile"], project, 1).stderr
        assert "--outfile requires --compile" in run([native, "build", "--outfile", "sample"], project, 1).stderr
        # Rebuild the same entry as a small inventory report. The records and
        # captured values cross the import boundary and the loop has two phis.
        (src / "stock.trb").write_text(
            "record Stock\n label: String\n count: Integer\nend\n"
            "def inventory(items: Array<Stock>): Integer\n mut total := 0\n"
            " items.each do |item|\n  if item.count > 0\n   total += item.count\n  end\n end\n"
            " return total\nend\n")
        main.write_text("import { Stock, inventory } from stock\ndef main()\n"
                        ' items := [Stock.new(label: "α", count: 40), Stock.new(label: "β", count: 2)]\n'
                        ' puts(items[-1].label)\n puts(inventory(items))\nend\n')
        run([native, "build"], project)
        if runtime != "browser":
            assert run([native, "run"], project).stdout == "β\n42\n"
            if reference:
                assert run([reference, "run"], project).stdout == "β\n42\n"
        (src / "catalog.trb").write_text("""import trb/std/result

def lookup(stock: Hash<String, Integer>, name: String): Result<Integer, String>
    if stock.key?(name)
        return Result<Integer, String>::Ok(stock[name])
    end
    return Result<Integer, String>::Err("missing " + name)
end

def label(stock: Hash<String, Integer>, name: String): Result<String, String>
    count := try lookup(stock, name)
    return Result<String, String>::Ok(name + "=" + count.to_s())
end
""")
        main.write_text("""import { label } from catalog
import trb/std/result
def main()
    mut stock := {"rice" => 40}
    stock["rice"] = stock["rice"] + 2
    ["rice", "tea"].each do |name|
        case label(stock, name)
        when Result::Ok(text)
            puts(text)
        when Result::Err(problem)
            puts(problem)
        end
    end
end
""")
        run([native, "build"], project)
        if mode == "typescript":
            run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext", entry], project)
        if runtime != "browser":
            for compiler in [native] + ([reference] if reference else []):
                assert run([compiler, "run"], project).stdout == "rice=42\nmissing tea\n"
        if runtime in ("ruby", "node"):
            browser_values(project, runtime)
            json_round_trip(project, runtime, entry)
        if runtime == "node":
            forwarding(project, entry)
        # Exercise the same inputs and expected output as the Native language corpus.
        for case in corpus_cases:
            main.write_text(case["declarations"] + "\ndef main()\n" + case["body"] + "\nend\n")
            run([native, "build"], project)
            expected = case["native"]["execute"]["stdout"]
            if mode == "typescript" and case["id"] == "builtin-number-i":
                # The first two successful inputs are "0" and "-0". The pinned
                # TypeScript backend passes both Numbers directly to console.log.
                zeros = "ok\n0\nok\n0\n"
                assert expected.startswith(zeros)
                expected = "ok\n0\nok\n-0\n" + expected[len(zeros):]
            if runtime == "browser":
                run(["tsc", "--strict", "--target", "esnext", "--module", "esnext", "--rewriteRelativeImportExtensions", "--outDir", js, entry], project)
                actual = run(["node", "--experimental-vm-modules", "-e", smoke, js / "trb/entry/application/main.js"], project).stdout
            else:
                actual = run([runtime, entry], project).stdout
            assert actual == expected, (runtime, case["id"], actual, expected)
        main.write_text('def main()\n value := "-0".to_i()\n puts(value)\n puts(value.to_s())\nend\n')
        run([native, "build"], project)
        if runtime == "browser":
            run(["tsc", "--strict", "--target", "esnext", "--module", "esnext", "--rewriteRelativeImportExtensions", "--outDir", js, entry], project)
            shown = run(["node", "--experimental-vm-modules", "-e", smoke, js / "trb/entry/application/main.js"], project).stdout
        else:
            shown = run([runtime, entry], project).stdout
        assert shown == ("0\n0\n" if runtime == "ruby" else "-0\n0\n"), (runtime, shown)
        if runtime != "browser":
            for expression, message in [
                ('"words".replace_all("", "!")', "String replacement pattern is empty"),
                ('"words".split("").size()', "String split separator is empty"),
                ('"1\\n".to_i()', "invalid Integer"),
                ('"1_0".to_f()', "invalid Float"),
                ('"1e500".to_f()', "Float is outside the portable range"),
                ('9007199254740992.0.to_i()', "Integer is outside the portable range"),
                ('"9007199254740992".to_i()', "Integer is outside the portable range"),
                ('"ab".slice(-1...1)', "String slice range is out of bounds"),
                ('"ab".slice(2...1)', "String slice range is out of bounds"),
                ('"ab".slice(1..2)', "String slice range is out of bounds"),
            ]:
                main.write_text("def main()\n puts(" + expression + ")\nend\n")
                run([native, "build"], project)
                failure = subprocess.run([runtime, entry], cwd=project, text=True, capture_output=True, timeout=30)
                assert failure.returncode and message in failure.stderr, (expression, failure)

        original = entry.read_bytes()
        main.write_text("def main()\n puts(missing)\nend\n")
        failure = run([native, "build"], project, 1)
        assert "main.trb:2:" in failure.stderr and entry.read_bytes() == original, failure
        if runtime == "browser":
            continue
        standalone = root / ("standalone " + runtime)
        standalone.mkdir()
        entry_file = standalone / "main.trb"
        shutil.copy(src / "totals.trb", standalone)
        entry_file.write_text("import { total } from totals\nimport trb/std/process\ndef main()\n"
                              ' puts("é 🌱")\n puts(total(40, 2))\n puts(Process.argv()[0])\nend\n')
        (standalone / "unused.trb").write_text("invalid sibling")
        args = ["--mode", mode]
        if mode == "typescript":
            args += ["--runtime=" + runtime]
        before = set(standalone.iterdir())
        argument = "quoted space; $literal"
        assert run([native, "run", *args, entry_file, "--", argument], standalone).stdout == "é 🌱\n42\n" + argument + "\n"
        nullable = [("String", '"xyz"'), ("Integer", "12"), ("Float", "1.5"), ("Boolean", "true"),
                    ("Array<Integer>", "[34, 5]"), ("Array<Array<String>?>", '[["xyz"], nil]')]
        entry_file.write_text("def main()\n" + "".join(
            f" v{i}: Array<{kind}?> := [{value}, nil]\n puts(v{i})\n" for i, (kind, value) in enumerate(nullable)) + "end\n")
        expected = "".join(f"[{value}, nil]\n" for _, value in nullable)
        assert run([native, "run", *args, entry_file], standalone).stdout == expected
        assert set(standalone.iterdir()) == before
        print(runtime, "application, standalone and test runner passed", flush=True)
    print("browser source checked, process boundaries passed", flush=True)
