#!/usr/bin/env python3
"""Exercise typed CLI applications as independent Native and Go executables."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def invoke(root, command, *args):
    return subprocess.run([command, *args], cwd=root, capture_output=True, text=True,
                          env=dict(os.environ, GOWORK="off"), timeout=120)


def success(root, command, *args):
    result = invoke(root, command, *args)
    assert result.returncode == 0, result
    return result.stdout


def expect(root, command, args, stdout="", stderr="", status=0):
    result = invoke(root, command, *args)
    assert (result.returncode, result.stdout, result.stderr) == (status, stdout, stderr), result


def configure(root, mode):
    config = {"name": "catalog", "mode": mode, "sourceDir": "src", "outDir": "out"}
    if mode == "go":
        config["go"] = {"module": "example.com/catalog"}
    (root / "trbconfig.jsonc").write_text(json.dumps(config))


DECLARATIONS = '''alias Label = String

record ImportArgs
	path: String @cli(value_name: "FILE", about: "Source path")
	name: Label? @cli(:option, long: "名前", short: "名")
	limit: Integer = 10 @cli(:option, short: "l")
	last: Integer = limit + 1 @cli(:option)
	tag: Array<String> = ["auto"] @cli(:option, short: "t")
	score: Array<Float> = [] @cli(:option)
	verbose: Boolean = false @cli(:option, short: "v")
end

enum Command
	ImportCSV(*, args: ImportArgs) @cli(about: "Read a table")
	ListAll @cli(name: "ls", about: "List tables")
	Stop
end

record Options
	limit: Integer @cli(:option, name: "root-limit")
	command: Command @cli(:subcommand)
	limit_provided: String = "no" @cli(:option)
end

alias Arguments = Options
'''

PROGRAM = '''import {
	run as parse,
	fail
} from trb/cli
import { Arguments, Command } from schema

def before(): String
	puts("before")
	return "left"
end

def combine(left: String, right: String): String
	return left + right
end

def main()
	args := parse<Arguments>(name: "catalog", version: "1.2", about: "Manage tables")
	case args.command
	when Command::ImportCSV(args: row)
		puts(args.limit)
		puts(args.limit_provided)
		puts(row.path)
		puts(row.limit)
		puts(row.last)
		puts(row.tag.join(","))
		puts(row.score)
		puts(row.verbose)
		puts(row.name)
	when Command::ListAll
		puts("list")
	when Command::Stop
		puts(combine(before(), fail("stopped")))
	end
end
'''


def application(compiler, root, mode):
    configure(root, mode)
    (root / "src/schema.trb").write_text(DECLARATIONS)
    (root / "src/main.trb").write_text(PROGRAM)
    success(root, compiler, "check")
    if mode == "go":
        success(root, compiler, "build")
    expect(root, compiler, ["run", "--", "--root-limit=3", "ls"], "list\n")
    binary = root / "catalog"
    success(root, compiler, "build", "--compile", "--outfile", binary)
    # Run away from the project with no generated schema or source on the path.
    outside = root.parent
    prefix = ["--root-limit", "3"]
    command = prefix + ["import-csv"]
    expect(outside, binary, ["--version"], "catalog 1.2\n")
    expect(outside, binary, prefix + ["ls"], "list\n")
    expect(outside, binary, command + ["--", "-data"],
           "3\nno\n-data\n10\n11\nauto\n[]\nfalse\nnil\n")
    expect(outside, binary, ["--limit-provided=yes", *command, "books", "-l", "bad",
                             "--limit=12", "--tag=one", "-t", "two", "--score=-1.25",
                             "--score", "2.5", "-v", "--verbose=false", "-名", "小説"],
           "3\nyes\nbooks\n12\n13\none,two\n[-1.25, 2.5]\nfalse\n小説\n")
    expect(outside, binary, prefix + ["stop"], "before\n", "stopped\n", 1)
    expect(outside, binary, command + ["data", "--score=1_0.5", "--score=-0x1.ap+2",
                                      "--score=0x1.00000000000008p0", "--score=0x1p-1075"],
           "3\nno\ndata\n10\n11\nauto\n[10.5, -6.5, 1.0, 0.0]\nfalse\nnil\n")
    help_text = success(outside, binary, "--help")
    assert help_text.startswith("Usage: catalog [OPTIONS] <COMMAND>\n\nManage tables\n"), help_text
    assert "Commands:\n  import-csv" in help_text and "Read a table" in help_text, help_text
    subhelp = success(outside, binary, "import-csv", "-h")
    assert subhelp.startswith("Usage: catalog import-csv [OPTIONS] <FILE>\n\nRead a table\n"), subhelp
    for label in ("Arguments:\n  <FILE>", "-t, --tag <TAG>...", "-名, --名前 <NAME>", "--version"):
        assert label in subhelp, subhelp
    assert "--root-limit" not in subhelp
    for args, message in [
        ([], "a command is required"),
        (["ls"], "missing option --root-limit"),
        (command, "missing argument path"),
        (command + ["-l"], "option -l requires a value"),
        (command + ["--root-limit=4"], "unknown option --root-limit"),
        (["--", "ls"], 'unexpected argument "ls"'),
        (["bogus"], 'unknown command "bogus"'),
        (["あ\u200b\u2028\U000e0001"], 'unknown command "あ\\u200b\\u2028\\U000e0001"'),
        (['"bad\\name\n\x1b'], 'unknown command "\\"bad\\\\name\\n\\x1b"'),
    ]:
        expect(outside, binary, args, stderr=f"error: {message}\nTry 'catalog --help' for more information.\n", status=2)
    for option, raw in [("limit", "9007199254740992"), ("score", "3.4.5"),
                        ("score", "0x1p1024"), ("score", "0x1.0"), ("score", "1__0"),
                        ("score", "+NaN"), ("score", "İnf"), ("verbose", "yes")]:
        expect(outside, binary, [*command, "file", f"--{option}={raw}"],
               stderr=f'error: invalid value "{raw}" for {option}\n', status=2)


def compatibility(compiler, root, mode):
    configure(root, mode)
    # Activation is local to this module and creates no binding for fail.
    (root / "src/display.trb").write_text('''activate trb/cli

def fail(text: String): String
	return text
end
''')
    (root / "src/main.trb").write_text('''import { run } from trb/platform/go/cli
import { fail } from display

record Args
	file: String
end

def main()
	args := run<Args>(name: "read", version: nil, about: nil)
	puts(fail(args.file))
end
''')
    binary = root / "read"
    success(root, compiler, "build", "--compile", "--outfile", binary)
    expect(root, binary, ["--", "--help"], "--help\n")
    expect(root, binary, ["--help"], "Usage: read <FILE>\n\nArguments:\n  " + "<FILE>".ljust(24) +
           " \n\nOptions:\n  -h, --help               Print help\n")


def call_forms(compiler, root, mode):
    configure(root, mode)
    (root / "src/main.trb").write_text('''import { run, fail as abort } from trb/cli

def default_port(): Integer
	values := [7000].concurrent_map do |value|
		value + 1
	end
	return values[0]
end

record Args
	port: Integer = default_port() @cli(:option)
end

def fail(message: String)
	puts(message)
end

def main()
	args := (run)<Args>(name: "listen")
	log := fail
	log(args.port.to_s())
	stop := fn(message: String)
		((abort))(message)
	end
	stop("closed")
end
''')
    binary = root / "listen"
    success(root, compiler, "build", "--compile", "--outfile", binary)
    expect(root, binary, [], "7001\n", "closed\n", 1)
    expect(root, binary, ["--port=8"], "8\n", "closed\n", 1)


def cleanup(compiler, root, mode):
    configure(root, mode)
    (root / "src/main.trb").write_text('''import { fail, run } from trb/cli
import { File, FileMode } from trb/std/file
import { FileSystemError } from trb/std/errors
import trb/std/path
import trb/std/result
import trb/std/unit

record Args
	path: String
	target: String?
end

def copy_file(path: Path, target: Path): Result<Unit, FileSystemError>
	bytes := try File.open(path) do |file|
		try file.read(max_bytes: 16)
	end
	return File.open(target, mode: FileMode::CreateNew) do |file|
		try file.write(bytes)
	end
end

def main()
	args := run<Args>(name: "save")
	target := args.target
	if target != nil
		case copy_file(Path.new(args.path), Path.new(target))
		when Result::Ok(_unit)
			return
		when Result::Err(error)
			fail(error.operation)
		end
	end
	result := File.open(Path.new(args.path), mode: FileMode::Write) do |file|
		try file.write_text("saved")
		fail("after write")
	end
	case result
	when Result::Ok(_value)
		return
	when Result::Err(error)
		fail(error.operation)
	end
end
''')
    binary = root / "save"
    success(root, compiler, "build", "--compile", "--outfile", binary)
    output = root / "stored.txt"
    output.write_text("old contents")
    expect(root, binary, [output], stderr="after write\n", status=1)
    assert output.read_text() == "saved"
    expect(root, binary, [root / "absent/file"], stderr="open\n", status=1)
    copied = root / "copy"
    output.write_bytes(b"\x00\xffdata")
    expect(root, binary, [output, copied])
    expect(root, binary, [output, copied], stderr="open\n", status=1)
    assert copied.read_bytes() == output.read_bytes()
    output.write_bytes(b"x" * 17)
    expect(root, binary, [output, root / "missing"], stderr="read\n", status=1)
    assert not (root / "missing").exists()
    source = root / "src/main.trb"
    source.write_text(source.read_text().replace('fail("after write")',
                                                'run<Args>(name: "nested").path'))
    rejected = invoke(root, compiler, "check")
    assert rejected.returncode and "scoped resource" in rejected.stderr, rejected
    assert "main.trb" in rejected.stderr, rejected


def terminal_values(compiler, root, mode):
    configure(root, mode)
    (root / "src/main.trb").write_text('''import { run, fail } from trb/cli

record Args
	kind: String
end

class Consumer
	def take(value: String): String
		return value
	end
end

def consumer(present: Boolean): Consumer?
	if present
		return Consumer.new()
	end
	return nil
end

def empty_text(): String?
	return nil
end

def fold(items: Array<Integer>): Integer
	return items.reduce(7) do |total, item|
		fail((total + item).to_s())
	end
end

def stop(): Array<String>
	return fail("source").map do |item|
		item
	end
end

def report(items: Array<String>)
	values := items.map do |item|
		puts("visiting " + item)
		fail(item)
	end
	puts(values)
	puts([values, values])
	puts(values.size())
	puts(values.dup().empty?())
	puts(values.reverse().slice(0...0).size())
	puts(values.concat(values).size())
	found: String? := values.find do |_item|
		true
	end
	puts(found == nil)
	values.each do |_item|
		puts("unreachable element")
	end
	keys := values.map do |_item|
		"unreachable key"
	end
	puts(keys.size())
end

def main()
	args := run<Args>(name: "stop")
	if args.kind == "reduce"
		puts(fold([]))
		puts(fold([1]))
	elsif args.kind == "map"
		puts(stop().size())
	elsif args.kind == "map-fail"
		report([])
		report(["first", "last"])
	elsif args.kind == "map-index"
		items: Array<String> := []
		mut values := items.map do |item|
			fail(item)
		end
		values[0] = fail("unreachable write")
	elsif args.kind == "loop"
		while fail("condition")
			puts("body")
		end
	elsif args.kind == "safe"
		value := consumer(false)&.take(fail("skipped"))
		puts(value == nil)
		found := empty_text()&.include?(fail("skipped search"))
		puts(found == nil)
		puts(consumer(true)&.take(fail("present")) == nil)
	else
		puts(fail("receiver")&.size())
	end
	puts("unreachable")
end
''')
    binary = root / "stop"
    success(root, compiler, "build", "--compile", "--outfile", binary)
    expect(root, binary, ["reduce"], "7\n", "8\n", 1)
    expect(root, binary, ["map"], stderr="source\n", status=1)
    expect(root, binary, ["map-fail"], "[]\n[[], []]\n0\ntrue\n0\n0\ntrue\n0\nvisiting first\n", "first\n", 1)
    result = invoke(root, binary, "map-index")
    assert result.returncode == 2 and "index is out of bounds" in result.stderr, result
    assert result.stdout == "" and "unreachable write" not in result.stderr, result
    expect(root, binary, ["loop"], stderr="condition\n", status=1)
    expect(root, binary, ["safe"], "true\ntrue\n", "present\n", 1)
    expect(root, binary, ["member"], stderr="receiver\n", status=1)


def initializers(compiler, root, mode):
    configure(root, mode)
    for declaration in ('value := fail("init")',
                        'def stop(): String\nreturn fail("init")\nend\nvalue: String := stop()'):
        (root / "src/main.trb").write_text(f'''import {{ fail }} from trb/cli
{declaration}
def main()
	puts("unexpected main")
end
''')
        binary = root / "initialize"
        success(root, compiler, "build", "--compile", "--outfile", binary)
        expect(root, binary, [], stderr="init\n", status=1)


def rejected(compiler, root):
    source = root / "main.trb"
    source.write_text('import { fail } from trb/cli\ndef main()\nfail("stop")\nend\n')
    for mode in ("ruby", "typescript"):
        result = invoke(root, compiler, "check", "--mode", mode, source)
        assert result.returncode != 0 and "trb/cli requires" in result.stderr, result
    source.write_text('import { _cli_finish } from trb/cli\ndef main()\n_cli_finish(0, "stop")\nend\n')
    result = invoke(root, compiler, "check", source)
    assert result.returncode != 0 and "trb/cli exports only" in result.stderr, result
    source.write_text('''import { run } from trb/platform/go/cli
import { fail } from trb/cli
record Args
end
def main()
	_args := run<Args>(name: "reader")
	fail("stop")
end
''')
    result = invoke(root, compiler, "check", source)
    assert result.returncode != 0 and "capabilities from trb/cli are already enabled" in result.stderr, result
    for imports in ("activate trb/cli\nactivate trb/platform/go/cli", "activate trb/cli as CLI",
                    "activate { fail } from trb/cli", "activate trb/std/process"):
        source.write_text(imports + '\ndef main()\nputs("unused")\nend\n')
        assert invoke(root, compiler, "check", source).returncode != 0, imports
    source.write_text('activate trb/cli\ndef main()\nfail("hidden")\nend\n')
    assert invoke(root, compiler, "check", source).returncode != 0
    for imported, name, body in (("fail", "fail", "_stop := fail"),
                                 ("fail as abort", "abort", "call(abort)"),
                                 ("run", "run", "_parse := run")):
        source.write_text(f'''import {{ {imported} }} from trb/cli
def call(callback: (String) -> Void)
	callback("stop")
end
def main()
	{body}
end
''')
        result = invoke(root, compiler, "check", source)
        assert result.returncode and f"function {name} requires an explicit fn wrapper" in result.stderr, result
        assert "main.trb" in result.stderr, result
    source.write_text('''import { fail } from trb/cli
def main()
	fail := fn(message: String)
		puts(message)
	end
	fail("local")
end
''')
    result = invoke(root, compiler, "check", source)
    assert result.returncode and "unused import fail" in result.stderr, result
    formatted = ('activate trb/cli\ndef activate(value: Integer)\n\tputs(value)\nend\n'
                 '\ndef main()\n\tactivate(6 / 2)\nend\n')
    source.write_text(formatted.replace("trb/cli", "trb / cli").replace("6 / 2", "6/2"))
    success(root, compiler, "fmt", source)
    assert source.read_text() == formatted
    success(root, compiler, "check", source)
    success(root, compiler, "fmt", "--check", source)
    session = subprocess.run([compiler, "repl"], cwd=root, input='''def activate(n: Integer): Integer
    return n + 1
end
activate(22)
answer := 21
import { run, fail } from trb/cli
record Options
    path: String
end
run<Options>(name: "demo")
fail("stop")
answer + answer
:quit
''', text=True, capture_output=True, timeout=90)
    assert session.returncode == 0 and "42 : Integer" in session.stdout, session
    assert "23 : Integer" in session.stdout, session
    for name in ("run", "fail"):
        assert f"trb.cli.{name} has no REPL runtime adapter" in session.stderr, session


def main():
    compiler = Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="typed cli ") as temporary:
        rejected(compiler, Path(temporary).resolve())
        for mode in ("go", "trb"):
            for case in (application, compatibility, call_forms, cleanup, terminal_values, initializers):
                root = Path(temporary).resolve() / mode / case.__name__
                (root / "src").mkdir(parents=True)
                case(compiler, root, mode)
    print("Typed CLI applications passed in Go and Native modes")


if __name__ == "__main__":
    main()
