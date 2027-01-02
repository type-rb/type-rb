# TypeRB for Visual Studio Code

Language support for [TypeRB](https://github.com/type-rb/type-rb).

> TypeRB and this extension are in preview. Language and tooling behavior may
> change before the first stable release.

## Features

The installed compiler determines which language services, execution modes
and debug operations are available. See the [Native editor guide](https://github.com/type-rb/type-rb/blob/main/docs/native-cli.md#editing-in-vs-code)
for the current Native scope.

- Syntax highlighting, indentation and snippets
- **TypeRB: Start REPL** in an integrated terminal
- Project-wide diagnostics and quick fixes
- Checked completion for declarations, instantiated generic and transparent
  alias members, and call arguments
- Auto-imports for unambiguous declaration roots and exact named declarations
- Hover information, signature help and inlay hints for inferred types
- Go to Definition from declarations, uses and complete project-import paths
- Go to Type Definition from checked variables, parameters, fields and call results
- Implementation navigation, references, symbol rename and project-wide symbol search
- Independent language servers for nested projects in monorepo workspaces
- Checked symbol occurrence highlighting within the current document
- Syntax-aware expanding and shrinking selections
- Document outline for types, fields, functions, and methods
- Structural code folding for declarations and expression blocks
- Compiler-aware semantic highlighting
- Deterministic, comment-preserving document formatting
- Run, stop, and restart a project or standalone file's top-level `main()`
  through Visual Studio Code's Run and Debug interface
- Source breakpoints, stepping, stack frames, and variable inspection for
  Go-mode projects and standalone file-root programs
- Test Explorer groups suites by `*_test.trb` file. Project and file runs also work with compilers that support only path selection.
- Test debugging with TypeRB breakpoints and variables for `mode: go`

The extension associates `trbconfig.jsonc` and `trbpackage.jsonc` with JSON
with Comments and `trb.lock` with JSON. The compiler rejects trailing commas
in all three files.

The extension discovers every `trbconfig.jsonc` in the opened workspace and
keeps each project in an independent language-server session. A repository may
therefore contain Go, Ruby, and TypeScript applications with overlapping type
names. Project diagnostics and symbols update when TypeRB files are created,
changed, or deleted outside the active editor.

An open `.trb` file that is not owned by a discovered project receives its own
file-root language-server session. No `trbconfig.jsonc` is created. Explicitly
imported local files participate in diagnostics and editor overlays, unrelated
sibling files are not compiled, and Go is the default target mode.

## Requirements

Use Visual Studio Code 1.130 or newer.

The extension uses an installed compiler. Install the native compiler on
`PATH` and check its version.

```sh
brew install type-rb/tap/trb
trb --version
```

## Getting started

Use the `main` snippet to create an entry point. The editor indents
declarations, conditional branches and collection blocks as you type.
After a collection and its dot, choose the `each` or `map` snippet to insert
a block with a linked parameter name.

Use **Snippets: Insert Snippet** to try `case`, `when`, `while`, `fn` and
`interface`. For example, inside `main`, enter `status := "ok"`, then insert
**Case with fallback**. The selector is linked to its use in the fallback.
After `transform := `, insert **Function literal**. Tab moves through the
parameter and types before selecting the returned expression.

New TypeRB buffers default to tabs, matching the file formatter. VS Code
can still detect indentation in an existing file. To align the current line
as you type, use a compiler with on-type formatting and enable this setting
for TypeRB in your VS Code settings.

```json
{
  "[trb]": {
    "editor.formatOnType": true
  }
}
```

Press Enter after `def greet(` or type a closing `)`, `]` or `}` at the
start of a line. Only leading whitespace on that line changes. The edit
uses the active document’s tab or space settings. **Format Document**
applies the canonical whole-file format.

Open or create a `.trb` file. The extension starts a standalone TypeRB language
server automatically. Standalone editing and Run default to Go. To build
native executables, set `"typerb.standalone.mode": "trb"`. Opening a folder
containing `trbconfig.jsonc` enables project-wide analysis with its own mode.

Select **▶ Run** above a top-level `main()` to run without debugging. Startup,
program output, and exit status appear in the Debug Console. Use Visual Studio
Code's standard Restart and Stop controls, or press `Shift+F5` to stop the
process. **TypeRB: Stop Project** remains available from the Command Palette.

For a Go-mode project or standalone file, install
[Delve](https://github.com/go-delve/delve) and set breakpoints in `.trb` files.
Configured projects start source debugging with `F5` or **Debug TypeRB** in Run
and Debug. A standalone entry additionally provides **Debug** above its
`main()` and **TypeRB: Debug File** in the Command Palette. TypeRB emits Go
debug information that refers directly to the original TypeRB source, so
Visual Studio Code's standard stepping, call stack, variables, watches, and
debug console are available. **Watch** accepts source identifiers such as
`saved_title` and `小計`. For reserved or conflicting names, use the name
shown in **Variables**.

Each application or test debug session gets its own temporary executable.
You can leave the application paused at a breakpoint while debugging a test.
**Restart** above `main()` restarts the application without ending the test.
Stopping a session removes its executable. Use **Run Without Debugging**
for native, Ruby and server-side TypeScript programs.

Use Test Explorer to run a project or a file. Failures link to the original
assertion in the `.trb` source, including after Japanese text or emoji.
When two files contain the same test name, clicking **Run Test** runs the
case in that file. Renaming or deleting a file or folder updates the test tree.
If your server exposes Test Explorer entries without actions above them,
the extension uses those entries to offer the same supported commands.

- In Go projects, use **▶ Run Test** or **Debug Test** above a case. The same
  commands in the Command Palette use the case under the cursor. To run a
  nested `describe` suite, select it in Test Explorer. The Native compiler
  builds the test program and the extension selects the file and exact case
  names when launching it.
- In Native, Ruby and server-side TypeScript projects, the Native compiler
  offers **▶ Run Test File** above the first suite. Browser projects do not
  yet have a test host.

To create a Go project and use its Go-mode REPL, install the Go companion.

```sh
brew install type-rb/tap/trbg
trbg init --mode go --module example.com/hello hello
code hello
```

See [A Tour of TypeRB](https://type-rb.github.io/tour/) for an introduction to
the language.

## Interactive terminal

Run **TypeRB: Start REPL** from the Command Palette. An active project file
selects its project configuration. For a standalone file the command starts
in its directory. Without an active TypeRB editor, choose a context when
more than one is available. Each invocation creates a new session. The
command leaves unsaved edits alone and does not submit the file contents.

Enter `name := "Ada"` and press Enter, then type `name.upc` and press Tab.
Press Enter to evaluate `name.upcase()`. Use `:quit` to exit.

## Configuration

VS Code reads these settings for each workspace folder. In a multi-root
workspace, use the **Folder** tab in Settings or edit that folder’s
`.vscode/settings.json`. Folder values take precedence over workspace and
user settings.

VS Code reloads affected language servers when you change the compiler,
standalone mode or TypeScript runtime, add or remove a workspace folder,
or save, create or remove a project configuration. Your editor buffers
stay open, including unsaved edits. After updating a compiler at the same
path, run **TypeRB: Restart Language Servers** from the Command Palette
to reconnect all projects. Running terminals and debug sessions continue.

For example, to edit a Ruby project with `trb` and start a Ruby-mode REPL
with the Go companion, put the following in that folder’s settings file.
`typerb.standalone.mode` also applies to files outside the project.

```json
{
	"typerb.server.path": "trb",
	"typerb.repl.path": "trbg",
	"typerb.standalone.mode": "ruby"
}
```

- `typerb.server.path` selects the `trb` executable. The default is `trb` from
  `PATH`; relative paths are resolved from the workspace folder.
- `typerb.repl.path` optionally selects a separate executable for the REPL.
  The command uses this first, followed by an explicitly set `typerb.server.path`.
  With neither path set, install `trb` on `PATH` for native mode or `trbg` for
  Go, Ruby and TypeScript modes. A standalone REPL starts with `trb` unless
  you select a different mode in `typerb.standalone.mode` or set a path.
- `typerb.server.config` adds an explicit `trbconfig.jsonc` when automatic
  workspace discovery is not sufficient. Relative paths are resolved from the
  workspace folder.
- `typerb.standalone.mode` selects `trb`, `go`, `ruby`, or `typescript` for files
  outside discovered projects. The default is `go`.
- `typerb.standalone.typescript.runtime` selects `node` or `bun` for a
  standalone TypeScript-mode file. The default is `node`.
- `typerb.debug.go.path` selects the Delve executable for Go source debugging.
  The default is `dlv` from `PATH`.

The selected compiler provides the language server. The available features
depend on its version. To try member completion, enter
`names := ["Ada", "Grace"]` in a function, then type
`names.map { |name| name.upc }` on the next line. Invoke **Trigger Suggest**
just after `upc` and accept `upcase`. Hover over the completed call to see
its return type.

With `editor.inlayHints.enabled` set to `"on"`, the editor shows
`: Array<String>` beside `names` and `: String` beside the block parameter.
Explicit annotations take the place of these hints.

TypeRB enables quick suggestions while identifiers are typed. If an inline
completion provider is configured to hide the suggestion widget whenever
ghost text is available, keep that behavior for other languages while showing
TypeRB completion with a language-specific override:

```json
"[trb]": {
	"editor.inlineSuggest.suppressSuggestions": false
}
```

Run and Debug selects the active TypeRB project automatically. A `launch.json`
configuration may set `config`, `args`, and `env` when explicit control is
needed:

```json
{
	"type": "typerb",
	"request": "launch",
	"name": "Debug API",
	"config": "${workspaceFolder}/apps/api/trbconfig.jsonc",
	"args": ["serve"],
	"env": {
		"PORT": "4000"
	}
}
```

If Visual Studio Code cannot find a Homebrew installation, set
`typerb.server.path` to the result of `command -v trb`.

## Local development

From the repository root, follow the [checkout bootstrap instructions](https://github.com/type-rb/type-rb/blob/main/docs/native-cli.md)
and build the extension.

```sh
./trb --version
npm ci --prefix editors/vscode
npm run build --prefix editors/vscode
npm test --prefix editors/vscode
```

For interactive testing, open `editors/vscode` in VS Code and press F5
with **Launch TypeRB Extension** selected. Open a sample folder in the
Extension Development Host and set `typerb.server.path` to the absolute
path of the checkout's `bin/trbn`. The extension runs from the checkout.

To drive the real language client and terminal in a temporary workspace
with isolated settings, set `VSCODE` to the VS Code application executable.
On macOS this is normally
`/Applications/Visual Studio Code.app/Contents/MacOS/Code`.

```sh
python3 tools/native-lsp-test.py bin/trbn --vscode "$VSCODE" --extension editors/vscode
```

The host test covers standalone and project files, including unsaved edits,
diagnostics, completion, hover, type hints, signature help and formatting. It also runs a
REPL in the integrated terminal. The test uses a separate profile and leaves
your installed extension unchanged.

## Documentation

Read the [TypeRB documentation](https://github.com/type-rb/type-rb/tree/main/docs)
for the language, CLI, packages, and target guides.
