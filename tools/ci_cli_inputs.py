"""Share one same-run Linux compiler and the already qualified dependency archives."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from network_artifacts import install, pack, target_name
from qbe_toolchain import backend_identity

TOOLS = {
    "trbn": "bin/trbn", "qbe": "bin/qbe", "compiler": ".trb/bootstrap/core/compiler",
    "build-info.txt": "bin/build-info.txt", "qbe-backend.json": "bin/qbe-backend.json",
}
LIBRARIES = ("network", "compression", "oidc", "sqlite")


def digest(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
        raise ValueError(f"missing or invalid input {path.name}")
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def inventory(directory, kind, revision, target):
    names = set(TOOLS) | {"crypto.tar.gz"} if kind == "compiler" else {
        name + ".tar.gz" for name in LIBRARIES
    }
    if {item.name for item in directory.iterdir()} != names:
        raise ValueError(f"unexpected {kind} file inventory")
    hashes = {name: digest(directory / name) for name in sorted(names)}
    if kind == "compiler":
        receipt = dict(line.split("=", 1) for line in (directory / "build-info.txt").read_text().splitlines())
        expected = {
            "revision": revision, "profile": target + "-v0",
            "compiler_sha256": hashes["trbn"], "qbe_sha256": hashes["qbe"],
        }
        if any(receipt.get(key) != value for key, value in expected.items()):
            raise ValueError("compiler build metadata differs from the selected inputs")
        if json.loads((directory / "qbe-backend.json").read_text()) != backend_identity():
            raise ValueError("compiler backend differs from the checked-out source")
    payload = json.dumps([kind, revision, target, hashes], sort_keys=True).encode()
    return hashlib.sha256(payload).hexdigest(), hashes


def stage(root, directory, kind, revision, target):
    directory.mkdir()
    if kind == "compiler":
        for name, path in TOOLS.items():
            shutil.copyfile(root / path, directory / name)
        pack(root / "bin/crypto", directory / "crypto.tar.gz", "crypto")
        # Bind all file hashes to the producer job output, outside the upload.
        (directory / "crypto.tar.gz.sha256").unlink()
    else:
        for family in LIBRARIES:
            source = root / "dist" / f"{family}-{target}.tar.gz"
            expected = source.with_suffix(".gz.sha256").read_text().split()[0]
            if digest(source) != expected:
                raise ValueError(f"qualified archive changed: {family}")
            shutil.copyfile(source, directory / f"{family}.tar.gz")
    return inventory(directory, kind, revision, target)[0]


def restore(root, directory, expected, revision, target):
    hashes = {}
    for kind in ("compiler", "libraries"):
        observed, files = inventory(directory / kind, kind, revision, target)
        if not expected.get(kind) or observed != expected[kind]:
            raise ValueError(f"wrong {kind} bundle for this revision and target")
        hashes.update(files)
    if (root / "bin").exists() or (root / ".trb/bootstrap/core").exists():
        raise ValueError("restore requires a clean checkout")
    with tempfile.TemporaryDirectory(dir=root) as temp:
        staging = Path(temp)
        for name, path in TOOLS.items():
            destination = staging / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(directory / "compiler" / name, destination)
            if name in ("trbn", "qbe", "compiler"):
                destination.chmod(0o755)
        # Recheck the static library inventories, pins and embedded identities.
        for family in ("crypto", *LIBRARIES):
            bundle = "compiler" if family == "crypto" else "libraries"
            name = family + ".tar.gz"
            install(directory / bundle / name, staging / "bin" / family, hashes[name], target, family)
        crypto = json.loads((staging / "bin/crypto/crypto-build.json").read_text())
        tls = json.loads((staging / "bin/oidc/oidc-build.json").read_text())["configuration"]
        if (tls["crypto_libraries"] != crypto["libraries"] or tls["openssl"] != crypto["pins"] or
                tls["crypto_configuration"] != crypto["configuration"]):
            raise ValueError("TLS and compiler crypto inputs differ")
        (root / ".trb/bootstrap").mkdir(parents=True, exist_ok=True)
        (staging / ".trb/bootstrap/core").rename(root / ".trb/bootstrap/core")
        (staging / "bin").rename(root / "bin")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("compiler", "libraries", "restore"))
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    revision = os.environ["GITHUB_SHA"]
    target = target_name()
    if target != "linux-arm64":
        parser.error("expected Linux arm64")
    if args.command == "restore":
        restore(Path.cwd(), args.directory, {
            "compiler": os.environ["COMPILER_DIGEST"], "libraries": os.environ["LIBRARIES_DIGEST"],
        }, revision, target)
    else:
        checksum = stage(Path.cwd(), args.directory, args.command, revision, target)
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            print("digest=" + checksum, file=stream)
            print(f"name=cli-{args.command}-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}",
                  file=stream)
