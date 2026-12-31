"""Run the same authored value assertions on generated-source test targets."""
import json
import shutil
import subprocess


def run(args, cwd, code, env=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=90, env=env)
    assert result.returncode == code, (args, result)
    return result


def events(binary, project, selection, code):
    result = run([binary, "test", "--reporter", "json", *selection], project, code)
    return [json.loads(line) for line in result.stdout.replace(str(project), "<project>").splitlines()]


def probe_value_assertions(binary, project):
    (project / "src/first_test.trb").write_text("""import { describe, expect, test } from trb/std/test

newtype Flag = Boolean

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

describe("Typed values") do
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
        flag: Flag? := Flag.new(false)
        choice: Boolean? | String := true
        optional: Boolean? := false
        dynamic: Any := optional
        expect(flag).to_be_false()
        expect(choice).to_be_true()
        expect(dynamic).to_be_false()
    end
    test("absent Boolean") do
        truth(nil)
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
    assert rows[-1] == {"type": "test_summary", "total": 8, "failed": 4}, rows
    failures = [row["message"] for row in rows if row["type"] == "test_failed"]
    assert failures == [
        'expected nil to equal "世界"', "expected nil to be true",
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
    test("Unicode scalar key order") do
        expect({"𐐀" => 2, "Ｚ" => 1}).to_equal({"𐐀" => 3, "Ｚ" => 1})
    end
    test("UTF-8 bytes") do
        expect("β".to_bytes()).to_equal("a".to_bytes())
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
        'expected {"Ｚ" => 1, "𐐀" => 2} to equal {"Ｚ" => 1, "𐐀" => 3}',
        "expected Bytes[206, 178] to equal Bytes[97]",
        "expected [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, ...] to equal [17]",
        "expected [[[[[[[[...]]]]]]]] to equal [[[[[[[[...]]]]]]]]",
        f"expected {bounded_grid} to equal [[0]]",
        "Hash key is missing",
    ], rows
    return rows


def value_fixtures(binary, fixtures, target, config=None):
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
        if config is not None:
            (project / "trbconfig.jsonc").write_text(json.dumps(config))
        failed = int(message is not None)
        rows = events(binary, project, [], failed)
        assert rows[-1] == {"type": "test_summary", "total": total, "failed": failed}, rows
        if message is not None:
            failure = rows[-2]
            assert failure["type"] == "test_failed" and failure["message"] == message, failure
            assert (failure["file"], failure["line"], failure["column"]) == origin, failure
        observations.append(rows)
    return observations
