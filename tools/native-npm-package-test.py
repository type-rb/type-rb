#!/usr/bin/env python3
"""Exercise managed npm resolution through a transitive local TypeRB package."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def save(path, value):
    path.write_text(json.dumps(value) + "\n")


def exercise(root, compiler, compare_reference):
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
    if compare_reference:
        development["typescript"] = "6.0.3"  # Pinned reference declaration indexer.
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
    save(words / "trbpackage.json", parent)
    save(numbers / "trbpackage.json", child)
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
    run("install", "--frozen", "--offline")
    assert lock.read_bytes() == saved
    run("check")
    run("build")
    generated = json.loads((app / "dist/package.json").read_text())
    assert generated["dependencies"] == manifest["dependencies"]
    assert generated["devDependencies"] == manifest["devDependencies"]
    entry = app / "dist/trb/entry/application/main.ts"
    assert subprocess.check_output(["node", entry], cwd=app, text=True) == "42\n"

    altered = dict(child, nativeDependencies={"typescript": {"acme-direct": "2"}})
    save(numbers / "trbpackage.json", altered)
    stale = run("install", "--frozen", error=True)
    assert "manifest changed" in stale.stderr, stale
    assert lock.read_bytes() == saved
    conflict = run("install", error=True)
    assert "conflicting versions of acme-direct" in conflict.stderr, conflict
    save(numbers / "trbpackage.json", child)
    save(app / "trbconfig.jsonc", dict(config, devDependencies={"acme-direct": "2"}))
    conflict = run("install", error=True)
    assert "dependency acme-direct is configured as 2" in conflict.stderr, conflict
    save(app / "trbconfig.jsonc", config)
    for invalid in ([], {"typescript": []}, {"javascript": {}}, {"typescript": {"acme": 1}},
                    {"typescript": {"": "1"}}, {"typescript": {"acme": " "}},
                    {"typescript": {"acme": "\u3000\u00a0"}}):
        save(words / "trbpackage.json", dict(parent, nativeDependencies=invalid))
        run("install", error=True)
    save(words / "trbpackage.json", parent)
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
    save(words / "trbpackage.json", dict(parent, nativeDependencies={}))
    save(numbers / "trbpackage.json", {k: v for k, v in child.items() if k != "nativeDependencies"})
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
    return json.loads(saved), manifest, generated


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="npm package project ") as directory:
        root = Path(directory).resolve()
        observed = exercise(root / "native", args.binary.resolve(), bool(args.reference))
        if args.reference:
            expected = exercise(root / "reference", args.reference.resolve(), True)
            assert observed == expected, (observed, expected)
    print("Managed npm package graph, Node execution, lock and failure checks passed")
