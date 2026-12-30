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
    run(path, "tsc", "--strict", "--noEmit", "--jsx", "react-jsx", "--target", "esnext",
        "--module", "esnext", "--moduleResolution", "bundler", *files)


def render(root, compiler):
    src = program(root)
    run(root, compiler, "build")
    dist = root / "dist"
    app = dist / "trb/entry/application"
    assert (app / "main.ts").read_text() == 'import "./bundle.js";\n'
    assert (app / "bundle.tsx").is_file()
    # Panel reaches JSX through a call. Its own source has no element.
    assert (dist / "panel.tsx").is_file() and not (dist / "panel.ts").exists()
    assert (dist / "shared.ts").is_file() and (dist / "main.tsx").is_file()
    package = json.loads((dist / "package.json").read_text())
    assert package["dependencies"] == {"react": "latest", "react-dom": "latest"}, package
    assert package["devDependencies"] == {"@types/react": "latest", "@types/react-dom": "latest"}
    text = (app / "bundle.tsx").read_text()
    assert "<Card " in text and "className=" in text and "onSubmit=" in text
    assert text.index("import * as React") < text.index("(() => {")
    assert text.index("from \"react-dom/client\"") < text.index("(() => {")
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
    original = bundle.read_bytes()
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
