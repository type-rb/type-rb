TypeRB v0.5.0-alpha.3 brings source projects to the Native `trb` command.

- Build Go executables and importable Go packages. Generated applications support typed records and collections, `Float`, callbacks, and `Any` arguments. Go projects can run their TypeRB tests and use Delve to inspect variables at authored TypeRB lines.
- Build Ruby and TypeScript applications and libraries. Ruby, Node and Bun can run supported project tests. The browser target produces TypeScript source.
- The public report tutorial exercises Web routes, SQLite ORM transactions and a queued job. Its generated Go request tests create and read a report. A Native worker processes the queued job. The generated Go listening server and worker entry are still under development.

Native archives include the compiler, QBE and the libraries used to build Native applications on Arm64 macOS and Linux. Native executable builds require the system C toolchain. Go source builds use Go, and Ruby and TypeScript execution use the selected runtime.

Use `brew install type-rb/tap/trb` or `brew upgrade type-rb/tap/trb` after the tap update. The matching `trbg` companion runs alongside it on Arm64 and x86-64 macOS and Linux. [Go companion release](https://github.com/type-rb/type-rb-go/releases/tag/v0.5.0-alpha.3)

See the [Native command guide](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.3/docs/native-cli.md) for the supported source operations and the [v0.5 transition contract](https://github.com/type-rb/type-rb/blob/v0.5.0-alpha.3/docs/native-transition.md) for the full release criteria.
