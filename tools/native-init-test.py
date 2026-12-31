#!/usr/bin/env python3
"""Check project creation, usable configurations and exclusive publication."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

binary = Path(sys.argv[1]).resolve()
repository = Path(__file__).resolve().parents[1]


def run(root, *args, error=None):
    result = subprocess.run([binary, *args], cwd=root, text=True, capture_output=True, timeout=45)
    if error is None:
        assert result.returncode == 0 and not result.stderr, (args, result)
    else:
        assert result.returncode == 1 and not result.stdout and error in result.stderr, (args, result)
    return result.stdout.splitlines()


def configuration(root):
    text = (root / "trbconfig.jsonc").read_text()
    return json.loads(text.split("\n", 1)[1])


def contents(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


with tempfile.TemporaryDirectory(prefix="project init ") as temp:
    base = Path(temp).resolve()
    manifests = {"trb": [], "go": ["go.mod"], "ruby": ["Gemfile"], "typescript": ["package.json"]}
    sources = ["src/main.trb", "src/routes/index.trb", "src/routes/_middleware.trb"]
    for mode, manifest in manifests.items():
        options = ["--mode", mode]
        if mode == "go":
            options.extend(["--module=example.com/service"])
        for web in (False, True):
            project = base / ("web" if web else "plain") / (mode + "-app")
            args = [*options, "--template", "web"] if web else options
            printed = run(base, "init", *args, project.relative_to(base))
            visible = ["trbconfig.jsonc", *manifest, *(sources if web else [])]
            assert printed == [str(project / name) for name in visible], printed
            expected = set(visible)
            if mode == "ruby":
                expected.add(".ruby-version")
            original = contents(project)
            assert set(original) == expected, original.keys()
            config = configuration(project)
            assert config["name"] == project.name and config["mode"] == mode
            assert config["version"] == "0.1.0" and config["packageManagement"] == "managed"
            assert config["outDir"] == "build" and config["copyFiles"] is True
            assert config["sourceDir"] == ("src" if web else ".")
            if mode == "go":
                assert config["go"]["module"] == "example.com/service"
                assert 'module example.com/service\n\ngo ' + config["go"]["version"] + '\n' in (project / "go.mod").read_text()
            elif mode == "ruby":
                version = (repository / ".ruby-version").read_text().strip()
                assert config["ruby"]["version"] == (project / ".ruby-version").read_text().strip() == version
                assert f'ruby "{version}"' in (project / "Gemfile").read_text()
            elif mode == "typescript":
                package = json.loads((project / "package.json").read_text())
                assert package["devDependencies"] == config["devDependencies"] == {
                    "typescript": (repository / ".typescript-version").read_text().strip()}
                assert config["typescript"]["runtime"] == "node" and package["packageManager"] == "npm"
            run(project, "init", "--mode", "trb", error="already exists")
            assert contents(project) == original
            if web:
                run(project, "fmt", "--check", "src")
                assert "Web.serve()" in (project / sources[0]).read_text()
                assert "Hello, TypeRB!" in (project / sources[1]).read_text()
                assert "RequestID.middleware()" in (project / sources[2]).read_text()
            else:
                (project / "main.trb").write_text('def main()\n\tputs("hello")\nend\n')
            run(project, "check")
            if not web or mode in ("trb", "go"):
                run(project, "build")

    for runtime in ("bun", "browser"):
        project = base / f'client "{runtime}"'
        project.mkdir()
        run(project, "init", "--mode=typescript", "--runtime=" + runtime)
        config = configuration(project)
        assert config["name"] == project.name and config["typescript"]["runtime"] == runtime
        manager = "bun" if runtime == "bun" else "npm"
        assert config["typescript"]["packageManager"] == manager
        assert json.loads((project / "package.json").read_text())["packageManager"] == manager

    run(base, "init", "--mode", "go", "--", "-sample")
    assert configuration(base / "-sample")["go"]["module"] == "-sample"

    for args, message in [
            ([], "init requires --mode"),
            (["--mode", "invalid"], "mode must be"),
            (["--mode", "ruby", "--runtime", "bun"], "--runtime is supported only"),
            (["--mode", "typescript", "--runtime", "deno"], "typescript.runtime must be"),
            (["--mode", "trb", "--template", "invalid"], "unknown project template"),
            (["--mode", "go", "one", "two"], "at most one directory"),
            (["--mode"], "missing value"), (["--unknown"], "unknown init option")]:
        run(base, "init", *args, error=message)
        assert not (base / "trbconfig.jsonc").exists()

    for mode, filename in [("trb", sources[-1]), ("ruby", ".ruby-version"),
                           ("go", "go.mod"), ("typescript", "package.json")]:
        project = base / ("existing-" + mode)
        target = project / filename
        target.parent.mkdir(parents=True)
        target.write_text("user content")
        run(project, "init", "--mode", mode, "--template", "web", error="would overwrite")
        assert contents(project) == {filename: b"user content"}
        assert not list(project.glob(".trb-source-*"))

    outside = base / "outside"
    outside.mkdir()
    project = base / "links"
    project.mkdir()
    (project / "src").symlink_to(outside, target_is_directory=True)
    run(project, "init", "--mode", "go", "--template", "web", error="cannot create")
    assert not contents(project) and not list(outside.iterdir())
    (project / "trbconfig.jsonc").symlink_to(outside / "missing")
    run(project, "init", "--mode", "trb", error="already exists")
    assert (project / "trbconfig.jsonc").is_symlink() and not list(outside.iterdir())

print("Native project initialization passed")
