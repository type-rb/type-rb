# TypeRB for Neovim

The TypeRB repository doubles as a Neovim plugin for projects and standalone
files. It registers `.trb` files and indents declarations, blocks and branches
as you type. Neovim opens `trbconfig.jsonc` and `trbpackage.jsonc` as JSONC
and `trb.lock` as JSON. Its built-in LSP client connects to `trb lsp` for
diagnostics, completion, highlighting, navigation and formatting.

## Requirements

- Neovim 0.12 or newer
- `trb` available on `PATH`

Install TypeRB first if necessary:

```sh
brew install type-rb/tap/trb
trb version
```

## Install

Install this repository as an ordinary Neovim plugin. No `setup()` call or
manual `vim.lsp.enable()` call is required. Load the plugin during startup so
its `.trb` file detection is available.

### Built-in package manager

With Neovim 0.12's built-in `vim.pack`, use the example matching your
configuration file.

For `init.vim`:

```vim
lua vim.pack.add({ { src = 'https://github.com/type-rb/type-rb' } }, { load = true })
```

For `init.lua`:

```lua
vim.pack.add({
	{ src = "https://github.com/type-rb/type-rb" },
}, { load = true })
```

### Other plugin managers

Add `type-rb/type-rb` with an existing plugin manager and load it during
startup. For example, with `lazy.nvim`:

```lua
{
	"type-rb/type-rb",
	lazy = false,
}
```

Filetype-only lazy loading is not recommended because this plugin registers the
`.trb` filetype itself.

## Default behavior

The plugin enables its native `typerb` LSP configuration when it loads and
formats `.trb` buffers before saving by default. No additional configuration
is required.

While you type, the local indent expression handles a multiline parameter
list separately from its function body. A guard such as `return if ready`
keeps the following statement at the same level. Try `gg=G` to reindent
a buffer without starting the server.

To select the Go implementation, set `vim.g.typerb_server_path = "trbg"`
before loading the plugin. To try a local build, use an absolute path to
the executable. The same setting applies to projects and standalone files.
Leave it unset to use `trb` from `PATH`.

Use `:TypeRBRepl` to open a terminal split in the nearest project or the
current file's directory. The command uses the on-disk configuration.
It leaves unsaved edits in your buffer. Set `vim.g.typerb_repl_path` to
choose a separate executable for the terminal. Otherwise the command
uses `vim.g.typerb_server_path` if configured, then `trbg` for Go, Ruby and
TypeScript projects or `trb` for Native projects and standalone files.
Type `name := "Ada"`, press Enter, then type `name.upc` and press Tab.
Use `:quit` in the REPL to finish.

The defaults can be disabled before loading the plugin:

| Behavior | `init.vim` | `init.lua` |
| --- | --- | --- |
| Disable format on save | `let g:typerb_format_on_save = v:false` | `vim.g.typerb_format_on_save = false` |
| Disable automatic LSP startup | `let g:typerb_auto_start = v:false` | `vim.g.typerb_auto_start = false` |

Disable automatic LSP startup only when another configuration should own the
TypeRB language-server lifecycle.

Open any `.trb` file. Below a `trbconfig.jsonc`, Neovim starts one `typerb`
client for the nearest project root and reuses it for other files in that
project. Without a project configuration, it starts an independent
`typerb-standalone` client with the equivalent of `trb lsp FILE.trb`. The
standalone session uses the selected compiler's default mode.

Check activation with:

```vim
:set filetype?
:checkhealth vim.lsp
```

The expected file type is `trb`, and the health report should list either the
`typerb` or `typerb-standalone` client as attached. Neovim's standard LSP
mappings use the capabilities advertised by the selected server. To try
completion, enter `name := "Ada"` inside `def main()`. On the next line type
`name.upc`, then press `<C-x><C-o>` in Insert mode and select `upcase`.
To open the project type of a variable or field, put the cursor on its
name and run `:lua vim.lsp.buf.type_definition()`. For example, on `entry`
in `entry := Entry.new(title: "sample")` this opens the `Entry` declaration.

When completing in the middle of `name.upcxx()`, put the cursor just before
`xx` and accept `upcase` with `<C-y>`. The built-in menu replaces the whole
name and keeps the existing parentheses. Use `<C-e>` to cancel instead.

To show inferred types in the current buffer, run
`:lua vim.lsp.inlay_hint.enable(true, { bufnr = 0 })`.
For `name := "Ada"`, the editor shows `: String` after `name` without
changing your source. Pass `false` to hide the hints again.

Neovim 0.12 turns hints off when the last provider detaches. To enable
them each time TypeRB attaches, including after `:lsp restart`, add this
to `init.lua`.

```lua
vim.api.nvim_create_autocmd("LspAttach", {
	callback = function(event)
		local client = vim.lsp.get_client_by_id(event.data.client_id)
		if client and (client.name == "typerb" or client.name == "typerb-standalone") then
			vim.lsp.inlay_hint.enable(true, { bufnr = event.buf })
		end
	end,
})
```

Format the current buffer manually with:

```vim
:lua vim.lsp.buf.format()
```

Formatting is skipped when no TypeRB language server with formatting support
is attached. If the formatter fails, Neovim reports a warning and continues
the save.

## Update

Update the TypeRB compiler installed by Homebrew with:

```sh
brew update
brew upgrade type-rb/tap/trb
```

For a plugin managed by `vim.pack`, run:

```vim
:lua vim.pack.update({ "type-rb" })
```

Review the proposed plugin update, write the confirmation buffer with
`:write`, and restart Neovim. Use the corresponding update command when the
plugin is owned by another manager.

## Testing a checkout

From the repository root, run the plugin tests and exercise a built server
in standalone and project buffers. The second command checks unsaved
completion edits and local imports, inferred types, shared diagnostics, Tab
in a project REPL and formatting on save.

```sh
nvim --headless -u NONE -i NONE -n -l editors/neovim/test/plugin_test.lua
nvim --headless -u NONE -i NONE -n -l editors/neovim/test/server_test.lua bin/trbn
```

## Scope

The initial plugin intentionally does not include a Vim syntax file, a
Tree-sitter parser, snippets, run or test commands, or debugging. The selected
language server supplies the supported semantic features and formatting.

Each config-free file keeps one standalone client for completion, navigation
and formatting. With a current server, an entry also sees unsaved changes to
the local files it imports under its directory. You can open a new helper
before its first save. Closing it with `:bwipeout!` discards the edits and
restores the caller's view of the file on disk. `:saveas` selects a client
for the new path, including when moving into or out of a project.
Use `:lsp restart` to restart the current entry. Other files in the same
directory keep their own clients.

Standalone imports start at the entry's directory. If `main.trb` imports
`lib/prices.trb`, a path in `prices.trb` such as `./tax.trb` resolves next
to `main.trb`. Opening `prices.trb` as its own entry starts at `lib/`. Use
a project configuration to give all files the same root.

When several entries import the same helper, Neovim shows one set of
diagnostics. Opening the helper gives its own client priority. Files in
projects with a `trbconfig.jsonc` use their separate project client.
