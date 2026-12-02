#!/usr/bin/env python3
"""Exercise the Go test toolchain through the same public command used by editors."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def run(args, cwd, code, env=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=90, env=env)
    assert result.returncode == code, (args, result)
    return result


def events(binary, project, selection, code):
    result = run([binary, "test", "--reporter", "json", *selection], project, code)
    return [json.loads(line) for line in result.stdout.replace(str(project), "<project>").splitlines()]


def exercise(binary, project):
    observations = []
    for selection, failed in [([], True), (["src"], True), (["src/first_test.trb"], False),
                              (["src/second_test.trb", "src/first_test.trb"], True),
                              (["src/first_test.trb", "src"], True)]:
        rows = events(binary, project, selection, int(failed))
        observations.append(rows)
        if failed:
            assert [row["type"] for row in rows] == [
                "test_started", "test_passed", "test_started", "test_failed", "test_summary"], rows
            assert rows[-1] == {"type": "test_summary", "total": 2, "failed": 1}
            assert rows[0]["name"] == rows[2]["name"] == "Shared / same"
            assert rows[0]["test_file"] == "<project>/src/first_test.trb"
            assert rows[3]["test_file"] == rows[3]["file"] == "<project>/src/second_test.trb"
            assert (rows[3]["line"], rows[3]["column"], rows[3]["message"]) == (5, 3, "expected 1 to equal 2")
        else:
            assert rows[-1] == {"type": "test_summary", "total": 1, "failed": 0}
    missing = run([binary, "test", "--reporter", "json", "src/missing_test.trb"], project, 1)
    assert not missing.stdout and "test path src/missing_test.trb" in missing.stderr

    for debug in (False, True):
        flags = ["--debug", "--outfile", "output/test with spaces"] if debug else []
        target = project / ("output/test with spaces" if debug else "bin/scenario-test")
        result = run([binary, "test", "--compile", *flags], project / "src", 0)
        assert result.stdout.strip() == f"test executable -> {target}", result
        execution = run([target], project.parent, 1)
        human = execution.stdout.replace(str(project), "<project>")
        assert "PASS Shared / same\nFAIL Shared / same\n" in human, human
        assert "<project>/src/second_test.trb:5:3: expected 1 to equal 2" in human
        observations.append(human)
        if debug:
            filtered = run([target], project.parent, 0, dict(os.environ,
                           TRB_TEST_REPORTER="json", TRB_TEST_NAMES=json.dumps(["Shared / same"]),
                           TRB_TEST_FILE=str(project / "src/first_test.trb")))
            selected = [json.loads(line) for line in filtered.stdout.splitlines()]
            assert selected[-1] == {"type": "test_summary", "total": 1, "failed": 0}, selected
            excluded = run([target], project.parent, 0, dict(os.environ,
                           TRB_TEST_REPORTER="json", TRB_TEST_NAMES=json.dumps(["another case"])))
            assert json.loads(excluded.stdout) == {"type": "test_summary", "total": 0, "failed": 0}
    # Selecting a file must not parse a failing sibling's source.
    invalid = project / "src/broken_test.trb"
    invalid.write_text("def unfinished(\n")
    try:
        assert events(binary, project, ["src/first_test.trb"], 0)[-1]["total"] == 1
    finally:
        invalid.unlink()
    config_file = project / "trbconfig.jsonc"
    original = config_file.read_text()
    config = json.loads(original)
    config["name"] = "../invalid"
    config_file.write_text(json.dumps(config))
    try:
        rejected = run([binary, "test", "--compile"], project, 1)
        assert 'cannot be used as a test executable filename; pass --outfile' in rejected.stderr, rejected
    finally:
        config_file.write_text(original)
    return observations


def probe_assertions(binary, project):
    (project / "src/assertions.trb").write_text(
        'import { expect } from trb/std/test\n'
        'def verify(text: String)\n    expect(text).to_equal("other")\nend\n')
    (project / "src/first_test.trb").write_text(
        'import { describe, expect, test } from trb/std/test\n'
        'import { verify } from assertions\n'
        'describe("Unicode 世界") do\n'
        '    test("helper") do\n        verify("値😀")\n    end\n'
        '    test("caught runtime failure") do\n'
        '        values := [1]\n        puts(values[4])\n    end\n'
        '    test("continues") do\n        expect(false).to_be_false()\n'
        '        expect(true).to_be_true()\n    end\nend\n')
    rows = events(binary, project, ["src/first_test.trb"], 1)
    failures = [row for row in rows if row["type"] == "test_failed"]
    assert len(failures) == 2 and rows[-1] == {"type": "test_summary", "total": 3, "failed": 2}, rows
    assert (failures[0]["line"], failures[0]["message"]) == (3, 'expected "値😀" to equal "other"')
    assert failures[0]["file"] == "<project>/src/assertions.trb"
    assert failures[0]["test_file"] == "<project>/src/first_test.trb"
    assert rows[-2]["type"] == "test_passed"
    return rows


def probe_value_assertions(binary, project):
    (project / "src/first_test.trb").write_text("""import { describe, expect, test } from trb/std/test

enum State
    Ready
    Done
end

enum Window
    Empty
    Span(low: Integer, high: Integer)
end

def width(window: Window): Integer
    case window
    when Window::Empty
        return 0
    when Window::Span(low, high)
        return high - low
    end
end

def compare(left: String?, right: String?)
    expect(left).to_equal(right)
end

def absent(value: Boolean?)
    expect(value).to_be_nil()
end

def truth(value: Boolean?)
    expect(value).to_be_true()
end

describe("Go values") do
    test("tag and payload order") do
        expect(width(Window::Empty)).to_equal(0)
        expect(width(Window::Span(3, 10))).to_equal(7)
        expect(State::Ready != State::Done).to_be_true()
        expect(State::Done == State::Done).to_be_true()
    end
    test("absent") do
        absent(nil)
        compare(nil, nil)
    end
    test("distinct boxes") do
        compare("hello", "hello")
    end
    test("different") do
        compare(nil, "世界")
    end
    test("present Boolean") do
        truth(true)
    end
    test("variant arguments") do
        expect(Window::Empty).to_equal(Window::Span(3, 10))
    end
    test("payloadless member") do
        expect(State::Ready).to_equal(State::Done)
    end
end
""")
    rows = events(binary, project, ["src/first_test.trb"], 1)
    assert rows[-1] == {"type": "test_summary", "total": 7, "failed": 4}, rows
    failures = [row["message"] for row in rows if row["type"] == "test_failed"]
    assert failures == [
        'expected nil to equal "世界"', "expected true to be true",
        "expected Window::Empty to equal Window::Span(3, 10)",
        'expected "Ready" to equal "Done"',
    ], failures
    return rows


def probe_structures(binary, project):
    (project / "src/first_test.trb").write_text("""import { describe, expect, test } from trb/std/test

class Link
    @value: Integer
    @next: Link?

    def initialize(value: Integer)
        @value = value
        @next = nil
    end

    def link(following: Link)
        @next = following
    end
end

describe("Structure") do
    test("cycles") do
        mut left := Link.new(1)
        mut right := Link.new(1)
        left.link(left)
        right.link(right)
        expect(left).to_equal(right)
        expect(left).to_equal(Link.new(2))
    end
    test("shared outside the current path") do
        shared := [1, 2]
        expect([shared, shared]).to_equal([[1, 2], [3]])
    end
    test("numeric key order") do
        expect({10 => "ten", -2 => "two"}).to_equal({10 => "ten", -2 => "deux"})
    end
    test("string key order") do
        expect({"値" => [2], "Ada" => [1]}).to_equal({"Ada" => [1], "値" => [3]})
    end
    test("item bound") do
        expect([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16]).to_equal([17])
    end
    test("depth bound") do
        expect([[[[[[[[1]]]]]]]]).to_equal([[[[[[[[2]]]]]]]])
    end
    test("total display budget") do
        row := [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
        grid := [row, row, row, row, row, row, row, row, row, row, row, row, row, row, row, row]
        expect(grid).to_equal([[0]])
    end
    test("missing key") do
        counts := {"Ada" => 0}
        expect(counts["Ren"]).to_equal(0)
    end
end
""")
    rows = events(binary, project, ["src/first_test.trb"], 1)
    failures = [row["message"] for row in rows if row["type"] == "test_failed"]
    full_row = "[" + ", ".join(str(i) for i in range(16)) + "]"
    bounded_grid = "[" + ", ".join([full_row] * 15 + ["..."]) + "]"
    assert failures == [
        "expected Link(value: 1, next: <cycle>) to equal Link(value: 2, next: nil)",
        "expected [[1, 2], [1, 2]] to equal [[1, 2], [3]]",
        'expected {-2 => "two", 10 => "ten"} to equal {-2 => "deux", 10 => "ten"}',
        'expected {"Ada" => [1], "値" => [2]} to equal {"Ada" => [1], "値" => [3]}',
        "expected [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, ...] to equal [17]",
        "expected [[[[[[[[...]]]]]]]] to equal [[[[[[[[...]]]]]]]]",
        f"expected {bounded_grid} to equal [[0]]",
        "Hash key is missing",
    ], rows
    return rows


def value_fixtures(binary, fixtures, target):
    observations = []
    parser_origin = ("<project>/src/parser_test.trb", 6, 12)
    for name, total, message, origin in (
        ("assert-basic-forms", 4, None, None),
        ("expect-ok-err-pass", 2, None, None),
        ("expect-ok-on-err-fails", 1, 'expected Ok, got Err("bad two")', parser_origin),
        ("expect-err-on-ok-fails", 1, "expected Err, got Ok(1)", parser_origin),
        ("assert-structural-equality", 4, None, None),
        ("assert-structural-failure", 1, "expected Point(x: 1, y: 2) to equal Point(x: 1, y: 3)",
         ("<project>/src/sample_test.trb", 15, 3)),
    ):
        project = (target / name).resolve()
        shutil.copytree(fixtures / name / "app", project)
        failed = int(message is not None)
        rows = events(binary, project, [], failed)
        assert rows[-1] == {"type": "test_summary", "total": total, "failed": failed}, rows
        if message is not None:
            failure = rows[-2]
            assert failure["type"] == "test_failed" and failure["message"] == message, failure
            assert (failure["file"], failure["line"], failure["column"]) == origin, failure
        observations.append(rows)
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/test-positional-duplicate-names/app"
    with tempfile.TemporaryDirectory(prefix="native-go-tests-") as work:
        observations = []
        for role, binary in (("native", args.native), ("reference", args.reference)):
            if binary is None:
                continue
            binary = binary.resolve()
            project = (Path(work) / role / "two files").resolve()
            shutil.copytree(fixture, project)
            (project / "src/main.trb").write_text('def main()\n    puts("application entry ran")\nend\n')
            results = exercise(binary, project)
            results.append(probe_assertions(binary, project))
            results.append(probe_value_assertions(binary, project))
            results.append(probe_structures(binary, project))
            results.extend(value_fixtures(binary, fixture.parents[1], Path(work) / role / "values"))
            observations.append(results)
            if role == "native":
                target = project / "output/test with spaces"
                before = target.read_bytes()
                failure = run([binary, "test", "--compile", "--outfile", str(target)], project, 1,
                              dict(os.environ, GOFLAGS="-invalid-typerb-test-flag"))
                assert "invalid-typerb-test-flag" in failure.stderr and not failure.stdout, failure
                assert target.read_bytes() == before and list(target.parent.iterdir()) == [target]
        if args.reference:
            assert observations[0] == observations[1], observations
    print("Go test selections, reporters, executable publication and authored locations passed")


if __name__ == "__main__":
    main()
