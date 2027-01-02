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

```trb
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

With `name := "Ada"` in scope, try completion on each `name` in
`{name: name}`. The first one spells a literal key. Only the second reads
the variable. In `{name => 1}` the key is an expression and can also
complete. For a Symbol, try `tag := :name.upc` and press Tab in the REPL.
The completed expression returns `"NAME"`.

If you leave `puts(` open and start `result := name.upc` on the next
line, both the editor and the REPL can still suggest `upcase()`.
The completion edits only `upc`. In the editor, the hint for
`result := name.replace_all("a",` shows the second parameter. Fix the
unfinished call before running the code, or press Ctrl+C to discard the
input in the REPL.

VS Code can also suggest words found in the file, including in literal
text. To disable those suggestions for TypeRB in one workspace, add this
to its `settings.json` or merge the setting into an existing `[trb]` block.

```json
{
  "[trb]": {
    "editor.wordBasedSuggestions": "off"
  }
}
```

## Show inferred types

With inlay hints enabled, `name := "Ada"` shows `: String` beside `name`.
In `names.map { |name| name.upcase() }` the block parameter also gets a
hint. The text on disk stays the same. Writing `name: String := "Ada"`
makes the type explicit and removes the hint.

In VS Code, set **Editor › Inlay Hints: Enabled** to **on**. In Neovim,
run `:lua vim.lsp.inlay_hint.enable(true, { bufnr = 0 })` for this buffer.
If an edit changes an imported function's return type, clients that
support refresh can update the caller's hints before you save.

## Navigate to the type of a value

Open this file and put the cursor on `post` in the last line of `main`.
Choose **Go to Type Definition** to open `record Post`. Now put the cursor
on `author`. The same command opens `record User`. **Go to Definition**
on `author` instead opens the field inside `Post`.

```trb
record User
  name: String
end

record Post
  author: User
end

def main()
  post := Post.new(author: User.new(name: "Ada"))
  puts(post.author.name)
end
```

The language server follows imports, including aliases, to project sources.
A built-in type such as `String` has no declaration in this project.
While you type `post.author.na`, you can still jump from `author` to
`record User` if the rest of the expression checks. The diagnostic for
`na` stays visible until you finish the name.

To try this inside a string, replace the last `puts` in the example with
`puts("📚 #{[post].map { |row| row.author.name }[0]}")`. Delete `name`,
leaving the dot after `author`. **Go to Definition** on `row` opens
`|row|`. **Go to Type Definition** on `author` opens `record User`.

If you keep `User` in a separate file, put its import at the top of your
standalone entry. The editor keeps tracking unsaved changes to `User` while
you type a trailing dot or leave a string open in the function.

## Navigate to an implementation

Place the cursor on `Labeler` in the interface below and choose **Go to
Implementation**. The editor opens `Plain`. Try the same command on
`label` to reach the method body.

```trb
interface Labeler
  label(input: String): String
end

class Plain implements Labeler
  def label(input: String): String
    return input
  end
end
```

While you type a member such as `row.te`, you can still inspect `row`
with **Hover**, **Go to Definition** or **Find All References**. The server
can check a copy of the current buffer with one unfinished expression
omitted. For example, in `puts((post.author.na)` you can jump to the
definition of `author` before you finish `name` or close the outer call.
The server can also follow the receiver across line breaks and inside
string interpolation. References in the omitted part are unavailable
until you finish typing.

Completion can also work past an earlier error, including a call that
spans multiple lines. For example, if `unknown(name)` fails after
`name := "Ada"`, you can still complete `nam` in `puts(nam)` or `upc` in
`name.upc` on the next line. A conflicting declaration or assignment can
prevent that suggestion.

Inside a block, the right side of `name := name.upc` still reads the
outer `name`. You can follow that use back to the outer declaration.
In `row := row.text.upc`, you can also follow `text` to its field in
another file when the rest of the expression checks.
To continue the expression on the next line, start with `name := (` and
close the group with `)`. A bare newline after `:=` ends the statement.
If the new name is a duplicate in the same scope, later uses are
ambiguous and are left out of the reference list.

The diagnostic stays visible. Fix the error before you use **Rename Symbol**.
The editor checks renames against the complete project, including unsaved
changes and test files.

## Complete a missing import

In a file without a time import, type `Date.new(2025, 1, 2).ye` inside
`def main()` and choose `year`. The language server supplies both edits
together. After accepting the suggestion, the program can look like this.

```trb
import { Date } from trb/std/time

def main()
  puts(Date.new(2025, 1, 2).year())
end
```

You can also start from a type annotation. Inside `def display(day: Date)`,
completing `day.ye` supplies `year()` and imports `Date`. The same works
for an element of `Array<Date>` and for a local assigned `Date.new(...)`.
Completing an unrelated `String` in that function leaves the imports alone.

When you write the import yourself, try completing `import trb/std/pa`
to `import trb/std/path`, or `import { Date } from trb/std/ti` to
`import { Date } from trb/std/time`. Within the braces, completion offers
the declarations exported by the given module and omits names already
imported. Type `/` in an import path to request the next suggestions in LSP
clients that support automatic triggers. A division operator leaves that
menu closed. You can choose a local alias after `as`.

In a configured project, the Native server also considers public declarations
in other project files, including open buffers with unsaved changes. If two
modules export the same name, import the desired declaration explicitly.
Use **Go to Definition** on the module path to open its source. For
example, choosing `models` in `import { Item } from models` opens
`models/index.trb` when that file defines the module. You can open the
module before using the imported name, even while a later declaration
is incomplete.

If a move leaves both `values.trb` and `values/index.trb` in the project,
the editor hides their conflicting exports until you finish the move.
You can still complete unrelated names while another open file contains
an unfinished declaration. The original diagnostic stays visible.

For an existing alias such as `import { Date as Day } from trb/std/time`,
start with `Day.new`. The editor keeps that spelling and its import.

When a name is already in the file, use **Quick Fix** on the missing name.
For example, either part of `Process::Output` in a parameter type can
offer **Add import for Process**. The edit changes only the import list.
In `alias Birthday = Date`, a missing `Date` can be imported from the
alias definition or from a parameter that the compiler flags as an
unknown `Birthday`. Names inside `#{...}` are also eligible. The same
spelling in the surrounding text is left alone. An unknown nested type
or an ambiguous declaration has no automatic fix.

## Portable syntax highlighting

TypeRB also publishes a canonical TextMate grammar for compatible editors and
documentation tools. It provides immediate lexical highlighting while
compiler-backed integrations provide semantic behavior. See the
[TextMate grammar documentation](../syntaxes/README.md) for metadata,
accuracy, and maintenance details.
