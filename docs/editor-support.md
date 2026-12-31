# Editor Support

TypeRB keeps editor integrations thin by sharing the compiler's language
services through `trb lsp`. Install TypeRB and make `trb` available on `PATH`
before configuring an editor.

| Editor | Integration | Setup and scope |
| --- | --- | --- |
| Visual Studio Code | Official extension with language services, run and debug support, and test integration | [Visual Studio Code guide](../editors/vscode/README.md) |
| Neovim | Official plugin using Neovim's native LSP client, with format on save by default | [Neovim guide](../editors/neovim/README.md) |
| JetBrains IDEs | Canonical TextMate grammar combined with LSP4IJ | [JetBrains guide](../editors/jetbrains/README.md) |
| GitHub | Chrome extension for files, pull request diffs, and Markdown code blocks | [Install from the Chrome Web Store](https://chromewebstore.google.com/detail/typerb-syntax-highlightin/icogpeecnhfgfdbdjihfhmngpengkcni) |

The editor-specific guides are the authoritative source for installation,
configuration, supported features, limitations, and updates.

## Try completion

In a terminal, start `trb repl`. In the VS Code extension built from this
checkout, use **TypeRB: Start REPL**. Type `name := "Ada"` and press Enter.
Then type `name.upc` and press Tab. Press Enter to evaluate `name.upcase()`
and get `"ADA"`. Type `:quit` to exit.

Try the same expression in a `.trb` file. Place the cursor immediately after
`upc` below, then invoke completion in your editor.

```ruby
def main()
  names := ["Ada", "Grace"]
  puts(names.map { |name| name.upc }.join(", "))
end
```

Choosing `upcase` completes the call inside the block. The finished program
prints `ADA, GRACE`. See the [Native editor guide](native-cli.md#editing-in-vs-code)
for server capabilities and the [REPL guide](native-cli.md#repl) for terminal
editing. Use the Go implementation's `trbg repl` for projects configured
for Go, Ruby or TypeScript.

## Portable syntax highlighting

TypeRB also publishes a canonical TextMate grammar for compatible editors and
documentation tools. It provides immediate lexical highlighting while
compiler-backed integrations provide semantic behavior. See the
[TextMate grammar documentation](../syntaxes/README.md) for metadata,
accuracy, and maintenance details.
