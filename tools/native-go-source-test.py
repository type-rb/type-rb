#!/usr/bin/env python3
"""Verify Go source output and CLI execution on ordinary projects."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile


native = Path(sys.argv[1]).resolve()
default_go_version = (Path(__file__).resolve().parents[1] / ".go-version").read_text().strip()


def run(command, cwd, *, check=True):
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=60)
    if check:
        assert result.returncode == 0, result
    return result


with tempfile.TemporaryDirectory(prefix="native-go-source-") as temporary:
    root = Path(temporary)
    project = root / "go project"
    source = project / "src"
    source.mkdir(parents=True)
    (project / "trbconfig.jsonc").write_text(json.dumps({
        "name": "source-check",
        "mode": "go",
        "sourceDir": "src",
        "outDir": "build",
        "packageManagement": "external",
        "go": {"module": "example.com/source-check", "version": "1.27"},
    }))
    (source / "totals.trb").write_text(
        "def sum(left: Integer, right: Integer): Integer\n"
        "    total := left + right\n"
        "    return total\nend\n"
    )
    main = source / "main.trb"
    main.write_text(
        "import { sum } from totals\n\n"
        "def main()\n    puts(sum(40, 2))\nend\n"
    )
    assert run([native, "check"], project).stdout == "ok\n"
    generated = run([native, "build", "--stdout"], project).stdout
    assert generated.startswith("package main\n")
    assert not (project / "build").exists()
    go_source = root / "main.go"
    go_source.write_text(generated)
    assert run(["go", "run", go_source], root).stdout == "42\n"
    assert run([native, "run"], project).stdout == "42\n"
    run([native, "build"], project)
    generated_module = project / "build" / "trb"
    module_text = (generated_module.parent / "go.mod").read_text()
    assert "example.com/source-check" in module_text
    assert "go 1.27" in module_text.splitlines(), module_text
    assert run(["go", "run", "."], generated_module).stdout == "42\n"
    extra = project / "build" / "keep.txt"
    extra.write_text("unrelated output")
    config_path = project / "trbconfig.jsonc"
    config = json.loads(config_path.read_text())
    del config["go"]["version"]
    config_path.write_text(json.dumps(config))
    run([native, "build"], project)
    assert f"go {default_go_version}" in (generated_module.parent / "go.mod").read_text().splitlines()
    assert extra.read_text() == "unrelated output"
    assert run(["go", "run", "."], generated_module).stdout == "42\n"

    destination = project / "bin with spaces" / "program"
    run([native, "build", "--compile", "--outfile", destination], project)
    assert run([destination], project).stdout == "42\n"
    debug_destination = project / "bin with spaces" / "debug program"
    run([native, "build", "--config", project / "trbconfig.jsonc",
         "--compile", "--debug", "--outfile", debug_destination], project)
    assert run([debug_destination], project).stdout == "42\n"
    locations = run(["go", "tool", "objdump", "-s", r"main\.function[0-9]+$", debug_destination], project).stdout
    assert str(main) in locations and "main.trb:4" in locations, locations
    assert str(source / "totals.trb") in locations and "totals.trb:2" in locations and "totals.trb:3" in locations, locations

    for flags, problem in (
        (["build", "--debug"], "--debug requires build --compile"),
        (["build", "--compile", "--debug", "--stdout"], "--compile cannot be combined with --stdout"),
    ):
        result = run([native, *flags], project, check=False)
        assert result.returncode == 1 and problem in result.stderr, result

    original_debug_binary = debug_destination.read_bytes()
    original_binary = destination.read_bytes()
    main.write_text("def main()\n    puts(missing)\nend\n")
    failure = run([native, "build", "--compile", "--outfile", destination], project, check=False)
    assert failure.returncode == 1 and "main.trb:2:" in failure.stderr, failure
    assert destination.read_bytes() == original_binary
    failure = run([native, "build", "--compile", "--debug", "--outfile", debug_destination],
                  project, check=False)
    assert failure.returncode == 1 and "main.trb:2:" in failure.stderr, failure
    assert debug_destination.read_bytes() == original_debug_binary
    assert sorted(p.name for p in debug_destination.parent.iterdir()) == ["debug program", "program"]

    control = root / "control.trb"
    control.write_text(
        "def main()\n"
        "    mut total := 0\n"
        "    while total < 41\n"
        "        total += 1\n"
        "    end\n"
        "    if total == 41\n"
        "        puts(total + 1)\n"
        "    end\n"
        "end\n"
    )
    assert run([native, "run", "--mode", "go", control], root).stdout == "42\n"

    optional = root / "optional.trb"
    optional.write_text('def main()\n a: Array<String?> := ["x", nil]\n b: Array<Array<Integer>?> := [[1], nil]\n puts(a)\n puts(b)\nend\n')
    assert run([native, "run", "--mode", "go", optional], root).stdout == '["x", nil]\n[[1], nil]\n'
    corpus = json.loads(Path(__file__).with_name("native-language-cases.json").read_text())
    for name in ("nullable-any-union", "nullable-any-nominal"):
        case = next(c for c in corpus["cases"] if c["id"] == name)
        optional.write_text(case["declarations"] + "\ndef main()\n" + case["body"] + "\nend\n")
        result = run([native, "run", "--mode", "go", optional], root)
        assert result.stdout == case["reference"]["execute"]["stdout"], (name, result)
    dynamic = root / "dynamic.trb"
    dynamic.write_text("""newtype Id = Integer
def main()
    items: Array<Integer | String> := [1, "a"]
    scores: Array<Float?> := [8.0, nil]
    values: Array<Any> := [items, scores, [Id.new(2)], items]
    puts(values)
    puts(values[0])
    puts(values[1])
    number: Any := 8.0
    puts(number)
    nothing: Any := nil
    puts(nothing)
end
""")
    expected = '[[1, "a"], [8.0, nil], [2], [1, "a"]]\n[1, "a"]\n[8.0, nil]\n8.0\nnil\n'
    assert run([native, "run", "--mode", "go", dynamic], root).stdout == expected
    for value in ['Point.new(x: 2)', '{"a" => 1}']:
        dynamic.write_text('record Point\n x: Integer\nend\ndef main()\n'
                           f' item: Any := {value}\n values: Array<Any> := [1, item]\n puts(values)\nend\n')
        failed = run([native, "run", "--mode", "go", dynamic], root, check=False)
        assert failed.returncode and not failed.stdout and "Any value cannot be printed" in failed.stderr, failed

    # The two paths return on different lines in one TypeRB function. Go
    # keywords, generated operands and the fmt import can all be TypeRB names.
    branches = root / "branches.trb"
    branches.write_text(
        "def pick(v0: Integer, fmt: Integer): Integer\n"
        "    if v0 > 0\n        return fmt\n    end\n"
        "    return v0\nend\n"
        "def double(値: Integer): Integer\n    値２ := 値 + 値\n    return 値２\nend\n"
        "def main()\n    go := pick(1, 42)\n"
        "    alias_value := go\n    puts(alias_value)\n    puts(pick(0, 9))\n    puts(double(21))\nend\n"
    )
    branch_debug = root / "branches debug"
    run([native, "build", "--mode", "go", "--compile", "--debug",
         "--outfile", branch_debug, branches], root)
    assert run([branch_debug], root).stdout == "42\n0\n42\n"
    locations = run(["go", "tool", "objdump", "-s", r"main\.function[0-9]+$", branch_debug], root).stdout
    assert "branches.trb:3" in locations and "branches.trb:5" in locations, locations

    standalone = root / "standalone.trb"
    standalone.write_text('def main()\n    puts("日本語")\n    puts(true)\nend\n')
    result = run([native, "run", "--mode", "go", standalone], root)
    assert result.stdout == "日本語\ntrue\n", result
    run([native, "build", "--mode", "go", standalone], root)
    assert f"go {default_go_version}" in (root / "build/trb/go.mod").read_text().splitlines()

    standalone_debug = root / "standalone debug"
    run([native, "build", "--mode", "go", "--compile", "--debug",
         "--outfile", standalone_debug, standalone], root)
    locations = run(["go", "tool", "objdump", "-s", r"main\.function[0-9]+$", standalone_debug], root).stdout
    assert str(standalone) in locations and "standalone.trb:2" in locations, locations
    assert run([standalone_debug], root).stdout == result.stdout

    # A nullable application input can become either Result variant. The
    # normal and debug builds lower the same checked values through different
    # optimization paths.
    parser = root / "parser.trb"
    parser.write_text("""import trb/std/result

def parse(text: String?): Result<Integer, String>
    if text == nil
        return Result<Integer, String>::Err("missing")
    end
    if text == "one"
        return Result<Integer, String>::Ok(1)
    end
    return Result<Integer, String>::Err("unknown " + text)
end

def format_number(input: String?): Result<String, String>
    number := try parse(input)
    return Result<String, String>::Ok("number=" + number.to_s())
end

def display(result: Result<String, String>): String
    case result
    when Result::Ok(value)
        return value
    when Result::Err(error)
        return error
    end
end

def main()
    puts(display(format_number(nil)))
    puts(display(format_number("one")))
    puts(display(format_number("two")))
end
""")
    expected = "missing\nnumber=1\nunknown two\n"
    assert run([native, "run", "--mode", "go", parser], root).stdout == expected
    parser_debug = root / "parser debug"
    run([native, "build", "--mode", "go", "--compile", "--debug",
         "--outfile", parser_debug, parser], root)
    assert run([parser_debug], root).stdout == expected

    counts = root / "counts.trb"
    counts.write_text("""def add(mut counts: Hash<String, Integer>, name: String)
    if counts.key?(name)
        counts[name] = counts[name] + 1
    else
        counts[name] = 1
    end
end

def main()
    mut counts: Hash<String, Integer> := {}
    puts(counts.empty?())
    add(counts, "Ada")
    add(counts, "Ada")
    add(counts, "Ren")
    puts(counts.size())
    puts(counts["Ada"])
    puts(counts["Ren"])
end
""")
    assert run([native, "run", "--mode", "go", counts], root).stdout == "true\n2\n2\n1\n"

    unavailable = run([native, "build", "--mode", "trb", "--compile", "--debug", standalone],
                      root, check=False)
    assert unavailable.returncode == 1 and "--debug is only available for mode go" in unavailable.stderr, unavailable
