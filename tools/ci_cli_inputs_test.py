"""Exercise the Linux CLI handoff without building or executing a compiler."""
import json
from pathlib import Path
import tempfile
import unittest

import ci_cli_inputs as inputs
import network_artifacts as artifacts


TARGET = "linux-arm64"


def fake_libraries(directory, family, crypto=None):
    directory.mkdir(parents=True)
    pins, files, marker, libraries = artifacts.artifact_spec(family)
    receipt = {
        "schema": 2, "linkage": "static", "target": TARGET, "pins": json.loads(pins.read_text()),
        "configuration": {}, "cc": "fixture", "cmake": "fixture",
        "builder_sha256": "1" * 64, "artifact_tool_sha256": "2" * 64,
    }
    if family == "oidc":
        receipt["configuration"] = {"crypto_libraries": crypto["libraries"], "openssl": crypto["pins"],
                                    "crypto_configuration": crypto["configuration"]}
    identity = family + "-identity.o"
    for name in files - {identity}:
        (directory / name).write_bytes(name.encode())
    receipt["libraries"] = {lib: inputs.digest(directory / (lib + ".a")) for lib in libraries}
    (directory / identity).write_bytes(marker + json.dumps(artifacts.identity(receipt)).encode() + b"\0")
    receipt["files"] = {name: {"bytes": (directory / name).stat().st_size,
                                "sha256": inputs.digest(directory / name)} for name in files}
    (directory / (family + "-build.json")).write_text(json.dumps(receipt))
    return receipt


class CLIInputsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.source, self.consumer, self.bundles = root / "source", root / "consumer", root / "bundles"
        self.consumer.mkdir()
        self.bundles.mkdir()
        for path in inputs.TOOLS.values():
            file = self.source / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(path)
        binary = self.source / "bin"
        (binary / "qbe-backend.json").write_text(json.dumps(inputs.backend_identity()))
        (binary / "build-info.txt").write_text(
            f"profile={TARGET}-v0\nrevision=abc\n"
            f"compiler_sha256={inputs.digest(binary / 'trbn')}\nqbe_sha256={inputs.digest(binary / 'qbe')}\n")
        (self.source / "dist").mkdir()
        self.crypto = fake_libraries(self.source / "bin/crypto", "crypto")
        for family in inputs.LIBRARIES:
            directory = self.source / family
            fake_libraries(directory, family, self.crypto)
            artifacts.pack(directory, self.source / f"dist/{family}-{TARGET}.tar.gz", family)
        self.digests = {key: inputs.stage(self.source, self.bundles / key, key, "abc", TARGET)
                        for key in ("compiler", "libraries")}

    def restore(self, revision="abc", target=TARGET):
        inputs.restore(self.consumer, self.bundles, self.digests, revision, target)

    def test_complete_handoff_and_modes(self):
        self.restore()
        for name, path in inputs.TOOLS.items():
            self.assertEqual((self.consumer / path).read_bytes(), (self.source / path).read_bytes())
            self.assertEqual(bool((self.consumer / path).stat().st_mode & 0o111),
                             name in ("trbn", "compiler", "qbe"))
        for family in (*inputs.LIBRARIES, "crypto"):
            artifacts.verify(self.consumer / "bin" / family, TARGET, family)
        with self.assertRaisesRegex(ValueError, "clean checkout"):
            self.restore()

    def test_missing_or_different_inputs_stop_before_installation(self):
        with self.assertRaises(ValueError):
            self.restore(revision="def")
        with self.assertRaises(ValueError):
            self.restore(target="linux-amd64")
        for name in ("compiler/trbn", "compiler/qbe", "compiler/compiler", "libraries/sqlite.tar.gz"):
            path = self.bundles / name
            original = path.read_bytes()
            path.write_bytes(original + b"changed")
            with self.assertRaises(ValueError):
                self.restore()
            path.write_bytes(original)
        self.digests.pop("libraries")
        with self.assertRaises(ValueError):
            self.restore()
        self.assertEqual(list(self.consumer.iterdir()), [])

    def test_producer_rejects_outdated_sidecars_before_upload(self):
        binary = self.source / "bin"
        for name in ("trbn", "qbe", "build-info.txt", "qbe-backend.json"):
            with self.subTest(name=name):
                path = binary / name
                previous = path.read_bytes()
                path.write_text("{}" if name == "qbe-backend.json" else "stale=1")
                with self.assertRaisesRegex(ValueError, "compiler (build metadata|backend) differs"):
                    inputs.stage(self.source, self.bundles / name, "compiler", "abc", TARGET)
                path.write_bytes(previous)

    def test_unexpected_bundle_and_invalid_install_leave_no_partial_consumer(self):
        path = self.bundles / "libraries"
        extra = path / "unexpected"
        extra.write_text("unexpected")
        with self.assertRaises(ValueError):
            self.restore()
        extra.unlink()
        bad = path / "sqlite.tar.gz"
        bad.write_bytes((path / "oidc.tar.gz").read_bytes())
        self.digests["libraries"] = inputs.inventory(path, "libraries", "abc", TARGET)[0]
        with self.assertRaises(ValueError):
            self.restore()
        self.assertEqual(list(self.consumer.iterdir()), [])

    def test_qualified_libraries_must_also_match_the_compiler(self):
        directory = self.source / "other"
        fake_libraries(directory, "oidc", {**self.crypto, "configuration": {"different": True}})
        target = self.bundles / "libraries"
        artifacts.pack(directory, target / "oidc.tar.gz", "oidc")
        (target / "oidc.tar.gz.sha256").unlink()
        self.digests["libraries"] = inputs.inventory(target, "libraries", "abc", TARGET)[0]
        with self.assertRaisesRegex(ValueError, "crypto inputs differ"):
            self.restore()
        self.assertEqual(list(self.consumer.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
