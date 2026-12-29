#!/usr/bin/env python3
"""Exercise TypeScript installation, protocol v2 overlays and v7 publication."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = (ROOT / ".typescript-version").read_text().strip()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False) + "\n")


def install(compiler, cwd, *, fail=False):
    result = subprocess.run([compiler, "install"], cwd=cwd, capture_output=True, text=True,
                            timeout=90, env=dict(os.environ, NO_COLOR="1", TERM="dumb"))
    assert (result.returncode != 0) == fail, result
    return result.stderr


def fixture(root):
    app = root / "client"
    modules = app / "node_modules"
    package = modules / "demo-kit"
    adapter = root / "adapter"
    for directory in (app / "src", package, adapter / "src"):
        directory.mkdir(parents=True)
    toolchain = Path(shutil.which("tsc")).resolve().parents[1]
    assert json.loads((toolchain / "package.json").read_text())["version"] == VERSION
    (modules / "typescript").symlink_to(toolchain, target_is_directory=True)
    for subpath, directory in (("project", app / "src/lib"), ("local", root / "local"),
                               ("package", adapter / "src/lib")):
        directory.mkdir(parents=True)
        (directory / "only_test.trb").write_text(f'import {{ label }} from "demo-kit/{subpath}"\n')
    for directory in ("build", "node_modules", ".trb", ".git"):
        excluded = app / "src" / directory
        excluded.mkdir()
        (excluded / "only_test.trb").write_text('import { ghost } from "demo-kit/excluded"\n')
    (app / "src/invalid.trb").write_text('import { label } from "demo-kit/before"\nBAD := "unfinished')
    (app / "src/escape.trb").write_text('BAD := "bad\\q"\nimport { label } from "demo-kit/after"\n')
    save(package / "package.json", {"name": "demo-kit", "version": "1.0.0", "type": "module",
                                   "exports": {".": "./index.d.ts", "./text": "./text.d.ts"}})
    (package / "index.d.ts").write_text('''
export declare function choose<T>(item: T): T
export declare function read(value: string): "x&y" | "a<b>" | "日本語"
export declare function readAgain(value: string): "x&y" | "a<b>" | "日本語"
export declare function maybe(value?: string): string | null
export declare function skip<T>(item: T): T
''')
    (package / "text.d.ts").write_text('export declare function label(value: string): string\n')
    save(app / "package.json", {"name": "client", "type": "module", "dependencies": {"demo-kit": "1.0.0"}})
    (app / "src/main.trb").write_text('''# import { ghost } from "demo-kit/absent"
import { choose } from "demo-kit"
import { label as text } from "demo-kit/text"
def main()
  puts(text(choose("hello")))
end
''')
    save(adapter / "trbpackage.json",
         {"name": "example/kit", "formatVersion": 1, "version": "1.0.0", "modes": ["typescript"],
          "nativeDependencies": {"typescript": {"demo-kit": "1.0.0"}},
          "declarationAdapters": {"typescript": "types.json"}})
    (adapter / "src/index.trb").write_text("# Declarations only\n")
    string = {"kind": "string", "name": "String"}
    choose = {"kind": "function", "type": string, "parameters": [string], "required": 1}
    props = {"kind": "named", "name": "TitleProps"}
    record = {"kind": "record", "type": props, "unsupportedFields": {"tag": "<a>&日本語"},
              "fields": [{"name": "title", "type": string, "optional": True}]}
    component = {"kind": "component", "type": {"kind": "named", "name": "ReactNode"},
                 "parameters": [props], "required": 1}
    save(adapter / "types.json", {"protocolVersion": 2, "modules": {"demo-kit": {
        "records": {"TitleProps": record},
        "exports": {"choose": choose, "Table": dict(component, members={"Row": component})}}}})
    return app, adapter / "types.json"


def compare(app, compiler, reference):
    index = app / ".trb/native-types.json"
    index.unlink(missing_ok=True)
    install(compiler, app / "src")
    data = index.read_bytes()
    if reference:
        index.unlink()
        install(reference, app / "src")
        assert index.read_bytes() == data, "Native and reference v7 bytes differ"
    return data


def empty(root, compiler, reference):
    app = root / "empty"
    (app / "src").mkdir(parents=True)
    (app / "src/main.trb").write_text("def main()\n  puts(1)\nend\n")
    save(app / "trbconfig.jsonc", {"name": "empty", "mode": "typescript",
                                    "packageManagement": "external", "sourceDir": "src",
                                    "typescript": {"packageManager": "npm"}})
    (app / ".trb").mkdir()
    (app / ".trb/native-types.json").write_text("old")
    install(compiler, app)
    assert json.loads((app / ".trb/native-types.json").read_text()) == {
        "formatVersion": 7, "dependencies": {}, "types": None, "modules": {}}
    compare(app, compiler, reference)


def offline(root, compiler, reference):
    app, catalog = fixture(root)
    index = app / ".trb/native-types.json"
    old = None
    for manager in ("npm", "bun"):
        save(app / "trbconfig.jsonc", {"name": "client", "mode": "typescript", "sourceDir": "src",
             "outDir": "src/build", "localPackages": {"demo/local": "../local"},
             "packageManagement": "external", "typescript": {"packageManager": manager},
             "packages": {"example/kit": {"path": "../adapter"}}})
        data = compare(app, compiler, reference)
        assert data.endswith(b"\n") and (old is None or old == data)
        old = data
        result = json.loads(data)
        assert result["formatVersion"] == 7 and result["typescriptVersion"] == VERSION
        assert result["declarationAdapterChecksums"] == {
            "example/kit#typescript": "sha256:" + hashlib.sha256(catalog.read_bytes()).hexdigest()}
        assert sorted(result["modules"]) == [
            "demo-kit", "demo-kit/after", "demo-kit/before", "demo-kit/local", "demo-kit/package", "demo-kit/project", "demo-kit/text"]
        assert "label" in result["modules"]["demo-kit/text"]["exports"]
        main = result["modules"]["demo-kit"]
        diagnostics = {result["diagnostics"][i - 1]["name"] for i in main["unsupported"]}
        assert "skip" in diagnostics and "choose" not in diagnostics, diagnostics
        exports = main["exports"]
        assert exports["read"] == exports["readAgain"] and "maybe" in exports
        assert exports["Table"]["members"]["Row"]["parameters"] == exports["Table"]["parameters"]
        assert exports["choose"]["parameters"] == [exports["choose"]["type"]]
        assert b"\\u0026" in data and b"\\u003c" in data
        install(compiler, app)
        assert index.read_bytes() == data
        toolchain = app / "node_modules/typescript"
        toolchain.rename(toolchain.with_name("held"))
        assert "TypeScript is not installed" in install(compiler, app, fail=True)
        assert index.read_bytes() == data
        toolchain.mkdir()
        (toolchain / "index.js").write_text('exports.version = "0.0.1"\n')
        error = install(compiler, app, fail=True)
        assert f"requires TypeScript {VERSION}" in error and "found 0.0.1" in error, error
        assert "devDependencies.typescript" in error and "trb install" in error
        assert index.read_bytes() == data
        (toolchain / "index.js").unlink()
        toolchain.rmdir()
        toolchain.with_name("held").rename(toolchain)
    catalog.write_text("invalid")
    install(compiler, app, fail=True)
    assert index.read_bytes() == old
    assert list(index.parent.glob("native-types.json*")) == [index]


def conformance(root, compiler, reference, checkout):
    # Use only committed files from the same reference pin as the indexer.
    revision = (ROOT / "TYPE_RB_REVISION").read_text().strip()
    folder = "examples/adapters/tanstack-query"
    paths = subprocess.check_output(["git", "-C", checkout, "ls-tree", "-rz", "--name-only",
                                     revision, "--", folder]).decode().split("\0")
    for name in filter(None, paths):
        destination = root / name
        destination.parent.mkdir(exist_ok=True, parents=True)
        destination.write_bytes(subprocess.check_output(["git", "-C", checkout, "show", f"{revision}:{name}"]))
    app = root / folder / "conformance"
    data = compare(app, compiler, reference)
    exports = json.loads(data)["modules"]["@tanstack/react-query"]["exports"]
    assert "useQuery" in exports and "QueryClient" in exports
    print(f"Public query adapter: {len(data)} identical bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--checkout", type=Path, help="also install the pinned public adapter conformance app")
    args = parser.parse_args()
    if args.checkout and not args.reference:
        parser.error("--checkout requires --reference")
    with tempfile.TemporaryDirectory(prefix="npm index ") as temporary:
        root = Path(temporary).resolve()
        compiler = args.binary.resolve()
        reference = args.reference.resolve() if args.reference else None
        empty(root, compiler, reference)
        offline(root, compiler, reference)
        if args.checkout:
            conformance(root, compiler, reference, args.checkout.resolve())
    print("TypeScript index installation and publication passed")
