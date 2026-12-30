#!/usr/bin/env python3
"""Exercise the explicit React provider with a real React DOM and strict TS."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile

fixture = Path(__file__).resolve().parent / "fixtures/jsx"
config = {"name": "test-jsx", "sourceDir": "src", "outDir": "dist", "mode": "typescript",
          "typescript": {"runtime": "browser", "moduleType": "module", "packageManager": "npm"}}


def run(root, *cmd, error=False):
    result = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=90)
    if (result.returncode == 0) == error or result.returncode < 0:
        raise AssertionError((cmd, result.returncode, result.stdout, result.stderr))
    return result.stdout + result.stderr


def project(path, mode="typescript"):
    path.mkdir(exist_ok=True)
    data = dict(config, mode=mode)
    if mode != "typescript":
        del data["typescript"]
    if mode == "go":
        data["go"] = {"module": "example.org/jsx"}
    if mode == "ruby":
        data["ruby"] = {"version": (fixture.parents[2] / ".ruby-version").read_text().strip()}
    (path / "trbconfig.jsonc").write_text(json.dumps(data))
    src = path / "src"
    src.mkdir(exist_ok=True)
    return src


def program(path):
    src = project(path)
    for source in fixture.glob("*.trb"):
        shutil.copy(source, src)
    return src


def rejected(root, compiler, reference):
    for mode in ("trb", "go", "ruby", "typescript"):
        path = root / mode
        src = project(path, mode)
        file = src / "main.trb"
        file.write_text("def main()\n x := <p />\nend\n")
        text = run(path, compiler, "check", error=True)
        assert "JSX requires an imported JSX provider" in text, (mode, text)
        if mode != "typescript":
            file.write_text('import { mount } from trb/platform/typescript/react\ndef main()\n mount(<p />, "root")\nend\n')
            text = run(path, compiler, "check", error=True)
            assert ("react" in text.lower() or "typescript" in text.lower()), (mode, text)
    for value, line in [(r'"x\q"', 5), (r'{"x\q"}', 5), ('{\n "x\\q"}', 6),
                        ('"x\ny"', 5), (r'{<b id="x\q" />}', 5)]:
        file.write_text('import { ReactNode } from trb/platform/typescript/react\n\n'
                        'def Page(): ReactNode\n return <div>\n'
                        f'  <p title={value} />\n </div>\nend\n')
        text = run(path, compiler, "check", error=True)
        assert f"main.trb:{line}:" in text and "String" in text, (value, text)
    src = program(path)
    good = (src / "main.trb").read_text()
    run(path, compiler, "check")
    for replacement in ('<Card />', '<Card label={123} />', '<Card label="x" other />',
                        '<Card label="x" label="y" />', '<p disabled="false" />',
                        '<p id={123} />', '<p></div>', '<p>', '<p>{1 2}</p>',
                        '<p>{1..2}</p>', '<Counters>unexpected</Counters>'):
        file.write_text(good.replace('<Card label="empty" />', replacement))
        text = run(path, compiler, "check", error=True)
        assert "JSX" in text or "expected" in text or "expression syntax" in text, (replacement, text)
    file.write_text(good)
    choices = src / "choices.trb"
    source = choices.read_text()
    choices.write_text(source.replace('tone="info"', 'tone="invalid"'))
    run(path, compiler, "check", error=True)
    choices.write_text(source)
    counter = src / "counters.trb"
    body = counter.read_text()
    for change in [body.replace("onClick", "onChange"), body.replace("first.value + 1", '"bad"')]:
        counter.write_text(change)
        run(path, compiler, "check", error=True)
    # Hook discipline belongs to React. Preserve even a conditional call at
    # its original position, without imposing a new language restriction.
    counter.write_text(body.replace("return use_state(value)",
                                    "if value == 0\n  return use_state(1)\n end\n return use_state(value)"))
    run(path, compiler, "check")
    counter.write_text(body)
    if not reference:
        # A transitive provider import cannot enable JSX in the importing file.
        file.write_text("import { Card } from card\ndef main()\n x := <Card label=\"x\" />\nend\n")
        assert "JSX requires an imported JSX provider" in run(path, compiler, "check", error=True)


def syntax(root, compiler):
    src = project(root)
    main = src / "main.trb"
    main.write_text('''import { ReactNode } from trb/platform/typescript/react
def App():ReactNode
puts(:<<)
n:=4
v:Array<Integer> :=[n]
return <div><i>A  B {v[0]+1}!</i><b>{n < 9}</b></div>
end
''')
    run(root, compiler, "fmt")
    formatted = main.read_text()
    assert 'return <div>\n\t\t<i>A  B {v[0] + 1}!</i>\n\t\t<b>{n < 9}</b>\n\t</div>' in formatted, formatted
    assert ":<<" in formatted and "Array<Integer>" in formatted
    run(root, compiler, "fmt", "--check")
    run(root, compiler, "check")


def editor(root, compiler):
    protocol = runpy.run_path(str(fixture.parents[1] / "native-lsp-test.py"))
    src = program(root)
    path = (src / "main.trb").resolve()
    doc = {"uri": path.as_uri()}
    text = path.read_text()
    with protocol["server"]([compiler, "lsp", "--config", str(root / "trbconfig.jsonc")], root) as client:
        client.request("initialize", {"capabilities": {}}, 1)
        client.send("initialized", {})
        client.send("textDocument/didOpen", {"textDocument": dict(
            doc, version=1, languageId="trb", text=text)})
        errors = client.diagnostics(doc["uri"], 1)
        assert not errors, errors
        for i, token in enumerate(("<Card ", "</Card>"), start=2):
            pos = text.index(token) + token.index("Card") + 1
            location = client.request("textDocument/definition", {
                "textDocument": doc, "position": protocol["document_point"](text, pos)}, i)
            assert location and location["uri"] == (src / "card.trb").resolve().as_uri(), location
            assert location["range"]["start"] == {"line": 8, "character": 4}, location
        client.request("shutdown", {}, 4)
        client.send("exit", {})


def typecheck(path, files):
    run(path, "tsc", "--strict", "--noEmit", "--allowImportingTsExtensions", "--jsx", "react-jsx", "--target", "esnext",
        "--module", "esnext", "--moduleResolution", "bundler", *files)


def render(root, compiler):
    src = program(root)
    run(root, compiler, "build")
    dist = root / "dist"
    app = dist / "trb/entry/application"
    assert 'from "../../../main.tsx"' in (app / "main.ts").read_text()
    assert not (app / "bundle.tsx").exists()
    # Panel reaches JSX through a call. Its own source has no element.
    assert (dist / "panel.ts").is_file() and not (dist / "panel.tsx").exists()
    assert (dist / "shared.ts").is_file() and (dist / "main.tsx").is_file()
    package = json.loads((dist / "package.json").read_text())
    assert package["dependencies"] == {"react": "latest", "react-dom": "latest"}, package
    assert package["devDependencies"] == {"@types/react": "latest", "@types/react-dom": "latest"}
    text = "\n".join(path.read_text() for path in dist.glob("*.tsx"))
    assert "<Card " in text and "className=" in text and "onSubmit=" in text
    runtime = (dist / "trb/runtime/$program.ts").read_text()
    assert runtime.count('from "react-dom/client"') == 1
    assert 'from "react-dom/client"' not in text
    entry = app / "main.ts"
    (root / "consumer.tsx").write_text('''import { Card, type CardProps } from "./dist/card";
const props: CardProps = {label: "external"};
export const element = <Card {...props}>text</Card>;
''')
    typecheck(root, [root / "consumer.tsx", *dist.rglob("*.ts"), *dist.rglob("*.tsx")])
    run(root, "bun", "build", entry, "--target=node", "--format=cjs", "--external", "react",
        "--external", "react-dom", "--outfile=app.cjs")
    shutil.copy(fixture / "render.cjs", root)
    run(root, "node", "render.cjs")
    (src / "main.trb").write_text("def main()\n puts(1)\nend\n")
    run(root, compiler, "build")
    assert not (app / "bundle.tsx").exists() and not (dist / "main.tsx").exists()
    assert (dist / "main.ts").is_file()


def intrinsic_props(root, compiler):
    src = project(root)
    file = src / "main.trb"
    file.write_text('''import { ReactNode, mount } from trb/platform/typescript/react
record Detail
 label: String?
end
record Box
 tones: Hash<String, Array<Detail>>
end
def Preview(): ReactNode
 items := [Detail.new(label: "left"), Detail.new(label: nil)]
 box := Box.new(tones: {"items" => items})
 return <p data-box={box} />
end
def main()
 mount(<Preview />, "root")
end
''')
    run(root, compiler, "build")
    typecheck(root, [root / "dist/main.tsx"])
    run(root, "bun", "build", "dist/main.tsx", "--target=node", "--format=cjs",
        "--external", "react", "--external", "react-dom", "--outfile=view.cjs")
    run(root, "node", "-e",
        'const node = require("./view.cjs").Preview();'
        'require("node:assert/strict").deepEqual(node.props["data-box"], '
        '{tones: {items: [{label: "left"}, {label: null}]}})')
    for declaration, value in [
        ("enum Format\n Small\n Large\nend", "Format::Small"),
        ("class Custom\nend", "Custom.new()"),
        ("", '{1 => "red"}'),
    ]:
        file.write_text('import { mount } from trb/platform/typescript/react\n'
                        f'{declaration}\ndef main()\n mount(<p data-box={{{value}}} />, "root")\nend\n')
        run(root, compiler, "check")
        error = run(root, compiler, "build", error=True)
        assert "unsupported JSX intrinsic attribute type" in error, error


def unsupported_props(root, compiler):
    src = project(root)
    for field in ("key: String", "value: Array<Integer> | Array<String>"):
        (src / "view.trb").write_text(
            'import { ReactNode } from trb/platform/typescript/react\n'
            f'record Props\n {field}\nend\n'
            'def View(_props: Props): ReactNode\n return <p />\nend\n')
        error = run(root, compiler, "build", error=True)
        assert "unsupported public" in error, error


def incremental(root, compiler):
    src = project(root)
    file = src / "reader.trb"
    file.write_text('def number(): Integer\n return 1\nend\n')
    run(root, compiler, "build")
    ts = root / "dist/reader.ts"
    tsx = ts.with_suffix(".tsx")
    original = ts.read_bytes()

    def checksum(data):
        return "sha256:" + hashlib.sha256(data).hexdigest()

    # Old receipts must still authorize only the exact bytes originally emitted.
    ledger = root / ".trb" / ("typescript-" + checksum(str(ts.parent).encode()) + ".txt")
    receipt = f"{checksum(b'reader.ts')} {checksum(original)}"
    assert receipt in ledger.read_text().splitlines()
    ledger.write_text(f"TypeRB outputs v1\n{receipt}\n")
    file.write_text('import { ReactNode } from trb/platform/typescript/react\ndef View(): ReactNode\n return <p />\nend\n')
    tsx.write_text("// authored")
    run(root, compiler, "build", error=True)
    assert ts.read_bytes() == original and tsx.read_text() == "// authored"
    tsx.unlink()
    ts.write_text("// edited")
    run(root, compiler, "build", error=True)
    assert not tsx.exists() and ts.read_text() == "// edited"
    ts.write_bytes(original)
    run(root, compiler, "build")
    assert tsx.is_file() and not ts.exists()
    file.write_text('def number(): Integer\n return 1\nend\n')
    run(root, compiler, "build")
    assert not tsx.exists() and ts.read_bytes() == original
    # Rebuild an ordinary project after cleaning its metadata, including
    # when upgrading from a compiler that never wrote ownership receipts.
    shutil.rmtree(root / ".trb")
    run(root, compiler, "build")
    assert ts.read_bytes() == original
    shutil.rmtree(root / ".trb")
    ts.write_text("// output from a prior compiler")
    run(root, compiler, "build")
    assert ts.read_bytes() == original
    shutil.rmtree(root / ".trb")
    file.write_text('import { ReactNode } from trb/platform/typescript/react\ndef View(): ReactNode\n return <p />\nend\n')
    message = run(root, compiler, "build", error=True)
    assert str(ts) in message and "Move or remove" in message, message
    assert ts.read_bytes() == original and not tsx.exists()
    ts.unlink()
    run(root, compiler, "build")
    shutil.rmtree(root / ".trb")
    run(root, compiler, "build")
    assert tsx.is_file() and not ts.exists()


def entry_changes(root, compiler):
    src = project(root)
    file = src / "main.trb"
    file.write_text('import { mount } from trb/platform/typescript/react\n'
                    'def main()\n mount(<p />, "root")\nend\n')
    shadow = src / "trb/entry/application/bundle.trb"
    shadow.parent.mkdir(parents=True)
    shadow.write_text('def price(): Integer\n return 1\nend\n')
    bundle = root / "dist/trb/entry/application/bundle.tsx"
    for selection in ([], [str(file)]):
        message = run(root, compiler, "build", *selection, error=True)
        assert "conflicts with the application bundle" in message, message
        assert not bundle.exists() and not bundle.with_suffix(".ts").exists()
    shadow.unlink()
    run(root, compiler, "build")
    # Simulate upgrading a previously owned JSX bundle to the module tree.
    original = b"// previous TypeRB output"
    bundle.write_bytes(original)
    def checksum(data):
        return "sha256:" + hashlib.sha256(data).hexdigest()
    ledger = root / ".trb" / ("typescript-" + checksum(str(root / "dist").encode()) + ".txt")
    with ledger.open("a") as handle:
        handle.write(f"{checksum(b'trb/entry/application/bundle.tsx')} {checksum(original)}\n")
    bundle.write_text("// edited")
    file.write_text('def main()\n puts("done")\nend\n')
    message = run(root, compiler, "build", error=True)
    assert str(bundle) in message and "Move or remove" in message, message
    assert bundle.read_text() == "// edited"
    bundle.write_bytes(original)
    run(root, compiler, "build")
    assert not bundle.exists()


def library(root, compiler):
    src = project(root)
    shutil.copy(fixture / "card.trb", src)
    (src / "passthrough.trb").write_text(
        'import { ReactNode } from trb/platform/typescript/react\n'
        'record TextProps\n content: ReactNode\nend\n'
        'def Plain(props: TextProps): ReactNode\n return props.content\nend\n')
    run(root, compiler, "build")
    assert (root / "dist/passthrough.ts").is_file()
    assert not (root / "dist/trb/entry/application").exists()
    (root / "consumer.tsx").write_text(
        'import { Card, type CardProps } from "./dist/card";\n'
        'const props: CardProps = {label: "library", hint: "tooltip"};\n'
        'export const element = <Card {...props}>content</Card>;\n')
    typecheck(root, [root / "consumer.tsx", root / "dist/passthrough.ts"])
    run(root, "bun", "build", "consumer.tsx", "--target=node", "--format=cjs",
        "--external", "react", "--outfile=consumer.cjs")
    run(root, "node", "-e",
        'const node = require("./consumer.cjs").element;'
        'const html = require("react-dom/server").renderToStaticMarkup(node);'
        'require("node:assert/strict").equal(html, '
        """'<aside class="card" data-hint="tooltip">librarycontent</aside>')""")


def modules(root, compiler, reference=False):
    """A story and a separate host test must share the same module instances."""
    src = project(root)
    (src / "data.trb").write_text("""import trb/std/result
newtype Code = Integer
record Product
 code: Code
 label: String
end
class Counter
 @value: Integer
 def initialize(n: Integer)
  @value = n
 end
 def add(n: Integer): Integer
  @value += n
  return @value
 end
end
mut sequence := 0
def allocate(): Integer
 sequence += 1
 return sequence
end
FIRST := allocate()
def read(product: Product): Result<Product, String>
 return Result<Product, String>::Ok(product)
end
def count(counter: Counter): Integer
 return counter.add(1)
end
def pass(items: Array<Product>): Array<Product>
 return items
end
def first(items: Array<Product>): Product
 return items[0]
end
""")
    (src / "nested").mkdir()
    (src / "nested/widget.trb").write_text("""import { ReactNode } from trb/platform/typescript/react
import { Product, FIRST, allocate } from data
record WidgetProps
 product: Product
 pick: (Product) -> ReactNode
end
def Widget(props: WidgetProps): ReactNode
 return <div>{props.pick(props.product)}</div>
end
def ticket(): Integer
 return FIRST * 10 + allocate()
end
""")
    (src / "main.trb").write_text("""import { Product, allocate, first } from data
import { ticket } from nested/widget
def current(items: Array<Product>): Product
 return first(items)
end
def next_ticket(): Integer
 return ticket() * 10 + allocate()
end
def main()
 puts(next_ticket())
end
""")
    (src / "rates.trb").write_text("""record Quote
 amount: Integer
end
PRICE := 2
def quote(): Quote
 return Quote.new(amount: PRICE)
end
""")
    (src / "checkout.trb").write_text("""import { PRICE, quote } from rates
def total(): Integer
 return PRICE + quote().amount
end
""")
    if not reference:
        (src / "table.trb").write_text("""mut table: Hash<String, Integer> := {"a" => 1}
def put(key: String, value: Integer)
 table[key] = value
end
def get_table(): Hash<String, Integer>
 return table
end
def sum_table(input: Hash<String, Integer>): Integer
 mut n := 0
 input.values().each do |v|
  n += v
 end
 return n
end
""")
    run(root, compiler, "build")
    (root / "Widget.stories.tsx").write_text('''import * as React from "react";
import { Widget, type WidgetProps } from "./dist/nested/widget.tsx";
import type { Product, Code } from "./dist/data.ts";

const code: Code = 7;
export const product: Product = {code, label:"fig"};
export default {component: Widget};
export const Basic = {args: {product, pick: (p:Product) => <b>{p.label}</b>} satisfies WidgetProps};
''')
    (root / "test.tsx").write_text('''import * as React from "react";
import { createRoot } from "react-dom/client";
import { flushSync } from "react-dom";
import story, { Basic, product } from "./Widget.stories.tsx";
import { Counter, FIRST, read, count, pass, first, type Product } from "./dist/data.ts";
import { next_ticket, current } from "./dist/main.ts";
import { ticket } from "./dist/nested/widget.tsx";

function check(condition:boolean) { if (!condition) throw Error("module assertion"); }
const items = [product];
check(FIRST === 1 && next_ticket() === 123 && ticket() === 14);
check(pass(items) === items && current(items) === product);
const next = {...product, label:"pear"};
pass(items)[0] = next;
check(first(items) === next && current(items) === next);
const result = read(product);
check(result.kind === "Ok" && result.value === product);
const counter = new Counter(7);
check(count(counter) === 8 && counter.add(2) === 10);
let renders = 0, effects = 0;
const Cell = React.memo(({entry}:{entry:Product}) => {
  check(entry === product);
  renders++;
  React.useEffect(() => { effects++; }, [entry]);
  return <b>{entry.label}</b>;
});
const pick = (p:Product) => <Cell entry={p} />;
const root = createRoot(document.body);
const Widget = story.component;
for (let i = 0; i < 3; i++) {
  flushSync(() => root.render(<Widget {...Basic.args} pick={pick} />));
}
check(document.body.textContent === "fig");
check(renders === 1 && effects === 1);
root.unmount();
console.log("shared state and identity", renders, effects);
''')
    typecheck(root, [root / "test.tsx"])
    run(root, "bun", "build", "test.tsx", "--target=node", "--format=cjs",
        "--external", "react", "--external", "react-dom", "--outfile=test.cjs")
    output = run(root, "node", "-e", '''
const {window} = new (require('jsdom').JSDOM)('<!doctype html><body></body>');
Object.assign(globalThis, {window, document:window.document});
require('./test.cjs');
window.close();
''')
    assert "shared state and identity 1 1" in output, output
    # A module double supplies only the public exports. In particular, no
    # generated private symbol or initialization helper can be required.
    rates = root / "dist/rates.ts"
    original = rates.read_text()
    try:
        rates.write_text("export const PRICE = 5; export function quote(){return {amount: 37};}\n")
        (root / "double.ts").write_text(
            'import { total } from "./dist/checkout.ts"; console.log(total());\n')
        assert run(root, "bun", "double.ts").strip() == "42"
    finally:
        rates.write_text(original)
    if not reference:
        # A direct generated call must never enter a host wrapper.
        main = (root / "dist/main.ts").read_text()
        assert 'from "./data.ts"' in main and 'from "./nested/widget.tsx"' in main
        assert 'class Row' not in main and "function $host" not in main
        assert "function $host" not in (root / "dist/trb/runtime/$program.ts").read_text()
        (root / "maps.ts").write_text("""import { put, get_table, sum_table } from "./dist/table.ts";
import { Counter, read } from "./dist/data.ts";
import assert from "node:assert/strict";
assert.equal(read.name, "read");
assert.equal(Counter.name, "Counter");
assert.equal(new Counter(7).__trb_value, 7);
put("b", 2);
const table = get_table();
put("c", 3);
assert.equal(table, get_table());
assert.deepEqual([...get_table()], [["a",1],["b",2],["c",3]]);
const input = new Map([["x",1]]);
assert.equal(sum_table(input), 1);
input.set("y",5);
assert.equal(sum_table(input), 6);
put("__proto__", 4);
put("2", 5);
assert.deepEqual([...table.keys()], ["a","b","c","__proto__","2"]);
""")
        run(root, "bun", "maps.ts")



def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--reference", action="store_true")
    parser.add_argument("--modules", type=Path, help="existing test node_modules")
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with tempfile.TemporaryDirectory(prefix="jsx-test-") as temp:
        root = Path(temp).resolve()
        rejected(root, compiler, args.reference)
        syntax(root / "format", compiler)
        if args.reference:
            program(root / "reference")
            run(root / "reference", compiler, "build")
        else:
            if args.modules:
                (root / "node_modules").symlink_to(args.modules.resolve(), target_is_directory=True)
            else:
                for name in ["package.json", "package-lock.json"]:
                    shutil.copy(fixture / name, root)
                run(root, "npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund")
            modules(root / "modules", compiler)
            render(root / "app", compiler)
            library(root / "library", compiler)
            intrinsic_props(root / "intrinsic", compiler)
            unsupported_props(root / "unsupported", compiler)
            incremental(root / "changes", compiler)
            entry_changes(root / "entry-changes", compiler)
            editor(root / "editor", compiler)
    print("PASS JSX provider, syntax, components and " + ("reference generation" if args.reference else "DOM interaction"))


if __name__ == "__main__":
    main()
