TypeRB v0.5.0-alpha.4 includes updates to the Native compiler and the Go companion.

- Native reduces allocations when decoding scalar values inside JSON containers. Numbers that require conversion retain their existing errors and JSON pointers.
- Native optimizes integer multiplication by small constants and remainder by positive literal divisors. Overflow and zero-divisor checks retain their existing behavior.
- The Go companion preserves the receiver when a TypeScript test inspects a method result. Tests running on Node and Bun can read instance fields and display the fields of the returned record in assertion diagnostics.

The report tutorial covers Go request dispatch, SQLite persistence and job submission to a Native worker. Generated Go listening servers and worker entry points remain under development.

Native archives include the compiler, QBE and the libraries used to build Native applications on Arm64 macOS and Linux. Native executable builds require the system C toolchain. Go source builds use Go, and Ruby and TypeScript execution use the selected runtime.

Use `brew install type-rb/tap/trb` or `brew upgrade type-rb/tap/trb` after the tap update. The matching `trbg` companion runs alongside it on Arm64 and x86-64 macOS and Linux. [Go companion release](https://github.com/type-rb/type-rb-go/releases/tag/v0.5.0-alpha.4)

See the [Native command guide](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.4/docs/native-cli.md) for the supported source operations and the [v0.5 transition contract](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.4/docs/native-transition.md) for the full release criteria.
