#!/usr/bin/env python3
"""Exercise Web header normalization and the byte/scalar boundary in generated Go."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

native = Path(sys.argv[1]).resolve()
reference = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None


def run(args, project):
    proc = subprocess.run(args, cwd=project, capture_output=True, timeout=90)
    assert proc.returncode == 0, (args, proc.stdout, proc.stderr)
    return proc.stdout


with tempfile.TemporaryDirectory(prefix="cookie headers ") as temp:
    root = Path(temp).resolve()
    src = root / "src"
    src.mkdir()
    (root / "trbconfig.jsonc").write_text(json.dumps({
        "name": "headers", "mode": "go", "sourceDir": "src", "go": {"module": "example.com/headers"},
    }))
    (src / "headers.trb").write_text('''def cookie_names(strings: String): String
 mut names: Array<String> := []
 strings.split(";").each do |field|
  parts := field.strip().split("=")
  name := parts[0].downcase()
  if parts.size() == 2 && name.start_with?("__host-") && !name.end_with?("-")
   names.push(name.replace_all("__host-", ""))
  end
 end
 return names.join(",")
end
''')
    main = src / "main.trb"
    main.write_text(r'''import { cookie_names } from headers
def show(found: Integer?)
 if found == nil
  puts("missing")
 else
  puts(found)
 end
end

def main()
 puts(cookie_names(" __HOST-Session=42; flag;__Host-Theme=dark;__Host-=x"))
 raw := "A\xffA\x80"
 puts(raw.include?("\xfe"))
 show(raw.index("\xfe"))
 show(raw.rindex("�"))
 show(raw.index("absent"))
 puts(raw.downcase())
 puts(raw.reverse())
 puts(raw.chars().join("/"))
 puts(raw.codepoints()[1])
 puts("\u0085x\ufeff ".lstrip().rstrip())
 puts("ßΣİ".upcase())
 puts(raw.replace_all("\xff", "\x00"))
 puts(raw.split("\x80").join("!"))
end
''')
    expected = ("session,theme\nfalse\n1\n3\nmissing\na�a�\n�A�A\n"
                "A/�/A/�\n65533\nx\ufeff\nßΣİ\n").encode() + b"A\x00A\x80\nA\xffA!\n"
    run([native, "check"], root)
    streamed = root / "streamed.go"
    streamed.write_bytes(run([native, "build", "--stdout"], root))
    assert run(["go", "run", streamed], root) == expected
    binary = root / "headers"
    run([native, "build", "--compile", "--debug", "--outfile", binary], root)
    assert run([binary], root.parent) == expected
    if reference:
        assert run([reference, "run"], root) == expected

    (src / "headers_test.trb").write_text('''import { cookie_names } from headers
import { describe, test, expect } from trb/std/test
describe("Cookie headers") do
 test("normalizes cookie names in header order") do
  expect(cookie_names("__HOST-A=1;__host-B=2")).to_equal("a,b")
  expect(cookie_names("")).to_equal("")
 end
end
''')
    events = run([native, "test", "--reporter", "json", "src/headers_test.trb"], root).splitlines()
    assert json.loads(events[-1]) == {"type": "test_summary", "failed": 0, "total": 1}, events

    fixtures = Path(__file__).resolve().parents[1] / "compiler/conformance/valid"
    for name in ("string-query-optional", "string-transforms-managed-mir",
                 "string-sequence-fresh-array-storage"):
        main.write_bytes((fixtures / (name + ".trb")).read_bytes())
        assert run([native, "run"], root) == (fixtures / (name + ".out")).read_bytes(), name

    for expression, message, trace in [
        ('mark("receiver").split(mark(""))', "String split separator is empty", b"[receiver]\n[]\n"),
        ('mark("receiver").replace_all(mark(""), mark("new"))', "String replacement pattern is empty",
         b"[receiver]\n[]\n[new]\n"),
    ]:
        main.write_text('def mark(text: String): String\n puts("[" + text + "]")\n return text\nend\n'
                        + 'def main()\n ' + expression + '\nend\n')
        run([native, "build", "--compile", "--outfile", binary], root)
        result = subprocess.run([binary], cwd=root.parent, capture_output=True, timeout=30)
        assert result.returncode != 0 and message.encode() in result.stderr, result
        assert result.stdout == trace, result

print("Go header normalization, raw UTF-8, selected tests and ordered failures passed")
