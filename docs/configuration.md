# Project configuration

`trbconfig.jsonc` is the source of truth for the project target, source and
output directories, TypeRB packages, and native target dependencies. It
accepts line and block comments, as does `trbpackage.jsonc`. Neither file
allows trailing commas. The generated `trb.lock` requires strict JSON.
See the [package metadata contract](guides/package-metadata.md) for validation
and checksum rules.

## Example

```jsonc
{
  // One target and package ecosystem for the whole project.
  "name": "my-app",
  "version": "0.1.0",
  "mode": "go",
  "sourceDir": ".",
  "outDir": "build",
  "copyFiles": ["public/**"],
  "packageManagement": "managed",
  "packages": {
    "acme/contracts": "v1.2.3"
  },
  "dependencies": {
    "example.com/acme/library": "v1.2.3"
  },
  "devDependencies": {},
  "go": {
    "module": "example.com/my-app",
    "version": "1.27.5"
  }
}
```

## Create a project

Run `trb init` to create the configuration and the selected mode's manifests.
The Native CLI refuses to overwrite an existing target. Add a `main.trb` at the
project root and run `trb check` from there. Go uses the directory name as
its default module path. TypeScript defaults to Node and npm. Selecting
`--runtime bun` also selects Bun as package manager. For a browser project,
use `--runtime browser`.

For an HTTP application, run `trb init --mode trb --template web api`.
The template sets `sourceDir` to `src` and creates an entry point, a JSON
route and request ID and logging middleware. Run `trb check` in `api`.
The Native CLI can build the server in Native and Go modes. Ruby and server
TypeScript can check the template but still lack the server transport.

Omit the destination to initialize the current directory. These examples
create separate projects.

```sh
trb init --mode trb hello
trb init --mode go --module example.com/my-app my-app
trb init --mode ruby ruby-app
trb init --mode typescript --runtime bun client
```

## Static project files

A Go, Ruby or TypeScript source build copies only files selected by
`copyFiles`. Omit the field or use `[]` to copy nothing.

```jsonc
"copyFiles": ["index.html", "public/**", "src/**/*.css"]
```

Paths start at the project root. The output keeps the relative path,
bytes and permission bits. With `outDir` set to `dist`, the example writes
`index.html` to `dist/index.html` and `src/main.css` to `dist/src/main.css`.

- Use `/` between components. A single `*` matches zero or more characters
  within a component. A complete `**` component matches zero or more levels.
  `src/**/*.css` includes both `src/main.css` and `src/theme/dark.css`.
- Wildcards do not match a leading dot. Write each hidden component
  explicitly. For example, `**` skips `.env`. Adding `.env` copies that file.
- Name regular files or use a pattern such as `public/**` for a directory.
  Absolute paths, empty components, `.`, `..`, negation, character classes
  and brace expansion are unsupported.
- A pattern that matches no eligible files is an error. A file matched
  several times is copied once. A collision with a generated file or its
  parent path is an error, including during a selected build. TypeScript
  reserves both `.ts` and `.tsx` for a module and reserves `package.json`
  when TypeRB manages packages. Use more specific patterns than `**`
  in managed projects. Generated manifests such as the Go module file
  and managed TypeScript package manifest do not require a copy pattern.
- Broad patterns skip symbolic links, TypeRB source files, the current
  output tree, `.trb`, `.git`, `node_modules` and directories starting with
  `trb-run-` or `trb-test-`. Directly selecting these paths fails.

Selecting one source still copies every configured asset. A full build
removes obsolete copies only if their contents and permissions are unchanged.
A selected build leaves obsolete copies in place. `trb build --no-copy`
skips the configured files for one build and follows the same cleanup rules.
The flag takes no value. `--stdout` skips copying, and `--compile` rejects
`--no-copy`.

## Modes

A project declares one mode: `go`, `ruby`, `typescript`, or `trb`. The mode
selects the backend, target toolchain, and package ecosystem. It does not
select a grammar variant or loosen portable type checking. Target-specific
capabilities require an explicit `trb/platform/<mode>/*` import.

The `trb` mode produces machine-code executables with the TypeRB runtime.
Use the Native compiler (`trb`) for this output. The Go companion (`trbg`)
can initialize the configuration but cannot produce a Native executable.
Without a template, `trb init --mode trb` writes only `trbconfig.jsonc`.

Go mode owns `go.mod`, Ruby mode owns `Gemfile` and `.ruby-version`, and
TypeScript mode owns `package.json`. These files are deterministic views of
the native `dependencies` and `devDependencies` in `trbconfig.jsonc`. Edit
native dependencies through the config or the Go companion commands
`trbg add --native` and `trbg remove --native`. For managed TypeScript
projects, run `trb sync` to regenerate `package.json` without installing
packages. Use `trbg sync` for Go and Ruby projects.

`go.version` must be Go 1.27 or later. Generated Go uses native generic
methods introduced in Go 1.27, so projects targeting Go 1.26 are rejected.

## TypeScript toolchain

By default, new managed TypeScript projects use ESM, npm, and TypeScript 7.0.2:

```jsonc
{
  "devDependencies": {
    "typescript": "7.0.2"
  },
  "typescript": {
    "packageManager": "npm",
    "moduleType": "module",
    "runtime": "node"
  }
}
```

The generated manifest fixes the TypeScript compiler version. Browser
applications are the primary TypeScript use case. Runtime-specific APIs use
explicit platform packages.

After native dependencies are installed, `trb install` also indexes supported
`.d.ts` exports into `.trb/native-types.json`. TypeRB source can import those
configured packages directly; ordinary builds and completion use the cached
index and generated TypeScript keeps the original package specifier. Native
declaration indexing uses the TypeScript 7.0.2 asynchronous compiler API.
Install that exact version for both npm and Bun projects. The Native
qualification suite keeps its historical reference compiler pinned and
checks its generated source with the registered TypeScript compiler.

`typescript.runtime` selects `browser`, `bun`, or `node` and defaults to
`node`. `browser` projects compile source for a browser application or bundler
and cannot use `trb run` as a process entrypoint. Bun server projects can
select both runtime and package manager without additional manifest files:

```jsonc
{
  "mode": "typescript",
  "typescript": {
    "runtime": "bun",
    "packageManager": "bun",
    "moduleType": "module"
  }
}
```

When `packageManager` is omitted, Bun runtime projects default to `bun`; other
TypeScript projects default to `npm`. The two settings remain independent, so
an explicitly configured npm installation can still be executed by Bun.

## TypeRB packages

`packages` declares portable TypeRB source packages. A short key defaults to a
GitHub repository, while the lock records its canonical manifest identity:

```jsonc
{
  "packages": {
    "acme/contracts": "v1.2.3",
    "company/auth": {
      "source": "gitlab.com/company/auth",
      "version": "v2.0.0"
    },
    "local/widgets": {
      "path": "../widgets"
    }
  }
}
```

`acme/contracts` resolves from `github.com/acme/contracts` by default and stays
the explicit source import. Full repository paths are also valid keys. Remote
packages accept an exact semantic-version tag, `latest`, or a Git revision.
`latest` is pinned until `trb update` is run. Local paths are development
inputs and are intentionally not content locked.

`trb update PACKAGE...` accepts direct keys from this `packages` map. It
re-resolves each selected package and its transitive graph while preserving the
locked graphs of unselected direct packages. The complete graph is re-resolved
when no package is named.

`trb.lock` records canonical package names, transitive dependencies, Git commit
IDs, and SHA-256 content checksums. Commit it to version control. Resolved
content lives below the ignored `.trb/packages` directory. Builds and the REPL
never contact a package source; run `trb install` after changing `packages`.
See the [package guide](guides/packages.md).

## Lint configuration

The optional `lint` section selects the small built-in ruleset and overrides
individual rule levels:

```jsonc
{
  "lint": {
    "preset": "recommended",
    "rules": {
      "trb/prefer-conditional-transfer": "warning",
      "trb/omit-terminal-void-return": "warning"
    }
  }
}
```

`preset` is `recommended` by default. Set it to `none` to start with every
built-in rule disabled, then enable selected rules explicitly. A rule level is
`off`, `warning`, or `error`. Unknown rule IDs and invalid levels are
configuration errors rather than silently ignored options.

Built-in lint behavior ships with the `trb` binary and uses the TypeRB release
version; there is no separate linter version. Machine-readable lint output has
its own numeric diagnostic schema version so report consumers can negotiate
shape independently from rule behavior. See the [linting guide](guides/linting.md).

## Native package management

The default `"packageManagement": "managed"` lets TypeRB generate and use the
target manifest from `dependencies` and `devDependencies`.

When TypeRB is embedded in an application that already owns its manifest, set:

```jsonc
{
  "packageManagement": "external"
}
```

`trb build` then generates source without reading or modifying the host
manifest. Native `sync`, add, remove, and install operations are disabled in
this mode. TypeRB source packages remain available because their lock and
source cache are independent of the target package manager.

## Database schema workflow

The optional `db` section configures mode-independent schema commands:

```jsonc
{
  "db": {
    "adapter": "sqlite",
    "database": "db/development.sqlite3",
    "schema": "db/schema.sql",
    "lock": "db/schema.lock.json",
    "sqldef": {
      "command": "sqlite3def",
      "version": "3.11.19"
    }
  }
}
```

`database` may instead be `{ "environment": "DATABASE_URL" }`. Adapter
defaults select `sqlite3def`, `psqldef`, or `mysqldef` and the sqldef version
supported by the current TypeRB release. `sqldef.arguments` adds project-owned
command options. See the [database schema guide](guides/database.md).

## Job adapter composition

Projects using `trb/jobs` select an adapter through one typed composition
module:

```jsonc
{
  "jobs": {
    "configuration": "config/jobs"
  }
}
```

The module returns the portable `JobAdapter` contract. The official SQL
adapter keeps database and worker choices outside application Job definitions:

```trb
import { JobAdapter } from trb/jobs
import { SQLAdapter, SQLDialect } from trb/jobs/sql
import { Duration } from trb/std/time

JOBS_ADAPTER: JobAdapter := SQLAdapter.new(
	dialect: SQLDialect::PostgreSQL,
	source: "postgres://localhost/jobs",
	source_environment: "JOBS_DATABASE_URL",
	poll_interval: Duration.seconds(1),
)
```

`configuration` is relative to `sourceDir`; a trailing `.trb` is optional.
Normal Job modules import only `trb/jobs`. Importing `trb/jobs/sql` in the
composition module also selects the target-native database dependency. The
initial compiler integration accepts one explicitly typed `JOBS_ADAPTER`
constant initialized directly with `SQLAdapter.new(...)`; duration and scalar
options are compile-time values. The configuration module initializes this
application-scoped adapter once, and all generated enqueue wrappers reuse the
same instance. It is not a factory evaluated for each enqueue.
This keeps native dependency and generated SQL selection deterministic while
the external adapter protocol is still under development.

Derived Job enqueue methods call the configured `JobAdapter` through its
portable `enqueue` and `enqueue_at` methods. Portable generated TypeRB owns
payload serialization and relative scheduling validation; the adapter owns ID
generation, persistence, and native error mapping. Worker lifecycle remains a
separate bundled integration in this alpha contract.

## Project entrypoint

A runnable project defines exactly one top-level `def main()`. `main` is a
language convention rather than a configurable entrypoint, so the config has no
entrypoint field. A library project may omit `main`.

The generated Go tree groups source modules by compilation unit, independently
of their source directories, with a separate program entry. Modules in nested
directories may import declarations from the module containing `main`, provided
source imports may form cycles within a compilation unit; dependencies between
units remain acyclic. Generated Go package names and paths
are compiler-owned and have no `rootPackage` setting.

All production files are checked. Startup initializes only the entry's import
closure and explicitly discovered integration roots, in the order specified by
[Program Entry](specification.md#38-program-entry). Ruby and TypeScript builds
write their startup driver to `trb/entry/application/main.rb` or
`trb/entry/application/main.ts` under `outDir`. Browser applications load that
driver as their module entry; source-module output contains declarations.

## Local packages

Map a portable source-only directory into the project import graph with
`localPackages`:

```jsonc
{
  "localPackages": {
    "acme/contracts": "../../packages/contracts/src"
  }
}
```

An `index.trb` file is the package entry module. Projects in different modes can
import the same package without copying its source. New reusable packages
should instead contain `trbpackage.jsonc` and use a `packages` path requirement,
which exercises the same manifest and dependency graph as a remote package.

## Ruby toolchain and loader

Ruby projects default to the current supported Ruby release and can select how
generated imports are loaded:

```jsonc
{
  "ruby": {
    "version": "4.1.0",
    "loader": "zeitwerk"
  }
}
```

For a managed Ruby project, `trbg sync` writes the configured version to both
`Gemfile` and `.ruby-version`. Bundler itself uses the version included with
that Ruby release.

The `require_relative` loader emits explicit relative requires. The `zeitwerk`
loader keeps project imports as compile-time dependencies without emitting
Ruby `require` calls.
