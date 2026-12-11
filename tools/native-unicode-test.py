#!/usr/bin/env python3
"""Compile the official Unicode package and check its public scalar operations."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


CLASS_SOURCE = """import trb/std/unicode
def class_result(): String
    return Unicode.version() + " " + Unicode.from_codepoint(128578)
end
"""

MAIN_SOURCE = """import { class_result } from class_probe
import trb/std/unicode as Runes
def main()
    puts(class_result())
    puts(Runes.valid_scalar(0))
    puts(Runes.valid_scalar(1114111))
    puts(Runes.valid_scalar(-1))
    puts(Runes.valid_scalar(55296))
    puts(Runes.valid_scalar(57343))
    puts(Runes.valid_scalar(1114112))
    puts(Runes.letter(66600))
    puts(Runes.letter(128578))
    puts(Runes.digit(1632))
    puts(Runes.uppercase(66560))
    puts(Runes.lowercase(66600))
    puts(Runes.whitespace(12288))
    puts(Runes.whitespace(8203))
    puts(Runes.identifier_start(64))
    puts(Runes.identifier_start(95))
    puts(Runes.identifier_start(1632))
    puts(Runes.identifier_part(1632))
    puts(Runes.identifier_part(33))
    puts(Runes.identifier_part(769))
    puts(Runes.from_codepoint(0))
end
"""
EXPECTED = ("17.0.0 🙂\n" + "\n".join((
    "true", "true", "false", "false", "false", "false", "true", "false", "true",
    "true", "true", "true", "false", "true", "true", "false", "true", "false", "false",
)) + "\n\0\n").encode()


def verify(tool, mode, root):
    src = root / "src"
    src.mkdir(parents=True)
    (src / "class_probe.trb").write_text(CLASS_SOURCE)
    main = src / "main.trb"
    main.write_text(MAIN_SOURCE)
    config = {"name": "unicode-example", "mode": mode, "sourceDir": "src"}
    if mode == "go":
        config["go"] = {"module": "example.com/unicode-example"}
    (root / "trbconfig.jsonc").write_text(json.dumps(config))
    binary = root / "probe"

    def run(argv, *, success=True):
        result = subprocess.run(argv, cwd=root, env=dict(os.environ, NO_COLOR="1"),
                                capture_output=True, timeout=120)
        assert (result.returncode == 0) == success, (argv, result.stdout, result.stderr)
        return result

    run([tool, "check"])
    run([tool, "build", "--compile", "--outfile", binary])
    result = run([binary])
    assert result.stdout == EXPECTED and not result.stderr, result
    main.write_text("import trb/std/unicode\ndef main()\n    puts(Unicode.from_codepoint(55296))\nend\n")
    run([tool, "build", "--compile", "--outfile", binary])
    invalid = run([binary], success=False)
    assert b"invalid Unicode code point" in invalid.stderr, invalid
    for name in ("letter", "_in_ranges"):
        main.write_text(f"import {{ {name} }} from trb/std/unicode\ndef main()\nend\n")
        assert b"export" in run([tool, "check"], success=False).stderr


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--go", action="store_true", help="also compile Native-emitted Go")
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="unicode-package-") as temporary:
        root = Path(temporary)
        verify(args.binary.resolve(), "trb", root / "native")
        if args.go:
            verify(args.binary.resolve(), "go", root / "emitted")
        if args.reference:
            verify(args.reference.resolve(), "go", root / "reference")
    print("Unicode package fixtures passed")


if __name__ == "__main__":
    main()

