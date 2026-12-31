# Build a command-line application

`trb/cli` turns a TypeRB record into a typed command-line parser. The Native
compiler can build a single executable directly in `mode: "trb"` or through the
Go toolchain in `mode: "go"`. Both paths use the same records, payload enums,
and metadata.

## Define the schema

Use records for argument groups and a payload enum for subcommands.
Import the names you need together, for example `import { run, fail } from trb/cli`.
The import enables the CLI provider in that source file. A file that only
needs the capability can use `activate trb/cli` without introducing either name.

```trb
import { run } from trb/cli

record ServeArgs
	directory: String
	port: Integer = 8080 @cli(:option, short: "p", about: "Port to listen on")
	verbose: Boolean = false @cli(:option, short: "v", about: "Enable verbose output")
	header: Array<String> = [] @cli(:option, value_name: "HEADER", about: "Add a header")
end

enum Command
	Serve(args: ServeArgs) @cli(about: "Start the server")
	Version @cli(about: "Print version details")
end

record AppArgs
	command: Command @cli(:subcommand)
end
```

An unannotated field such as `directory` is positional. An option uses its
kebab-cased field name by default, so `verbose` becomes `--verbose` and
`output_path` becomes `--output-path`. `name` or `long` overrides the long
name. If supplied, `short` must contain exactly one character. The same record
defaults apply to CLI parsing and ordinary construction. Subcommand names
cannot begin with `-`, long option names cannot contain `=`, and `-` cannot
serve as a short option. U+0000 is reserved in subcommand and option names because
it cannot appear in an operating-system argument; other Unicode names are
supported. `trb check` reports reserved names instead of generating help for
an option or command that the parser cannot select.

Use `about` and `value_name` to describe a positional field in generated help.
Options accept those keys plus `name` (or `long`) and `short`. The root
subcommand selector itself has no naming metadata; put `name` and `about` on
its enum members.

The root `@cli(:subcommand)` field is required and non-nullable and cannot have
a record default in the initial contract. Defaults and nullable types make
ordinary scalar positional or option fields omittable.

The record passed to `run<...>` must itself be non-nullable and non-generic in
the initial contract. Transparent non-generic aliases are accepted, but forms
such as `run<AppArgs?>` and `run<AppArgs<Integer>>` are reported before native
executable generation.

A transparent alias of the root record uses the same schema:

```trb
alias Arguments = AppArgs

args := run<Arguments>(name: "fileserver")
```

## Parse and dispatch

Call `run` once from the application and match the returned payload enum:

```trb
def main()
	args := run<AppArgs>(name: "fileserver", version: "1.0.0", about: "Serve a local directory")

	case args.command
	when Command::Serve(serve)
		puts("serving " + serve.directory)
		puts("port " + serve.port.to_s())
	when Command::Version
		puts("extended version details")
	end
end
```

Typical calls are:

```sh
fileserver serve public
fileserver serve public --port 9000 --verbose
fileserver serve public -p 9000 -v
fileserver serve --help
fileserver --version
```

Long values may use `--port=9000`. `--` ends option parsing. Boolean options
are flags and also accept an explicit long value such as `--verbose=false`.
Generated usage errors go to standard error and exit with status 2.

An option field may use `Array<String>`, `Array<Integer>`, `Array<Float>`, or
`Array<Boolean>`. Every occurrence appends one converted scalar in command-line
order, for example `--header one --header=two`. Arrays are not positional
arguments. A required Array option must occur at least once; a record default
such as `[]` makes it optional. If a non-empty default is declared, the first
explicit occurrence replaces the default and later occurrences append to that
parsed value. Repeating a non-Array scalar option retains its existing
last-occurrence-wins behavior.

Import `fail` when argument parsing succeeded but the selected command cannot
complete:

```trb
import { fail } from trb/cli

def execute()
	# ...perform the selected command...
	fail("configuration is invalid")
end
```

`fail` unwinds structured cleanup such as an active
`File.open(...) do |file| ... end` block, then writes the supplied message and
a newline to standard error and exits with status 1. The generated boundary
also covers package-scope binding and constant initializers, including failures
reached through a helper before `main`, plus field and parameter defaults when
construction or a call evaluates them. Keep application work in `main`.

If a `map` block always calls `fail`, an empty input still returns an empty
array. Its inferred type has no writable elements. Searching the array with
`find` returns `nil` and execution continues. Give that result a nullable
annotation such as `found: String?` when binding it to a variable. With a
nonempty input, the first call to `fail` ends the command.

Call `run` and `fail` directly. To pass either operation as a callback, use a
typed `fn` that makes the call.

```trb
stop := fn(message: String)
	fail(message)
end
```

| Outcome | Output | Exit status |
| --- | --- | --- |
| Help or version | Standard output | 0 |
| Application failure via `fail` | Standard error | 1 |
| Invalid arguments or conversion | Standard error | 2 |

## Compile one executable

Set the project mode in `trbconfig.jsonc`. The Native compiler accepts
`"trb"` for direct compilation and `"go"` for Go output. The Go compiler
uses `"go"`. Run these commands from the project root.

```sh
trb check
trb run -- serve public -p 9000
trb build --compile --outfile fileserver
./fileserver --help
./fileserver serve public --port=9000
```

The command schema is compiled into the executable. You can run it outside
the project without the compiler or a schema file. Use `trb run` or the
executable to exercise `run` and `fail`. The REPL type-checks these calls and
reports that they have no runtime adapter.

## Initial contract

The current implementation supports scalar `String`, `Integer`, `Float`, and
`Boolean` fields, repeated scalar option Arrays, one required root subcommand
field, payloadless commands, and commands with one record payload. Root options
must appear before the selected subcommand.

Environment fallback, option aliases, validation constraints, mutually
exclusive groups, shell completion, nested subcommands, optional or default
root commands, variadic positionals, and combined short flags are not yet
supported. These are reserved as extensions to the same record and payload-enum
schema. Dynamic plugins and Ruby or TypeScript launcher generation are outside
the package's single-binary model.

`trb/platform/go/cli` was published in TypeRB 0.3.44 and remains accepted as a
compatibility import. Use `trb/cli` in new source.
