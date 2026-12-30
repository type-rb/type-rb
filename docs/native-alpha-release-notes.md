TypeRB v0.5.0-alpha.7 pairs the Native compiler `trb` with the Go companion `trbg`.

## Language and output changes

Put parentheses around the parameters in every function and method definition. Use `def ready()` for an empty parameter list. A binary operator at the end of a line continues the expression on the next line. Compound conditions narrow nullable values and stable fields, and branches use the expected type.

`puts` prints an absent value as `nil`. JSON encoding sorts object keys by UTF-8 bytes and writes both signed zeros as `0`.

## Build React applications

In TypeScript mode, `trb` checks JSX, emits TSX and supports state, events and typed props. You can import generated modules from TypeScript using their public names. Modules share state and class identity, and calls between them use public exports. Public functions take the declared arguments without a hidden execution parameter.

Use npm declaration indexing and adapters for supported external components, functions and classes. Projects with npm dependencies need TypeScript 7.0.2 for `trb install`, including projects that manage their own dependencies. Browser applications can send requests with Fetch, decode typed JSON, read files and handle text or binary responses. Ambient cancellation and automatic copying of static assets are still open.

## Run workers and work with related rows

Generated Go applications can run SQL Jobs on MySQL 8.4. The queue and ORM can use separate databases. Workers sharing a queue table must use the same lease timeout of at least one second. Store times in UTC when sharing a table with other workers. Direct Native executables still require SQLite for these database operations.

Schema-locked models support drafts, bulk inserts, upserts, joins, existence filters and dependent actions for `destroy`. SQLite association lookups use the referenced column's collation. Bulk writes reject MySQL association keys that may have lost precision.

## Run and diagnose applications

Native Web servers can serve the same address from multiple processes. Native panics report source locations. This release reduces work in string indexing, JSON parsing, Hash snapshots and generation of TypeScript branches.

The Go companion keeps the caller's working directory for `trbg run`, improves nullable field checks and handles nested arrays and JSON output more consistently.

## Install the pair

After the tap update, run `brew install type-rb/tap/trb type-rb/tap/trbg` or upgrade an existing installation with `brew upgrade type-rb/tap/trb type-rb/tap/trbg`. Native archives include QBE and the supporting libraries for Arm64 macOS and Linux. Building executables requires the system C toolchain and, on Linux, `ld.lld`. The [Go companion](https://github.com/type-rb/type-rb-go/releases/tag/v0.5.0-alpha.7) also runs on x86-64 macOS and Linux and remains available for source workflows outside the Native subset.

This prerelease leaves full language, package, tooling and platform qualification open. See the [Native command guide](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.7/docs/native-cli.md) and [transition contract](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.7/docs/native-transition.md).
