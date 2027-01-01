#!/usr/bin/env python3
"""Exercise TypeScript installation, protocol v2 overlays and v7 publication."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import signal
import statistics
import subprocess
import tempfile
import time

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
    save(adapter / "trbpackage.jsonc",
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


def editor(app, compiler, source, index):
    # Synthetic diagnostics, all unrelated to the requested subpath. Measure
    # the entire check process and didChange through publishDiagnostics.
    server = runpy.run_path(str(ROOT / "tools/native-lsp-test.py"))["server"]
    good = source.read_text()
    local = 'def main()\n  puts("ok")\nend\n'
    data = json.loads(index.read_bytes())
    data["diagnostics"] = [{"name": f"unused{i}", "message": "unsupported generic declaration " + "x" * 30}
                           for i in range(1900)]
    data["modules"]["demo-kit"]["unsupported"] = list(range(1, len(data["diagnostics"]) + 1))
    packed = json.dumps(data, separators=(",", ":")).encode()
    index.write_bytes(packed)
    uri = source.as_uri()
    document = {"uri": uri}

    def elapsed(start):
        return (time.perf_counter_ns() - start) / 1_000_000

    for title, program in (("local", local), ("import", good)):
        source.write_text(program)
        checks, changes = [], []
        for _ in range(7):
            start = time.perf_counter_ns()
            subprocess.run([compiler, "check"], cwd=app, capture_output=True, check=True, timeout=30)
            checks.append(elapsed(start))
        with server([compiler, "lsp", "--config", app / "trbconfig.jsonc"], app) as client:
            client.request("initialize", {"capabilities": {}}, 1)
            client.send("initialized", {})
            start = time.perf_counter_ns()
            client.send("textDocument/didOpen", {"textDocument": dict(
                document, version=1, languageId="trb", text=program)})
            errors = client.diagnostics(uri, 1)
            opened = elapsed(start)
            assert not errors, errors

            def edit(version):
                client.send("textDocument/didChange", {
                    "textDocument": dict(document, version=version),
                    "contentChanges": [{"text": program + f"# edit {version}\n"}]})
                return client.diagnostics(uri, version)

            for version in range(2, 13):
                start = time.perf_counter_ns()
                errors = edit(version)
                changes.append(elapsed(start))
                assert not errors, errors
            changed = packed.replace(b'"label":', b'"other":')
            assert packed != changed and len(changed) == len(packed)
            index.write_bytes(changed)
            errors = edit(13)
            if title == "import":
                assert errors and "does not export label" in errors[0]["message"], errors
            else:
                assert not errors, errors
            index.write_bytes(packed)
            assert not edit(14)
            client.request("shutdown", None, 3)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        print(f"{title}, {len(packed)} bytes: median of 7 checks {statistics.median(checks):.2f} ms, "
              f"open {opened:.2f} ms, median of 11 edits {statistics.median(changes):.2f} ms")


def consumer(root, compiler):
    app, adapter = fixture(root)
    for name in ("escape", "invalid"):
        (app / f"src/{name}.trb").unlink()
    config = {"name": "client", "mode": "typescript", "sourceDir": "src", "outDir": "src/build",
              "packageManagement": "external", "typescript": {"packageManager": "npm"},
              "packages": {"example/kit": {"path": "../adapter"}}}
    save(app / "trbconfig.jsonc", config)
    source = app / "src/main.trb"
    original = source.read_text()
    index = app / ".trb/native-types.json"

    def check(expected="", line=1):
        result = subprocess.run([compiler, "check"], cwd=app, capture_output=True, text=True, timeout=30)
        if expected:
            assert result.returncode == 1 and expected in result.stderr, result
            assert f"main.trb:{line}:" in result.stderr, result
        else:
            assert result.returncode == 0, result

    install(compiler, app)
    check()
    assert not (index.parent / "typescript-declarations.json").exists()
    saved = index.read_bytes()
    index.unlink()
    check("run trb install", 2)
    for invalid in (b"", b"broken", saved.replace(b'"formatVersion":7', b'"formatVersion":6')):
        assert invalid != saved
        index.write_bytes(invalid)
        check(".trb/native-types.json", 2)
    index.write_text("broken")
    source.write_text('def main()\n  puts("demo-kit")\nend\n')
    check()
    source.write_text(original)
    check("run trb install", 2)
    index.write_bytes(saved)
    source.write_text(original.replace("choose", "skip"))
    check("unsupported TypeScript declaration skip", 2)
    source.write_text(original)
    check()

    # An interrupted refresh must not validate a new adapter against an old index.
    adapter.write_bytes(adapter.read_bytes() + b"\n")
    toolchain = app / "node_modules/typescript"
    toolchain.rename(toolchain.with_name("held"))
    assert "TypeScript is not installed" in install(compiler, app, fail=True)
    assert index.read_bytes() == saved
    check("adapters are stale", 2)
    toolchain.with_name("held").rename(toolchain)
    install(compiler, app)
    check()

    # A direct dependency uses the same index without any TypeRB packages.
    del config["packages"]
    config["dependencies"] = {"demo-kit": "1.0.0"}
    save(app / "trbconfig.jsonc", config)
    source.write_text('import { label } from "demo-kit/text"\ndef main()\n  puts(label("ok"))\nend\n')
    check("adapters are stale")
    install(compiler, app)
    check()
    editor(app, compiler, source, index)
    config["dependencies"]["demo-kit"] = "2.0.0"
    save(app / "trbconfig.jsonc", config)
    check("types are stale")


def execution(root, compiler, manager, runtime):
    app = root / manager
    src = app / "src"
    src.mkdir(parents=True)
    modules = app / "node_modules"
    package = modules / "local-text"
    package.mkdir(parents=True)
    (modules / "typescript").symlink_to(Path(shutil.which("tsc")).resolve().parents[1],
                                       target_is_directory=True)
    save(package / "package.json", dict(name="local-text", version="1.0.0", type="module",
                                       main="./index.js", types="./index.d.ts"))
    (package / "index.d.ts").write_text("export function _wrap(x: string): string;\n"
                                         "export function add(x: number): number;\n"
                                         "export function shape(a?: string | null, b?: string): string;\n")
    (package / "index.js").write_text("""
import { writeFileSync } from "node:fs";
export function _wrap(x) {
  if (process.env.TEST_READY) {
    writeFileSync(process.env.TEST_READY, "running");
    setInterval(() => {}, 500);
  }
  return "[" + x + "]";
}
export function add(x) { return x + 0.25; }
export function shape(a, b) { return [arguments.length, String(a), String(b)].join(":"); }
""")
    deps = {"local-text": "1.0.0"}
    save(app / "package.json", dict(name="example", type="commonjs", dependencies=deps))
    save(app / "trbconfig.jsonc", dict(name="example", mode="typescript", sourceDir="src", outDir="build",
                                      dependencies=deps, packageManagement="external",
                                      typescript=dict(packageManager=manager, runtime=runtime)))
    imp = 'import { _wrap as wrap, add, shape } from "local-text"\n'
    production = src / "main.trb"
    test = src / "main_test.trb"
    production.write_text(imp + """def display(): String
  return wrap("blue")
end
def main()
  puts(display())
  puts(add(2.5))
  puts(shape())
  puts(shape(nil))
  puts(shape("a", nil))
  puts(shape("a", "b"))
end
""")
    checks = '''import { describe, test, expect } from trb/std/test
%sdescribe("colors") do
  test("renders a label") do
    expect(%s).to_equal("[blue]")
  end
end
'''
    test.write_text(checks % ('import { display } from main\n', 'display()'))
    install(compiler, app)
    metadata = app / ".trb"

    def invoke(cmd, expected=0):
        result = subprocess.run([compiler, cmd], cwd=src, text=True, capture_output=True, timeout=25)
        assert result.returncode == expected, result
        assert not list(metadata.glob(cmd + "-*")), list(metadata.iterdir())
        return result

    expected = ["[blue]", "2.75", "0:undefined:undefined", "1:null:undefined", "2:a:undefined", "2:a:b"]
    invoke("check")
    invoke("build")
    subprocess.run(["tsc", "--ignoreConfig", "--noEmit", "--allowImportingTsExtensions", "--strict", "--module", "nodenext",
                    "--target", "es2023", "build/trb/entry/application/main.ts"], cwd=app, check=True, timeout=60)
    assert invoke("run").stdout.splitlines() == expected
    invoke("test")
    # Prove the runner observes the imported value even on a failing assertion.
    correct = test.read_text()
    test.write_text(correct.replace("[blue]", "[red]"))
    failed = invoke("test", 1)
    assert "[blue]" in failed.stdout + failed.stderr, failed
    test.write_text(correct)
    for cmd, sig in (("run", signal.SIGINT), ("test", signal.SIGTERM)):
        ready = app / (cmd + ".ready")
        with subprocess.Popen([compiler, cmd], cwd=src, env=dict(os.environ, TEST_READY=str(ready)),
                              text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                for _ in range(500):
                    if ready.exists() or process.poll() is not None:
                        break
                    time.sleep(.02)
                assert ready.exists(), cmd
                assert len(list(metadata.glob(cmd + "-*"))) == 1
                process.send_signal(sig)
                out, err = process.communicate(timeout=10)
                assert process.returncode == 130, (cmd, process.returncode, out, err)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
        assert not list(metadata.glob(cmd + "-*"))
    held = app / "saved"
    metadata.rename(held)
    metadata.symlink_to(held, target_is_directory=True)
    try:
        for cmd in ("run", "test"):
            assert "native-types.json" in invoke(cmd, 1).stderr
    finally:
        metadata.unlink()
        held.rename(metadata)
    production.write_text('def main()\n  puts("local")\nend\n')
    test.write_text(checks % ('import { _wrap } from "local-text"\n', '_wrap("blue")'))
    install(compiler, app)
    invoke("test")
    print(f"{manager}/{runtime} project and test-only npm imports passed")


def query_screen(root, app, compiler, reference):
    fixture = ROOT / "tools/fixtures/query"
    # Keep the upstream managed install intact. Make the new test component
    # a separate, local package and index its public declarations directly.
    kit = app / "node_modules/demo-list"
    kit.mkdir()
    save(kit / "package.json", dict(name="demo-list", version="1.0.0", type="commonjs",
                                    main="./index.js", types="./index.d.ts"))
    for name in ("index.js", "index.d.ts"):
        shutil.copy(fixture / name, kit)
    for name in ("package.json", "trbconfig.jsonc"):
        file = app / name
        config = json.loads(file.read_text())
        config.setdefault("dependencies", {})["demo-list"] = "1.0.0"
        if name == "trbconfig.jsonc":
            config["packageManagement"] = "external"
        save(file, config)
    source = app / "src/app.trb"
    text = source.read_text()
    assert text.count("title: String") == 1
    source.write_text('import { Panel, observe, schedule } from "demo-list"\n' +
                      text[:text.index("def Todos")].replace("title: String", "title: String\n\titems: Array<String>") +
                      (fixture / "todos.trb").read_text() + "\n" + text[text.index("def App"):])
    shutil.copy(fixture / "main.trb", app / "src")
    shutil.copy(fixture / "render.cjs", app)
    dom = root / "dom"
    dom.mkdir()
    for name in ("package.json", "package-lock.json"):
        shutil.copy(ROOT / "tools/fixtures/jsx" / name, dom)
    subprocess.run(["npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=dom, check=True, timeout=120)
    env = dict(os.environ, TEST_DOM=str(dom / "node_modules/jsdom"))
    observations = []
    for tool in filter(None, (reference, compiler)):
        install(tool, app)
        subprocess.run([tool, "check"], cwd=app, check=True, timeout=30)
        subprocess.run([tool, "build"], cwd=app, check=True, stdout=subprocess.DEVNULL, timeout=60)
        subprocess.run(["node_modules/.bin/tsc", "-p", "tsconfig.json"], cwd=app, check=True, timeout=60)
        # Read the options directly from the public module, without a hook
        # or another generated function adapting its callback.
        (app / "options.ts").write_text("""
import { QUERY_CLIENT, todo_options } from "./build/app.tsx";
import { QueryClient } from "@tanstack/react-query";
import assert from "node:assert/strict";
assert.ok(QUERY_CLIENT instanceof QueryClient);
const options = todo_options();
const todo = {id: 1, title: "Sample", items: ["One"]};
globalThis.fetch = async () => new Response(JSON.stringify(todo));
assert.deepEqual(await options.queryFn(), todo);
globalThis.fetch = async () => new Response("{}");
await assert.rejects(options.queryFn(), e => Boolean(e.__trb_message));
""")
        if tool == compiler:
            with (app / "options.ts").open("a") as probe:
                probe.write("""
import { runWithSignal } from "./build/trb/runtime/cancellation.ts";
import { observe_title } from "./build/app.tsx";
const a = new AbortController(), b = new AbortController();
await runWithSignal(a.signal, observe_title, "title: ");
const left = await runWithSignal(a.signal, todo_options);
const right = await runWithSignal(b.signal, todo_options);
assert.notEqual(left.queryFn, right.queryFn);
let started = 0;
globalThis.fetch = async () => { ++started; return new Response(JSON.stringify(todo)); };
const why = new Error('cancel one consumer');
a.abort(why);
await new Promise(resolve => setTimeout(resolve, 0));
// A completed registration still supplies its signal to nested async work.
assert.equal(globalThis.formatLabel("one"), "title: one");
await assert.rejects(globalThis.pending, e => e === why);
assert.equal(started, 0);
await assert.rejects(left.queryFn(), e => e === why);
assert.deepEqual(await right.queryFn(), todo);
assert.deepEqual(await options.queryFn(), todo);
assert.equal(started, 2);
""")
        subprocess.run(["bun", "options.ts"], cwd=app, check=True, timeout=30)
        entry = "build/main.tsx" if tool == reference else "build/trb/entry/application/main.ts"
        subprocess.run(["bun", "build", entry, "--target=node", "--format=cjs", "--packages=external",
                        "--outfile=view.cjs"], cwd=app, check=True, timeout=30)
        data = subprocess.check_output(["node", "render.cjs"], cwd=app, env=env, timeout=30)
        # Keep this run's consumer and bundle out of the next build's inputs.
        (app / "options.ts").unlink()
        (app / "view.cjs").unlink()
        observations.append(json.loads(data))
        print("Reference" if tool == reference else "Native", observations[-1])
        (app / "build").rename(root / f"build-{len(observations)}")
    assert observations[0] == observations[-1], observations
    assert observations[-1]["unchanged"] == 0, observations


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
    for tool in filter(None, (reference, compiler)):
        subprocess.run([tool, "check"], cwd=app, check=True, timeout=30)
    query_screen(root, app, compiler, reference)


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
        consumer(root / "consumer", compiler)
        execution(root, compiler, "npm", "node")
        execution(root, compiler, "bun", "bun")
        if args.checkout:
            conformance(root, compiler, reference, args.checkout.resolve())
    print("TypeScript index installation and publication passed")
