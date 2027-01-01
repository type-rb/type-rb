#!/usr/bin/env python3
"""Exercise managed npm resolution through a transitive local TypeRB package."""
import argparse
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile


def save(path, value):
    path.write_text(json.dumps(value) + "\n")


def sync_projects(root, compiler, native):
    config = {"name": "sample", "mode": "typescript", "sourceDir": "src", "outDir": "src/dist"}
    root.mkdir()
    path = root / "trbconfig.jsonc"
    manifest = root / "package.json"
    results = []

    def sync(*args, cwd=root, error=False):
        before = manifest.read_bytes() if manifest.exists() else None
        result = subprocess.run([compiler, "sync", *args], cwd=cwd, text=True, capture_output=True,
                                env=dict(os.environ, PATH=""), timeout=30)
        if error:
            assert result.returncode and result.stderr, result
            assert (manifest.read_bytes() if manifest.exists() else None) == before
            return
        assert result.returncode == 0 and result.stdout == str(manifest) + "\n", result
        assert not result.stderr, result
        results.append(manifest.read_bytes())
        return json.loads(results[-1])

    save(path, config)
    sync("--config", path, cwd=root.parent)
    (root / "src/dist").mkdir(parents=True)
    (root / "src/dist/ignored.trb").write_text("import trb/orm\n")
    source = root / "src/main.trb"
    source.write_text('# import trb/orm\ndef main()\n  puts("import trb/jobs/sql")\nend\n')
    test = root / "src/main_test.trb"
    test.write_text("import trb/std/process\n")
    node = sync(cwd=source.parent)
    assert node.get("dependencies") == {"koffi": "3.3.7"} and not node.get("devDependencies"), node
    assert sync("--config=trbconfig.jsonc") == node
    assert results[-1] == results[-2]
    if native:
        subprocess.run([compiler, "check"], cwd=root, check=True, timeout=30)
        assert manifest.read_bytes() == results[-1]
    save(path, dict(config, dependencies={"koffi": "1"}))
    sync(error=True)
    test.unlink()

    library = root / "lib"
    library.mkdir()
    (library / "view.trb").write_text("import trb/platform/typescript/react\n")
    save(path, dict(config, localPackages={"ui": "lib"}, typescript={"runtime": "browser"}))
    browser = sync()
    assert browser["dependencies"] == {"react": "latest", "react-dom": "latest"}, browser
    assert browser["devDependencies"] == {"@types/react": "latest", "@types/react-dom": "latest"}
    bun = dict(config, typescript={"runtime": "bun"})
    save(path, bun)
    source.write_text("import trb/orm\nimport trb/web/auth/bearer\n")
    data = sync()
    assert data["dependencies"] == {"tr46": "6.0.0", "punycode": "2.3.1"}, data
    assert data["devDependencies"] == {"@types/bun": "latest", "@types/tr46": "5.0.1"}, data
    source.write_text('import { JobAdapter } from trb/jobs\n'
                      'import { SQLAdapter, SQLDialect } from trb/jobs/sql\n'
                      'JOBS_ADAPTER: JobAdapter := SQLAdapter.new(dialect: SQLDialect::SQLite, '
                      'source_environment: "JOBS_DATABASE_URL")\n')
    sync(error=True)
    save(path, dict(bun, jobs={"configuration": "main"}))
    assert sync()["devDependencies"] == {"@types/bun": "latest"}
    source.write_text("")
    save(path, dict(config, packageManagement="external"))
    sync(error=True)
    save(path, dict(config, packages={"local/words": {"path": "lib"}}))
    sync(error=True)
    if native:
        for mode in ("go", "ruby", "trb"):
            save(path, dict(config, mode=mode))
            sync(error=True)
        save(path, config)
        for args in (("--frozen",), ("--offline",), ("extra",)):
            sync(*args, error=True)
        target = root / "original.json"
        manifest.rename(target)
        manifest.symlink_to(target)
        sync(error=True)
        assert manifest.is_symlink()
    for name in (".trb", "node_modules", "trb.lock", "package-lock.json", "bun.lock"):
        assert not (root / name).exists(), name
    return results


def install_toolchain(root):
    # Keep the offline package graphs unchanged. Resolve the same TypeScript
    # as the host tsc in a parent directory, outside the managed npm project.
    directory = root / "node_modules"
    directory.mkdir(parents=True)
    typescript = Path(shutil.which("tsc")).resolve().parents[1]
    (directory / "typescript").symlink_to(typescript, target_is_directory=True)


def exercise(root, compiler, compare_reference, native=True):
    install_toolchain(root)
    synced = sync_projects(root / "sync", compiler, native)
    app = root / "app"
    words = root / "words"
    numbers = words / "numbers"
    for directory in (app, words, numbers):
        (directory / "src").mkdir(parents=True)
    (numbers / "src/index.trb").write_text("def value(): Integer\n  return 42\nend\n")
    (words / "src/index.trb").write_text(
        "import { value } from local/numbers\n\ndef score(): Integer\n  return value()\nend\n")
    (app / "src/main.trb").write_text(
        "import { score } from local/words\n\ndef main()\n  puts(score())\nend\n")

    # Real, local npm packages let the normal test run entirely offline.
    def npm_package(name):
        directory = root / name.split("/")[-1]
        directory.mkdir()
        save(directory / "package.json", {"name": name, "version": "1.0.0",
                                         "main": "index.js", "types": "index.d.ts"})
        (directory / "index.js").write_text("exports.answer = 42\n")
        (directory / "index.d.ts").write_text("export declare const answer: number;\n")
        return "file:../" + directory.name

    direct = npm_package("acme-direct")
    nested = npm_package("acme-nested")
    types = npm_package("@types/acme-example")
    development = {"acme-direct": direct}
    config = {"name": "package-example", "version": "1.0.0", "mode": "typescript",
              "sourceDir": "src", "outDir": "dist", "devDependencies": development,
              "typescript": {"runtime": "node", "packageManager": "npm",
                             "scripts": {"example": "node --version"}},
              "packages": {"local/words": {"path": "../words"}}}
    parent = {"formatVersion": 1, "name": "example/words", "version": "1.0.0",
              "modes": ["typescript"], "packages": {"local/numbers": {"path": "numbers"}},
              "nativeDependencies": {"typescript": {"acme-direct": direct}, "ruby": {"other": ">= 1, < 2"}}}
    child = {"formatVersion": 1, "name": "example/numbers", "version": "1.0.0",
             "modes": ["typescript"],
             "nativeDependencies": {"typescript": {"acme-direct": direct, "@types/acme-example": types,
                                                    "acme-nested": nested}}}
    save(app / "trbconfig.jsonc", config)
    save(words / "trbpackage.jsonc", parent)
    save(numbers / "trbpackage.jsonc", child)
    env = dict(os.environ, NO_COLOR="1", TERM="dumb", npm_config_fund="false",
               npm_config_audit="false", npm_config_offline=str(not compare_reference).lower())

    def run(*args, error=False, cwd=app):
        result = subprocess.run([compiler, *args], cwd=cwd, env=env, capture_output=True,
                                text=True, timeout=90)
        assert (result.returncode != 0) == error, (args, result)
        return result

    run("install", cwd=app / "src")
    lock = app / "trb.lock"
    saved = lock.read_bytes()
    manifest = json.loads((app / "package.json").read_text())
    assert manifest["scripts"] == config["typescript"]["scripts"], manifest
    assert manifest["dependencies"] == {"acme-nested": nested}, manifest
    assert manifest["devDependencies"] == dict(development, **{"@types/acme-example": types}), manifest
    for name in ("acme-direct", "acme-nested", "@types/acme-example"):
        assert (app / "node_modules" / name / "package.json").is_file(), name
    (app / "package.json").unlink()
    run("sync", cwd=app / "src")
    assert json.loads((app / "package.json").read_text()) == manifest
    assert lock.read_bytes() == saved
    run("install", "--frozen", "--offline")
    assert lock.read_bytes() == saved
    run("check")
    run("build")
    generated = json.loads((app / "dist/package.json").read_text())
    assert generated["dependencies"] == manifest["dependencies"]
    assert generated["devDependencies"] == manifest["devDependencies"]
    for module in ("example/words", "example/numbers"):
        assert (app / "dist" / module / "index.ts").is_file(), module
    entry = app / "dist/trb/entry/application/main.ts"
    assert subprocess.check_output(["node", entry], cwd=app, text=True) == "42\n"

    altered = dict(child, nativeDependencies={"typescript": {"acme-direct": "2"}})
    save(numbers / "trbpackage.jsonc", altered)
    before = (app / "package.json").read_bytes()
    run("sync", error=True)
    assert (app / "package.json").read_bytes() == before and lock.read_bytes() == saved
    stale = run("install", "--frozen", error=True)
    assert "manifest changed" in stale.stderr, stale
    assert lock.read_bytes() == saved
    conflict = run("install", error=True)
    assert "conflicting versions of acme-direct" in conflict.stderr, conflict
    save(numbers / "trbpackage.jsonc", child)
    save(app / "trbconfig.jsonc", dict(config, devDependencies={"acme-direct": "2"}))
    conflict = run("install", error=True)
    assert "dependency acme-direct is configured as 2" in conflict.stderr, conflict
    save(app / "trbconfig.jsonc", config)
    for invalid in ([], {"typescript": []}, {"javascript": {}}, {"typescript": {"acme": 1}},
                    {"typescript": {"": "1"}}, {"typescript": {"acme": " "}},
                    {"typescript": {"acme": "\u3000\u00a0"}}):
        save(words / "trbpackage.jsonc", dict(parent, nativeDependencies=invalid))
        run("install", error=True)
    save(words / "trbpackage.jsonc", parent)
    save(app / "trbconfig.jsonc", dict(config, packageManagement="external"))
    host_manifest = app / "package.json"
    host_text = host_manifest.read_text().replace('"private": true', '"private": false')
    host_manifest.write_text(host_text)
    run("install", "--frozen")
    assert host_manifest.read_text() == host_text
    save(app / "trbconfig.jsonc", dict(config, packageManagement="external",
                                       dependencies={"acme-nested": "2"}))
    conflict = run("install", "--frozen", error=True)
    assert "acme-nested" in conflict.stderr and host_manifest.read_text() == host_text

    # Removing the final requirements refreshes both managed manifests.
    save(app / "trbconfig.jsonc", dict(config, devDependencies={}))
    save(words / "trbpackage.jsonc", dict(parent, nativeDependencies={}))
    save(numbers / "trbpackage.jsonc", {k: v for k, v in child.items() if k != "nativeDependencies"})
    run("install")
    run("build")
    for path in (app / "package.json", app / "dist/package.json"):
        assert not json.loads(path.read_text()).get("dependencies")
        assert not json.loads(path.read_text()).get("devDependencies")
    if not compare_reference:
        # Selecting the Bun runtime also selects Bun as the default manager.
        bun = dict(config, typescript={"runtime": "bun"}, dependencies={"acme-nested": nested},
                   devDependencies={})
        save(app / "trbconfig.jsonc", bun)
        run("install", cwd=app / "src")
        assert (app / "bun.lock").is_file()
        assert json.loads((app / "package.json").read_text())["packageManager"] == "bun"
    return json.loads(saved), manifest, generated, synced



def adapter_reports(root, compiler):
    """Check the public protocol before installing or running package code."""
    package = root / 'adapter "example"'
    (package / "src").mkdir(parents=True)
    marker = root / "unexpected-command"
    manifest = package / "trbpackage.jsonc"
    catalog = package / "catalog.json"
    config = package / "tests.json"
    save(config, {})
    metadata = {"formatVersion": 1, "name": "example/tools", "version": "1.0.0",
                "modes": ["typescript"], "nativeDependencies": {"typescript": {"sample": "1"}}}
    projected = dict(metadata, declarationAdapters={"typescript": catalog.name},
                     adapterTests={"typescript": {"config": config.name, "command": ["touch", str(marker)]}})
    function = {"kind": "function", "type": {"kind": "string", "name": "String"}}
    record = {"kind": "record", "type": {"kind": "named", "name": "Options"}}
    module = {"exports": {"label": function}, "records": {"Options": record}}
    valid = {"protocolVersion": 2, "modules": {"sample": module, "sample/child": {"exports": {
        "one": function, "two": function}}}}
    observations = []

    def invoke(*flags, cwd=package):
        result = subprocess.run([compiler, "adapter", "check", *flags], cwd=cwd,
                                text=True, capture_output=True, timeout=15)
        assert not marker.exists() and not (package / "trb.lock").exists(), result
        return result

    def check(code=None, path=None, counts=(0, 0, 0)):
        result = invoke("--format", "json")
        repeated = invoke("--format=json", package.name, cwd=root)
        assert result.returncode == repeated.returncode == int(code is not None), result
        assert not result.stderr and not repeated.stderr and result.stdout == repeated.stdout, result
        report = json.loads(result.stdout)
        assert report["protocolVersion"] == 2 and report["compilerVersion"]
        if code == "TRB4000":
            assert "package" not in report
        else:
            assert report["package"] == {"name": metadata["name"], "version": metadata["version"],
                                         "manifestPath": str(manifest)}
        modules, exports, records = counts
        totals = {"modules": modules, "exports": exports, "supportingRecords": records, "runtimeBindings": 0}
        adapters = []
        if path == catalog or code is None:
            adapter = dict(totals, mode="typescript", path=str(catalog), valid=code is None)
            if modules:
                adapter["declarationProtocolVersion"] = 2
            adapters.append(adapter)
        assert report["adapters"] == adapters, report
        assert report["summary"] == dict(totals, adapters=len(adapters), validAdapters=int(code is None),
                                         errors=int(code is not None), warnings=0), report
        if code:
            diagnostic, = report["diagnostics"]
            assert diagnostic["code"] == code and diagnostic["severity"] == "error", diagnostic
            zero = {"offset": 0, "line": 0, "column": 0}
            assert diagnostic["location"] == {"path": str(path), "span": {"start": zero, "end": zero}}
            # Wording belongs to each validator. Compare all structured fields.
            assert diagnostic.pop("message")
        else:
            assert not report["diagnostics"]
        observations.append(report)

    check("TRB4000", manifest)
    save(manifest, metadata)
    check("TRB4001", manifest)
    save(manifest, projected)
    check("TRB4000", manifest)
    catalog.write_text("{")
    check("TRB4001", catalog)
    save(catalog, dict(valid, protocolVersion=1))
    check("TRB4001", catalog)
    save(catalog, dict(valid, modules={"other": module}))
    check("TRB4001", catalog, (1, 1, 1))
    save(catalog, valid)
    check(counts=(2, 3, 1))
    human = invoke("--format=human")
    assert human.returncode == 0 and not human.stderr
    assert human.stdout == invoke().stdout == "checked 1 declaration adapter(s) for package example/tools\n"
    for args in [("--format",), ("--format=xml",), ("--format=json", ".", ".")]:
        problem = invoke(*args)
        assert problem.returncode == 1 and problem.stderr and not problem.stdout, problem
    return observations


def declarations(root, compiler):
    """An installed package supplies types without a declaration-file export."""
    install_toolchain(root)
    app, package = root / "app", root / "package"
    module = app / "node_modules" / "sample-text"
    for directory in (app / "src", package / "src", module):
        directory.mkdir(parents=True)
    marker = root / "unexpected-command"
    config = {"name": "consumer", "mode": "typescript", "sourceDir": "src",
              "outDir": "build", "packageManagement": "external",
              "typescript": {"runtime": "node", "moduleType": "module"},
              "packages": {"example/text": {"path": "../package"}}}
    manifest = {"formatVersion": 1, "name": "example/text", "version": "1.0.0",
                "modes": ["typescript"], "nativeDependencies": {"typescript": {"sample-text": "1"}},
                "declarationAdapters": {"typescript": "catalog.json"},
                "adapterTests": {"typescript": {"config": "test.json", "command": [
                    "node", "-e", "require('fs').writeFileSync(" + json.dumps(str(marker)) + ", 'bad')"]}}}
    save(package / "test.json", config)
    save(package / "trbpackage.jsonc", manifest)
    save(app / "trbconfig.jsonc", config)
    save(app / "package.json", {"type": "module", "dependencies": {"sample-text": "1"}})
    save(module / "package.json", {"name": "sample-text", "version": "1.0.0", "type": "module",
                                   "main": "index.js", "types": "index.d.ts"})
    (package / "src/index.trb").write_text("# Package declarations\n")
    (module / "index.js").write_text("export function render(value) { return value.toUpperCase() }\n")
    (module / "index.d.ts").write_text("export {};\n")
    string = {"kind": "string", "name": "String"}
    function = {"kind": "function", "type": string, "parameters": [string], "required": 1}
    catalog = package / "catalog.json"

    def data(exports, name="sample-text"):
        return {"protocolVersion": 2, "modules": {name: {"exports": exports}}}

    original = data({"render": function})
    save(catalog, original)
    source = app / "src/main.trb"
    program = ('import { render as show } from "sample-text"\n\n'
               'def main()\n  puts(show("greeting"))\nend\n')
    source.write_text(program)

    def run(*args, error=False):
        p = subprocess.run([compiler, *args], cwd=app, capture_output=True, text=True, timeout=60)
        assert not marker.exists(), args
        assert p.returncode == (1 if error else 0), (args, p)
        if error:
            assert p.stderr, p
        return p.stderr

    install = ("install", "--offline")
    frozen = (*install, "--frozen")
    run("adapter", "check", package)
    assert not (app / "trb.lock").exists()
    run(*install)
    lock = (app / "trb.lock").read_bytes()
    run(*frozen)
    run("check")
    run("build")
    entry = app / "build/main.ts"
    assert 'from "sample-text"' in (entry.parent / "trb/runtime/$program.ts").read_text()
    (module / "index.d.ts").write_text("export declare function render(value: string): string;\n")
    subprocess.run(["tsc", "--ignoreConfig", "--noEmit", "--allowImportingTsExtensions", "--strict", "--module", "nodenext",
                    "--target", "es2023", entry], cwd=app, check=True, timeout=60)
    output = subprocess.check_output(["node", "--input-type=module", "--eval",
                                     "import('./build/main.ts').then(m => m.__trb_start())"],
                                     cwd=app, text=True, timeout=30)
    assert output == "GREETING\n", output
    assert subprocess.check_output(["node", app / "build/trb/entry/application/main.ts"],
                                   cwd=app, text=True, timeout=30) == output
    for arguments in ('42', '', '"one", "two"'):
        source.write_text(program.replace('"greeting"', arguments))
        assert "main.trb" in run("check", error=True)
    source.write_text(program)
    # Exercise a multi-argument Void declaration and a local quoted import
    # alongside the catalog, then drop all exports and try a local shadow.
    number = {"kind": "int", "name": "Integer"}
    boolean = {"kind": "bool", "name": "Boolean"}
    record = {"kind": "function", "type": {"kind": "void", "name": "Void"},
              "parameters": [number, boolean], "required": 2}
    save(catalog, data({"recordValue": record, "render": function}))
    run(*frozen)
    helper = app / "src/helper.trb"
    helper.write_text("def enabled(): Boolean\n  return true\nend\n")
    source.write_text('import { enabled } from "helper"\n'
                      'import { recordValue } from "sample-text"\n\n'
                      'def main()\n  recordValue(42, enabled())\nend\n')
    run("check")
    run("build")
    assert "recordValue as " in (entry.parent / "trb/runtime/$program.ts").read_text() and "render as " not in (entry.parent / "trb/runtime/$program.ts").read_text()
    (module / "index.js").write_text("export function recordValue(n, b) { console.log(n, b) }\n")
    (module / "index.d.ts").write_text("export declare function recordValue(n: number, b: boolean): void;\n")
    subprocess.run(["tsc", "--ignoreConfig", "--noEmit", "--allowImportingTsExtensions", "--strict", "--module", "nodenext",
                    "--target", "es2023", entry], cwd=app, check=True, timeout=60)
    assert subprocess.check_output(["node", app / "build/trb/entry/application/main.ts"],
                                   cwd=app, text=True, timeout=30) == "42 true\n"
    helper.unlink()
    source.write_text(program)
    shadow = app / "src/sample-text.trb"
    shadow.write_text("def render(value: String): String\n  return value\nend\n")
    save(catalog, data({}))
    run(*frozen)
    assert "does not export render" in run("check", error=True)
    shadow.unlink()
    save(catalog, data({"other": function}))
    assert "stale" in run("check", error=True)
    run(*frozen)
    assert "render" in run("build", error=True)
    for invalid in (dict(original, protocolVersion=1), dict(original, unknown=True),
                    data({"render": function}, "sample-text-extra"),
                    data({"render": function}, "sample-text/../outside"),
                    data({"render": dict(function, required=2)}),
                    data({"render": dict(function, type={"kind": "any", "name": "Any"})}),
                    data({"render": dict(function, parameters=[dict(string, unknown=True)])}),
                    data({"render": dict(function, resultBridge={"kind": "unknown", "error": string})}),
                    data({"render": dict(function, resultBridge={
                        "kind": "promise_rejection_to_result", "error": string})})):
        save(catalog, invalid)
        run("adapter", "check", package, error=True)
        run(*frozen, error=True)
    catalog.write_text(json.dumps(original) + "{}")
    run(*frozen, error=True)
    catalog.unlink()
    run(*frozen, error=True)
    outside = root / "outside.json"
    save(outside, original)
    catalog.symlink_to(outside)
    run(*frozen, error=True)
    catalog.unlink()
    (package / "linked").symlink_to(root, target_is_directory=True)
    save(catalog, original)
    for path in ("../outside.json", str(outside), "src", "linked/outside.json", "absent.json", ""):
        save(package / "trbpackage.jsonc", dict(manifest, declarationAdapters={"typescript": path}))
        run(*install, error=True)
        assert (app / "trb.lock").read_bytes() == lock
    save(package / "trbpackage.jsonc", manifest)
    run(*frozen)
    assert (app / "trb.lock").read_bytes() == lock
    other = root / "other"
    (other / "src").mkdir(parents=True)
    (other / "src/index.trb").write_text("# Another contribution\n")
    save(other / "test.json", config)
    save(other / "trbpackage.jsonc", dict(manifest, name="example/other"))
    config["packages"]["example/other"] = {"path": "../other"}
    save(app / "trbconfig.jsonc", config)
    save(other / "catalog.json", original)
    assert "both declare" in run(*install, error=True)
    save(other / "catalog.json", data({"second": function}))
    run(*install)
    source.write_text(program.replace("render as show", "second as show"))
    run("check")
    save(other / "catalog.json", data({"render": function}, "sample-text/sub"))
    run(*frozen)
    source.write_text(program.replace("sample-text", "sample-text/sub"))
    run("check")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="npm package project ") as directory:
        root = Path(directory).resolve()
        reports = adapter_reports(root / "reports", args.binary.resolve())
        if args.reference:
            shutil.rmtree(root / "reports")
            assert reports == adapter_reports(root / "reports", args.reference.resolve())
        observed = exercise(root / "native", args.binary.resolve(), bool(args.reference))
        declarations(root / "catalog", args.binary.resolve())
        if args.reference:
            expected = exercise(root / "reference", args.reference.resolve(), True, native=False)
            assert observed == expected, (observed, expected)
    print("Managed npm package graph, Node execution, lock and failure checks passed")
