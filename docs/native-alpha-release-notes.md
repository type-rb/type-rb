TypeRB v0.5.0-alpha.5 pairs the Native compiler `trb` with the Go companion `trbg`. The Go companion keeps the compiler behavior of v0.5.0-alpha.4.

## Run the report API

The [report tutorial](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.5/docs/tutorials/web-orm-jobs.md) runs with Native executables and generated Go. A POST request creates a SQLite record and enqueues a job. A Native or Go worker processes the job, and a GET request reads the updated record. Generated Go can now serve HTTP requests and run the worker and administration commands. Native and Go also support request logging, scoped SQLite associations and the portable Unicode package.

## Submit jobs from Ruby and Bun

Generated applications and tests can use `perform_later`, `perform_in` and `perform_at` with a SQLite queue. Ruby requires the external `sqlite3` gem, tested with 2.9.5. Bun supplies `bun:sqlite`. TypeScript projects that import Jobs or ORM must select Bun. Use Native or Go mode for the worker. Building the complete report server and running its Web tests in Ruby or Bun still require additional operations.

## Install TypeScript packages

Native resolves package-declared npm dependencies and declaration catalogs. Imported functions with supported scalar signatures are checked and emitted as TypeScript imports. Object and generic declarations, Promise conversion and JSX remain outside this support.

## Installation and scope

MySQL applications still need a Native adapter. This alpha does not establish full v0.5 compatibility.

Native archives include the compiler, QBE and the libraries used to build Native applications on Arm64 macOS and Linux. Native executable builds require the system C toolchain. Go source builds use Go, and Ruby and TypeScript execution use the selected runtime.

Use `brew install type-rb/tap/trb` or `brew upgrade type-rb/tap/trb` after the tap update. The matching `trbg` companion runs alongside it on Arm64 and x86-64 macOS and Linux. [Go companion release](https://github.com/type-rb/type-rb-go/releases/tag/v0.5.0-alpha.5)

See the [Native command guide](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.5/docs/native-cli.md) for the supported source operations and the [v0.5 transition contract](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.5/docs/native-transition.md) for the full release criteria.
