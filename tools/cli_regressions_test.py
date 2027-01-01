"""Exercise the CLI group runner without invoking a compiler."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cli_regressions as suites


class Regressions(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.work = Path(root.name).resolve()
        self.binary = self.work / "bin/trbn"
        self.binary.parent.mkdir()
        self.binary.write_bytes(b"one")
        self.core = self.work / ".trb/bootstrap/core/compiler"
        self.core.parent.mkdir(parents=True)
        self.core.write_bytes(b"core")
        self.qbe = self.work / "bin/qbe"
        self.qbe.write_bytes(b"qbe")
        self.receipts = self.work / "results"

    def test_all_registered_commands_are_checked_and_bound_to_the_compiler(self):
        with patch.object(subprocess, "run") as run:
            for group, files in suites.GROUPS.items():
                run.reset_mock()
                suites.run_group(group, self.binary, self.receipts)
                self.assertEqual(len(run.call_args_list), len(files))
                for result, name in zip(run.call_args_list, files):
                    args = [str(self.binary)]
                    if group in ("sqlite", "mysql"):
                        args.insert(0, "--native")
                    if group in ("strings", "storage", "mark"):
                        args = ["--qbe", str(self.qbe), "--compiler", str(self.core)]
                    self.assertEqual(result.args[0],
                                     [sys.executable, str(suites.TOOLS / name), *args])
                    self.assertEqual(result.kwargs, {"check": True})
        suites.verify(self.binary, self.receipts)
        self.binary.write_bytes(b"two")
        with self.assertRaisesRegex(ValueError, "stale"):
            suites.verify(self.binary, self.receipts)
        self.binary.write_bytes(b"one")
        path = self.receipts / "language.json"
        record = json.loads(path.read_text())
        del record["passed"]["native-hash-range-test.py"]
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, "incomplete"):
            suites.verify(self.binary, self.receipts)
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            suites.verify(self.binary, self.receipts)

    def test_core_checks_require_both_original_tools(self):
        with patch.object(subprocess, "run"):
            for group in suites.GROUPS:
                suites.run_group(group, self.binary, self.receipts)
        for tool in (self.core, self.qbe):
            previous = tool.read_bytes()
            tool.write_bytes(b"replacement")
            with self.assertRaisesRegex(ValueError, "stale"):
                suites.verify(self.binary, self.receipts)
            tool.unlink()
            with self.assertRaises(FileNotFoundError):
                suites.verify(self.binary, self.receipts)
            tool.write_bytes(previous)
        for group in ("strings", "storage", "mark"):
            receipt = json.loads((self.receipts / (group + ".json")).read_text())
            self.assertEqual(receipt["core"], suites.digest(self.core))
            self.assertEqual(receipt["qbe"], suites.digest(self.qbe))

    def test_child_failure_rejects_stale_success_and_stops_the_group(self):
        with patch.object(suites, "TOOLS", self.work):
            first, second = suites.scripts("selection")
            first.write_text("raise SystemExit(0)")
            second.write_text("raise SystemExit(0)")
            suites.run_group("selection", self.binary, self.receipts)
            record = self.receipts / "selection.json"
            self.assertTrue(record.is_file())
            first.write_text("raise SystemExit(23)")
            second.write_text("raise SystemExit(24)")
            with self.assertRaises(subprocess.CalledProcessError) as error:
                suites.run_group("selection", self.binary, self.receipts)
            self.assertEqual(error.exception.returncode, 23)
            self.assertFalse(record.exists())


if __name__ == "__main__":
    unittest.main()
