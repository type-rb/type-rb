#!/usr/bin/env python3
"""Load generated library modules from Ruby, Node and Bun as external callers."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

native = Path(sys.argv[1]).resolve()
ruby_version = (Path(__file__).resolve().parents[1] / ".ruby-version").read_text().strip()


def run(args, project, status=0):
    result = subprocess.run(args, cwd=project, text=True, capture_output=True, timeout=60)
    assert result.returncode == status, (args, result.stdout, result.stderr)
    return result


def build(project, *args, status=0):
    return run([native, "build", *args], project, status)


def consume(project, mode, stem, ts, rb, expected):
    if mode == "ruby":
        source = project / (stem + ".rb")
        source.write_text(rb)
        assert run(["ruby", source], project).stdout == expected
        return
    source = project / (stem + ".ts")
    source.write_text(ts)
    run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext",
         "--allowImportingTsExtensions", source], project)
    for runtime in ("node", "bun"):
        assert run([runtime, source], project).stdout == expected


def ruby_collision(module, name):
    identity = "\0".join((module, name, name)).encode()
    return "__trb_function_" + hashlib.sha256(identity).hexdigest()[:16]


def exercise(project, mode):
    src = project / "src"
    prices = src / "prices"
    prices.mkdir(parents=True)
    ext = "rb" if mode == "ruby" else "ts"
    config = {"name": "shop", "mode": mode, "sourceDir": "src", "outDir": "dist"}
    if mode == "ruby":
        config["ruby"] = {"version": ruby_version, "loader": "require_relative"}
    (project / "trbconfig.jsonc").write_text(json.dumps(config))
    (project / "package.json").write_text('{"type":"module"}')
    unit = prices / "unit.trb"
    unit.write_text("""def _fee(): Integer
 return 2
end
def quote(count: Integer): Integer
 return count + _fee()
end
def available?(count: Integer): Boolean
 return count > 0
end
def title!(): String
 return "stock"
end
def lookup(term: String?, fallback: String): String
 return fallback if term == nil
 return term
end
def discount(value: Integer?): Integer?
 return value
end
def flag(value: Boolean?): Boolean?
 return value
end
def inventory(values: Array<Integer>?): Array<Integer>?
 return values
end
""")
    dist = project / "dist"
    assert run([native, "check"], project).stdout == "ok\n"
    single = build(project, "--stdout").stdout
    assert single and not dist.exists()
    assert build(project, "--stdout", "src/prices/unit.trb").stdout == single
    (project / ("single." + ext)).write_text(single)
    available = "$trb$question$" + "available?".encode().hex()
    title = "$trb$bang$" + "title!".encode().hex()
    consume(project, mode, "use_single",
            f'import {{ quote, {available} as available, {title} as title }} from "./single.ts";\n'
            'console.log(quote(40), available(1), title());\n',
            'require_relative "single"\nputs [quote(40), available?(1), title!].join(" ")\n',
            "42 true stock\n")

    consume(project, mode, "use_nullable", """import { lookup, discount, flag, inventory } from "./single.ts";
const values = [1, 2];
const selected: number[] | null = inventory(values);
const checked: boolean | null = flag(false);
console.log(lookup(null, "all"), lookup("", "all") === "", lookup("sku", "all"));
console.log(discount(null) === null, discount(0) === 0, discount(42) === 42);
console.log(checked === false, flag(null) === null, selected === values, inventory(null) === null);
""", '''require_relative "single"
values = [1, 2]
puts [lookup(nil, "all"), lookup("", "all") == "", lookup("sku", "all")].join(" ")
puts [discount(nil).nil?, discount(0) == 0, discount(42) == 42].join(" ")
puts [flag(false) == false, flag(nil).nil?, inventory(values).equal?(values), inventory(nil).nil?].join(" ")
''', "all true sku\ntrue true true\ntrue true true true\n")

    totals = src / "totals.trb"
    totals.write_text("""import { quote as unit_quote } from prices/unit
def report(items: Array<Integer>): Integer
 mut total := 0
 items.each do |item|
  total += unit_quote(item)
 end
 return total
end
""")
    assert "exactly one input file" in build(project, "--stdout", status=1).stderr
    selected = build(project, "--stdout", "src/totals.trb").stdout
    assert not dist.exists()
    (project / ("selected." + ext)).write_text(selected)
    consume(project, mode, "use_selected",
            'import { report } from "./selected.ts";\nconsole.log(report([10, 28]));\n',
            'require_relative "selected"\nputs report([10, 28])\n', "42\n")

    build(project, "src/prices")
    output = dist / "prices" / ("unit." + ext)
    assert not (dist / ("totals." + ext)).exists()
    if mode == "ruby":
        assert output.read_text() == single
    else:
        assert 'from "../trb/runtime/$program.ts"' in output.read_text()
    saved = dist / "asset.txt"
    saved.write_text("local asset\n")

    another = src / "retail.trb"
    another.write_text("def quote(count: Integer): Integer\n return count + 4\nend\n")
    build(project)
    unit_quote = ruby_collision("prices/unit", "quote")
    if mode == "typescript":
        # Rebuilding the leaf must not strip symbols needed by an existing
        # consumer from either its exports or the shared runtime.
        before = (dist / "totals.ts").read_bytes()
        build(project, "src/prices")
        assert (dist / "totals.ts").read_bytes() == before
    retail_quote = ruby_collision("retail", "quote")
    consume(project, mode, "use_tree", """import { quote as unit } from "./dist/prices/unit.ts";
import { quote as retail } from "./dist/retail.ts";
import { report } from "./dist/totals.ts";
console.log(unit(40), retail(38), report([10, 28]));
""", f'''require_relative "dist/prices/unit"
require_relative "dist/retail"
require_relative "dist/totals"
puts [{unit_quote}(40), {retail_quote}(38), report([10,28])].join(" ")
''', "42 42 42\n")

    main = src / "main.trb"
    main.write_text("import { report } from totals\ndef main()\n puts(report([10, 28]))\nend\n")
    result = build(project, "--stdout", "src/main.trb", status=1)
    assert not result.stdout and "build a target tree" in result.stderr
    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(lambda _: build(project), range(2)))
    assert not list(dist.glob(".trb-source-*"))
    consume(project, mode, "use_main",
            'import { __trb_start } from "./dist/main.ts";\nconsole.log("loaded");\n__trb_start();\n',
            'require_relative "dist/main"\nputs "loaded"\n__trb_start\n', "loaded\n42\n")
    entry = dist / "trb/entry/application" / ("main." + ext)
    assert run(["ruby" if mode == "ruby" else "node", entry], project).stdout == "42\n"
    main.unlink()
    stable = output.read_bytes()
    unit.write_text(unit.read_text().replace("return 2", "return 7"))
    target = dist / ("totals." + ext)
    target.unlink()
    target.mkdir()
    error = build(project, status=1).stderr
    assert str(target) in error and output.read_bytes() == stable
    assert saved.read_text() == "local asset\n" and not list(dist.glob(".trb-source-*"))
    target.rmdir()
    outside = project / "outside"
    outside.mkdir()
    shutil.rmtree(output.parent)
    output.parent.symlink_to(outside, target_is_directory=True)
    assert "output directory" in build(project, status=1).stderr
    assert not any(outside.iterdir())
    output.parent.unlink()
    build(project)
    assert output.read_bytes() != stable
    stable = output.read_bytes()
    for authored, symbol in [
        ("record Price\n cents: Integer\nend\n", "Price"),
        ("def identity<T>(value: T): T\n return value\nend\n", "identity"),
        ("def priced(count: Integer = 2): Integer\n return count\nend\n", "priced"),
        ("def value(x: Array<Integer?>): Array<Integer?>\n return x\nend\n", "value"),
    ]:
        invalid = src / "unsupported.trb"
        invalid.write_text(authored)
        if mode == "typescript" and symbol in ("Price", "value", "priced"):
            build(project)
            generated = dist / "unsupported.ts"
            assert (f"export type {symbol} =" if symbol == "Price" else f" as {symbol} ") in generated.read_text()
            generated.unlink()
            invalid.unlink()
            # A successful tree build can renumber internal type IDs. Compare
            # the next failed build with the most recent successful publish.
            stable = output.read_bytes()
            continue
        result = build(project, status=1)
        assert str(invalid) in result.stderr and symbol in result.stderr and "unsupported public" in result.stderr, result
        assert output.read_bytes() == stable and not (dist / ("unsupported." + ext)).exists()
        invalid.unlink()


def check_global_diagnostic(project, mode):
    src = project / "src"
    src.mkdir(parents=True)
    config = {"name": "prices", "mode": mode, "sourceDir": "src", "outDir": "dist"}
    if mode == "go":
        config["go"] = {"module": "example.com/prices"}
    if mode == "ruby":
        config["ruby"] = {"version": ruby_version, "loader": "require_relative"}
    (project / "trbconfig.jsonc").write_text(json.dumps(config))
    (src / "main.trb").write_text("import { BASE_PRICE } from pricing\ndef main()\n _price := BASE_PRICE\nend\n")
    declaration = src / "pricing.trb"
    value = "Integer | String := 42"
    declaration.write_text(f"# Price declaration.\n\nBASE_PRICE: {value}\n")
    run([native, "check"], project)
    error = build(project, status=1).stderr
    assert str(declaration) + ":3:" in error and "BASE_PRICE" in error, error
    assert not (project / "dist").exists()


with tempfile.TemporaryDirectory(prefix="script libraries ") as temporary:
    for target in ("ruby", "typescript"):
        exercise(Path(temporary).resolve() / target, target)
    for mode in ("go", "ruby", "typescript"):
        check_global_diagnostic(Path(temporary).resolve() / ("global-" + mode), mode)
print("Ruby and TypeScript library outputs passed external consumer checks")
