"""Exercise static assets through the configured source build commands."""
import json
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile


def build(compiler, root, *args, fail=False):
    result = subprocess.run([compiler, "build", *args], cwd=root,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == int(fail), (args, result)
    return result


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def project(root, mode):
    config = {"mode": mode, "name": "catalog", "sourceDir": "src", "outDir": "out/site"}
    if mode == "typescript":
        config["typescript"] = {"runtime": "node", "moduleType": "module"}
    elif mode == "ruby":
        version = Path(__file__).resolve().parents[1].joinpath(".ruby-version").read_text().strip()
        config["ruby"] = {"loader": "require_relative", "version": version}
    else:
        config["go"] = {"module": "example.org/catalog"}
    put(root / "src/card.trb", b'def label(): String\n return "item"\nend\n')
    put(root / "trbconfig.jsonc", json.dumps(config).encode())
    return config


def compare(compiler, root, mode):
    config = project(root, mode)
    out = root / config["outDir"]
    paths = {
        "index.html": b'<link rel="stylesheet" href="src/style.css">',
        "src/style.css": b"button { color: red }",
        "test/card.test.tsx": b'import { label } from "../card.ts"',
        "tools/show": b"#!/bin/sh\necho ok\n",
        ".settings": b"theme=light",
        "images/ice cream \u2603": bytes(range(256)) * 1025,
        "empty": b"",
    }
    for path, data in paths.items():
        put(root / path, data)
    (root / "tools/show").chmod(0o751)
    ignored = [".git", "node_modules", ".trb", "trb-run-123", "trb-test-temp"]
    for name in ignored:
        put(root / "nested" / name / "skip", b"unexpected")
    (root / "link").symlink_to("index.html")
    (root / "dirlink").symlink_to("images", target_is_directory=True)
    build(compiler, root)
    for path, data in paths.items():
        assert (out / path).read_bytes() == data, path
    assert stat.S_IMODE((out / "tools/show").stat().st_mode) == 0o751
    for path in ("link", "dirlink", "nested", "src/card.trb", "out/site"):
        assert not (out / path).exists(), path
    # A selected source still uses the entire project's file set.
    put(root / "index.html", b"changed")
    build(compiler, root, "src/card.trb")
    assert (out / "index.html").read_bytes() == b"changed"
    assert not (out / "out/site").exists()
    (root / "src/style.css").unlink()
    build(compiler, root)
    assert not (out / "src/style.css").exists()
    build(compiler, root, "--copy=false")
    assert not (out / "index.html").exists()
    config["copyFiles"] = False
    put(root / "trbconfig.jsonc", json.dumps(config).encode())
    build(compiler, root)
    assert not (out / "index.html").exists()
    build(compiler, root, "--copy", "true")
    assert (out / "index.html").read_bytes() == b"changed"
    build(compiler, root, "--copy=invalid", fail=True)
    build(compiler, root, "--compile", "--copy=false", fail=True)
    if mode == "typescript":
        shutil.rmtree(out)
        result = build(compiler, root, "--copy=true", "--stdout", "src/card.trb")
        assert result.stdout and not out.exists()


def no_output(native, root):
    config = project(root, "typescript")
    put(root / "index.html", b"excluded")
    put(root / "src/main.trb", b'def main()\n puts(42)\nend\n')
    for command in ("check", "run"):
        result = subprocess.run([native, command], cwd=root, capture_output=True,
                                text=True, timeout=30, check=True)
        if command == "run":
            assert result.stdout == "42\n"
        assert not (root / config["outDir"]).exists()


def protection(native, root):
    config = project(root, "typescript")
    out = root / config["outDir"]
    put(root / ".git", b"gitdir: elsewhere")
    put(root / "card.ts", b"shadow")
    put(root / "card.tsx", b"alternate shadow")
    put(root / "index.html", b"initial")
    put(root / "permissions", b"same bytes")
    (root / "permissions").chmod(0o600)
    put(root / "assets/raw", b"\x00\xff")
    build(native, root)
    assert not (out / ".git").exists()
    assert b"label" in (out / "card.ts").read_bytes()
    assert not (out / "card.tsx").exists()
    original = (out / "card.ts").read_bytes()
    put(root / "src/card.trb", b'def label(): String\n return "new"\nend\n')
    put(root / "index.html", b"changed")
    target = root.parent / "outside"
    put(target / "raw", b"untouched")
    (out / "assets/raw").unlink()
    (out / "assets/raw").symlink_to(target / "raw")
    build(native, root, fail=True)
    (out / "assets/raw").unlink()
    (out / "assets").rmdir()
    (out / "assets").symlink_to(target, target_is_directory=True)
    build(native, root, fail=True)
    assert (target / "raw").read_bytes() == b"untouched"
    assert (out / "card.ts").read_bytes() == original
    assert (out / "index.html").read_bytes() == b"initial"
    assert not list(out.glob(".trb-source-*"))
    (out / "assets").unlink()
    build(native, root)
    put(out / "unrelated", b"keep")
    put(out / "index.html", b"local")
    (root / "index.html").unlink()
    (root / "permissions").unlink()
    (out / "permissions").chmod(0o700)
    (root / "assets/raw").unlink()
    build(native, root, "src/card.trb")
    assert (out / "assets/raw").read_bytes() == b"\x00\xff"
    build(native, root)
    assert not (out / "assets/raw").exists()
    assert (out / "index.html").read_bytes() == b"local"
    assert (out / "unrelated").read_bytes() == b"keep"
    assert stat.S_IMODE((out / "permissions").stat().st_mode) == 0o700
    shutil.rmtree(out)
    out.symlink_to(target, target_is_directory=True)
    message = build(native, root, "--config=./trbconfig.jsonc", fail=True).stderr
    assert "symlink" in message and str(out) in message, message
    assert list(target.iterdir()) == [target / "raw"]


def snapshot(root):
    return {path.relative_to(root): (path.lstat().st_mode,
            path.readlink() if path.is_symlink() else path.read_bytes() if path.is_file() else None)
            for path in root.rglob("*")}


def replacements(compiler, root, protect):
    config = project(root, "typescript")
    out = root / config["outDir"]
    put(root / "a", b"one")
    put(root / "b/sub/old", b"two")
    put(root / "index.html", b"before")
    build(compiler, root)
    (root / "a").unlink()
    put(root / "a/sub/new", b"three")
    put(root / "a/other", b"four")
    shutil.rmtree(root / "b")
    put(root / "b", b"five")
    put(root / "index.html", b"after")

    if protect:
        def unchanged():
            prior = snapshot(out)
            build(compiler, root, fail=True)
            assert snapshot(out) == prior

        put(out / "a", b"local")
        unchanged()
        put(out / "a", b"one")
        put(out / "b/sub/old", b"local")
        unchanged()
        put(out / "b/sub/old", b"two")
        old = out / "b/sub/old"
        mode = stat.S_IMODE(old.stat().st_mode)
        old.chmod(mode ^ stat.S_IXUSR)
        unchanged()
        old.chmod(mode)
        put(out / "b/.git/extra", b"local")
        unchanged()
        shutil.rmtree(out / "b/.git")
        (out / "b/link").symlink_to(root / "index.html")
        unchanged()
        (out / "b/link").unlink()
        # Both shape changes are eligible, but a separate write fails.
        put(root / "z", b"last")
        (out / "z").symlink_to(root / "index.html")
        unchanged()
        (out / "z").unlink()

    build(compiler, root)
    assert (out / "a/sub/new").read_bytes() == b"three"
    assert (out / "a/other").read_bytes() == b"four"
    assert (out / "b").read_bytes() == b"five"
    assert (out / "index.html").read_bytes() == b"after"
    shutil.rmtree(root / "a")
    put(root / "a", b"again")
    (root / "b").unlink()
    put(root / "b/again", b"restored")
    build(compiler, root)
    assert (out / "a").read_bytes() == b"again"
    assert (out / "b/again").read_bytes() == b"restored"


def generated_directory(compiler, root, mode, protect):
    config = project(root, mode)
    out = root / config["outDir"]
    put(root / "lib", b"old")
    build(compiler, root)
    assert (out / "lib").read_bytes() == b"old"
    (root / "lib").unlink()
    put(root / "src/lib/x.trb", b"def x(): Integer\n return 42\nend\n")
    if protect and mode != "go":
        put(out / "lib", b"edited")
        before = snapshot(out)
        build(compiler, root, fail=True)
        assert snapshot(out) == before
        put(out / "lib", b"old")
    build(compiler, root)
    if mode == "go":
        # Go puts source modules in a common package, not under lib.
        assert not (out / "lib").exists()
        assert any((out / "trb/application").glob("*.go"))
    else:
        suffix = "ts" if mode == "typescript" else "rb"
        assert (out / f"lib/x.{suffix}").is_file()


def go_package_directory(compiler, root, protect):
    # Ruby has no generated trb directory. Switch the existing project to Go.
    out = root / project(root, "ruby")["outDir"]
    put(root / "trb", b"old")
    build(compiler, root)
    (root / "trb").unlink()
    project(root, "go")
    if protect:
        put(out / "trb", b"edited")
        before = snapshot(out)
        build(compiler, root, fail=True)
        assert snapshot(out) == before
        put(out / "trb", b"old")
    build(compiler, root)
    assert any((out / "trb/application").glob("*.go"))


def probe_project_files(root, native, reference=None):
    go_package_directory(native, root / "go-directory", True)
    if reference:
        go_package_directory(reference, root / "go-directory-ref", False)
    for mode in ("typescript", "ruby", "go"):
        generated_directory(native, root / ("generated-" + mode), mode, True)
        compare(native, root / mode, mode)
        if reference:
            generated_directory(reference, root / ("generated-ref-" + mode), mode, False)
            compare(reference, root / ("reference-" + mode), mode)
    if reference:
        replacements(reference, root / "reference-replace", False)
    replacements(native, root / "replace", True)
    protection(native, root / "protected")
    no_output(native, root / "no output")


if __name__ == "__main__":
    import sys
    with tempfile.TemporaryDirectory(prefix="source files ") as directory:
        probe_project_files(Path(directory).resolve(), *(Path(p).resolve() for p in sys.argv[1:]))
