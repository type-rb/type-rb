#!/usr/bin/env python3
import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import language_batches as batches

spec = importlib.util.spec_from_file_location("coverage", Path(__file__).with_name("native-language-coverage.py"))
coverage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coverage)


class LanguageCoverageTests(unittest.TestCase):
    def setUp(self):
        self.document = json.loads(Path(__file__).with_name("native-language-cases.json").read_text())

    def test_registry_and_distinct_execution_paths(self):
        cases = coverage.validate(self.document)
        self.assertGreaterEqual(len(cases), 80)
        self.assertTrue({"named-arguments", "utf8-values", "unused-binding", "record-equality",
                         "generic-function", "result-try"}.issubset({case["id"] for case in cases}))
        utf8 = next(case for case in cases if case["id"] == "utf8-string")
        expected = coverage.expected_native(utf8)
        self.assertEqual(expected["check"]["code"], 0)
        self.assertEqual(expected["build"]["code"], 0)
        self.assertEqual(expected["execute"]["stdout"], "日本語\n")
        self.assertEqual(expected["repl"]["code"], 0)
        self.assertEqual(expected["repl"]["stderr"], "")

    def test_empty_duplicate_unknown_or_unreviewed_registry_is_rejected(self):
        def duplicate_syntax(document):
            features = iter(feature for feature in document["features"] if feature["syntax"])
            target, source = next(features), next(features)
            target["syntax"].append(source["syntax"][0])

        mutations = [lambda d: d.update(schemaVersion=True), lambda d: d.update(extra=1),
                     lambda d: d.update(referenceAstSha256=None),
                     lambda d: d.update(cases=[]), lambda d: d["cases"].append(copy.deepcopy(d["cases"][0])),
                     lambda d: d["cases"][0].update(native=None), lambda d: d["cases"][0].update(extra=1),
                     lambda d: d["cases"][0].update(id="../outside"),
                     lambda d: d["cases"][0]["native"].update(check=""),
                     lambda d: d["cases"][0]["native"]["repl"].update(code=True),
                     lambda d: d["cases"][0]["native"].update(execute=None),
                     lambda d: d["cases"][0]["files"].update({"../outside.trb": ""}),
                     lambda d: d["features"][0]["cases"].append("unknown"),
                     lambda d: d["features"][0].update(cases=[]),
                     duplicate_syntax]
        for mutation in mutations:
            document = copy.deepcopy(self.document)
            mutation(document)
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                coverage.validate(document)

    def test_project_route_paths_stay_inside_the_fixture(self):
        for name in ("routes/items/[id].trb", "routes/files/[...rest].trb", "routes/café.trb"):
            self.assertTrue(coverage.valid_case_file(name, True))
            self.assertFalse(coverage.valid_case_file(name, False))
        for name in ("/routes/x.trb", "routes/../outside.trb", "routes//x.trb",
                     "routes/./x.trb", "routes/x\\escape.trb", "routes/evil\n.trb",
                     "routes/evil\0.trb", "main.trb"):
            self.assertFalse(coverage.valid_case_file(name, True), name)
        document = copy.deepcopy(self.document)
        document["cases"][0]["projectCheck"] = "true"
        with self.assertRaises(ValueError):
            coverage.validate(document)

    def test_text_inputs_stay_under_the_fixture_directory(self):
        self.assertTrue(coverage.valid_case_file("fixtures/resource.txt"))
        for name in ("resource.txt", "/fixtures/resource.txt", "fixtures/../resource.txt",
                     "fixtures//resource.txt", "fixtures/./resource.txt", "fixtures/a/b.txt",
                     "fixtures/resource.py", "fixtures/resource\\escape.txt"):
            self.assertFalse(coverage.valid_case_file(name), name)

    def test_project_check_explicitly_checks_the_same_route_graph_as_build(self):
        case = copy.deepcopy(self.document["cases"][0])
        case.update(projectCheck=True, files={"routes/[id].trb": "def get()\nend\n"})
        calls = []
        def observe(binary, arguments, root, *input):
            calls.append(arguments)
            self.assertTrue((root / "routes/[id].trb").is_file())
            self.assertTrue((root / "trbconfig.jsonc").is_file())
            return {"code": 1, "stdout": "", "stderr": "fixture rejected"}
        with tempfile.TemporaryDirectory() as directory, patch.object(coverage, "observe", side_effect=observe):
            coverage.collect(case, Path("native"), None, Path(directory))
        self.assertEqual(calls[0], ["check", "--config", "trbconfig.jsonc"])
        self.assertNotIn("main.trb", calls[1])

    def test_states_do_not_count_session_exit_zero_as_feature_support(self):
        states = [(case["title"], coverage.coverage_states(case)) for case in coverage.validate(self.document)]
        for title, repl in [("UTF-8 String literal", "matches reference"), ("while", "matches reference"),
                            ("Union inferred hash", "matches reference"), ("Union retained mutation", "output differs"),
                            ("elsif", "matches reference")]:
            with self.subTest(case=title):
                self.assertIn((title, dict(check="accepts", build="accepts", execute="matches reference", repl=repl)),
                              states)

    def test_exact_output_and_diagnostics_are_not_normalized_away(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            observed = coverage.observe(Path(sys.executable),
                                        ["-c", "import os,sys; print(os.getcwd()); print('diagnostic',file=sys.stderr); sys.exit(7)"], root)
        self.assertEqual(observed, {"code": 7, "stdout": "<case>\n", "stderr": "diagnostic\n"})

    def test_timeout_kills_the_owned_process_group_and_remains_failure(self):
        child = Mock(pid=123, returncode=-9)
        child.communicate.side_effect = [subprocess.TimeoutExpired("synthetic", 30), (b"partial", b"error")]
        with patch.object(coverage.subprocess, "Popen", return_value=child) as spawn, patch.object(coverage.os, "killpg") as kill:
            observed = coverage.observe(Path("/synthetic"), [], Path("/case"))
        self.assertTrue(spawn.call_args.kwargs["start_new_session"])
        kill.assert_called_once_with(123, coverage.signal.SIGKILL)
        self.assertEqual(observed, {"code": 124, "stdout": "partial", "stderr": "error", "timedOut": True})

    def test_invalid_reference_input_cannot_be_counted_as_native_gap(self):
        changed = copy.deepcopy(self.document["cases"][0]["reference"])
        changed["check"] = {"code": 1, "stdout": "", "stderr": "invalid source"}
        with patch.object(sys, "argv", ["coverage", "--reference", sys.executable, "--case", "integer", "--observe"]), \
                patch.object(coverage, "collect", return_value={"reference": changed}), patch("builtins.print") as output:
            self.assertEqual(coverage.main(), 1)
            output.assert_any_call("Language case mismatches (1): integer", file=sys.stderr)

    def test_cli_worker_counts_preserve_order_errors_and_case_isolation(self):
        from threading import Barrier, Event
        for workers in (3, 4):
            with self.subTest(workers=workers):
                cases = self.document["cases"][:workers]
                ready = Barrier(workers, timeout=10)
                later = Event()
                roots = []

                def collect(case, native, reference, root):
                    roots.append(root)
                    (root / "native-history.json").write_text(case["id"])
                    ready.wait()
                    self.assertEqual((root / "native-history.json").read_text(), case["id"])
                    if case is cases[0]:
                        self.assertTrue(later.wait(timeout=10))
                        raise ValueError("missing executable")
                    later.set()
                    return {"native": case["native"]}

                with patch.object(coverage, "collect", side_effect=collect):
                    results = coverage.run_cases(cases, Path("native"), None, workers)
                self.assertEqual([case for case, _ in results], cases)
                self.assertEqual(results[0][1], {"error": "missing executable"})
                self.assertEqual([data["native"] for _, data in results[1:]],
                                 [case["native"] for case in cases[1:]])
                self.assertEqual(len(set(roots)), workers)
                self.assertFalse(any(root.exists() for root in roots))

    def test_finished_case_files_are_released_before_the_next_case_even_after_failure(self):
        case = next(case for case in self.document["cases"] if case["id"] == "integer")
        cases = [{**case, "id": f"integer-{index}"} for index in range(4)]
        roots = []

        def observations(case, native, reference, root):
            self.assertTrue(all(not previous.exists() for previous in roots))
            roots.append(root)
            (root / "generated-program").write_bytes(b"temporary executable")
            if len(roots) == 1:
                raise ValueError("synthetic missing executable")
            return {"reference": case["reference"]}

        argv = ["coverage", "--reference", sys.executable, "--jobs", "1"]
        with patch.object(sys, "argv", argv), patch.object(coverage, "validate", return_value=cases), \
                patch.object(coverage, "collect", side_effect=observations), patch("builtins.print") as output:
            self.assertEqual(coverage.main(), 1)
        self.assertTrue(all(not root.exists() for root in roots))
        report = json.loads(output.call_args_list[0].args[0])
        self.assertEqual(len(report["cases"]), 4)
        self.assertEqual(report["failures"], ["integer-0"])
        self.assertEqual(report["cases"][0]["error"], "synthetic missing executable")

    def test_rejection_and_runtime_failure_cases_retain_each_oracles_outcome(self):
        cases = {case["id"]: case for case in coverage.validate(self.document)}
        self.assertNotEqual(cases["unused-binding"]["reference"]["check"]["code"], 0)
        self.assertNotEqual(cases["unused-binding"]["native"]["check"]["code"], 0)
        self.assertNotIn("check", coverage.parity_gaps(cases["unused-binding"]))
        failure = cases["array-runtime-bounds"]["reference"]["execute"]
        self.assertNotEqual(failure["code"], 0)
        good = {"code": failure["code"], "stdout": failure["stdout"],
                "stderr": failure["stderrFirstLine"] + "\n\nsynthetic stack location\n"}
        self.assertTrue(coverage.outcome_matches(good, failure))
        self.assertFalse(coverage.outcome_matches({**good, "stderr": "panic: wrong failure\n"}, failure))
        self.assertFalse(coverage.outcome_matches({**good, "stdout": "unexpected effect\n"}, failure))
        self.assertFalse(coverage.outcome_matches({**good, "invalidUtf8": {"stderr": "e6"}}, failure))

    def test_invalid_utf8_output_is_preserved_as_a_gap_instead_of_crashing_the_runner(self):
        with tempfile.TemporaryDirectory() as temporary:
            observed = coverage.observe(Path(sys.executable),
                                        ["-c", "import sys; sys.stderr.buffer.write(bytes([230]))"], Path(temporary))
        self.assertEqual(observed["stderr"], "\\xe6")
        self.assertEqual(observed["invalidUtf8"], {"stderr": "e6"})
        self.assertFalse(coverage.outcome_matches(observed, {"code": 0, "stdout": "", "stderr": "\\xe6"}))

    def test_equivalent_runtime_failure_contracts_have_matching_parity_and_display(self):
        prefix = {"code": 2, "stdout": "effect\n", "stderrFirstLine": "panic: failure"}
        full = {"code": 2, "stdout": "effect\n", "stderr": "panic: failure\n"}
        stack = {**full, "stderr": "panic: failure\n\nunstable stack frame\n"}
        for left, right in ((prefix, full), (prefix, stack), (prefix, prefix), (full, full)):
            for native, reference in ((left, right), (right, left)):
                case = copy.deepcopy(self.document["cases"][0])
                case["native"]["execute"] = native
                case["reference"]["execute"] = reference
                with self.subTest(native=native, reference=reference):
                    self.assertNotIn("execute", coverage.parity_gaps(case))
                    self.assertEqual(coverage.coverage_states(case)["execute"], "matches reference")

    def test_execution_parity_preserves_failure_differences_and_missing_execution(self):
        prefix = {"code": 2, "stdout": "effect\n", "stderrFirstLine": "panic: failure"}
        full = {"code": 2, "stdout": "effect\n", "stderr": "panic: failure\n"}
        different = [
            (prefix, {**full, "code": 1}),
            (prefix, {**full, "stdout": ""}),
            (prefix, {**full, "stderr": "panic: another failure\n"}),
            (prefix, {**full, "invalidUtf8": {"stderr": "e6"}}),
            (prefix, {**full, "invalidUtf8": {"stdout": "e6"}}),
            (prefix, {**prefix, "stderrFirstLine": "panic: another failure"}),
            (prefix, {**prefix, "code": 1}),
            (prefix, {**prefix, "stdout": ""}),
            (full, {**full, "stderr": "panic: failure\nextra output\n"}),
            (full, {**full, "invalidUtf8": {"stderr": "e6"}}),
            (None, full),
            (None, prefix),
            (prefix, {**full, "timedOut": True}),
            ({**full, "timedOut": True}, {**full, "timedOut": True}),
        ]
        for left, right in different:
            for native, reference in ((left, right), (right, left)):
                case = copy.deepcopy(self.document["cases"][0])
                case["native"]["execute"] = native
                case["reference"]["execute"] = reference
                with self.subTest(native=native, reference=reference):
                    self.assertIn("execute", coverage.parity_gaps(case))
        self.assertTrue(coverage.execution_expectations_match(None, None))

    def test_runtime_parity_does_not_weaken_independent_regression_expectations(self):
        cases = {case["id"]: case for case in self.document["cases"]}
        case = cases["array-copy-first-empty"]
        native, reference = case["native"]["execute"], case["reference"]["execute"]
        self.assertNotIn("execute", coverage.parity_gaps(case))
        self.assertEqual(coverage.coverage_states(case)["execute"], "matches reference")
        self.assertIn("execute", coverage.parity_gaps(cases["array-runtime-bounds"]))
        self.assertTrue(coverage.outcome_matches(native, reference))
        changed = {**native, "stderr": native["stderr"] + "unexpected Native output\n"}
        self.assertTrue(coverage.outcome_matches(changed, reference))
        self.assertFalse(coverage.outcome_matches(changed, native))

    def test_reference_syntax_cannot_disappear_or_arrive_in_another_file_unnoticed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "ast.go"
            nodes = [node for feature in self.document["features"] for node in feature["syntax"]]
            source.write_text("\n".join(f"func (*{node}) expressionNode() {{}}" for node in nodes))
            document = copy.deepcopy(self.document)
            document["referenceAstSha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
            coverage.verify_reference_ast(document, source)
            extra = root / "extra.go"
            extra.write_text("func (node *UnmappedSyntax) statementNode() {}")
            with self.assertRaisesRegex(ValueError, "unmapped or unknown"):
                coverage.verify_reference_ast(document, source)
            extra.unlink()
            source.write_text(source.read_text() + "\n// new reference pin\n")
            with self.assertRaisesRegex(ValueError, "reference AST changed"):
                coverage.verify_reference_ast(document, source)

    def test_known_rejections_and_uncovered_contracts_cannot_pass_strict_parity(self):
        def observations(case, *_args):
            result = copy.deepcopy({role: case[role] for role in ("native", "reference")})
            for role in result.values():
                runtime = role["execute"]
                if runtime and "stderrFirstLine" in runtime:
                    runtime["stderr"] = runtime.pop("stderrFirstLine") + "\n"
            return result
        argv = ["coverage", "--native", sys.executable, "--reference", sys.executable,
                "--reference-ast", "synthetic-ast.go", "--require-parity"]
        with patch.object(sys, "argv", argv), patch.object(coverage, "verify_reference_ast"), \
                patch.object(coverage, "collect", side_effect=observations), patch("builtins.print"):
            self.assertEqual(coverage.main(), 1)
        self.assertTrue(any(feature["pending"] for feature in self.document["features"] if feature["scope"] == "basic"))

    def test_feature_table_does_not_present_ast_inventory_as_language_completion(self):
        table = coverage.feature_table(self.document)
        self.assertIn("not language coverage percentages", table)
        self.assertIn("Uncovered contracts", table)
        self.assertIn("Target source interop | toolchain", table)

    def test_changed_native_observation_fails_without_rewriting_expectations(self):
        case = self.document["cases"][0]
        wrong = copy.deepcopy(coverage.expected_native(case))
        wrong["execute"]["stdout"] = "wrong\n"
        registry = Path(__file__).with_name("native-language-cases.json")
        before = registry.read_bytes()
        for observe, status in ((False, 1), (True, 0)):
            argv = ["coverage", "--native", sys.executable, "--case", case["id"]]
            if observe:
                argv.append("--observe")
            with patch.object(sys, "argv", argv), patch.object(coverage, "collect", return_value={"native": wrong}), patch("builtins.print"):
                self.assertEqual(coverage.main(), status)
            self.assertEqual(registry.read_bytes(), before)


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root / "observations"
        self.script = self.root / "tools/native-language-coverage.py"
        self.script.parent.mkdir()
        self.script.write_bytes(Path(coverage.__file__).read_bytes())
        (self.root / "TYPE_RB_REVISION").write_text("a" * 40)
        self.ast = self.root / "ast.go"
        self.ast.write_text("func (*Int) expressionNode() {}")
        self.registry = self.script.with_name("native-language-cases.json")
        case = json.loads(Path(__file__).with_name(self.registry.name).read_text())["cases"][0]
        self.ids = ["first", "second", "third", "last"]
        self.doc = {"schemaVersion": 2, "referenceAstSha256": coverage.digest(self.ast),
                    "cases": [{**copy.deepcopy(case), "id": name} for name in self.ids],
                    "features": [{"id": "test", "title": "Test", "scope": "basic", "syntax": ["Int"],
                                  "cases": self.ids, "pending": [], "note": ""}]}
        self.registry.write_text(json.dumps(self.doc))
        self.compilers = [self.root / name for name in ("native", "reference")]
        for path in self.compilers:
            path.write_text(path.name)
        self.argv = [str(self.script), "--native", str(self.compilers[0]), "--reference", str(self.compilers[1]),
                     "--reference-ast", str(self.ast), "--jobs", "1"]
        self.options = ["--batch-dir", str(self.directory), "--batch-size", "2"]
        self.calls = []
        self.bad = set()
        self.discover = batches.toolchain
        self.tool = self.start(patch.object(batches, "toolchain", return_value="compiler-v1"))
        self.start(patch.object(coverage, "__file__", str(self.script)))
        self.start(patch.object(coverage, "collect", side_effect=self.collect))

    def start(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def collect(self, case, *_):
        name = case["id"]
        self.calls.append(name)
        result = copy.deepcopy({role: case[role] for role in ("native", "reference")})
        if name in self.bad:
            if name == "second":
                raise OSError("cannot start")
            if name == "third":
                result["reference"]["repl"].update(code=124, timedOut=True)
            else:
                result["native"]["build"]["stderr"] = "unexpected"
        return result

    def invoke(self, *extra, batched=True):
        argv = self.argv + (self.options if batched else []) + list(extra)
        with patch.object(sys, "argv", argv), patch("sys.stdout", new_callable=io.StringIO) as out, \
                patch("sys.stderr", new_callable=io.StringIO) as err:
            status = coverage.main()
            return status, out.getvalue(), err.getvalue()

    def test_interrupted_run_and_retry_match_one_shot(self):
        expected = self.invoke(batched=False)
        self.assertEqual(expected[0], 0)
        self.calls.clear()
        replace = Path.replace

        def interrupt(path, destination):
            if destination.name == "batch-1.json":
                raise InterruptedError("interrupted publication")
            return replace(path, destination)

        with patch.object(Path, "replace", interrupt):
            self.assertIn("interrupted publication", self.invoke()[2])
        self.assertTrue((self.directory / "batch-0.json").exists())
        self.assertFalse((self.directory / "batch-1.json").exists())
        (self.directory / ".writing-leftover").write_text("{")
        self.calls.clear()
        self.assertEqual(self.invoke("--merge-only")[0], 1)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.invoke(), expected)
        self.assertEqual(self.calls, self.ids[2:])
        self.assertFalse(self.directory.exists())

    def test_retry_only_transient_failures_and_preserve_first_evidence(self):
        expected = self.invoke(batched=False)
        self.bad.update(["second", "third"])
        first = self.invoke()
        self.assertEqual(first[0], 1)
        self.assertEqual(json.loads(first[1])["failures"], ["second", "third"])
        log = self.directory / "first-failures.json"
        evidence = json.loads(log.read_bytes())
        self.assertIn("cannot start", evidence["second"]["launchError"])
        self.assertTrue(evidence["third"]["reference"]["repl"]["timedOut"])
        self.assertEqual(set(evidence["third"]), {"reference"})
        self.assertEqual(set(evidence["third"]["reference"]), {"repl"})
        self.calls.clear()
        self.assertEqual(self.invoke("--merge-only"), first)
        self.assertEqual(self.calls, [])
        self.bad.clear()
        self.assertEqual(self.invoke()[:2], expected[:2])
        self.assertEqual(self.calls, ["second", "third"])
        self.assertEqual(list(self.directory.iterdir()), [log])
        self.assertEqual(json.loads(log.read_bytes()), evidence)

    def test_successful_retry_reports_first_failures_on_stderr_only(self):
        expected = self.invoke(batched=False)
        self.bad.update(["second", "third"])
        initial = self.invoke()
        log = (self.directory / "first-failures.json").resolve()
        notice = f"Earlier language case failures (second, third): {log}\n"
        self.assertTrue(initial[2].endswith(notice))
        self.bad.clear()
        self.assertEqual(self.invoke(), (expected[0], expected[1], notice))

    def test_merge_reruns_comparison_and_parity_without_collecting(self):
        self.bad.add("first")
        self.assertEqual(self.invoke(), self.invoke(batched=False))
        self.calls.clear()
        self.assertEqual(self.invoke("--merge-only")[0], 1)
        with patch.object(coverage, "outcomes_match", return_value=True) as compare:
            self.assertEqual(self.invoke("--merge-only")[0], 0)
            self.assertEqual(compare.call_count, 2 * len(self.ids))
        self.assertEqual(self.calls, [])
        self.assertFalse(self.directory.exists())
        self.bad.clear()
        self.doc["features"][0]["pending"] = ["missing contract"]
        self.registry.write_text(json.dumps(self.doc))
        self.assertEqual(self.invoke("--require-parity"), self.invoke("--require-parity", batched=False))
        self.assertEqual(self.invoke("--require-parity", "--merge-only")[0], 1)

    def test_incompatible_inputs_are_not_combined(self):
        self.bad.add("last")
        self.assertEqual(self.invoke()[0], 1)
        self.calls.clear()
        changed = copy.deepcopy(self.doc)
        changed["cases"][0]["files"] = {"fixtures/new.txt": "changed"}
        sibling = self.ast.with_name("more.go")
        for path, contents in ([(path, b"updated") for path in self.compilers] +
                               [(self.registry, json.dumps(changed).encode()), (self.script, b"changed"),
                                (self.ast, b"changed"), (sibling, b"// new file"),
                                (self.root / "TYPE_RB_REVISION", b"b" * 40)]):
            with self.subTest(path=path):
                old = path.read_bytes() if path.exists() else None
                path.write_bytes(contents)
                with patch.object(coverage, "verify_reference_ast"):
                    self.assertIn("inputs changed", self.invoke()[2])
                if old is None:
                    path.unlink()
                else:
                    path.write_bytes(old)
        with patch.object(batches.platform, "machine", return_value="different"):
            self.assertIn("inputs changed", self.invoke()[2])
        with patch.object(batches.platform, "release", return_value="different"):
            self.assertIn("inputs changed", self.invoke()[2])
        for extra in (["--jobs", "2"], ["--observe"], ["--require-parity"], ["--batch-size", "1"]):
            self.assertIn("inputs changed", self.invoke(*extra)[2])
        self.tool.return_value = "compiler-v2"
        self.assertIn("inputs changed", self.invoke()[2])
        self.assertEqual(self.calls, [])

    def test_link_inputs_are_bound_by_contents_and_qbe_location(self):
        # Exercise discovery with a synthetic toolchain beside the selected QBE.
        directory = self.root / "external" / "network"
        directory.mkdir(parents=True)
        qbe = directory.parent / "qbe"
        qbe.write_bytes(b"backend")
        tools = {"GOROOT": str(self.root), "GOTOOLDIR": str(self.root), "CC": "cc"}
        with patch.dict(os.environ, {"TRBN_QBE": str(qbe), "TRBN_NETWORK_LIB_DIR": ""}), \
                patch.object(batches.subprocess, "check_output", return_value=json.dumps(tools).encode()), \
                patch.object(batches.shutil, "which", return_value=str(self.compilers[0])):
            first = self.discover(self.compilers[0])
            with patch.dict(os.environ, {"GOCACHE": str(self.root / "other-cache")}):
                self.assertEqual(self.discover(self.compilers[0]), first)
            library = directory / "input.a"
            library.write_bytes(b"v1")
            second = self.discover(self.compilers[0])
            library.write_bytes(b"v2")
            third = self.discover(self.compilers[0])
            self.assertEqual(len({first, second, third}), 3)

    def test_changes_while_collecting_do_not_publish(self):
        self.tool.side_effect = ["before", "after"]
        self.assertIn("changed during execution", self.invoke()[2])
        self.assertFalse(any(self.directory.glob("batch-*.json")))

    def test_merge_rejects_missing_duplicate_extra_and_damaged_observations(self):
        self.bad.add("last")
        self.invoke()
        path = self.directory / "batch-0.json"
        original = path.read_bytes()
        self.calls.clear()
        for mutate in (lambda rows: rows.pop(), lambda rows: rows.append(rows[0]),
                       lambda rows: rows.__setitem__(1, rows[0]), lambda rows: rows.reverse(),
                       lambda rows: rows[0]["observations"].pop("native"),
                       lambda rows: rows[0]["observations"]["native"].pop("repl"),
                       lambda rows: rows[0]["observations"]["native"]["build"].pop("code")):
            part = json.loads(original)
            mutate(part["rows"])
            part["sha256"] = batches.sha(batches.encode(part["rows"]))
            path.write_text(json.dumps(part))
            self.assertEqual(self.invoke("--merge-only")[:2], (1, ""))
        for broken in (original[:-1], original.replace(b"stdout", b"badkey")):
            path.write_bytes(broken)
            self.assertEqual(self.invoke("--merge-only")[:2], (1, ""))
        path.write_bytes(original)
        (self.directory / "batch-2.json").write_bytes(original)
        self.assertEqual(self.invoke("--merge-only")[:2], (1, ""))
        self.assertEqual(self.calls, [])


    def test_wrapper_failure_cannot_publish_a_completed_worker(self):
        def failed_wrapper(command, **_):
            with patch.object(sys, "argv", command[2:]):
                self.assertEqual(coverage.main(), 0)
            raise subprocess.CalledProcessError(7, command)

        with patch.object(batches.subprocess, "run", side_effect=failed_wrapper):
            self.assertIn("exit status 7", self.invoke("--batch-runner", "runner")[2])
        self.assertEqual(self.calls, self.ids[:2])
        self.assertEqual(self.invoke("--merge-only")[:2], (1, ""))
        self.assertEqual(list(self.directory.iterdir()), [self.directory / "inputs.json"])

    def test_only_dedicated_scratch_space_is_accepted(self):
        self.directory.mkdir()
        other = self.directory / "keep"
        other.write_text("unrelated")
        self.assertEqual(self.invoke()[0], 1)
        self.assertEqual(other.read_text(), "unrelated")
        self.assertEqual(self.calls, [])

    @patch.object(batches, "RUNNER_YIELD_SECONDS", 2.0)
    def test_waiting_processes_run_between_batches(self):
        # Run real child processes and locks. Substitute only compiler output
        # and toolchain discovery so the test itself needs no compilers.
        entry = self.root / "entry.py"
        entry.write_text(f"""
import runpy, sys
sys.path.insert(0, {str(Path(batches.__file__).parent)!r})
import language_batches
language_batches.toolchain = lambda _: "compiler-v1"
main = runpy.run_path({str(self.script)!r})["main"]
main.__globals__["collect"] = lambda c, *_: {{role: c[role] for role in ("native", "reference")}}
sys.exit(main())
""")
        self.argv[0] = str(entry)
        runner = self.root / "runner.py"
        runner.write_text("""
import fcntl, subprocess, sys, time
from pathlib import Path
root = Path(__file__).parent
role, count = sys.argv[1:3]
deadline = time.monotonic() + 15
def wait_for(name):
    while not (root / name).exists():
        if time.monotonic() > deadline:
            sys.exit("synchronization timeout")
        time.sleep(0.01)
with (root / "events").open("a") as lock:
    if role != "batch":
        wait_for("started")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            (root / role).touch()
        else:
            sys.exit("waiter did not encounter a held lock")
    fcntl.flock(lock, fcntl.LOCK_EX)
    print(role, file=lock, flush=True)
    if role == "batch":
        if sys.argv[-1] == "0":
            (root / "started").touch()
            for i in range(int(count)):
                wait_for(str(i))
        sys.exit(subprocess.call(sys.argv[3:]))
""")
        for count in (1, 2):
            command = [sys.executable, str(runner)]
            waiters = [subprocess.Popen([*command, str(i), str(count)]) for i in range(count)]
            try:
                with patch.object(sys, "stderr", sys.__stderr__):
                    # The wrapper sends its logs to a real descriptor, separate from the report.
                    argv = self.argv + self.options + ["--batch-runner", *command, "batch", str(count)]
                    with patch.object(sys, "argv", argv), patch("sys.stdout", new_callable=io.StringIO):
                        self.assertEqual(coverage.main(), 0)
                for waiter in waiters:
                    self.assertEqual(waiter.wait(timeout=10), 0)
                events = (self.root / "events").read_text().splitlines()
                self.assertEqual((events[0], events[-1]), ("batch", "batch"))
                self.assertCountEqual(events[1:-1], [str(i) for i in range(count)])
            finally:
                for waiter in waiters:
                    if waiter.poll() is None:
                        waiter.kill()
                    waiter.wait()
                for name in ("events", "started", "0", "1"):
                    (self.root / name).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
