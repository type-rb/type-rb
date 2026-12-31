#!/usr/bin/env python3
"""Exercise npm conversions in a real React tree with a fresh package."""
import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
BOARD = FIXTURES / "npm-boundary"


def save(path, obj):
    path.write_text(json.dumps(obj) + "\n")


def run(root, *args):
    result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, (args, result.stdout, result.stderr)
    return result.stdout


def declarations():
    def named(name):
        return dict(kind="named", name=name)

    def array(item):
        return dict(kind="array", name="Array", arguments=[item])

    def record(identifier, **fields):
        return dict(kind="record", type=named(identifier),
                    fields=[dict(name=field, type=typ) for field, typ in fields.items()])

    def function(result, *args, kind="function"):
        return dict(kind=kind, type=result, parameters=args, required=len(args))

    string = dict(kind="string", name="String")
    strings = array(string)
    card = named("Card")
    cards = array(card)
    callback = dict(kind="function", name="Function", arguments=[dict(kind="void", name="Void")])
    t = named("T")
    return dict(cacheKeys=dict(function(string, array(t)), typeParameters=["T"]),
                echoKey=dict(function(t, t), typeParameters=["T"]),
                Card=record("Card", name=string, tags=strings),
                Options=record("Options", queryKey=strings), options=function(named("Options")),
                Page=record("Page", data=cards), GridProps=record("GridProps", cards=cards),
                Grid=function(named("ReactNode"), named("GridProps"), kind="component"),
                useCards=function(named("Page")), useSelection=function(string, strings, card, callback),
                lookup=function(card), observe=function(string, card), describe=function(string, cards))


def prepare(root):
    for name in ("package.json", "package-lock.json"):
        shutil.copy(FIXTURES / "jsx" / name, root)
    run(root, "npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund")
    modules = root / "node_modules"
    (modules / "typescript").symlink_to(Path(shutil.which("tsc")).resolve().parents[1], target_is_directory=True)
    package = modules / "demo-board"
    package.mkdir()
    save(package / "package.json", dict(name="demo-board", version="1.0.0", type="commonjs",
                                       main="./index.cjs", types="./index.d.ts"))
    for name in ("index.d.ts", "index.cjs"):
        shutil.copy(BOARD / name, package)
    adapter = root / "adapter"
    (adapter / "src").mkdir(parents=True)
    (adapter / "src/index.trb").write_text("# Declarations only\n")
    save(adapter / "trbpackage.jsonc",
         dict(name="example/board", version="1.0.0", formatVersion=1, sourceDir="src", modes=["typescript"],
              nativeDependencies={"typescript": {"demo-board": "1.0.0"}},
              declarationAdapters={"typescript": "declarations.json"}))
    save(adapter / "declarations.json", dict(protocolVersion=2, modules={"demo-board": {"exports": declarations()}}))


def project(root, name):
    app = root / name
    (app / "src").mkdir(parents=True)
    (app / "node_modules").symlink_to(root / "node_modules", target_is_directory=True)
    deps = {"react": "latest", "react-dom": "latest", "demo-board": "1.0.0"}
    save(app / "package.json", dict(name="sample", type="module", dependencies=deps))
    save(app / "trbconfig.jsonc", dict(name="sample", mode="typescript", sourceDir="src", outDir="build",
                                       dependencies=deps, packageManagement="external",
                                       packages={"example/board": {"path": "../adapter"}},
                                       typescript=dict(packageManager="npm", runtime="browser", moduleType="module")))
    shutil.copy(FIXTURES / "query/main.trb", app / "src")
    shutil.copy(BOARD / "app.trb", app / "src")
    shutil.copy(BOARD / "render.cjs", app)
    return app


def build(app, compiler, native):
    for command in ("install", "check", "build"):
        run(app, compiler, command)
    entry = "build/trb/entry/application/main.ts" if native else "build/main.tsx"
    run(app, "tsc", "--ignoreConfig", "--strict", "--jsx", "react-jsx", "--module", "nodenext",
        "--target", "es2024", "--allowImportingTsExtensions", "--noEmit", entry)
    run(app, "bun", "build", entry, "--target=node", "--format=cjs", "--packages=external", "--outfile=view.cjs")


def screen(root, compiler, native):
    app = project(root, "native" if native else "reference")
    shutil.copy(BOARD / "keys.trb", app / "src")
    build(app, compiler, native)
    (app / "inspect.ts").write_text("""
import {query_key} from "./build/keys.ts";
import assert from "node:assert/strict";
assert.deepEqual(query_key(), ["items", 7]);
""")
    run(app, "bun", "inspect.ts")
    result = json.loads(run(app, "node", "render.cjs"))
    print(app.name, result)
    return result


def required_props(root, compiler):
    # A required property stays present even when nil means undefined.
    app = project(root, "formats")
    (app / "src/app.trb").write_text("""import { ReactNode } from trb/platform/typescript/react
import { Formats } from "demo-board"

def App(): ReactNode
    absent: String? := nil
    return <Formats missing={absent} blank={absent} both={absent} />
end
""")
    build(app, compiler, True)
    run(app, "node", "render.cjs", "formats")


def callback_nils(root, compiler):
    app = project(root, "wire")
    (app / "src/app.trb").unlink()
    config = app / "trbconfig.jsonc"
    settings = json.loads(config.read_text())
    settings["typescript"]["runtime"] = "node"
    save(config, settings)
    (app / "src/main.trb").write_text("""import { capture, reader, show } from "demo-board"

def main()
    none := fn(): String?
        return nil
    end
    send := reader()
    puts(show(nil, nil, nil))
    puts(capture(none, none))
    puts(send(nil))
end
""")
    run(app, compiler, "install")
    base = ["undefined/null/null", "null/null", "null"]
    assert run(app, compiler, "run").splitlines() == base
    # The pinned indexer declines callbacks containing undefined. Exercise the
    # wire contract directly without changing that tool or its output format.
    path = app / ".trb/native-types.json"
    index = json.loads(path.read_bytes())
    types = index["types"]
    exports = index["modules"]["demo-board"]["exports"]

    def with_undefined(identifier, slot):
        callback = types[identifier - 1]
        args = callback["args"].copy()
        item = types[args[slot] - 1]
        assert item["nullable"]
        types.append(dict(item, nativeNil="undefined"))
        args[slot] = len(types)
        types.append(dict(callback, args=args))
        return len(types)

    parameters = exports["capture"]["parameters"]
    parameters[0] = with_undefined(parameters[0], -1)
    exports["reader"]["type"] = with_undefined(exports["reader"]["type"], 0)
    save(path, index)
    actual = run(app, compiler, "run").splitlines()
    assert actual == [base[0], "undefined/null", "undefined"], actual


def rejected(root, compiler):
    app = project(root, "unsupported")
    source = app / "src/app.trb"
    source.write_text("""import { HttpClient } from trb/platform/typescript/browser
import { ReactNode } from trb/platform/typescript/react
import trb/std/result
import { Choice } from "demo-board"

CLIENT := HttpClient.new("https://example.test")

def App(): ReactNode
    load := fn(): String
        case CLIENT.request("/status")
        when Result::Ok(reply)
            return reply.status.to_s()
        when Result::Err(error)
            return error.message
        end
    end
    return <Choice make={load} />
end
""")
    catalog = root / "adapter/declarations.json"
    adapter = json.loads(catalog.read_text())
    declarations = adapter["modules"]["demo-board"]["exports"]
    for name in ("Reserved", "String", "Integer", "Hash"):
        declarations[name] = dict(kind="record", type=dict(kind="named", name=name), fields=[
            dict(name="end" if name == "Reserved" else "title", type=dict(kind="string", name="String"))])
    save(catalog, adapter)
    run(app, compiler, "install")
    result = subprocess.run([compiler, "build"], cwd=app, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and "app.trb:17:" in result.stderr, result
    assert "unsupported TypeScript boundary for Choice" in result.stderr, result
    for name in ("Reserved", "String", "Integer", "Hash"):
        source.write_text(f'\nimport {{ {name} }} from "demo-board"\n')
        result = subprocess.run([compiler, "check"], cwd=app, capture_output=True, text=True, timeout=30)
        assert result.returncode == 1 and "app.trb:2:" in result.stderr, result
        assert f"unsupported TypeScript declaration {name} from demo-board" in result.stderr, result

    # These declarations pass the checker, but their concrete arguments or
    # return values cannot safely cross the JavaScript boundary.
    for definitions, call in [
        ("class Local\nend", "cacheKeys<Local>([Local.new()])"),
        ("enum Shape\n    Point(x: Integer)\nend", "cacheKeys<Shape>([Shape::Point(2)])"),
        ("", 'cacheKeys<Hash<Integer, String>>([{1 => "one"}])'),
        ("record Left\n    value: String\nend\nrecord Right\n    value: Integer\nend",
         'echoKey<Left | Right>(Left.new(value: "one"))'),
    ]:
        name = call.split("<")[0]
        prefix = ('import { ReactNode } from trb/platform/typescript/react\n'
                  f'import {{ {name} }} from "demo-board"\n{definitions}\ndef App(): ReactNode\n')
        source.write_text(prefix + f'    _item := {call}\n    return <p />\nend\n')
        run(app, compiler, "check")
        result = subprocess.run([compiler, "build"], cwd=app, capture_output=True, text=True, timeout=30)
        assert result.returncode == 1 and f"app.trb:{len(prefix.splitlines()) + 1}:" in result.stderr, result
        assert f"unsupported TypeScript boundary for {name}" in result.stderr, result

    # Reject unknown bridge metadata even if the callback shape itself is valid.
    source.write_text('\nimport { capture } from "demo-board"\n')
    path = app / ".trb/native-types.json"
    index = json.loads(path.read_bytes())
    capture = index["modules"]["demo-board"]["exports"]["capture"]
    callback = index["types"][capture["parameters"][0] - 1]
    callback["resultBridge"] = dict(kind="unknown", error=capture["type"])
    save(path, index)
    result = subprocess.run([compiler, "check"], cwd=app, capture_output=True, text=True, timeout=30)
    assert result.returncode == 1 and "app.trb:2:" in result.stderr, result
    assert "unsupported TypeScript declaration capture" in result.stderr, result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="npm-boundary-") as path:
        root = Path(path)
        prepare(root)
        native = screen(root, args.compiler.resolve(), True)
        required_props(root, args.compiler.resolve())
        callback_nils(root, args.compiler.resolve())
        if args.reference:
            assert native == screen(root, args.reference.resolve(), False)
        rejected(root, args.compiler.resolve())


if __name__ == "__main__":
    main()
