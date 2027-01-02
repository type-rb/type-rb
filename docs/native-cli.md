# Native CLI and REPL

The v0.5 alpha installs this compiler as `trb`. Development builds in this
repository also provide the `trbn` launcher.

Run `trb -v` or `trb --version` to see the installed compiler version. An
interactive REPL shows the same version at startup.

`trbn` is TypeRB Native's command-line executable. Its default mode is
`trb`, including a standalone file, a configuration without `mode`, and the
REPL. An explicit configuration mode is authoritative. Go, Ruby and TypeScript modes support project builds, execution and tests
for the source subsets described below. Checking, portable package installation and Web contract
generation accept every declared mode.

Compiled Web projects can call `Web.serve` using the pinned
[HTTP network libraries](native-network.md). Install those libraries once and
keep them in `network/` beside QBE, or set `TRBN_NETWORK_LIB_DIR` when building.
The compiled server contains the HTTP libraries and needs no runtime override.

Go projects using `Web.serve` use Go's `net/http` for connections and HTTP
framing. The server loop processes one application request at a time while
other connections can transfer data. It shares file routes and middleware with
Native executables. No Native network libraries are needed for this output.
Use `Process.argv()` to read the program arguments without the executable name.

The official `trb/web/middleware/logger` runs in Native executables and generated
Go applications. Register `Logger.middleware()` or call `Logger.call(context,
next_handler)` from file-route middleware. Each completed request writes one
JSON line with its method, path, status, level, UTC timestamp and elapsed
milliseconds. Failures write status 500 before propagating. Pass
`LoggerOptions.new(stderr: true, exclude_paths: ["/health"])` to select
standard error and skip that exact path. The default stream is standard output.

The [gzip middleware](native-compression.md) additionally uses the pinned static
libdeflate installation in `compression/` beside QBE, or the build-time
`TRBN_COMPRESSION_LIB_DIR` override. The compiler itself needs no gzip library.
The [digest/HMAC provider](native-crypto.md) uses static OpenSSL `libcrypto`.
The CLI includes it for REPL parity; the core compiler and lockfile checksum
implementation remain independent. Applications acquire it only when they import
Digest, HMAC or SecureCompare.

[Time services](native-time-services.md) use system or configured timezone data.
`TZ` selects the local zone; `ZONEINFO` can provide a directory or stored ZIP
archive for named zones. Applications do not yet bundle an embedded timezone
database. Record the chosen data source when distributing an application.

## Build and run from a checkout

To try a release already installed on your PATH, use `trb repl`.
The relative commands `./trb` and `./trbn` build this checkout. They need
the pinned crypto archives even when the input does not import a crypto
package. A matching Homebrew installation can supply the archives directly.

```sh
crypto="$(brew --prefix trb)/libexec/crypto"
python3 tools/crypto_artifacts.py verify "$crypto"
TRBN_CRYPTO_LIB_DIR="$crypto" ./trb repl
```

If the installed bundle does not match the checkout, build the pinned
dependencies from source. On Darwin arm64, install the Xcode command-line
tools. On Linux arm64, install a C toolchain, `make`, `curl`, `xz` and `lld`.
The crypto source build also needs Perl. Run the following commands from
the repository root with a fresh `bin/crypto` destination.

```sh
python3 tools/build-crypto-dependencies.py --archives .trb/bootstrap/sources --output bin/crypto
./trbn --version
./trbn run
./trbn
```

The first invocation downloads a checksum-verified native bootstrap seed and
QBE 1.3, builds the compiler from TypeRB sources, and checks byte-identical
core and CLI rebuilds. It does not invoke Go. Subsequent invocations reuse
`bin/trbn` until the compiler sources or build inputs change. Build messages
go to stderr. Source hashes are computed in batches. Documentation-only
commits and timestamp-only changes reuse the binary. A CLI-only source change
reuses the cached, verified core and performs both CLI builds; core or toolchain
changes still perform the full four-core/two-CLI chain. Test sources are outside
this bootstrap input set. `build-info.txt` records the revision at which the
artifact was built, which can precede the current checkout revision when the
build inputs are unchanged. To build without launching a command:

```sh
tools/build-native.sh
```

The outputs are `bin/trbn`, its `bin/qbe` sidecar, and `bin/build-info.txt`.
Keep the executables and `crypto/` archives together when copying a development
compiler installation elsewhere. The CLI itself runs without the archives, but
compiling a crypto application needs them. The system C
driver/linker and system libraries remain runtime build dependencies.
The terminal editor is implemented in TypeRB and uses POSIX terminal I/O on
both systems; it has no libedit or Wasm dependency.
Checkout bootstrap currently supports Darwin arm64 and Linux arm64, even
though the internal compiler also has a Linux amd64 target profile.

The script pins the `bootstrap-seed-2026-09-29-module-cycles` release assets and their SHA-256
digests, and the QBE 1.3 archive digest. Cache files live in `.trb/bootstrap`;
downloaded seeds live under their release tag there. Updating the pin selects
a new cache entry without overwriting an older seed. The changed build script
also invalidates the verified core/CLI cache by content.
See [seed update policy](bootstrap-seed-updates.md) for compatibility-driven
refreshes and the separate pre-/post-publication verification boundary.
`TRBN_BOOTSTRAP_SEED` can select a local copy of that exact pinned seed.
`TRBN_QBE` and `TRBN_CC` select explicit executable paths. Overrides participate
in build invalidation. A lock serializes concurrent checkout builds; a killed
build may leave a lock that must be inspected before removing it.

## Commands and project configuration

```sh
./trbn sync [--config PATH]
./trbn install
./trbn install --frozen --offline
./trbn check examples/main.trb
./trbn check --diagnostic-format json
./trbn build
./trbn build --stdout
./trbn build --compile
./trbn build --compile --outfile bin/example
./trbn run
./trbn test
./trbn test src/domain src/requests_test.trb
./trbn test --reporter json
./trbn test --compile --outfile bin/project-tests
./trbn /path/to/standalone.trb -- "program argument"
./trbn repl
./trbn web openapi --output docs/openapi.json
./trbn web client --name PublicClient --output generated/api_client.trb
```

Use `trb check --diagnostic-format json` for a project or add a standalone
file path. All four modes write one schema version 1 report to stdout.
The exit status is 0 for a successful check and 1 on failure. The default
`--diagnostic-format human` keeps the text output. Invalid options use stderr.

The report contains `diagnostics` and a `summary` with error and warning
counts. Native reports its first error with the same code and message as
the text diagnostic. Source locations use a point span, a zero-based byte
offset and the lexer's one-based line and column. A line-only diagnostic uses
column zero and the line's starting offset. Project errors without a
source location use `TRB4000` and omit `location`.

In mode `trb`, `build` writes QBE source to the configured `outDir` (default `build`), named
`<project-name>.ssa`. `build --compile` writes `bin/<project-name>` by default.
For standalone files, paths are relative to the entry file's directory and
its basename supplies the project name. `--outfile` is for executable builds.
`run` builds in a temporary directory, forwards arguments after `--`, and
returns the program's exit status. Failed executable builds preserve an
existing output.

In mode `go`, `trbn build` writes a configured project's `go.mod` at the
root of `outDir`. Go callers import its authored API from
`<go.module>/trb/application`. A library can omit `main`. For an application,
run `go run ./trb` from the output directory or use `trbn run`. An
application exports public functions from the modules its entry imports and
from the entry module itself. A library exports from all its source modules.

For example, given `go.module` of `example.com/metrics` and a public
`def relay(value: Any): Any` that returns `value`, another Go module can use
the generated package locally with `go mod edit -require=example.com/metrics@v0.0.0`
and `go mod edit -replace=example.com/metrics=../metrics/build`:

```text
import metrics "example.com/metrics/trb/application"

func same(item *int) bool {
    return metrics.Relay(item) == item
}
```

Supported public signatures include `Integer` (`int`), `Float` (`float64`),
`String` (`string`), `Boolean` (`bool`), `Bytes` (`[]byte`), and `Any` (`any`).
Typed callbacks use Go function types and records are named Go structs.
Arrays use `*[]T` so a caller observes growth and mutation. Hashes use Go
maps, and nullable values use pointers. Ordinary names such as
`add_value` become `AddValue`. Omitted positional arguments
use a variadic `...any` tail. When a function also takes named-only arguments,
pass its optional positional values in `[]any` and its named arguments in
`map[string]any`. File-private helpers remain internal.

A standalone file builds an executable module under `<outDir>/trb`. For both
standalone files and configured applications, `build --stdout` prints a
single Go source file and `build --compile` writes the executable.
Execution and executable builds require Go on `PATH`. Keep the generated
module in a dedicated output directory. A rebuild migrates earlier generated
application trees. If Go tooling has updated the module file, the compiler preserves
it when the module path matches and the Go version is supported.

Go mode currently supports modules with ordinary functions, imported scalar
functions, scalar control flow and output, and selected numeric, Boolean and
String operations. Float arithmetic and comparisons can mix Float and Integer.
`Math.sqrt`, rounding, `to_i`, decimal formatting, and both `String.to_f`
and `String.try_to_f` operate on binary64 values. For example, a report can
accept `Array<Float>` samples, scale them through a Go callback, and return a
record with Float totals and averages.

Functions can pass and return nullable values and enum variants with
supported payload types. For example, a parser can accept a
`String?` and return `Result<Integer, String>`. Callers can use `try` to
propagate an error or `case` to handle `Ok(value)` and `Err(error)`.
Hashes keyed by String or Integer support literals, reads, writes, iteration
and their methods with supported value types. TypeRB leaves the enumeration
order unspecified; generated Go visits the keys in ascending order.
`Digest`, `HMAC` and `SecureCompare` use the Go standard library, so a request
handler can verify a signed header. Middleware can attach a typed value with
`ContextKey<T>` for the handler to read.
Go applications and tests can use module constants and mutable file-level
bindings with supported Go output types. Imports determine initializer order.
For example, a catalog can initialize a pricing record once and use a
mutable counter to number invoices. All calls within the running program
share that counter. A fresh process starts with the declared value.
An interface-typed binding can hold different implementations. For
example, a queue can call the configured adapter, replace it, and send
the next job to the new adapter. Named arguments keep their labels when
an implementation declares them in a different order.
Functions can take and return callbacks whose argument and result types
are supported by Go output. A transaction callback can take a record and
return a `Result` with either a receipt or an error. A returned callback
keeps its captured values after its creator returns. Callbacks created
in the same scope share writes to a captured mutable binding.
Go output supports String case conversion, whitespace trimming, prefix,
suffix and substring tests, and `index` and `rindex`. Indexed searches
report Unicode code-point positions. Literal predicates compare bytes.
For example, a header parser can split fields, trim whitespace, normalize
names with `downcase` and join selected fields. It can also use `chars`,
`codepoints`, `reverse` and literal `replace_all`. An empty split separator
or replacement pattern fails after its arguments have been evaluated.
An Integer range keeps its inclusive (`..`) or exclusive (`...`) end when
passed to a function or callback. Go callers can pass `[3]int{start, end, flag}`,
where the flag is 0 for an inclusive end and 1 for an exclusive end.
String slices use Unicode code-point offsets. Array slices copy the selected
elements into a new array. Negative, reversed or out-of-bounds slice endpoints
raise an error. An exclusive empty slice at the end is valid.

A Go report handler can bind an Integer path parameter, call `Report.find(id)`
and return JSON or a missing-row response. Unscoped SQLite queries also
support creating a row, updating selected columns, reading an ordered result
set and deleting a row. The compiler reads the schema lock at build time.
The generated application reads the configured database path at runtime.

When the program uses SQLite, `trbn build` emits `go.mod` and `go.sum`
with the SQLite module versions and checksums. Compile from the generated
directory with `go build -mod=readonly ./trb`. The first Go compilation
needs the pinned modules in the Go module cache or access to a module proxy.
The application can build with `CGO_ENABLED=0`. Callers that maintain their
own `go.mod` can add the pinned requirements with
`go get modernc.org/sqlite@v1.53.0 modernc.org/libc@v1.73.4`.

Generated Go can use `Database.transaction`, nested savepoints and
`Model.using(tx)`. A callback failure rolls back its changes. A Go process
can also enqueue a SQLite job with `perform_later`. Process it with `trbn jobs start`
in the same Go project or with a Native worker on the same queue.

Unsupported operations report a source diagnostic before the Go tool is launched.

In mode `ruby` or `typescript`, build a project with a top-level `main()` to
generate an application entry at `<outDir>/trb/entry/application/main.rb`
or `main.ts`. Ruby bundles the checked functions in the entry. TypeScript
loads the generated modules through relative ES imports with explicit
`.ts` or `.tsx` extensions. Use a TypeScript-aware runtime or bundler. For
`tsc --noEmit`, enable `allowImportingTsExtensions`. When emitting JavaScript,
enable `rewriteRelativeImportExtensions`.
It supports Integer arithmetic, Boolean control flow, String output, and
arrays, String- or Integer-keyed hashes, records, plain classes, nullable
values and enum payloads. TypeScript represents a union with the value
itself. A pattern test must be able to distinguish alternatives at runtime.
For example, a newtype and its underlying number can be passed through a
function, but a pattern cannot tell them apart. Union globals are unsupported. Both outputs support Unicode whitespace
trimming, literal replacement, prefix/suffix/substring tests, and code-point
offsets from `String#index` and `rindex`. Integer ranges support iteration and
inclusive or exclusive Unicode code-point slices. Both outputs also support strict
decimal `to_i` and `try_to_i` within the portable Integer range. Strings support
`to_f`, `reverse`, `chars` and `codepoints`. Floats support `to_i`, `round`,
`floor` and `ceil`. Array `reverse` returns a copy, while `shift` and `unshift`
modify the original array. Hash operations include `values`, `dup`, `delete`,
`each`, `merge` and `update`. A merge copies the hash before applying the
new entries. Both outputs support `Bytes#concat`, checked array slices,
`each_slice`, `Integer#clamp`, multiplication and exponentiation. Integer
powers reject negative exponents and results outside the portable range.

The generated entry initializes globals in dependency order. It skips
modules outside the entry's imports. Each directly loaded Ruby bundle
has its own state. TypeScript modules in a build share one runtime, class
definitions and global slots. A host can call exports without starting the
application. Importing a module initializes its constants once. Members
of an import cycle share the compiler's initialization order. Other modules
import public functions and constants from that same path by their public
names. A test can substitute those exports without knowing compiler IDs.
A global can hold an interface such as a queue adapter. Calls use the
checked implementation and preserve named argument order. A callback
created inside a loop retains the values captured on that iteration.

A Ruby or TypeScript project can also contain only library functions. For
example, `src/prices/unit.trb` with `def quote(count: Integer): Integer`
produces `<outDir>/prices/unit.rb` or `.ts`. Ruby callers can use
`require_relative "dist/prices/unit"` and call `quote(40)`. TypeScript
callers can use `import { quote } from "./dist/prices/unit.ts"`.
A host can load the authored main module and call `__trb_start()`
explicitly. Running the application entry starts the program immediately.
TypeScript callers can omit trailing positional arguments that have
defaults on an exported function, constructor or method. Defaults evaluate
in order on each call. An asynchronous default runs in the function body
before later defaults. Constructors cannot suspend. Imported standard
classes expose their public methods even when called only by the host.
Use the public names from the source. Compiler-generated bindings shared
between files are internal to a single build.

`trb build src/prices` writes the selected modules and, for TypeScript,
the dependencies they need. Build the whole tree when deploying it.
To stream a single
library module without writing the output tree, use
`trb build --stdout src/prices/unit.trb`. A library with one source file
also supports `trb build --stdout`. An application with a `main()` needs
the generated entry and uses a tree build.

For Go, Ruby and TypeScript source trees, set
[`copyFiles`](configuration.md#static-project-files) to a list such as
`["index.html", "public/**", "src/**/*.css"]`. The default is no copies.
Each pattern must match a file. Wildcards skip hidden names. A selected
source build includes the entire configured selection. Use `--no-copy`
to skip the selection once. A full build, including one with copying
disabled, removes only obsolete copies whose bytes and permissions still
match the receipt in `.trb`. A selected build keeps obsolete copies.

Native rejects symlinks in the path to `outDir` and collisions with generated
files. A full build can exchange a copied file and a directory when all
displaced files match their receipts. A selected asset replaces a regular
file at its destination.

Generated TypeScript uses plain objects with named fields for records.
Newtypes use the underlying value and nullable values use `null` for absence.
An enum without payloads uses its raw value or variant name. Other enums use
objects with a `kind` discriminator and named fields, including `value` or
`error` for Result. Class instances share a constructor and keep their fields
under `__trb_` names. npm instances and browser File values retain their
original prototypes. An npm options record with a Result-to-Promise callback
exposes that callback as a Promise-returning function when constructed.

Calls between generated modules and calls from TypeScript use the same
values. Passing records, arrays and maps preserves identity and mutations.
A Hash is a `Map` even at a public TypeScript export. The reference backend
uses plain objects. Map retains insertion order for numeric-looking strings
and treats `__proto__` as an ordinary key. npm declarations that require
string-keyed objects still receive objects at the npm boundary.

Ruby and single-file library exports accept fixed positional parameters and use
`Integer`, `String`, `Boolean`, arrays of those values, or a `Void`
return. A nullable parameter or result around a supported scalar or array
uses Ruby `nil` or TypeScript `null` for absence. Present values, including
`false`, zero and an empty string, pass through as ordinary host values.
Ruby retains callable suffixes such as `available?`. TypeScript
encodes that name as `$trb$question$617661696c61626c653f` and uses
`$trb$bang$` for the corresponding bang suffix. Library-only builds report
unsupported public declarations with their source locations. Additional
library signatures, generated package manifests and package runtime
integration remain open. The Web/ORM/Jobs report API runs as a Native
executable. In Go mode, an in-process test can dispatch a request to a
file-based route, decode a percent-encoded path parameter, bind typed path
and body fields, and return a JSON response. For example, a POST can parse
`{"ms":2.25}` and return the same JSON with status 202. The dispatcher also
handles HEAD, unsupported methods and handler failures.
The tutorial's Go tests dispatch requests in-process. POST creates a pending
report in a transaction, queues its job and returns 202. GET reads the
persisted report and returns 200, 404 for a missing row, or 400 for an
invalid ID. A Go or Native worker changes the report to `ready` and removes
the job from the queue. The same routes can receive real HTTP requests
through `Web.serve` in a compiled Go application.
The report passes project checking for Ruby and TypeScript with Bun.
These targets can submit SQLite jobs. Building the full report server
and running its in-process request tests still require additional Web
and ORM support. See the
[report API tutorial](tutorials/web-orm-jobs.md) for the runnable paths.

Run the project with `trb run`. Ruby uses `ruby` on `PATH`. TypeScript
uses the configured `typescript.runtime`, which defaults to Node. Bun
projects use `bun run`. For a configured project using npm imports,
`trb run` and `trb test` load the same declaration index as `trb check`.
They execute a temporary module under the project's `.trb` directory so
the runtime can find local packages. The directory must be writable and
must not be a symbolic link. Browser projects produce a TypeScript entry for
an application or bundler and report an error for process execution.
A standalone entry can import local files and select its runtime explicitly.

```sh
trb run --mode ruby report.trb
trb run --mode typescript --runtime bun report.trb
```

For a Go-mode application, add `--debug` to `build --compile` to retain
authored statement locations in the executable. The binary can be opened with
Delve after the temporary Go module is removed. Use `--outfile` to give each
debugger session its own executable. Stepping to an explicit return shows its
TypeRB line. At a statement breakpoint Delve can inspect authored parameters
and visible locals by name. For example, after a branch updates a mutable
local, its value at the join reflects the branch taken. A name declared
inside that branch leaves scope at the join, and a shadowed outer name
becomes visible again. Watches accept available Go identifiers, including
Unicode letters and decimal digits after the first character. For example,
`小計 := 単価 * 個数` exposes all three names at the next statement.
For reserved or conflicting names, use the generated names shown by Delve.

The official VS Code extension offers Run on the top-level `main()`
declaration and Debug on a standalone Go entry. Compiled Go tests use
the same authored locations and local-variable information. An application
can stay paused while you debug a test in the same project. **Restart** above
`main()` reruns the application's executable and leaves a paused test alone.
Starting a new session rebuilds edited source.

```sh
trb build --config trbconfig.jsonc --compile --debug --outfile bin/debug
trb build --mode go --compile --debug --outfile bin/file-debug example.trb
```

To exercise the configured debugger with the checkout compiler, install Delve
on `PATH` and run the extension-host fixture from `editors/vscode`.

```sh
npm ci
npm run test:integration:prepare
npx --no-install vscode-test --label native-go-debug
```

Compiled programs and the retained REPL support `trb/std/process`. `argv`
returns a fresh array, `environment` distinguishes empty and absent values,
and `working_directory` reports host errors as a typed result. `run` starts a
literal executable with separate arguments, gives it EOF on stdin, and captures
stdout and stderr independently. Output uses `Bytes#to_s()` decoding. A child
that starts and exits with status 127 is an `Ok` result. Attempting to launch an
unsupported executable format returns a typed error. REPL interruption joins
its owned child before accepting the next submission.

`test` discovers `*_test.trb` files recursively under the configured `sourceDir`.
Positional files and directories select tests relative to the current directory;
overlapping selections run each file once. Production sources remain available
for imports, but unselected test bodies are not loaded. Tests execute in file
order and then declaration order, without invoking the application's `main`.
Selected test files must declare a top-level `describe` suite, and suites must
contain a `test` or nested suite. Missing files and empty suites are errors.

The human reporter prints each outcome and a summary. `--reporter json` emits
one JSON object per event: `test_started`, `test_passed`, `test_failed`, and
`test_summary`. Test-written output still goes to the same stdout stream.
Assertion failures retain their call location; supported runtime failures use
the test declaration's location. Later cases continue after a caught failure,
and the process exits with status 1 if any case failed. Fatal runtime failures
remain terminal. Tests share one compiled process and its module state.

In Native mode, `test --compile` writes `bin/<project-name>.test` by default.
A relative `--outfile` uses the current directory. Compilation uses QBE, the
C driver and the project's Native dependencies.

In Go mode, `test` invokes the Go toolchain on `PATH` and runs the resulting
executable. File and directory selection, assertion locations and the JSON
reporter use the same checked test declarations as Native mode. Integer,
Boolean and String assertions support equality, inequality and scalar
predicates. Nullable scalars support equality by payload and assertions for
absence. Boolean predicates distinguish a plain Boolean from a present
`Boolean?` value. Use `expect_ok` and `expect_err` to extract
supported Result payloads in tests. A wrong variant reports the authored
assertion location and the actual payload. Structural assertions compare
supported arrays, typed hashes, records, enums and concrete class values.
Diagnostics preserve TypeRB field names and declaration order, sort hash
keys and mark cycles. See the [testing guide](guides/testing.md) for examples.

```sh
trb test src/first_test.trb --reporter json
trb test --compile --debug --outfile bin/debug-tests
```

The default Go test executable is `bin/<project-name>-test`. A relative
`--outfile` uses the project root. The VS Code test debugger can select a
file and exact case names when it launches the compiled binary. The two
compile modes check their sources before replacing an existing executable
and remove temporary build files after success or failure.

Name selection with `-t` or `--test-name-pattern` is an
[approved v0.5 deferral](https://github.com/type-rb/type-rb-native/issues/643).
Both flags report an error directing the caller to file or directory selection.
Ruby, Node and Bun projects use the same test selection and reporters.
Tests support the same nullable predicates and Result assertions described
above for Go. Structural comparisons cover arrays, hashes, records, enums,
bytes and plain classes. Failures report the authored location, sorted
hash keys and bounded displays of nested or cyclic values. Browser projects reject test
execution. Source-mode test executable builds require Go.
In Native mode, `expect` provides deep equality, inequality and scalar predicates, and
`expect_ok`/`expect_err` return typed Result payloads. Failure messages use TypeRB
names and declaration-order fields, including nested collections, enums and
classes. Hashes have deterministic key order. Rendering does not call authored
formatters; cycles, depth, element counts and total visited values are bounded.
Strings use JSON control escaping and preserve other Unicode. The
[shared display contract](https://github.com/type-rb/type-rb/blob/main/docs/guides/testing.md)
also applies to the reference source backends. Full test-command parity is tracked
by the [v0.5 contract qualification](https://github.com/type-rb/type-rb-native/issues/1221);
[#624](https://github.com/type-rb/type-rb-native/issues/624) owns the initial runner slice.
Comparisons involving opaque provider values such as `StringBuilder` remain
unavailable; their Boolean/nil predicates can report the opaque value normally.
Boolean predicates preserve the current Go behavior for nullable values; the
cross-mode inconsistency is tracked in
[#1310](https://github.com/type-rb/type-rb-native/issues/1310).
Authored `Nil` type arguments also expose a separate reference-checking
inconsistency tracked in [#1297](https://github.com/type-rb/type-rb-native/issues/1297);
they are not included in passing portable Result coverage.

Configuration discovery searches from the source file/directory, or the
current directory when no source is given, upwards for `trbconfig.jsonc`.
A discovered configuration selects the project. `--config PATH` explicitly
selects one. `--mode` may select a standalone mode; it cannot override a
configured build. `repl --mode trb` can explicitly select a REPL mode.

### React and JSX in TypeScript projects

Use a TypeScript project with the browser runtime. Import the React platform
package in each file containing JSX. Run `trb install` and `trb build`, then
point the browser bundler at `trb/entry/application/main.ts` under `outDir`.

```trb
import { ReactNode, mount } from trb/platform/typescript/react

record CardProps
	label: String
end

def Card(props: CardProps): ReactNode
	return <strong>{props.label}</strong>
end

def main()
	mount(<Card label="Hello" />, "root")
end
```

Provide an element with the selected id in the host page. Managed projects
request `react` and `react-dom` plus development declarations `@types/react`
and `@types/react-dom`. The official package specifies `latest`. Use the
application's package manager lockfile for repeatable installations.

Lowercase tags denote intrinsic elements. Capitalized tags resolve to local
or imported TypeRB functions returning `ReactNode` with zero parameters or
one props record. Nullable fields may be omitted. A component receiving
nested JSX needs a `children` field. Public components receive named props
in TypeScript. A public props record defined alongside the component is
available to consumers as an exported type. Props support scalar values,
React nodes and events, nullable values, arrays, and unions whose alternatives
can be distinguished in JavaScript. TypeScript tree builds can also pass records to callbacks across
the public boundary. Single-file exports require callback arguments and
results to be directly usable in JavaScript.

Within an application, components can also pass records, lists of records,
enums, state handles, string literal choices and callbacks taking records or
nullable values. React reserves `key`. A component cannot declare it as a
props field. Unions with ambiguous alternatives such as two array types are
unsupported.

Quoted attributes use TypeRB string escapes. For example, `title="a&amp;b"`
passes the seven characters `a&amp;b`. Child text follows JSX rules instead.
Intrinsic attributes such as `style` convert records and string-keyed hashes
to JavaScript objects, including nested values. Unsupported representations
such as user classes, enums and non-string hash keys cause a build error.

Attribute names keep their spelling, including `className`, `onClick`,
`onChange`, `onSubmit`, `onKeyDown` and `onKeyUp`. The event types are
`MouseEvent`, `ChangeEvent`, `FormEvent` and `KeyboardEvent`. The callback
receives the original event. `use_state(initial)` provides `value` and
`set(next)`. Follow React's Rules of Hooks. TypeRB preserves the call sites
and does not diagnose conditional hook calls.

A file containing generated JSX uses `.tsx`. A module that only calls
an imported component can keep `.ts`. Use the same components and props
types in a TSX test or a story by importing the generated source module,
for example `import { Card, type CardProps } from "./dist/card.tsx"`.
Mounting is separate from loading the component. The application driver
imports the main module and calls its start function.

The CLI records output checksums under the project's `.trb` directory. If a
module changes extension, the previous file must match the recorded bytes.
Move any hand-written files outside the generated paths before rebuilding.
A missing receipt or a local edit prevents automatic removal. Rebuilding the
same output path can overwrite it even if the metadata has been cleared.
On an extension change, move any occupied destination out of the way too.

Named React components from npm can use indexed props, including fields
declared by a package adapter. Required and optional fields may appear in
either order. A required field typed as `string | undefined` is present
with value `undefined` when passed `nil`. Optional fields defaulted to
`nil` are omitted. A handler that makes a browser request can be passed
to a `() => void` prop.

An adapter can declare optional callbacks, literal unions and compound
components such as `Ribbon.Mark`. Use the imported name or its local alias
as the root of the JSX tag. The element keeps the actual React component,
including memo and forwarded refs. Hyphenated attributes such as
`aria-label` keep their original spelling. An unsupported indexed prop
reports an error at the attribute when used.

Event callbacks receive the original React event. The browser `File`
record exposes the file metadata and retains the original file on an
unchanged round trip to the package. Optional props objects and trailing
arguments can be omitted. Omission alone does not allow an explicit `nil`
argument when the adapter declares a non-null type.

The formatter may preserve braces on a string attribute or a separate closing
tag for an empty child expression where the reference formatter simplifies it.
The React project tests cover a subset of `language.jsx`. Complete shared
contract and release qualification remain open.

### Browser requests in TypeScript

Import `HttpClient` and `RequestError` from `trb/platform/typescript/browser`.
A call to `client.request(path)` uses Fetch. The method defaults to GET and
accepts named method, query, headers, body and timeout_milliseconds arguments.
HTTP error statuses are still responses. Transport errors distinguish
network failure, abort and timeout. Use `try raw.json<Array<Item>>()` on
the raw response to decode a typed body. Invalid UTF-8, malformed JSON and
schema errors yield a contract error carrying the raw response.

For other payloads, use `raw.bytes()` or `raw.text()`. Both preserve the
response metadata. Text decoding replaces invalid UTF-8 with U+FFFD.
`raw.no_body()` returns an error carrying the response if any bytes remain.
Use `try json_body(value)` to prepare a typed request body with the JSON
content type. A browser `File` received through an npm callback retains the
original host object. Its asynchronous `read()` and `read_text()` methods
return bytes or text in a `Result` with a `FileReadError` on failure.

The emitter propagates asynchronous calls to the enclosing functions. Use
a callback for requests in React. Requests during rendering and global
initialization are unsupported.

Projects with asynchronous browser operations expose
`trb/runtime/cancellation.ts` in the generated tree. Pass an AbortSignal,
a generated function and its ordinary arguments to `runWithSignal`.

```text
import { runWithSignal } from "./dist/trb/runtime/cancellation.ts"
import { load } from "./dist/catalog.ts"

const controller = new AbortController()
const pending = runWithSignal(controller.signal, load, "books")
controller.abort(new Error("page closed"))
```

The returned promise rejects with `signal.reason` on cancellation. An
already aborted signal prevents entry. Cancellation stops the request and
body read and bypasses TypeRB Result recovery. A request's own timeout
still produces a transport error. File reads can stop waiting but cannot
interrupt the underlying browser operation.

Generated functions retain their signal across suspension. Outgoing npm
callbacks retain the signal they captured at registration even after the
registering call finishes. After cancellation, synchronous callbacks can
still return values and register callbacks. Asynchronous work started in
that scope rejects with the original reason. A replacement that calls the
original function synchronously forwards the signal. After the replacement's
own `await` that propagation is not guaranteed. The same applies to handwritten
async wrappers. Public function signatures do not include a scope parameter.

In TypeScript output, `Array#concurrent_map` suspends its caller. It limits
active elements to eight by default and returns values in input order.
A nested map shares the outer group's capacity. Its parent releases its
slot while waiting and reacquires it before continuing. A smaller nested
limit bounds that map's own workers. Browser requests may overlap.

Cancellation or an escaping exception stops admission and signals active
workers. The map waits for started work to settle. A host function that
ignores cancellation can therefore delay completion. A returned `Result`
is an ordinary element, including an `Err`. Generated mapping code uses
`AbortSignal.any` to isolate calls that share a parent signal.

The [Web timeout middleware](native-deadlines.md#typescript-timeout-middleware)
propagates the earliest deadline into browser requests and map workers.
Only the middleware that owns the expired deadline returns HTTP 504.

### MySQL models in generated Go

The [reports project](../tools/fixtures/mysql-reports/trbconfig.jsonc) uses
a committed MySQL schema lock. Set `mode` to `go`, select `mysql` in both
`db.adapter` and `packageOptions["trb/orm"].adapter`, and specify
`database` as `{ "environment": "DATABASE_URL" }`. Use `trbg db lock --from-db`
to refresh the lock against the intended schema. The default path is
`db/schema.lock.json`. Set the ORM `schemaLock` if the lock is elsewhere.

`trb check` and `trb build` use the lock without a database or credentials.
The generated module pins the Go MySQL driver and its checksums. Download
those dependencies once before compiling offline. The compiled program,
`trb run` and `trb test` read the environment variable when opening a session.
Supply a `mysql://` URL or a Go MySQL driver DSN. Supported options are
`timeout`, `readTimeout`, `writeTimeout`, `charset` (`utf8mb4` or `utf8`),
`parseTime`, `tls` and `allowPublicKeyRetrieval`. The last two accept `true`
or `false`. The portable public-key option is removed before connecting.
The ORM decodes temporal fields itself. Unsupported options produce
`DbErrorKind::Connection` without printing the source.

The reports example covers a single generated integer key, bound text values,
`find`, `count`, `create`, `update`, `delete` and transaction rollback.
Writes reload the row on the same session. A connection failure during
commit can leave the outcome unknown. Check the stored state before deciding
whether to retry. The driver does not replay the operation.

Draft writes that run several statements outside your own transaction start
again when MySQL ends them to resolve a deadlock. A deadlock or lock timeout
inside `Database.transaction` ends the whole transaction: later operations in
it fail, and nothing is committed even if the block ignores the error.

MySQL currently requires Go output. Native executable linking and the other output modes
remain unsupported.

### SQLite models

Native projects can declare a class derived from the official `Model` and
configure `packageOptions.trb/orm` with the SQLite adapter, database source and
committed schema lock. Checking and compilation read the lock offline. A
compiled application opens its configured SQLite database when it runs a model
operation.

A model with one primary key can use
`Report.create(title: "draft")`, `Report.find(id)` and `report.delete()`.
The lock can declare Integer, String, Boolean, Float, Bytes, Date, TimeOfDay,
DateTime and Instant columns. Temporal values retain fractional seconds, and
Instant values round-trip in UTC. Use `create` or `find` to obtain models
with required temporal columns. Omitting an optional column lets
SQLite apply its default. Passing `nil` to a nullable column stores SQL NULL.
A missing key returns `Ok(nil)`. Deleting a loaded model returns `Ok(true)`
when it removes a row and `Ok(false)` when the row has already been deleted.
Use `report.update(title: "ready")` to write immediately, or prepare changes
with `report.with(title: "ready")` and call `save()` later. Each update writes
only the supplied columns and returns the refreshed model. Saving changes
after the target row has been deleted returns an `InvalidData` error.
Models can also use `count()`. Native executables use the same pinned SQLite
bundle as SQLite Jobs.

For generated Ruby or Bun applications, use the same model and lock.
Select `mode: "ruby"` with the `sqlite3` gem installed (tested with 2.9.5),
or `mode: "typescript"` with `typescript.runtime` set to `"bun"` for
`bun:sqlite`. The host supplies SQLite. Node and browser projects reject ORM
imports. Set the configured database environment variable before running
the application or its tests. Use a separate database for tests.

The [model operations project](../fixtures/projects/sqlite-model-operations)
exercises typed reads, projections, aggregates, writes and transactions in
both hosts. A nested transaction uses a savepoint on its parent's connection.
An exception that leaves the transaction rolls back outstanding changes
before returning control to the host. Run
`python3 tools/native-orm-schema-test.py --native bin/trbn --scripts`
to compare application output and stored rows and exercise `trb run` and
`trb test` with both hosts.

Use `Model.using(tx)` inside a transaction to keep operations on its
connection. A successful block commits its final value. A propagated database
error rolls back before the caller's `catch` runs.

```trb
def publish(title: String): DbResult<Integer>
    return Database.transaction() do |tx|
        reports := Report.using(tx)
        report := try reports.create(title: title)
        report.id
    end
end
```

For a one-to-many relation, place the two model declarations in the same
directory. The locked table for the related model must have a foreign key to
the owner's key. For example, with `posts.user_id` referencing `users.id`:

```trb
import { Model, has_many } from trb/orm

class User < Model
    has_many(Post)
    has_many(Post, name: :published_posts) do |posts|
        posts.where(published: true).order(id: :desc)
    end
end
```

`try user.posts` and `try user.published_posts` return arrays of the related
model. A successful read is cached on that owner, including an empty result.
`user.published_posts_query()` builds a fresh query with the same owner and
scope. It uses the owner's transaction when the row came from a transaction.
The supported scope is a chain of named literal equality filters and column
orders. Use `name`, `foreign_key` and `references` for explicit names.

To read an owner from a post in the same model directory, declare
`belongs_to` on the model holding the foreign key.

```trb
import { Model, belongs_to } from trb/orm

class Post < Model
    belongs_to(User)
    belongs_to(User, name: :editor, foreign_key: :reviewer_id, references: :id)
end
```

The first declaration reads `posts.user_id`. The second uses
`posts.reviewer_id`. Each key must reference the corresponding column on
`users` in the lock. A named association defaults to the association name
with `_id` appended if you omit `foreign_key`.

`try post.editor` returns an optional user and caches a successful read on
that post. A null key or a missing owner yields `nil`.
`post.editor_query()` builds a fresh query in the post's transaction.
With a null key, the query stays empty even after changing the limit.
See the [SQLite association example](../fixtures/projects/sqlite-model-associations).

SQLite compares foreign keys with the collation of the column they name.
Associations and `dependent:` rules do the same, whatever collation the foreign
key column has: with a `BINARY` referenced column, `'a'` and `'A'` are different
owners, and with a `NOCASE` one they are the same. Give both columns the same
collation if you can. With different ones, finding the related rows of an owner
uses an index only if that index has the referenced column's collation. See the
[SQLite collation example](../fixtures/projects/sqlite-model-collations).

`has_one` stores the key on the related model, like `has_many`, but reads one
optional row. The schema does not need a unique constraint. Reading an
association with more than one matching row returns an `InvalidData` error.

```trb
class User < Model
    has_one(Profile)
    has_many(Post)
end
```

`preload` reads an association for all selected owners with one further query
and fills the same cache. Its optional second argument filters, orders or
preloads the related rows.

```trb
def recent_users(): DbResult<Array<User>>
    posts := Post.where(published: true).order(id: :desc).preload(:comments)
    return User.order(id: :asc).limit(20).preload(:profile).preload(:posts, posts).all()
end
```

The association name must be a literal. A second `preload` of the same
association replaces the first. The related query uses the owners' transaction;
giving it a limit, an offset or its own transaction returns an `InvalidData`
error. `count`, `exists?`, `pluck` and other reads that return no models skip
preloads. The key must be a String, Integer, Float or Boolean column. SQLite's
limit on bound values applies to the number of distinct keys.
Preloading compares String keys exactly. If the referenced column uses another
collation, such as `NOCASE`, a row whose key is spelled differently returns an
`InvalidData` error instead of an incomplete association.
For `belongs_to` with a String key, a second query checks the keys that found no
row.

`user.posts.loaded?()` reports whether the value is cached. `load()` reads it
like the property, and `reload()` queries again. A failed reload keeps the
earlier value. See the
[SQLite preload example](../fixtures/projects/sqlite-model-preloads).
Associations through another model remain open.

Map a String or Integer column to a domain enum with `enum_column`. The
enum can be declared beside the model or imported from another module.

```trb
import { Model, enum_column } from trb/orm

enum OrderStatus
    Pending = "PENDING"
    Completed = "COMPLETED"
end

enum FulfillmentPhase
    PendingReview
    ReadyToShip
end

class Order < Model
    enum_column(:status, OrderStatus)
    enum_column(:phase, FulfillmentPhase)
end
```

Raw-value enums store their exact values. Ordinary enums store lower snake
case names, so `PendingReview` is stored as `pending_review`. Model fields,
writes, equality filters, projections and subqueries then use the enum type.
The locked column decides whether the value can be `nil`. Reading a stored
value that has no member returns an `InvalidData` error. Use `create` or `find`
to obtain a model with a required enum column. Association scopes accept
members such as `orders.where(status: OrderStatus::Completed)`. See the
[SQLite enum example](../fixtures/projects/sqlite-model-enums).

SQLite keeps a BLOB in a text or Integer column without converting it. String
columns read its UTF-8 text, and Integer columns read an optional sign followed
by decimal digits within the exact range. Enum columns then match that value.
Invalid UTF-8, other number formats and out-of-range values return an
`InvalidData` error. So does a BLOB in a primary key or in a column that an
association uses to find related rows, because SQLite treats it as different
from equal text and a later write could change another row. In those columns,
text for a Bytes value and text or a BLOB for a Boolean value are rejected too.

Build a read query from the model or its transaction scope. Equality filters
accept scalar values (including `nil` for nullable columns), arrays, integer
ranges and single-column subqueries. `Report.where(id: [2, 3])` matches either
value, and an empty typed array matches no rows. Array elements cannot be `nil`.
For example, `Report.where(id: 2...5)` includes 2, 3 and 4.
`select(:id)` creates a typed subquery and preserves its filters, ordering,
limit and offset. A transaction-scoped subquery requires the same outer
transaction or savepoint. An unscoped subquery can be used in either context.
The three-argument form checks the column, operator and value against the lock;
`=` and `!=` also accept a compatible subquery.
Text columns also support SQLite `LIKE`. Each modifier returns a new query. Table reads also work when the locked
schema has no primary key or has a composite primary key.

```trb
def recent_reports(): DbResult<Array<Report>>
    base := Report.where(title: "published")
    return base.where("id", ">", 10).order(id: :desc).limit(20).offset(5).all()
end
```

`order` accepts one or more named columns with `:asc` or `:desc` in priority
order. Use an explicit order when row identity matters. `first()` returns a
nullable model. `count()` counts the selected page, including its limit and
offset. A zero limit gives an empty array, a missing first row and a count of
zero. These reads also work through `Report.using(tx)`.

Join alternative conditions with `or`. Each side stays grouped, so
conditions added afterwards apply to both. Both sides must be queries of the
same model and transaction scope with at least one condition each. Apply
`distinct`, joins, `order`, `limit`, `offset` and `preload` after `or`. Combining
queries that already use them stops the program with an error.

```trb
def open_reports(): DbResult<Array<Report>>
    waiting := Report.where(title: "draft").or(Report.where(title: "review"))
    return waiting.where("id", ">", 10).order(id: :asc).all()
end
```

`not` excludes the rows that match one named condition, such as
`Report.not(title: "draft")`. If the column is nullable, rows with SQL NULL match
neither the condition nor its negation. `not(note: nil)` selects the rows that
have a value.

These methods select rows by an association. The association name must be a
literal. An optional query adds conditions for the related rows:

```trb
def reviewed_authors(): DbResult<Array<Author>>
    return Author.join(:books, Book.where(active: true)).distinct().order(id: :asc).all()
end

def authors_without_books(): DbResult<Array<Author>>
    return Author.where_not_exists(:books).order(id: :asc).all()
end
```

| Method | Selected rows |
| --- | --- |
| `join(:books)` | One row for each related row, and none without a related row |
| `left_join(:books)` | One row for each related row, and one without a related row |
| `where_exists(:books)` | Each row that has a related row, once |
| `where_not_exists(:books)` | Each row that has no related row |

The result always contains the queried model, never columns of the related table.
Reads, counts, aggregates and pages see the repeated rows of a join, so add
`distinct` or use `where_exists` when each row should count once. The association
can refer to its own table, and its declared scope applies as well.

The optional query accepts only `where`, `not` and `or`, and no transaction.
Select the transaction on the outer query. Anything else in that query, including
another association condition, stops the program with an error. To follow a second
association, use a subquery such as
`Author.join(:books, Book.where(id: Review.select(:book_id)))`. Apply joins after
`or`. `update_all` and `delete_all` accept association conditions but not joins.
`destroy_all` accepts both and removes a repeated row once. See the
[SQLite join example](../fixtures/projects/sqlite-model-joins).

`distinct()` removes repeated rows. Model reads and `count()` compare all
columns of the model; `pluck`, `pick`, `select` and aggregates compare the
selected column. For example, `Report.distinct().pluck(:title)` returns each
title once.

Use `sum(:column)` and `average(:column)` for numeric columns. For example,
`Report.order(id: :desc).offset(2).limit(3).sum(:id)` adds the IDs of the
three rows after the first two. `minimum` and `maximum` also accept text
and temporal columns. These operations ignore SQL NULL and respect the
selected transaction. If the page has no non-NULL values, `sum` gives a
typed zero and the other three operations give `nil`.

Use `pluck(:column)` to read one typed column and `pick(:column)` to
read its first value. Both preserve the ordering and bounds on the query.
A nullable column keeps its SQL NULL values, and an empty page gives
`pick` a nil result. `ids()` returns the declared type of the primary key
on models with a single key. These operations select only the requested
column, so other fields do not need to be decoded.

```trb
def recent_titles(): DbResult<Array<String>>
    return Report.order(id: :desc).limit(20).pluck(:title)
end
```

`Report.exists?(status: "published")` checks whether a matching row exists.
On a transaction scope or a derived query, add the conditions with `where`
and call `exists?()`. `find_by` accepts one or more named column filters
and returns the first matching model or nil. Each terminal runs on the
connection selected by `using(tx)`.

`update_all` and `delete_all` change every selected row with one statement
and do not load the models. They return the number of rows changed directly,
without rows changed by triggers or foreign key actions.

```trb
def archive_drafts(): DbResult<Integer>
    return Report.where(title: "draft").update_all(title: "archived", note: nil)
end
```

`update_all` needs at least one named column and does not accept primary or
generated columns. Omitted columns keep their values, and `nil` stores SQL
NULL. Calling either method on the model itself changes the whole table.
A query with `distinct`, a join, `order`, `limit`, `offset` or `preload` returns an
`InvalidData` error without changing any rows. MySQL does not count rows that
already had the new values. See the
[SQLite bulk write example](../fixtures/projects/sqlite-model-writes).

`destroy` removes one model together with the related rows that its associations
name with `dependent:`. `destroy_all` does the same for every selected row:

```trb
class Post < Model
    has_many(Comment, dependent: :destroy)
    has_many(Attachment, dependent: :restrict)
end

def remove_post(post: Post): DbResult<Boolean>
    return post.destroy()
end
```

| Rule | Related rows |
| --- | --- |
| `:destroy` | Destroyed one by one, following their own rules |
| `:delete` | Deleted with one statement, ignoring their own rules |
| `:nullify` | Their key is set to NULL. The column must be nullable; not available on `belongs_to` |
| `:restrict` | Any related row stops the call with a `Constraint` error |

Rules run in declaration order, before the row itself is deleted, and apply only
to rows that match the association's scope. Everything happens in one
transaction. Inside `Database.transaction` a failed call restores its own
changes and keeps your earlier ones.

- `destroy` reads the row again by its primary key and follows its current
  associations, not the values in your model. It returns `false` when the row
  no longer exists.
- A row reached more than once is handled once, so circular rules finish.
- `destroy_all` returns the number of selected rows that it deleted itself. It
  does not count rows removed by a rule, a trigger or a foreign key action.
- If a trigger keeps the row, or a related row that a rule had to change, the
  call returns a `Constraint` error and restores every row.
- If an earlier rule's trigger changes the row, later rules follow its new
  associations.
- `delete` and `delete_all` ignore these rules.

`destroy`, `delete` and `update` return an `InvalidData` error on a model made
with `new`, which has no stored row.

Your database still checks its foreign keys. With `dependent: :destroy` or
`:delete` on `belongs_to`, or with circular rules, a related row is deleted
while another still refers to it. MySQL allows that only if the foreign key
uses `ON DELETE SET NULL` or `ON DELETE CASCADE`. Models need a single primary
key for `destroy`. MySQL can store `DECIMAL` keys that a Float rounds, so Float
columns cannot be primary keys or rule keys for `destroy` there. Calling
`destroy_all`, `delete_all` or `update_all` through an association whose key
holds such a value returns `InvalidData`, because the rows could belong to
another parent. See the [SQLite destroy example](../fixtures/projects/sqlite-model-destroy).

`build` checks the same named values as `create` but does not write them. The
result is a draft with one method, `save()`, which inserts it and returns the
model. A draft keeps the columns you supplied. Leaving out a column uses its
database default, and `nil` stores SQL NULL. A draft from
`Report.using(tx).build(...)` is written in that transaction and cannot be
written after it ends. Every operation below follows the same rule.

```trb
def import_products(rows: Array<Row>): DbResult<Integer>
    drafts := rows.map { |row| Product.build(name: row.name, price: row.price) }
    return Product.upsert_all(drafts, unique_by: [:name], update: [:price])
end
```

- `Product.insert_all(drafts)` inserts every draft or none, and returns the
  number of rows. Drafts may supply different columns.
- `Product.insert_if_absent(draft, unique_by: [:name])` returns `true` when it
  inserted the row and `false` when a row with those values already exists. It
  also returns `false` when a SQLite trigger skips the row with `RAISE(IGNORE)`.
- `draft.upsert(unique_by: [:name], update: [:price])` inserts the draft or
  updates the listed columns of the existing row, and returns the model.
- `Product.upsert_all(drafts, unique_by: ..., update: ...)` applies the drafts
  in order. It writes all of them or none, and returns the number of drafts,
  including any that updated the same row.

`unique_by` names one primary key or unique constraint from the schema lock,
with its columns in the lock's order. `update` names at least one column that
is neither generated nor part of the primary key. Both are arrays of literal
symbols or strings. Only the named constraint counts as a conflict; breaking
any other one returns a `Constraint` error. SQL NULL never conflicts. The draft
must supply every column in `unique_by` and `update`, and `update` cannot
repeat a `unique_by` column. Otherwise the result is an `InvalidData` error.
The drafts in one call must share a transaction scope.

Single-row writes read the stored row back into the model. If it holds a value
that the model cannot represent, such as a database default outside an enum,
the call returns an error although the row was written. Inside
`Database.transaction` you can still roll it back. See the
[SQLite draft example](../fixtures/projects/sqlite-model-drafts).

`find`, `find_by`, `where`, `exists?`, `build`, `create`, `update`, `with` and
`update_all` also accept a newtype whose representation matches the column.
This includes optional values, and Arrays in named conditions:

```trb
newtype ProductId = Integer

parent: ProductId? := nil
products := try Product.where(id: [ProductId.new(1), ProductId.new(2)]).all()
changed := try Product.where(id: ProductId.new(3)).update_all(parent_id: parent)
```

Models return the column type, so construct the newtype from a value that was
read. A closed newtype can be written and compared, but only its factory
creates one. `limit`, `offset` and ordinary functions stay nominal. See the
[SQLite newtype example](../fixtures/projects/sqlite-model-newtypes).

A nested `tx.transaction() do |inner| ... end` uses a savepoint. Catching an
inner failure lets the outer transaction continue with its earlier changes.
Unscoped model calls use their own connection. If a SQLite trigger or conflict
rule rolls back the whole transaction, later calls in its scopes return an
error and the transaction does not commit.

### SQLite Jobs

Ruby and TypeScript applications can submit SQLite jobs from generated
source. For TypeScript, select `typescript.runtime` of `"bun"`. Node and
browser builds reject Jobs and ORM imports during project checking. Ruby
execution requires the `sqlite3` gem (tested with 2.9.5). Bun supplies
`bun:sqlite`. Generating the source does not open a database.

Set `jobs.configuration` to `"config/jobs"` in the project configuration.
Use the following in `src/config/jobs.trb`.

```trb
import { JobAdapter } from trb/jobs
import { SQLAdapter, SQLDialect } from trb/jobs/sql

JOBS_ADAPTER: JobAdapter := SQLAdapter.new(
    dialect: SQLDialect::SQLite,
    source_environment: "JOBS_DATABASE_URL",
)
```

Set `JOBS_DATABASE_URL` to a writable database file path for both the
producer and worker. The producer can use `perform_later` or schedule
a job with `perform_in` or `perform_at`. Handle the returned result before
using the job reference. An unset environment variable or a rejected
insert returns an enqueue error. The generated application and its test
runner use the real queue, so give tests their own temporary database.

For example, [the submission test](../tools/native-script-jobs-test.py)
enqueues an immediate job and two scheduled jobs. A Native worker using
the same job class and queue processes the first and leaves both future
jobs in the queue. Worker commands still require Native or
Go mode. Running the full report server and its in-process Web tests
remains outside Ruby and Bun output coverage.

Use `trbn jobs start` from a Native or Go project with `jobs.configuration` and a
SQLite `JOBS_ADAPTER`. `--config PATH` selects the project explicitly,
`--queue NAME` limits acquisition to one queue, and `--once` processes up to
one eligible job. The initial worker dispatches Integer, String, Float and
Boolean payload arguments to `perform` and records its outcome in SQLite.
A `perform` parameter can also be an open newtype of one of these types. The
queue stores its representation, so jobs submitted before the parameter became
a newtype remain readable. Closed and nested newtypes are rejected.

Use the same project and SQLite adapter to manage its persistent queue:

| Command | Effect |
| --- | --- |
| `trbn jobs list` | Lists jobs by creation time, then ID. Each line contains the ID, state, job name, attempts/maximum attempts and last error, separated by tabs. An empty queue prints nothing. |
| `trbn jobs retry ID` | Makes a failed job eligible immediately and clears its attempts, claim and last error. A worker picks it up on a subsequent poll. |
| `trbn jobs discard ID` | Removes a job in any state except running. |

All three commands accept `--config PATH`. A missing or ineligible ID gives a
nonzero exit status. The administration commands leave running handlers and
their leases intact.

The worker updates the active lease while the handler runs in a child process.
The first interrupt or termination request stops acquisition and gives the
handler 30 seconds to finish. A repeated request or grace expiry terminates
and reaps the active handler, preserving its lease for recovery. The CLI waits
for the worker to exit before removing its temporary build directory.

In Go mode, the CLI uses the configured module and Go toolchain to compile
a temporary worker entry. The application entry and its published files are
left alone. A separate handler process verifies the running job ID and its
owner before loading the payload from SQLite. The CLI never passes payloads
on the command line. The SQLite driver uses the same module versions and
checksums as generated Go applications.

### MySQL Jobs in generated Go

In Go mode, `SQLDialect::MySQL` keeps the queue in MySQL 8.4. Give
`source_environment` a variable that holds the kind of source described in
[MySQL models in generated Go](#mysql-models-in-generated-go). The `trbn jobs`
commands work as they do with SQLite. The queue and the ORM choose their
databases separately.

```trb
JOBS_ADAPTER: JobAdapter := SQLAdapter.new(
    dialect: SQLDialect::MySQL,
    source_environment: "JOBS_DATABASE_URL",
)
```

The dialect selects the driver during checking, so declare `JOBS_ADAPTER` with a
direct `SQLAdapter.new` call and write the dialect as a member of `SQLDialect`.
A computed dialect, PostgreSQL, and MySQL in any other mode are errors in
`check` and `build`.

- Several workers can share one queue. Each claims a job in a short transaction
  that passes over jobs that another worker is claiming. The handler starts
  after that transaction commits.
- Delivery is at least once. A worker that disappears leaves its job running
  until the lease expires, and another worker then runs it again. All workers
  that use one `trb_jobs` table need the same `lease_timeout`, even for different
  queue names. It must be at least one second.
- Enqueueing uses its own connection. It is not part of a
  `Database.transaction` block and remains if that block rolls back.
- A connection failure during enqueue can leave the outcome unknown. The
  driver does not repeat the insert.
- Times are stored in UTC, whatever the server's time zone is. When the `trb`
  compiler's programs share the table, their sessions must also use UTC.
- The first enqueue or worker creates `trb_jobs` if it is missing. Where they
  lack the privilege to create tables, create it in advance. Producers need
  INSERT on the table. Workers need SELECT, UPDATE and DELETE.

### SQLite in Native mode

In Native mode, SQLite Jobs links the pinned static bundle beside QBE in `sqlite/` or from
`TRBN_SQLITE_LIB_DIR`. A development checkout can build the bundle with
`python3 tools/build-sqlite-dependencies.py --output bin/sqlite`.

Configurations follow the reference schema and validation, including `lint`,
`packageOptions`, `jobs`, `db` and the mode-specific sections. `check` accepts
every declared mode (`go`, `ruby`, `typescript` and `trb`). Build and run
support mode `trb` and the Go subset described above. The REPL uses mode `trb`.
`install` resolves portable TypeRB local-path and Git packages in
every declared mode. It writes reference-compatible `trb.lock` metadata and
uses a content-addressed `.trb/packages` cache. Git must be installed and on
`PATH`; TypeRB passes argument vectors to it without a shell. Git handles normal
SSH/HTTPS credentials. Password-bearing URLs, URL queries/fragments and
unsupported version ranges are rejected before acquisition.

In a managed TypeScript project, run `trb sync` to refresh `package.json`
without invoking npm or Bun. The command prints the manifest path. It finds
the configuration from the current directory or accepts `--config PATH`.
It reads project and package imports, including tests, and skips the output
directory. If declared TypeRB packages need a new lock, run `trb install`
first. Sync leaves lockfiles and installed packages alone. It rejects
externally managed projects. Use `trbg sync` for Go and Ruby manifests.

Both `trb sync` and `trb install` merge the
`nativeDependencies.typescript` requirements of direct and transitive TypeRB
packages with the project's npm dependencies. Matching versions can be shared.
A conflicting requirement reports the package name and both versions. Existing
development dependencies stay in `devDependencies`, as do new `@types/`
requirements. Other target groups are skipped. For example, a package with
`"nativeDependencies": {"typescript": {"uuid": "11.1.0"}}` adds `uuid` to the
application's generated `package.json`.

If a lock produced by an older Native compiler contains a path or manifest
value with `<`, `>` or `&`, run `trb install` once before using `--frozen`.
This refreshes its checksum with the encoding used by the Go implementation.

Install invokes the configured npm or Bun package manager at the project root.
Its registry and offline settings apply to that invocation. Managed TypeScript
builds also write the manifest beside the generated source in `outDir`.
With `"packageManagement": "external"`, the host project manages its own npm
manifest and installation. Projects with npm dependencies must still make
TypeScript 7.0.2 available to `trb install`, even with external management.
Add `"typescript": "7.0.2"` to the host's `devDependencies`, install the
host dependencies and rerun `trb install`. Installation runs the indexer
with Node for npm or Bun for Bun. It reads declared dependencies and imported
subpaths (including test imports), applies declaration adapters and replaces
`.trb/native-types.json` only after the full version 7 index succeeds.

Check and build read this index on the first npm import. A missing or stale
index is reported at the import. The editor reuses the decoded index while
its contents are unchanged. None of these commands run the indexer.

A TypeScript package can declare `"declarationAdapters": {"typescript":
"declarations/typescript.json"}` beside its native dependencies. Install
validates the Protocol v2 modules, exports, supporting records and bridge
metadata. Each module must belong to a declared dependency or its subpath.
Contributions from separate packages can add distinct names to one module.
Catalogs and optional `adapterTests.typescript.config` must be regular files
below the package root. Run `trb adapter check [PACKAGE]` to validate an adapter
without installation. Neither installation nor checking runs the package's
test command. The explicit adapter test runner is still unavailable.

For CI, use `trb adapter check --format json [PACKAGE]`. The default package
root is the current directory. The command writes one protocol v2 report to
stdout and exits with status 0 for success or 1 for validation errors.
Check `summary.validAdapters` and `diagnostics` alongside the counts of
modules, exports and supporting records. A readable catalog can report counts
even if a module has no matching dependency. An invalid manifest omits the
package identity. Invalid command options produce a usage error on stderr.
Use `--format human` for the default text output.

For example, a catalog for a package depending on `sample-text` can contain

```json
{
  "protocolVersion": 2,
  "modules": {
    "sample-text": {
      "exports": {
        "render": {
          "kind": "function",
          "type": {"kind": "string", "name": "String"},
          "parameters": [{"kind": "string", "name": "String"}],
          "required": 1
        }
      }
    }
  }
}
```

Use `import { render } from "sample-text"` in a configured TypeScript project.
The compiler expands imported names and their referenced types on demand.
The supported declarations include functions with explicit type arguments,
opaque classes and interfaces, React components, records with optional fields
and aliases for unions discriminated by literal fields. A function returning
`ReactNode` is called with its positional arguments. A declaration marked
as a component creates a React element. Adapter parameters and results of
type `Bytes` use JavaScript `Uint8Array` values. TypeScript `number` maps to
`Float`. A trailing optional parameter may be omitted even if its indexed
type is non-nullable. For `label(text?: string)`, calling `label()`
passes zero arguments and `label(nil)` passes one `undefined` argument.
An explicit `nil` passes `null` when the type also accepts `null`.
Rerun install after editing a catalog. Even a frozen installation can refresh
the local declaration checksums without changing the portable package lock.

For example, the public TanStack Query adapter uses a generic options record
with a `queryFn` callback. Its `result_to_promise_rejection` bridge resolves
a successful TypeRB result to its public value and rejects a failure with
the converted error. An options helper can return the original callback.
The npm boundary converts string-keyed hashes to objects, maps absent
nullable results to `null` and distinguishes union alternatives. It trusts
the package declaration for plain scalar results and arrays of strings,
numbers or booleans. It does not validate each element. These arrays share
storage across the boundary, so package mutations are visible to the caller. Package changes
to a converted record or to the slots of an array of records do not update
the TypeRB value. A shared scalar array inside a record still uses the
same storage.

For records, hashes and arrays that need conversion, the bundle reuses
the previous conversion of the same source object when the converted
fields or elements are unchanged. An unchanged record passed back to npm
retains extra properties on the original object. Callback wrappers are
reused for the same function and conversion contract. The pinned indexer
rejects callback signatures that require conversion of `undefined` values.

Conversion reads every declared field of an incoming record. With TanStack
Query this can subscribe a component to changes in `data` even if its
TypeRB code reads only `status`. Refetching changed data can therefore
trigger an extra render without changing the displayed status.

Indexed instance methods call the host object with its original receiver.
Only classes can be constructed. Interfaces describe objects obtained from
the host. Overload selection, method-specific type parameters and converting
arbitrary Promise callbacks back to TypeRB remain unsupported. Importing
records from npm does not change the restrictions on public exports
from a TypeRB library.

Git requirements accept exact semantic-version tags, `latest` (the greatest
semantic-version tag), or a commit revision. Exact refs retain short versions
and build metadata, such as `v1.2` and `v1.2.3+build.9`; version precedence is
used only to select `latest`. The manifest identity determines
the canonical import name; configured aliases can differ. Dependencies retain
their own alias scopes. Conflicting canonical identities, dependency cycles,
tag/manifest version mismatches and unsupported package modes are rejected.
Successful acquisition removes Git metadata and verifies every regular file's
raw bytes and relative path. Symlinks are rejected. Temporary fetch trees are
removed on success or failure; cached trees are reused by checksum.

`check`, build, run and REPL read the current lock and verify cached contents;
they never fetch a missing dependency or repair a stale lock implicitly. Local
package source edits remain live, while local manifest edits require install.
Git cache edits fail checksum verification. `localPackages` also maps names
directly to source directories without a manifest or lock. Aliases take
precedence over an identically spelled project import.

`install --frozen` requires a current lock and preserves its bytes, modification
time and file identity. It may restore a missing Git cache from the locked
revision when online. `--offline` requires cached Git packages and rejects an
unlocked direct Git requirement; the flags can be combined. **Pinned reference
exception:** fresh resolution through a local-path requirement can still fetch
its transitive Git dependencies during `--offline`. This is retained for
compatibility and tracked by [proposal #1224](https://github.com/type-rb/type-rb-native/issues/1224).
Do not treat that fresh local/transitive path as an unconditional no-Git mode.
Current locked offline installations do not invoke Git. Empty projects need no
lock. Explicit Boolean flag values such as `--frozen=false` are accepted.

`add [--source GIT | --path DIRECTORY] PACKAGE [VERSION]` changes the configured
requirement and resolves the graph. `PACKAGE@VERSION` is also accepted; an
omitted Git version means `latest`. `remove PACKAGE` removes a direct requirement.
Both follow the reference's full-resolution behavior. `update` resolves all
requirements again, while `update PACKAGE...` requires a current lock and pins
the unselected dependency graphs. A selected graph that conflicts with a pinned
graph fails without replacing the lock. Each metadata file is published by
atomic replacement after successful resolution; configuration and lock are two
separate files, not a filesystem transaction. Resolution failures preserve both.

`web openapi` generates an OpenAPI 3.1 document from checked
[endpoint contracts](native-web-endpoints.md). It accepts `--config`, `--title`,
`--api-version` and `--output`. Title and API version default to the project name
and version. Output defaults to stdout; `--output -` also selects stdout.
A file output path must be relative to and remain below the project root.
Successful file output atomically replaces the destination and prints its path;
failed generation preserves an existing file. No handler, program entry point,
server or external target tool is executed. The pinned Web integration still
requires a project with a `main` entry for contract discovery.

`web client` generates TypeRB browser-client source from the same checked
contracts. It accepts `--config`, `--name` and `--output`; the class name defaults
to `ApiClient`. It has the same stdout, file publication, configuration discovery
and target-tool independence rules as `web openapi`. Shared imported contract
types must also be available to the consuming browser project. See the endpoint
guide for generated request/response behavior and pinned consumer limitations.
This metadata command does not provide general source-backend compilation or
execution of browser APIs in Native programs.

Nonempty native-dependency/adapter manifest fields and target-language
dependency-management options remain unimplemented and fail explicitly. Configuration JSON Unicode
escapes retain their current limitations; package manifests and locks decode
JSON Unicode escapes separately.

Import `trb/std/unicode` to use `Unicode`. An alias such as
`import trb/std/unicode as Runes` provides the same class methods.
Native executables and Go output use Unicode 17.0.0 for letter, decimal digit,
case, whitespace and identifier predicates. `valid_scalar` rejects surrogates
and values outside the Unicode range. `from_codepoint` returns a one-scalar
String for valid input and raises a runtime error on invalid input.

`trb/std/path` provides `Path` and validated `RelativePath` values. Validation,
composition, parent lookup and private construction follow the portable source.
`Path#join` preserves its parent text and appends the validated descendant using
the slash separator of the supported Native targets. These value operations do
not access the filesystem. Scoped `File.open`, bounded byte/text reads and writes,
`Dir.children` and `Dir.create_all` use these values in ordinary programs and the
REPL. See [path values](native-path-values.md) and
[file and directory operations](native-filesystem.md).

The checkout root contains a small `mode: trb` example project in `examples/`.
Reference-compiler development checks use the separate
`recovery/trbconfig.jsonc` explicitly:

```sh
trb check --config recovery/trbconfig.jsonc
trb test --config recovery/trbconfig.jsonc
tools/check-native-cli.sh /path/to/trb
```

There is no special directory exemption in Native configuration discovery.
The core and benchmark subprojects retain their explicit reference-validation
configurations; opening one with `trbn` honors its configured mode too.

## Editing in VS Code

Set `typerb.server.path` in the official TypeRB extension to the absolute
path of the built `bin/trbn`. The extension starts `trbn lsp --config
<trbconfig.jsonc>` for a project, or `trbn lsp --mode <mode> <file.trb>`
for a standalone file. The language server communicates over standard input
and output. Each server owns its project or standalone import graph.

Set the compiler, configuration, standalone mode, TypeScript runtime,
REPL and debugger separately for each workspace folder. The extension
reconnects affected language servers when you change the compiler,
standalone mode, TypeScript runtime or project configuration.
Unsaved text stays in the editor. After rebuilding the same executable,
run **TypeRB: Restart Language Servers** to reload it. Existing terminals
and debug sessions keep running.

The server checks unsaved edits and publishes the Native checker's first
diagnostic on the file that contains the error. An imported file can show
an error even when its tab is closed. Closing a tab restores the version
on disk. Fixing the error clears its diagnostic. A standalone file also
stops reporting errors in a helper when it loses its last import of that
helper.
Use **Go to Definition** on a local binding, record field, argument label
or method to find its declaration. A project import path opens the file
the compiler selected. For example, the path in
`import { Item } from models` can open `models/index.trb`. Editor
positions and incremental edits use UTF-16 units. Semantic tokens
supplement the extension's syntax highlighting. Use the document outline,
workspace symbol search, folding and selection expansion to navigate
the current source.

Enable [inlay hints](editor-support.md#show-inferred-types) to see the
types inferred for variables, block parameters and pattern bindings.
For example, after `import { User as Author } from people`, a value
constructed with `Author.new(...)` shows `: Author`.

Use **Go to Type Definition** on a variable, parameter, field or call
result to open its project type. For example, `post.author` can take you to
`record Post` or `record User`, depending on the selected name. Try the
[editor example](editor-support.md#navigate-to-the-type-of-a-value).

The checkout extension provides **TypeRB: Start REPL**. It starts a new
terminal in the active project or standalone file's directory. It selects
`trb` for native mode and `trbg` for Go, Ruby and TypeScript projects when
neither `typerb.repl.path` nor `typerb.server.path` is explicitly set.
**Run** starts a top-level `main()` for a runnable project or standalone
file. TypeScript browser projects use their browser toolchain. Source
breakpoints require Go mode.

Completion uses the checked type of the expression before the dot. For
example, in `names.map { |name| name.upc }` with `names: Array<String>`,
accepting `upcase` inserts `upcase()` and leaves the closing brace intact.
It also works after an index or a call such as `names[0].strip().`.
Use `State::` for enum variants and `State.` for enum class methods.
With `import trb/std/process`, typing `out: Process::` offers `Output`
and `Error`. The editor preserves an existing nullable suffix and uses
the local name of an aliased import. When a missing declaration has
one known source, the editor can add its standard or project import as
part of [accepting completion](editor-support.md#complete-a-missing-import).
For a name already written, place the cursor on the unresolved name and
choose **Quick Fix**. The server checks the proposed import in a temporary
copy of the current buffer, including changes to other open files. It
offers the edit for the first reported error when that use resolves.

The language server can still complete a member when a later call is
unfinished or one unrelated line fails to check. It checks a temporary
copy of the current buffer and keeps the diagnostic on the original text.
If it cannot determine the receiver type, it leaves the member list empty.

In a call, completion suggests remaining record fields and named parameters
once the required positional arguments are present. For example, after the
path in `File.open` it offers `mode: `. It leaves an existing colon or
argument list in place.

Hover shows types and method signatures. A complete function header can
still show its signature while you are editing the body. For a direct call
through an unambiguous named import, **Go to Definition** can find the
current declaration even when that body contains an error. For example,
after `import { greet as welcome } from helper`, the command on
`welcome("Ada")` opens the declaration of `greet` in `helper.trb`.

Signature help follows the active argument of a function, record
constructor or supported method, including nested calls. These operations
use unsaved buffers in the current project or standalone file.

In a configured project, an open `*_test.trb` file is checked against
the production sources. You can complete a local inside `expect(...)`,
inspect its type and apply a missing import without fixing other suites
first. An error in a test file does not block ordinary source editing.

Find References, Rename Symbol and document highlights use checked
bindings and imports. For example,
renaming a directly imported function updates its declaration, import and
calls. In configured projects the search includes `*_test.trb` files and
unsaved test buffers. Standalone files use the entry file's import graph.
References include expressions in string interpolation, named arguments,
record fields on computed receivers and class method calls. A rename of
`@name` updates `self.name` and `person.name` while preserving the `@` on
the field. An initializer parameter named `name` keeps its own references.
Field and method references follow the checked declaration. For portable
accessors, use a private backing field such as `@_name` with `name()`
while [field and method collisions](specification.md) remain unsettled.

The server checks the proposed edits against a copy of the current buffers.
It refuses the rename if the project has errors, the new name conflicts
with another declaration or the uses no longer resolve together. Resolve
diagnostics in test files as well as application files before renaming.
For renames and import quick fixes, clients that support versioned edits
receive the open document versions. This lets the editor reject stale edits
when a buffer changes before the user accepts the suggestion.

Use **Go to Implementation** on an interface to find classes that
declare `implements` for that interface. On an interface method or a
call through the interface, the editor shows the corresponding method
in each class. A local import alias still leads to the original contract.

For a configured project, `typerb/discoverTests` lists suites and cases
with their parent identities, file URIs and declaration ranges. Project
and file runs use the ordinary `test --reporter json` command.
In Go mode, `textDocument/codeLens` offers **Run Test** and **Debug Test**
above each case. VS Code passes the file and exact case names to the
compiled test program. Other process modes offer **Run Test File** above
the first suite. Browser projects have no test actions. CLI name patterns
remain [deferred for v0.5](https://github.com/type-rb/type-rb/issues/1112).

With **Editor: Format On Type** enabled for TypeRB, Enter and a leading
`)`, `]` or `}` ask the server for the current line’s indentation. The reply
changes only the leading whitespace and uses the editor’s tab or space
settings. For example, a multiline function declaration indents its
parameters one level further than the function body.

Format Document applies the same formatter as `trbn fmt` to the editor
buffer. An incomplete expression or an already formatted document produces
no edit. Saving a document or changing a watched source on disk refreshes
diagnostics against the open buffers and the updated project sources.

## Source formatting

`trbn fmt [PATH ...]` formats `.trb` files, including test files. Directory
selections skip `.git`, `.trb` and `node_modules`; overlapping selections are
deduplicated. Without paths, the configured source directory is selected,
falling back to the current directory. `--check` reports changed paths on stderr
and exits unsuccessfully without writing. `-w=false` lists changed paths without
writing; `fmt -` formats stdin to stdout. Existing file permissions are preserved.

The formatter and interactive REPL share a TypeRB implementation. It parses
supported declarations and statements before printing lossless token spellings,
preserving comments, quoted text and escapes. It verifies the formatted syntax
and normalized token stream before accepting a result. It does not execute
input, resolve imported modules, or require expressions to type-check.
Unsupported or incomplete input is rejected before that file is written; in the
editor it remains unchanged for normal diagnostics. File indentation uses tabs.
The REPL displays two spaces per level, including a `catch` body and a
continued expression. A trailing `if` on `return`, `break` or `next` needs no
extra `end`. You can continue a parenthesized expression or an index on
the next line and complete a method immediately after the closing delimiter.

Full reference formatting remains incomplete: project-aware import
canonicalization, native-language islands, percent and heredoc literals and
spellings not accepted by the Native parser still need qualification. In
particular, raw multiline quoted strings, exponent/base numeric spellings and
keyword Hash labels
remain explicit rejected cases in the formatter comparison. Reference formatting
success alone is not evidence of Native execution support.

## REPL

No arguments start a REPL when stdin and stdout are terminals. Noninteractive
no-argument invocations print usage; use `trbn repl` to read a piped session.

The REPL uses the ordinary compiler's parser, name resolution and type checker.
A TypeRB-authored evaluator retains bindings and aggregate identities between
submissions. It executes only the new input, so earlier I/O is not replayed.
Functions, records, imports, multiline control flow, scalar values and the
ordinary compiler's supported arrays can be explored interactively.

Successful nullable assignments retain the ordinary checker's flow facts across
inputs. `:type` uses those facts without evaluation; direct assignments display
their declared type and mutable marker, with Nil for a nil assignment. Static
rejection preserves existing facts. Runtime failure or interruption discards
earlier narrowing because completed writes may have changed retained values.
A fresh guard or successful assignment can establish narrowing again.

Explicit replay rebuilds accepted inputs with their recorded checking boundaries;
it does not replay failed inputs or their partial effects. See the
[checked submission decision](decisions/0043-checked-repl-submissions.md).
As in the reference REPL, authored `return` requires a function or method.

Unique project exports are available automatically. Authored named imports
(including aliases), unaliased bare imports and local declarations suppress the
corresponding generated imports. The ordinary resolver still rejects duplicate
authored bindings. A declaration that invalidates earlier session input is
rejected before evaluation and leaves the session usable. Only explicit load or
reload replays earlier effects.

Project/prelude construction is isolated in `compiler/cli/repl/project.trb`.
The filter uses parsed declarations and preserves hidden prelude line counts;
comments and strings do not become imports. Reconstructed bindings and type
labels use visible record aliases, including nested Array/Hash values, while
stored values retain their canonical record identity. Supported standard-package
aliases resolve through the checked import binding in the evaluator.

```text
mut values := [1, 2]
values.push(3)
values
:type values
```

`:type EXPRESSION` checks without evaluating. `:load FILE` adds declarations or
statements and replays the session,
`:reload` reloads the project and replays the session, `:help` shows help, and
`:quit` (`:q` / `:exit`) or Ctrl-D exits. Explicit `:load` and `:reload`
replay earlier side effects; ordinary submissions do not. Ctrl-C cancels input or evaluation.
An interactive terminal provides:

- Live syntax colors for keywords, strings, numbers, comments, types and calls,
  with unfinished strings marked separately. Prompts, type annotations and
  diagnostic severity have distinct roles. `NO_COLOR=1` disables colors;
  `TERM=dumb` uses plain line input without terminal editing sequences.
- A single editable multiline buffer, two-space indentation on Enter, and
  canonical spacing when the complete submission is accepted (for example,
  `s:=123` becomes `s := 123`). Up/Down move between
  buffer lines and then through history at the first/last line. Returning
  to the draft restores the original insertion point.
- Bracketed paste, retained as one submission until Enter. Pasted control
  sequences are not interpreted as editing commands.
- Tab completion of session/project names, record fields and supported methods,
  filtered at type positions. Tab/Shift-Tab cycle ambiguous candidates with a
  type/signature description; Enter accepts a selected candidate before a
  subsequent Enter submits the buffer.
- Ctrl-R searches history in reverse. Press it again for an older match.
  Enter accepts the match for editing. Ctrl-G restores the draft and cursor.
- Left/Right, Home/End, Delete/Backspace, Ctrl-A/E/B/F/P/N, Ctrl-K/U/W to kill
  text, Ctrl-L to clear the screen, Ctrl-Y to yank it, and Ctrl-_ to undo up to 64 edits.
- Left/Right, Backspace and Delete handle an extended grapheme cluster as
  a unit, including combining marks, flags and joined emoji. For example,
  Backspace removes all of `👩‍💻` at once. In the program itself,
  `"👩‍💻".size()` still counts three code points. The viewport follows
  the cursor and accounts for wide characters. The terminal retains incomplete
  UTF-8 characters between reads, including during bracketed paste.
  Resize starts a fresh display region so old terminal reflow cannot corrupt
  cursor placement. Terminal settings are restored before evaluation and exit.

Try entering `name := "Ada"` and pressing Tab after `name.upc`. A single
match expands to `name.upcase()`. Press Enter to evaluate it. With
`names := ["Ada", "Grace"]`, try the same operation inside
`names.map { |name| name.upc`, then finish the block with ` }`. The editor
checks the unfinished input without running it, so requesting completion
after a call such as `items.pop().` does not remove an item.

Tab leaves quoted text alone and offers code inside `#{...}` in a
double-quoted string. A multiline literal stays together as one submission
even when the compiler rejects it. Press Ctrl-C to discard unfinished input.

In an instance method, try Tab after
`@na` to complete the declared field `@name`. You can complete calls
with or without `self.`. Private members are available on `self` and
stay out of the suggestions for other receivers.

To try a standard package, type `Diges` in a fresh prompt and press Tab.
The candidate shows `import trb/std/digest`. Escape, Backspace or Delete
dismisses the selection and keeps the typed prefix. Press Enter once to put
the import in the buffer, then again to submit it. You can also press `.`
while the candidate is selected to keep writing `Digest.` below the import.
For functions that take arguments, `(` continues the call. When writing an
explicit import, try pressing Tab after `import { Date } from trb/std/ti`.
It completes the path in place.

Inside a longer expression such as `year := Date.new(2025, 1, 2).ye`, Tab
can insert `year()` and the missing import together. Ctrl-_ undoes both
edits. Enter submits the edited input. A failed check leaves the earlier
session intact. The `:type` command only completes names already in scope.

Project history is `.trb/repl_history`; standalone
history is `~/.cache/trbn/repl_history_trb`. `TRBN_HISTORY` overrides that file.
History uses the reference REPL's JSON string-array format.

The CLI currently implements part of `trb`. Full command and backend parity,
stable CLI contracts and supported distribution are [project goals](architecture.md#complete-toolchain-goal).
See the [ordinary coverage plan](native-language-coverage.md) for path-specific
tracking; snapshot/recovery capabilities do not establish ordinary CLI support.
The ordinary compiler's language and package restrictions still apply.
Ordinary UTF-8 literals, code-point size/indexing and concatenation work in compiled programs
and the REPL; invalid source encoding is rejected before token decoding.
See [Editing in VS Code](#editing-in-vs-code) for the language server.
Host-language dependency management remains a gap.
The editor supports a subset of readline bindings. Import suggestions cover
portable standard modules and project files. Choose an explicit source for
ambiguous names. Emoji width can vary with the terminal and font.
Completion follows the executable Native subset. Submissions are bounded to
64 KiB, including paste; overflow is rejected without evaluating a prefix.
The evaluator has a 256-call depth bound and retains reachable session values.
It is not a sandbox and is not yet qualified for production use.

## CI artifacts and validation

Run the **Native CLI validation** workflow with `workflow_dispatch`, selecting
the desired revision. The same checkout launcher builds Darwin arm64 and
Linux arm64, verifies fixed points, runs CLI and real-terminal tests, and
uploads `trbn-<platform>` artifacts containing a tarball and checksum. Each
archive includes `trbn`, QBE, build metadata, this guide, and the project
license. The `network` directory contains qualified libuv and llhttp
binaries, dependency notices and a build receipt; `HTTP-NETWORK.md` describes
their runtime configuration. Artifacts are development CI outputs, not supported
releases.

Run the same integration tests locally after building:

```sh
python3 tools/native-cli-test.py bin/trbn
python3 -m venv .trb/repl-tests
.trb/repl-tests/bin/pip install -r tools/repl-test-requirements.txt
.trb/repl-tests/bin/python tools/native-repl-editor-test.py bin/trbn
# Optional: run the shared screen scenarios against the reference REPL too.
.trb/repl-tests/bin/python tools/native-repl-editor-test.py bin/trbn --reference /path/to/trb
```

Compiler implementation stays in `compiler/src`; CLI, terminal integration
and evaluation live in `compiler/cli`. The bootstrap stages a shared import
root without changing those canonical source trees. Typed host declarations
are backed by a compiler-owned POSIX QBE template only at the CLI compiler
entry. This is internal bootstrap machinery, not a public FFI facility.

## Builtin output

Like the reference prelude, `puts` takes one value and writes its text followed
by a newline. Both compiled programs and the REPL accept String, Integer,
Float and Boolean values and arrays of these types, including nested arrays.
An absent value prints as `nil` both on its own and in an array, such as
`[1, nil]`. Both `puts` and `IO.puts` accept arrays with nullable, union or
`Any` elements. Newtypes print like their underlying values, including
inside arrays. An array stored in `Any` uses the same array formatting.
Hashes and records have no portable array display format. If an `Any`
element contains one, output fails with `Any value cannot be printed`
before writing the line.
For example, `IO.puts([1, 2])` prints `[1, 2]`. String elements use
[double-quoted TypeRB literals](specification.md) so they can be read back
without evaluating interpolation. This also applies to nested arrays.
Printing a String directly preserves the original text. Compiled
programs assemble the full line before writing it through the same output
routine as scalar values. In the REPL and compiled programs, `puts` prints
Float elements using the same decimal notation as individual Floats. Arguments are
evaluated once. This builtin output conversion does not invoke user-defined
`to_s` methods or make ordinary String parameters accept other types.

`python3 tools/native-puts-test.py bin/trbn --reference /path/to/trb` compares
compiled and REPL output with the reference compiler. After a normal checkout
build, `python3 tools/native-bootstrap-test.py` checks cache invalidation, core
reuse, failed-build preservation and concurrent callers in an isolated copy.
`tools/build-native.sh --plan` prints the scope a build would take (`cached`,
`cli` or `core`) from the same content keys without building; the test uses it
for edits, additions, removals and nested inputs, and performs two real
rebuilds: a replaced core, and a CLI rebuild shared by concurrent callers.

## Diagnostics

File checking, QBE emission, executable builds and execution report frontend
errors on stderr as `path:line[:column]: error[CODE]: message`, using the actual entry or
imported file. REPL diagnostics use `(trb)` and the cumulative authored line
number of accepted submissions; generated imports, the entry function and
stored bindings do not add visible lines. Failed submissions do not advance
that line count. REPL runtime failures use `error: message` at the invoking
statement, including division by zero.

This follows the pinned reference CLI's location/severity/code presentation.
Operator failures name the operator and operand types, for example
`operator + does not support Integer and String`. For directly authored
operators, the column identifies that operator token, including compact input,
tabs and Unicode identifiers. Interpolation is currently lowered to String
concatenation, so its type errors still describe that generated operation;
generic-template diagnostics may retain only a line origin.
The reference currently points to the start of the expression instead. Other
diagnostics include a column only when an actual token origin is available;
line-only diagnostics do not fabricate one. Structured colored REPL diagnostics emphasize
the severity word and reset before the code and message. Its `TRBN` diagnostic codes and detailed messages
remain distinct where its supported subset and diagnosis differ from the
reference frontend. It reports the first error rather than accumulating the
reference compiler's complete diagnostic set. External tool diagnostics and the internal core
compiler protocol retain their existing contracts.

An uncaught panic in a compiled Native program keeps its first line and
exits with status 2. When the failing operation has a known source location,
the next line identifies the logical TypeRB file and line. For example, a
function in an imported module can report

```text
panic: index is out of bounds
  at helper.trb:2
  index: 5
```

Array, String and Bytes bounds errors include the index. A missing Hash key
can show an Integer or a quoted String. Only printable ASCII strings of at
most 48 bytes without quotes or backslashes are shown. The runtime omits
locations for synthetic sources and failures without a reliable source
operation, including stack overflow. Recovery and test notifications keep
their original messages.

Run `python3 tools/native-diagnostics-test.py bin/trbn --reference /path/to/trb`
to compare file, imported-module and cumulative REPL origins against the pinned
reference executable. The artifact workflow runs the same Native assertions
on both supported checkout platforms.

## String interpolation

Double-quoted Strings evaluate `#{expression}` through the shared Native
frontend in both compiled programs and the REPL. Expressions must return
String; use an explicit supported conversion such as `value.to_s()` for an
Integer. Multiple expressions run once each, from left to right. Grouping
preserves expression precedence and postfix operations on the resulting String.
Nested quoted Strings and nested interpolation support UTF-8 literal text
within the existing expression subset.

Use `\#` to suppress interpolation: `"\#{name}"` produces the literal text
`#{name}`. With two backslashes, `"\\#{name}"` produces one backslash followed
by the value of `name`. Undefined escapes such as `\{` and `\q` are errors,
including in literal segments next to interpolation. Escaped markers retain
literal coloring in the REPL and round-trip unchanged through its history.

The REPL colors interpolation delimiters and embedded expressions separately
from literal text, including while input is incomplete. JSON history retains
interpolation as source text and never interprets it while loading.

`python3 tools/native-interpolation-test.py bin/trbn --reference /path/to/trb`
compares evaluation, side effects and type rejection with the pinned reference.
Empty interpolation markers remain literal as in that reference. Malformed
nonempty expressions and unterminated interpolation receive diagnostics; no
implicit conversion or unchecked evaluation is introduced.

The [key-reader interruption checks](native-cli-interruption.md) document the
nonblocking read boundary, exact flag restoration and deterministic regressions.
