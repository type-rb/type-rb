#!/usr/bin/env python3
"""Exercise the ordinary language server over the same stdio protocol as the editor."""

import argparse
import contextlib
import json
from pathlib import Path
import queue
import subprocess
import tempfile
import threading
import time


VALID = (
    'import { Greeting, greeting_text } from helper\n\n'
    'def main()\n\trow := Greeting.new(text: "hi")\n'
    '\tputs("🍋" + row.text)\n\tputs("🍋🍋🍋" + greeting_text(row))\nend\n'
)
INVALID = VALID.replace('row.text)', '1)')


def messages(stream):
    while line := stream.readline():
        headers = {}
        while line != b"\r\n":
            if not line:
                raise EOFError("incomplete LSP headers")
            key, value = line.decode("ascii").split(":", 1)
            headers[key.lower()] = value.strip()
            line = stream.readline()
        size = int(headers["content-length"])
        body = stream.read(size)
        if len(body) != size:
            raise EOFError("incomplete LSP response")
        yield json.loads(body)


class Client:
    def __init__(self, proc):
        self.proc = proc
        self.inbox = queue.Queue()
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        try:
            for packet in messages(self.proc.stdout):
                self.inbox.put(packet)
        except Exception as exc:
            self.inbox.put(exc)
        finally:
            self.inbox.put(None)

    def send(self, method, params, request_id=None):
        packet = {"jsonrpc": "2.0", "method": method, "params": params}
        if request_id is not None:
            packet["id"] = request_id
        payload = json.dumps(packet, ensure_ascii=False).encode()
        self.proc.stdin.write(f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload)
        self.proc.stdin.flush()

    def receive(self, matches):
        deadline = time.monotonic() + 20
        while True:
            packet = self.inbox.get(timeout=max(0, deadline - time.monotonic()))
            if packet is None:
                raise EOFError(self.proc.stderr.read().decode())
            if isinstance(packet, Exception):
                raise packet
            if matches(packet):
                return packet

    def request(self, method, params, request_id):
        self.send(method, params, request_id)
        response = self.receive(lambda item: item.get("id") == request_id)
        assert "error" not in response, response
        return response["result"]

    def diagnostics(self, uri, version, nonempty=None):
        def matches(packet):
            params = packet.get("params", {})
            return (packet.get("method") == "textDocument/publishDiagnostics"
                    and params.get("uri") == uri and params.get("version") == version
                    and (nonempty is None or bool(params["diagnostics"]) == nonempty))
        return self.receive(matches)["params"]["diagnostics"]


@contextlib.contextmanager
def server(command, root):
    with subprocess.Popen(command, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        client = Client(proc)
        try:
            yield client
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            client.reader.join(timeout=2)


def fixture(root, configured):
    src = root / "src" if configured else root
    src.mkdir(exist_ok=True)
    main, helper = src / "main.trb", src / "helper.trb"
    main.write_text(VALID, encoding="utf-8")
    helper.write_text("record Greeting\n\ttext: String\nend\n\n"
                      "def greeting_text(row: Greeting): String\n\treturn row.text\nend\n",
                      encoding="utf-8")
    if not configured:
        return main, helper, ["--mode", "go", str(main)]
    config = root / "trbconfig.jsonc"
    config.write_text(json.dumps({"mode": "go", "name": "editor", "sourceDir": "src",
                                  "go": {"module": "example.com/editor"}}))
    return main, helper, ["--config", str(config)]


def expect_definition(client, document, helper, line, function=False):
    # A cleared diagnostic can arrive before the reference finishes debounced analysis.
    start, end = (4, 17) if function else (7, 15)
    expected = {"start": {"line": line, "character": start}, "end": {"line": line, "character": end}}
    position = {"line": 3, "character": 10}
    if function:
        # Use the very last letter. Counting Unicode scalars would miss the identifier.
        prefix = VALID.splitlines()[5].split("greeting_text")[0] + "greeting_tex"
        position = {"line": 5, "character": len(prefix.encode("utf-16-le")) // 2}
    target = None
    for request_id in range(10, 60):
        target = client.request("textDocument/definition", {
            "textDocument": document, "position": position}, request_id)
        if isinstance(target, list):
            target = next(iter(target), None)
        if target and target["uri"] == helper.as_uri() and target["range"] == expected:
            return
        time.sleep(0.1)
    raise AssertionError(f"Expected definition at {helper.as_uri()} {expected}, received {target}")


def exercise(executable, configured):
    with tempfile.TemporaryDirectory(prefix="trb editor ") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, configured)
        on_disk = [path.read_bytes() for path in (main, helper)]
        document = {"uri": main.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            caps = client.request("initialize", {"capabilities": {}}, 1)["capabilities"]
            assert caps.get("definitionProvider"), caps
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(
                document, version=1, languageId="trb", text=INVALID)})
            errors = client.diagnostics(main.as_uri(), 1)
            assert errors and errors[0]["range"]["start"]["line"] == 4, errors
            assert caps["codeLensProvider"].get("resolveProvider", False) is False
            lenses = client.request("textDocument/codeLens", {"textDocument": document}, 60)
            assert lenses == [{"range": {"start": {"line": 2, "character": 4},
                                         "end": {"line": 2, "character": 8}},
                               "command": {"command": "typerb.runProject", "title": "▶ Run",
                                           "arguments": [main.as_uri()]}}], lenses
            assert client.request("textDocument/codeLens", {
                "textDocument": {"uri": helper.as_uri()}}, 61) == []
            change = {"text": VALID}
            if caps["textDocumentSync"]["change"] == 2:
                # The emoji preceding the edited operand occupies two UTF-16 code units.
                before = INVALID.splitlines()[4].partition("1)")[0]
                offset = len(before.encode("utf-16-le")) // 2
                change = {"text": "row.text", "range": {
                    "start": {"line": 4, "character": offset},
                    "end": {"line": 4, "character": offset + 1}}}
            client.send("textDocument/didChange", {
                "textDocument": dict(document, version=2), "contentChanges": [change]})
            assert client.diagnostics(main.as_uri(), 2) == []
            expect_definition(client, document, helper, 0)
            expect_definition(client, document, helper, 4, function=True)
            imported = {"uri": helper.as_uri()}
            authored = helper.read_text()
            client.send("textDocument/didOpen", {"textDocument": dict(
                imported, version=1, languageId="trb", text="\n\n" + authored)})
            expect_definition(client, document, helper, 2)
            options = {"textDocument": imported, "options": {"tabSize": 4, "insertSpaces": False}}
            assert caps.get("documentFormattingProvider")
            client.send("textDocument/didChange", {"textDocument": dict(imported, version=2),
                        "contentChanges": [{"text": authored.replace("\ttext: String", "text:String")}]})
            edits = client.request("textDocument/formatting", options, 71)
            assert len(edits) == 1 and edits[0]["newText"] == authored, edits
            client.send("textDocument/didSave", {"textDocument": imported, "text": authored})
            assert client.request("textDocument/formatting", options, 72) == []
            client.send("textDocument/didChange", {"textDocument": dict(imported, version=3),
                        "contentChanges": [{"text": "record\n"}]})
            assert client.request("textDocument/formatting", options, 73) == []
            client.send("textDocument/didClose", {"textDocument": imported})
            expect_definition(client, document, helper, 0)
            # A separate writer modifies a closed dependency while the main buffer is open.
            watched = {"changes": [{"uri": helper.as_uri(), "type": 2}]}
            helper.write_text(authored.replace("text: String", "text: Integer"))
            client.send("workspace/didChangeWatchedFiles", watched)
            client.diagnostics(main.as_uri(), 2, nonempty=True)
            helper.write_text(authored)
            client.send("workspace/didChangeWatchedFiles", watched)
            client.diagnostics(main.as_uri(), 2, nonempty=False)
            for version, declaration in enumerate(
                    ["def main(input: String)", "def main<T>()", "def main(): String"], start=3):
                client.send("textDocument/didChange", {
                    "textDocument": dict(document, version=version),
                    "contentChanges": [{"text": declaration + "\n    return \"x\"\nend\n"}]})
                assert client.request("textDocument/codeLens", {"textDocument": document}, 80 + version) == []
            client.send("textDocument/didClose", {"textDocument": document})
            client.request("shutdown", None, 3)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        assert on_disk == [path.read_bytes() for path in (main, helper)]
        print(f"{'configured' if configured else 'standalone'} editor session passed")


def document_point(text, offset):
    lines = text[:offset].split("\n")
    return {"line": len(lines) - 1, "character": len(lines[-1].encode("utf-16-le")) // 2}


def retry_response(check, expected):
    deadline = time.monotonic() + 5
    while True:
        actual = check()
        if expected(actual):
            return actual
        if time.monotonic() >= deadline:
            raise AssertionError(f"semantic request returned {actual!r}")
        time.sleep(0.1)


def semantic_session(executable, configured):
    with tempfile.TemporaryDirectory(prefix="trb-semantic-workspace-") as tmp:
        root = Path(tmp).resolve()
        first, other = root / "first", root / "other"
        first.mkdir()
        other.mkdir()
        main, helper, args = fixture(first, configured)
        unrelated, _, _ = fixture(other, configured)
        source = main.read_text().replace(
            "greeting_text(row))", 'combine(greeting_text(row), "🍋"))')
        source += ('\ndef combine(left: String, right: String): String\n'
                   '\treturn left + right\nend\n'
                   '\ndef separate(row: Integer): Integer\n\treturn row + 1\nend\n')
        main.write_text(source)
        doc = {"uri": main.as_uri()}
        imported = {"uri": helper.as_uri()}
        with server([executable, "lsp", *args], first) as client:
            caps = client.request("initialize", {"capabilities": {}}, 1)["capabilities"]
            for cap in ("completionProvider", "hoverProvider", "signatureHelpProvider"):
                assert caps.get(cap), cap
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(
                doc, version=1, languageId="trb", text=source)})
            client.diagnostics(doc["uri"], 1, nonempty=False)
            expect_definition(client, doc, helper, 0)
            request_id = 100

            def ask(method, offset, text=source, document=doc):
                nonlocal request_id
                request_id += 1
                return client.request("textDocument/" + method, {"textDocument": document,
                    "position": document_point(text, offset)}, request_id)

            def details(offset, text=source):
                result = ask("completion", offset, text)
                return {item["label"]: item for item in result["items"]}

            def change(text, version):
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                    "contentChanges": [{"text": text}]})

            receiver = source.index("row.text")
            member = receiver + len("row.")
            end = receiver + len("row.text")
            hover = ask("hover", receiver + 1)
            assert "row: Greeting" in hover["contents"]["value"], hover
            assert hover["range"] == {"start": document_point(source, receiver),
                                      "end": document_point(source, receiver + 3)}, hover
            for needle, offset, expected in [("row.text", 5, "text: String"),
                    ("Greeting.new", 2, "record Greeting"), ("return row + 1", 8, "row: Integer"),
                    ("greeting_text(row)", 2, "greeting_text(row: Greeting): String")]:
                answer = ask("hover", source.index(needle) + offset)
                assert answer and expected in answer["contents"]["value"], (needle, answer)
            field = details(member)["text"]
            assert (field["kind"], field["detail"]) == (5, "String"), field
            assert field["textEdit"] == {"range": {"start": document_point(source, member),
                "end": document_point(source, end)}, "newText": "text"}, field
            visible = details(source.index("greeting_text(row)") + 4)
            assert visible["greeting_text"]["kind"] == 3, visible
            for needle, param, label in [('greeting_text(', 0, "greeting_text(row: Greeting): String"),
                    ('greeting_text(row), ', 1, "combine(left: String, right: String): String")]:
                # Skip the import statement and target the call after three emoji.
                entry = source.index(needle, source.index("def main"))
                help_ = ask("signatureHelp", entry + len(needle))
                assert help_ and help_["signatures"][0]["label"] == label, help_
                assert help_["activeParameter"] == param, help_
            incomplete = source[:member] + source[end:]
            change(incomplete, 2)
            retry_response(lambda: details(member, incomplete), lambda items: "text" in items)
            change(source, 3)
            client.diagnostics(doc["uri"], 3, nonempty=False)
            for version, tail, method, expected in [
                    (4, "greeting_text(", "signatureHelp", "greeting_text(row: Greeting): String"),
                    (5, "greeti", "completion", "greeting_text"),
                    (6, "greeting_text(ro", "completion", "row")]:
                unfinished = source.replace('combine(greeting_text(row), "🍋"))', tail)
                at = unfinished.index(tail, unfinished.index("def main")) + len(tail)
                change(unfinished, version)
                client.diagnostics(doc["uri"], version)
                if method == "completion":
                    retry_response(lambda: details(at, unfinished), lambda items: expected in items)
                else:
                    retry_response(lambda: ask(method, at, unfinished),
                                   lambda answer: answer and answer["signatures"][0]["label"] == expected)
            change(source, 7)
            client.diagnostics(doc["uri"], 7, nonempty=False)
            helper_text = helper.read_text().replace("text: String", "text: String\n\tcount: Integer = 0")
            client.send("textDocument/didOpen", {"textDocument": dict(
                imported, version=1, languageId="trb", text=helper_text)})
            fields = retry_response(lambda: details(member), lambda items: "count" in items)
            assert fields["count"]["detail"] == "Integer", fields
            client.send("textDocument/didClose", {"textDocument": imported})
            retry_response(lambda: details(member), lambda items: "text" in items and "count" not in items)
            assert ask("hover", receiver + 1, document={"uri": unrelated.as_uri()}) is None
            # Only the CLI provider's operation terminates control flow.
            for version, declaration, name, terminal in [
                    (8, "import { fail } from trb/cli", "fail", True),
                    (9, "import { fail as abort } from trb/platform/go/cli", "abort", True),
                    (10, "def fail(message: String)\n\tputs(message)\nend", "fail", False)]:
                program = declaration + '\n\ndef main()\n\t' + name + '("stop")\nend\n'
                change(program, version)
                client.diagnostics(doc["uri"], version, nonempty=False)
                call = program.rindex(name + "(")
                hover = ask("hover", call + 1, program)
                signature = ask("signatureHelp", call + len(name) + 1, program)
                completion = details(call + 2, program)[name]
                for label in (hover["contents"]["value"], signature["signatures"][0]["label"],
                              completion["detail"]):
                    assert ("): Never" in label) == terminal, (name, label)
            for version, package, binding, name in [
                    (11, "trb/cli", "run", "run"),
                    (12, "trb/platform/go/cli", "run as parse", "parse")]:
                program = (f"import {{ {binding} }} from {package}\n"
                           "record Options\n\tinput: String\nend\n"
                           f'def main()\n\t_opts := {name}<Options>(name: "files")\nend\n')
                change(program, version)
                client.diagnostics(doc["uri"], version, nonempty=False)
                call = program.rindex(name + "<")
                hover = ask("hover", call + 1, program)
                assert hover, name
                completion = details(call + 2, program)[name]
                assert completion["kind"] == 3, completion
                for label in (hover["contents"]["value"], completion["detail"]):
                    assert "run<T>(*, name: String, version: String?" in label, (name, label)
                    assert "about: String?" in label and "): T" in label, (name, label)
            assert main.read_text() == source and "count:" not in helper.read_text()
            client.request("shutdown", None, 10000)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        print(f"{'configured' if configured else 'standalone'} editor semantic session passed")


def discovery_session(executable):
    # Compare complete items, including declaration IDs (UTF-8 bytes) and
    # editor ranges (UTF-16). The emoji occurs both before and inside a case.
    sample = ("# 🍋\nimport { describe, expect, test } from trb/std/test\n"
              'describe("Totals") do\n\ttest("same") { expect("🍋").to_equal("🍋") }\nend\n')

    def expected(path, source, name):
        def point(index):
            before = source[:index]
            return {"line": before.count("\n"),
                    "character": len(before.rsplit("\n", 1)[-1].encode("utf-16-le")) // 2}

        suite_start = source.index('describe("')
        case_start = source.index('test("')
        suite_id = f"{path}:{len(source[:suite_start].encode())}"
        return [{"id": suite_id, "kind": "suite", "name": "Totals", "fullName": "Totals",
                 "uri": path.as_uri(), "range": {"start": point(suite_start),
                                                 "end": point(source.rindex("end") + 3)}},
                {"id": f"{path}:{len(source[:case_start].encode())}", "parentId": suite_id,
                 "kind": "test", "name": name, "fullName": "Totals / " + name,
                 "uri": path.as_uri(), "range": {"start": point(case_start),
                                                 "end": point(source.rindex("}") + 1)}}]

    with tempfile.TemporaryDirectory(prefix="trb-test-discovery-") as tmp:
        root = Path(tmp).resolve()
        project, other = root / "first", root / "other"
        project.mkdir()
        other.mkdir()
        main, _, args = fixture(project, True)
        sibling, _, _ = fixture(other, True)
        (sibling.parent / "foreign_test.trb").write_text(sample)
        first, second = main.parent / "one_test.trb", main.parent / "two_test.trb"
        first.write_text(sample)
        (main.parent / "decoy_test.trb").write_text(sample.replace(
            "import { describe, expect, test } from trb/std/test", "# names without test imports"))
        with server([executable, "lsp", *args], project) as client:
            client.request("initialize", {"capabilities": {}}, 1)
            client.send("initialized", {})
            request_id = 2

            def verify(want):
                nonlocal request_id
                deadline = time.monotonic() + 5
                while True:
                    request_id += 1
                    rows = client.request("typerb/discoverTests", {}, request_id)
                    if sorted(rows, key=lambda item: item["id"]) == sorted(want, key=lambda item: item["id"]):
                        return
                    if time.monotonic() >= deadline:
                        raise AssertionError((want, rows))
                    time.sleep(0.1)

            def watched(kind):
                client.send("workspace/didChangeWatchedFiles", {
                    "changes": [{"uri": second.as_uri(), "type": kind}]})

            one = expected(first, sample, "same")
            verify(one)
            second.write_text(sample)
            watched(1)
            verify(one + expected(second, sample, "same"))
            changed = sample.replace('"same"', '"updated"')
            second.write_text(changed)
            watched(2)
            verify(one + expected(second, changed, "updated"))
            edited = changed.replace('"updated"', '"unsaved"')
            client.send("textDocument/didOpen", {"textDocument": {
                "uri": second.as_uri(), "languageId": "trb", "version": 1, "text": edited}})
            verify(one + expected(second, edited, "unsaved"))
            client.send("textDocument/didClose", {"textDocument": {"uri": second.as_uri()}})
            verify(one + expected(second, changed, "updated"))
            second.unlink()
            watched(3)
            verify(one)
            nested = sample.replace('describe("Totals") do', 'describe("Outer") do\n\tdescribe("Inner") do') + "end\n"
            second.write_text(nested)
            watched(1)
            deadline = time.monotonic() + 5
            while True:
                request_id += 1
                rows = [row for row in client.request("typerb/discoverTests", {}, request_id)
                        if row["uri"] == second.as_uri()]
                if [row["fullName"] for row in rows] == ["Outer", "Outer / Inner", "Outer / Inner / same"]:
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError(rows)
                time.sleep(0.1)
            assert rows[2]["parentId"] == rows[1]["id"] and rows[1]["parentId"] == rows[0]["id"]
            client.request("shutdown", None, 100000)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        print("configured editor test discovery, refresh and project isolation passed")


def runnable_modes(executable, configured):
    with tempfile.TemporaryDirectory(prefix="trb run lenses ") as tmp:
        root = Path(tmp).resolve()
        main, _, args = fixture(root, configured)
        source = "def main()\n\tputs(42)\nend\n"
        main.write_text(source)
        cases = [("trb", ""), ("ruby", ""), ("typescript", "node"), ("typescript", "bun")]
        if configured:
            cases.append(("typescript", "browser"))
        else:
            cases.append(("", ""))
        for mode, runtime in cases:
            if configured:
                config = {"name": "example", "mode": mode, "sourceDir": "src"}
                if runtime:
                    config["typescript"] = {"runtime": runtime}
                Path(args[-1]).write_text(json.dumps(config))
            else:
                args = (["--mode", mode] if mode else []) + (["--runtime", runtime] if runtime else []) + [str(main)]
            with server([executable, "lsp", *args], root) as client:
                caps = client.request("initialize", {"capabilities": {}}, 1)["capabilities"]
                client.send("initialized", {})
                doc = {"uri": main.as_uri()}
                client.send("textDocument/didOpen", {"textDocument": dict(
                    doc, version=1, languageId="trb", text=source)})
                lenses = client.request("textDocument/codeLens", {"textDocument": doc}, 2)
                if runtime == "browser":
                    assert "codeLensProvider" not in caps and lenses == [], (caps, lenses)
                else:
                    assert "codeLensProvider" in caps and len(lenses) == 1, (mode, runtime, lenses)
                    assert lenses[0]["command"]["command"] == "typerb.runProject", lenses
                client.request("shutdown", None, 3)
                client.send("exit", None)
                assert client.proc.wait(timeout=5) == 0


def member_session(executable, configured):
    with tempfile.TemporaryDirectory(prefix="trb-members-") as tmp:
        root = Path(tmp).resolve()
        main, _, args = fixture(root, configured)
        doc = {"uri": main.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": {}}, 1)
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(
                doc, version=1, languageId="trb", text=VALID)})
            client.diagnostics(doc["uri"], 1, nonempty=False)
            version = 1

            def query(body, method="completion", declarations="", expect_diagnostic=False):
                nonlocal version
                version += 1
                prefix, suffix = (declarations + "def main()\n\t" + body + "\nend\n").split("‸")
                source = prefix + suffix
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                    "contentChanges": [{"text": source}]})
                if expect_diagnostic:
                    assert client.diagnostics(doc["uri"], version, nonempty=True)
                return client.request("textDocument/" + method, {"textDocument": doc,
                    "position": document_point(source, len(prefix))}, 100 + version)

            for body in ['name := "Ada"\n\tname.upc‸', '"Ada".upc‸']:
                result = query(body)
                edit = next(item for item in result["items"] if item["label"] == "upcase")
                assert edit["detail"] == "upcase(): String" and edit["kind"] == 2, edit
                assert edit["textEdit"]["newText"] == "upcase()", edit

            # The pinned CLI predates live iteration and index receivers.
            if info.get("serverInfo", {}).get("name") == "TypeRB Native":
                # Methods are checked in a separate template program. No
                # constructor or call site should be necessary to edit them.
                for decl in [
                        "def display<T>(value: T, name: String)\n puts(name.upc‸)\nend\n",
                        "class User\n @name: String\n def initialize(name: String)\n"
                        "  @name = name\n end\n def upper(): String\n  return @name.upc‸\n end\nend\n",
                        "class User\n def name(): String\n  return \"Ada\"\n end\n"
                        " def upper(): String\n  return self.name().upc‸\n end\nend\n"]:
                    choices = query("", declarations=decl)["items"]
                    assert any(item["textEdit"]["newText"] == "upcase()" for item in choices), (decl, choices)
                for body in [
                        'name := "Ada"\n\tage: Integer := true\n\tname.upc‸',
                        'name := "Ada"\n\tunknown()\n\tname.upc‸',
                        'name := "Ada"\n\tother.\n\tname.upc‸',
                        'name := "Ada"\n\tname.upc‸\n\tputs(',
                        'name := "Ada"\n\tname.upc‸\n\tputs("',
                        'name := "Ada"\n\tname.upc‸\n\tother.']:
                    matches = query(body, expect_diagnostic=True)
                    assert matches["isIncomplete"], matches
                    assert [item["textEdit"]["newText"] for item in matches["items"]] == ["upcase()"], matches
                for body in [
                        'name := "Ada"\n\tname := 42\n\tname.upc‸',
                        'name := "Ada"\n\tname = 42\n\tname.upc‸',
                        'name := "Ada"\n\tif true\n\t\tname: Integer := "Ada"\n\t\tname.upc‸\n\tend',
                        'name := 42\n\tunknown()\n\tname.upc‸',
                        'name := 42\n\tname.upc‸\n\tputs(']:
                    assert not query(body)["items"], body
                names = 'names := ["Ada", "Grace"]\n\t'
                for body, label, insertion in [
                        (names + 'names.map { |name| name.upc‸ }', 'upcase', 'upcase()'),
                        (names + 'names.map { |name| name.upc‸', 'upcase', 'upcase()'),
                        (names + 'names.map { |word| wo‸ }', 'word', 'word'),
                        (names + 'names.each { |word| ‸ }', 'word', 'word'),
                        (names + 'value := true ? ["a"] : nam‸', 'names', 'names'),
                        (names + 'puts(\n\t\tnames.first().‸\n\t)', 'upcase', 'upcase()'),
                        (names + 'list := [\n\t\tnames[0].‸,\n\t\tnames[1]\n\t]', 'upcase', 'upcase()'),
                        (names + 'names[0].‸ # input', 'upcase', 'upcase()'),
                        (names + 'names.map { |word| "🍐 #{word.upc‸}" }', 'upcase', 'upcase()'),
                        (names + 'puts("hello #{names[0].upc‸', 'upcase', 'upcase()'),
                        (names + 'names.each do |name|\n\t\tname.upc‸\n\tend', 'upcase', 'upcase()'),
                        (names + 'names.map do |word|\n\t\tword.upc‸', 'upcase', 'upcase()'),
                        (names + 'names[0].downc‸', 'downcase', 'downcase()'),
                        (names + 'names.ma‸', 'map', 'map'),
                        (names + 'names.map.wi‸', 'with_index', 'with_index'),
                        (names + 'names.each_slice(2).wi‸', 'with_index', 'with_index'),
                        (names + 'names.map.with_index { |word, i| i.pos‸ }', 'positive?', 'positive?()'),
                        (names + 'names.‸', 'join', 'join'),
                        ('" Ada ".strip().upc‸', 'upcase', 'upcase()'),
                        ('" Ada ".upc‸ase()', 'upcase', 'upcase'),
                        ('"Ada".size().pos‸', 'positive?', 'positive?()'),
                        ('scores := {ada: 42}\n\tscores.keys().first().upc‸', 'upcase', 'upcase()'),
                        ('name: String? := nil\n\tname&.upc‸', 'upcase', 'upcase()')]:
                    items = query(body)["items"]
                    matches = [item for item in items if item["label"] == label]
                    assert len(matches) == 1 and matches[0]["textEdit"]["newText"] == insertion, (body, items)
                for declaration in [
                        "def select<T>(item: ‸)\nend\n",
                        "class User\n def self.show(name: ‸)\n end\nend\n",
                        "def show(name: Integer | ‸)\nend\n"]:
                    labels = {choice["label"] for choice in query("", declarations=declaration)["items"]}
                    assert "String" in labels and labels.isdisjoint({"Nil", "puts", "if"}), (declaration, labels)
                scoped = query("", declarations=(
                    "def closed<Other>(other: Other)\nend\n"
                    "class Box<Element>\n def wrap<Key>(value: ‸)\n end\nend\n"))
                parameters = {item["label"] for item in scoped["items"] if item["kind"] == 25}
                assert parameters == {"Key", "Element"}, scoped
                edit = query('value: Byt‸es? := nil')["items"][0]["textEdit"]
                assert edit["newText"] == "Bytes" and edit["range"]["end"]["character"] == 13, edit
                entry = query('puts("🍋" + "Ada".upc‸)')["items"][0]
                assert entry["textEdit"]["range"] == {
                    "start": {"line": 1, "character": 19}, "end": {"line": 1, "character": 22}}, entry
                assert not query('number := 42\n\tnumber.upc‸')["items"]
                for body in ['# name.upc‸', '"name.upc‸"', r'"literal \#{name.upc‸}"',
                             "'#{name.upc‸}'", '"#{name} name.upc‸"']:
                    assert not query('name := "Ada"\n\t' + body)["items"], body
                hover = query('name := "Ada"\n\tputs("🍐 #{name.upc‸ase()}")', "hover")
                assert "upcase(): String" in hover["contents"]["value"], hover
                hover = query('puts("Ada".upc‸ase())', "hover")
                assert "upcase(): String" in hover["contents"]["value"], hover
                identity = 'def identity<T>(value: T): T\n\treturn value\nend\n'
                for body, header, detail, active in [
                        ('puts(‸', '', 'puts(value: String | Integer | Boolean)', 0),
                        ('identity<String>(‸', identity, 'identity<String>(value: String): String', 0),
                        ('identity<Array<String>>(‸["Ada"])', identity,
                         'identity<Array<String>>(value: Array<String>): Array<String>', 0),
                        ('Process.run("echo", ‸["hello"])', 'import trb/std/process\n',
                         'run(command: String, args: Array<String>)', 1)]:
                    signature = query(body, "signatureHelp", header)
                    assert signature and signature["activeParameter"] == active, (body, signature)
                    assert signature["signatures"][0]["label"].startswith(detail), (body, signature)
                files = "import trb/std/file\nimport trb/std/path\n"
                choices = query("_text := File.‸", declarations=files)["items"]
                assert [item["label"] for item in choices] == ["open"], choices
                assert "*, mode: FileMode" in choices[0]["detail"], choices
                signature = query('_text := File.open(Path.new("sample"), ‸)', "signatureHelp", files)
                assert signature and signature["activeParameter"] == 1, signature
                assert len(signature["signatures"][0]["parameters"]) == 2, signature
                choices = query('_text := File.open(Path.new("sample"), mo‸)', declarations=files)["items"]
                assert any(item["textEdit"]["newText"] == 'mode: ' for item in choices), choices
                choices = query('File.‸', declarations="class File\nend\n")["items"]
                assert all(item["label"] != "open" for item in choices), choices
                process_header = 'import trb/std/process\n'
                for annotation in ['value: Process::‸? := nil', 'items: Array<Process::‸> := []',
                                   'value: Process::‸', 'mut items: Array<Process::‸',
                                   'value: Process::‸ # still editing']:
                    choices = query(annotation, declarations=process_header)["items"]
                    assert {item["label"] for item in choices} == {"Output", "Error"}, choices
                    assert all(item["kind"] == 7 and item["textEdit"]["newText"] == item["label"]
                               for item in choices), choices
                choices = query("output: Proc‸", declarations=process_header)["items"]
                assert {item["label"] for item in choices} == {"Process::Output", "Process::Error"}, choices
                partial = process_header + "def use(values: Array<Process::O‸\nend\n"
                choices = query("", declarations=partial)["items"]
                assert [item["label"] for item in choices] == ["Output"], choices
                choices = query("", declarations=process_header + "def use(value: Proc‸)\nend\n")["items"]
                assert {item["label"] for item in choices} == {"Process::Output", "Process::Error"}, choices
                choices = query("result: Pro‸::Output? := nil", declarations=process_header)["items"]
                assert [(item["textEdit"]["newText"], item["kind"]) for item in choices] == [("Process", 9)], choices
                alias = 'import { Process as Runner } from trb/std/process\n'
                choices = query("value: Runner::O‸utput? := nil", declarations=alias)["items"]
                assert len(choices) == 1 and choices[0]["textEdit"]["newText"] == "Output", choices
                assert choices[0]["textEdit"]["range"]["end"]["character"] == 22, choices
                hover = query("value: Runner::Ou‸tput? := nil\n\tputs(value == nil)", "hover", alias)
                assert "record Process::Output" in hover["contents"]["value"], hover
                choices = query("type_name: Run‸? := nil", declarations=alias)["items"]
                assert {item["label"] for item in choices} == {"Runner::Output", "Runner::Error"}, choices
                assert not query("value: Process.‸? := nil", declarations=process_header)["items"]
                choices = query("Process::ar‸", declarations=process_header)["items"]
                assert [item["textEdit"]["newText"] for item in choices] == ["argv()"], choices
                local = "module Catalog\n record Entry\n  name: String\n end\nend\n"
                choices = query("value: Catalog::‸? := nil", declarations=local)["items"]
                assert [item["label"] for item in choices] == ["Entry"], choices
                process = query('Process.‸', declarations='import trb/std/process\n')
                members = {item['label'] for item in process['items']}
                assert {'argv', 'environment', 'run', 'working_directory'} <= members, members
                assert {'Output', 'Error'} <= members, members
                assert not {'_run', 'new'} & members, members
                for separator in (".", "::"):
                    output = "Runner" + separator + "Output"
                    choices = query("Runner" + separator + "Ou‸", declarations=alias)["items"]
                    assert [(item["textEdit"]["newText"], item["kind"]) for item in choices] == [("Output", 7)], choices
                    choices = query(output + ".new(stdou‸)", declarations=alias)["items"]
                    assert any(item["textEdit"]["newText"] == "stdout: " for item in choices), choices
                    hover = query("Runner" + separator + "Ou‸tput.new()", "hover", alias)
                    assert "record Process::Output" in hover["contents"]["value"], hover
                hover = query('pu‸ts("Ada")', "hover")
                assert "puts(value:" in hover["contents"]["value"], hover
                help_ = query('puts("Ada".replace_all("a,", ‸"b"))', "signatureHelp")
                assert help_["activeParameter"] == 1, help_
                assert help_["signatures"][0]["parameters"] == [
                    {"label": "pattern: String"}, {"label": "replacement: String"}], help_
                for receiver, required, absent in [
                        ('"Ada"', {'chars', 'upcase', 'try_to_i', 'replace_all'}, {'push'}),
                        ('42', {'positive?', 'to_s', 'clamp'}, {'upcase'}),
                        ('0.5', {'round', 'to_i', 'finite?'}, {'even?'}),
                        ('true', {'to_s'}, {'size'}),
                        ('"Ada".to_bytes()', {'valid_utf8?', 'at'}, {'upcase'}),
                        ('["Ada"]', {'sort', 'join', 'each', 'map', 'select'}, {'keys'}),
                        ('[1]', {'sort', 'reduce', 'each_slice', 'include?'}, {'join'}),
                        ('(1..3)', {'to_a', 'map'}, {'sort_by'}),
                        ('{ada: 1}', {'each', 'keys', 'values', 'fetch'}, {'map'})]:
                    items = query(receiver + ".‸")["items"]
                    labels = {item["label"] for item in items}
                    assert len(items) == len(labels) and required <= labels and not labels & absent, (receiver, labels)
                declarations = """record User
  name: String
  age: Integer
end
class Box<T>
  readonly @label: String
  @_value: T
  def initialize(label: String, value: T)
    @label = label
    @_value = value
  end
  def read(): T
    return @_value
  end
  def _hidden(): T
    return @_value
  end
end
newtype Label = String do
  private new
  def self.parse(text: String): Label
    return self.new(text)
  end
  def text(): String
    return value()
  end
end
enum State
  Ready = "ready"
  Done = "done"
  def ready?(): Boolean
    return self == State::Ready
  end
end
enum Message
  Hello(text: String)
  Bye
end
module Greeter
  def self.greet(text: String): String
    return "Hi " + text
  end
  def self._hidden()
  end
end
def greet(who: String, *, prefix: String, loud: Boolean = false): String
  if loud
    return prefix + who.upcase()
  end
  return prefix + who
end
"""
                more = 'LIMIT := 2\ninterface Named\n  display(): String\nend\n' + declarations
                for expr, label, kind in [
                        ('Gre‸', 'Greeter', 9), ('Bo‸', 'Box', 7), ('Nam‸', 'Named', 8),
                        ('Sta‸', 'State', 13), ('La‸', 'Label', 7), ('LIM‸', 'LIMIT', 21),
                        ('value: Byt‸', 'Bytes', 7), ('value: Array<Us‸', 'User', 7),
                        ('pu‸', 'puts', 3), ('whi‸', 'while', 14)]:
                    result = query(expr, declarations=more)
                    assert any(item["label"] == label and item["kind"] == kind for item in result["items"]), (expr, result)
                    assert all("::" not in item["label"] and "$" not in item["label"] for item in result["items"]), result
                result = query("value: ‸", declarations=more)
                names = {item["label"] for item in result["items"]}
                assert {"User", "State", "String", "Box", "Named"} <= names, result
                assert not names & {"LIMIT", "puts", "greet", "Greeter", "if"}, result
                result = query('salutation := "Hi "\n\tgreet("Ada", prefix: salu‸)', declarations=more)
                assert any(item["label"] == "salutation" for item in result["items"]), result
                result = query("puts(LI‸MIT)", "hover", more)
                assert "LIMIT: Integer" in result["contents"]["value"], result
                for expr, expected, hidden in [
                        ('User', {'new': 'new(name: String, age: Integer): User'}, {'age', 'name'}),
                        ('Box<String>', {'new': 'new(label: String, value: String): Box<String>'}, {'read', 'label'}),
                        ('User.new(name: "Ada", age: 1)', {'name': 'String', 'age': 'Integer'}, {'new'}),
                        ('Box<String>.new("item", "Ada")', {'label': 'String', 'read': 'read(): String'},
                         {'initialize', '_hidden', '_value', 'new'}),
                        ('Label', {'parse': 'parse(text: String): Label'}, {'text', 'new'}),
                        ('Label.parse("Ada")', {'text': 'text(): String', 'value': 'value(): String'}, {'parse'}),
                        ('Greeter', {'greet': 'greet(text: String): String'}, {'_hidden'}),
                        ('State', {'from_raw': 'from_raw(value: String): Result<State, EnumValueError>'}, {'ready?', 'Ready'}),
                        ('State::Ready', {'ready?': 'ready?(): Boolean', 'raw_value': 'raw_value(): String'}, {'from_raw'})]:
                    result = query(expr + ".‸", declarations=declarations)
                    members = {item["label"]: item["detail"] for item in result["items"]}
                    assert expected.items() <= members.items() and not hidden & members.keys(), (expr, members)
                for expr, variants in [('State::‸', {'Ready', 'Done'}), ('State::Re‸', {'Ready'}),
                                       ('Message::‸', {'Hello', 'Bye'})]:
                    result = query(expr, declarations=declarations)
                    assert {item["label"] for item in result["items"]} == variants, result
                    for item in result["items"]:
                        assert item["kind"] == 20 and item["textEdit"]["newText"] == item["label"], item
                result = query('Message::Hello(‸"Ada")', "signatureHelp", declarations)
                assert result["signatures"][0]["label"] == "Hello(text: String): Message", result
                result = query('puts(State::Re‸ady.raw_value())', "hover", declarations)
                assert "State::Ready" in result["contents"]["value"], result
                result = query('User.new(age: ‸2, name: "Ada")', "signatureHelp", declarations)
                assert result["activeParameter"] == 1 and result["signatures"][0]["label"].endswith(": User"), result
                for body, expected in [
                        ('User.new(na‸', {'name:': 'name: '}),
                        ('User.new(age: 2, na‸)', {'name:': 'name: '}),
                        ('User.new(na‸me: "Ada", age: 2)', {'name:': 'name'}),
                        ('User.new(name: "Ada", na‸)', {}),
                        ('User.new(na‸, name: "Ada")', {}),
                        ('User.new(name: greet("A,", prefix: "Hi"), ag‸)', {'age:': 'age: '}),
                        ('greet("Ada", ‸)', {'prefix:': 'prefix: ', 'loud:': 'loud: '}),
                        ('greet("Ada", lo‸, loud: true)', {}),
                        ('greet("Ada", loud: true, lo‸)', {}),
                        ('greet(lo‸)', {}),
                        ('greet("Ada", prefix: lo‸)', {}),
                        ('greet("Ada", prefix: greet("Bob", lo‸))', {'loud:': 'loud: '})]:
                    items = query(body, declarations=declarations)["items"]
                    labels = {item["label"]: item["textEdit"]["newText"]
                              for item in items if item["label"].endswith(":")}
                    assert labels == expected, (body, labels)
                result = query('Box<String>.new("label", "Ada").re‸ad()', "hover", declarations)
                assert "read(): String" in result["contents"]["value"], result
                # Like check, both workspace kinds must accept library-only buffers.
                library = "def normalize(value: String): String\n\treturn value.upcase()\nend\n"
                version += 1
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                    "contentChanges": [{"text": library}]})
                assert not client.diagnostics(doc["uri"], version)
                assert not client.request("textDocument/codeLens", {"textDocument": doc}, 7001)
                position = document_point(library, library.index("upcase") + 3)
                result = client.request("textDocument/completion", {"textDocument": doc, "position": position}, 7002)
                assert [(item["label"], item["textEdit"]["newText"]) for item in result["items"]] == [("upcase", "upcase")], result
                result = client.request("textDocument/hover", {"textDocument": doc, "position": position}, 7003)
                assert "upcase(): String" in result["contents"]["value"], result
                version += 1
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                    "contentChanges": [{"text": "def main(value: String)\n\tputs(value)\nend\n"}]})
                errors = client.diagnostics(doc["uri"], version)
                assert errors and "main must take no parameters" in errors[0]["message"], errors
            assert main.read_text() == VALID
            client.request("shutdown", None, 10000)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        if info.get("serverInfo", {}).get("name") == "TypeRB Native":
            runnable_modes(executable, configured)
        print(f"{'configured' if configured else 'standalone'} member completion passed")


def rejected_rename(client, params, name, prefix):
    client.send("textDocument/rename", dict(params, newName=name), 70)
    error = client.receive(lambda m: m.get("id") == 70)["error"]
    assert error["code"] == -32803 and error["message"].startswith(prefix), error


def navigation(executable, configured):
    with tempfile.TemporaryDirectory(prefix="navigation ") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, configured)
        if configured:
            (main.parent / "other.trb").write_text('def greeting_text(): String\nreturn "other"\nend\n')
        document = {"uri": main.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            initialized = client.request("initialize", {"capabilities": {}}, 1)
            caps = initialized["capabilities"]
            client.send("initialized", {})
            for path in (main, helper):
                client.send("textDocument/didOpen", {"textDocument": dict(
                    uri=path.as_uri(), version=1, languageId="trb", text=path.read_text())})
                assert not client.diagnostics(path.as_uri(), 1)
            def pos(line, character):
                return {"line": line, "character": character}
            def span(line, first, last):
                return {"start": pos(line, first), "end": pos(line, last)}
            def ask(name, path=main, **params):
                return client.request("textDocument/" + name, dict(
                    textDocument={"uri": path.as_uri()}, **params), 2)
            def refs(line, col, declaration=True):
                return ask("references", position=pos(line, col), context={"includeDeclaration": declaration})
            call = pos(5, 20)
            found = [{"uri": path.as_uri(), "range": span(*bounds)} for path, bounds in (
                (helper, (4, 4, 17)), (main, (0, 19, 32)), (main, (5, 17, 30)))]
            assert refs(5, 20) == found
            assert refs(0, 21, False) == found[1:]
            assert ask("prepareRename", position=call) == {"range": span(5, 17, 30), "placeholder": "greeting_text"}
            assert ask("documentHighlight", position=call) == [
                {"range": r["range"], "kind": 1} for r in found[1:]]
            assert len(refs(4, 18)) == 4  # Field, constructor label and two reads.
            assert len(refs(3, 2)) == 3  # The parameter in helper is unrelated.
            assert not refs(4, 8)  # Inside the first emoji.
            # The pinned server only validates spelling. Native also checks
            # the complete candidate program for name collisions.
            if initialized.get("serverInfo", {}).get("name") == "TypeRB Native":
                rejected_rename(client, dict(textDocument=document, position=call), "main", "Rename rejected:")
            client.send("textDocument/rename", {"textDocument": document, "position": call,
                                               "newName": "if"}, 3)
            assert client.receive(lambda m: m.get("id") == 3)["error"]["code"] == -32602
            assert caps["semanticTokensProvider"]["legend"] == {
                "tokenTypes": ["type", "variable", "string", "number", "comment", "function", "method", "keyword"],
                "tokenModifiers": ["readonly"]}
            assert ask("semanticTokens/full")["data"] == [
                0,0,6,7,0, 0,9,8,0,0, 0,10,13,5,0, 2,0,3,7,0, 0,4,4,5,0,
                1,8,8,0,0, 0,9,3,6,0, 0,10,4,2,0, 1,1,4,5,0, 0,5,4,2,0,
                0,11,4,6,0, 1,1,4,5,0, 0,5,8,2,0, 0,11,13,5,0, 1,0,3,7,0]
            outline = ask("documentSymbol", helper)
            assert [(item["name"], item["kind"], item["detail"]) for item in outline] == [
                ("Greeting", 23, "record"), ("greeting_text", 12, "(row: Greeting): String")]
            assert outline[0]["children"][0]["selectionRange"] == span(1, 1, 5)
            assert ask("foldingRange") == [{"startLine": 2, "startCharacter": 0, "endLine": 6, "endCharacter": 3}]
            selection, = ask("selectionRange", positions=[call])
            for expected in (span(5, 17, 30), span(5, 0, 36),
                             {"start": pos(2, 0), "end": pos(6, 3)}, {"start": pos(0, 0), "end": pos(7, 0)}):
                assert selection["range"] == expected, selection
                selection = selection.get("parent")
            assert selection is None
            fields = client.request("workspace/symbol", {"query": "TeXt"}, 4)
            assert fields[-1]["containerName"] == "Greeting" and fields[-1]["name"] == "text"
            assert len(fields) == (3 if configured else 2), fields

            # Open edits use the latest buffer, even
            # when an older version arrives after the most recent didChange.
            def change(path, version, text):
                client.send("textDocument/didChange", {
                    "textDocument": {"uri": path.as_uri(), "version": version},
                    "contentChanges": [{"text": text}]})
            change(helper, 2, "# unsaved\n" + helper.read_text())
            assert not client.diagnostics(helper.as_uri(), 2)
            change(helper, 1, "def broken(")
            change(main, 3, "# shifted\n\n" + VALID)
            assert not client.diagnostics(main.as_uri(), 3)
            assert ask("rename", position=call, newName="changed") is None
            edit = ask("rename", position=pos(7, 20), newName="changed")
            assert set(edit["changes"]) == {main.as_uri(), helper.as_uri()}
            for path, skipped in ((main, 0), (helper, 1)):
                text = ("# shifted\n\n" + VALID) if path == main else ("# unsaved\n" + helper.read_text())
                lines = text.splitlines(True)
                for item in reversed(edit["changes"][path.as_uri()]):
                    start, end = (item["range"][k] for k in ("start", "end"))
                    line = start["line"]
                    assert line in ([5] if skipped else [2, 7])
                    raw = lines[line].encode("utf-16-le")
                    lhs, rhs = start["character"] * 2, end["character"] * 2
                    assert raw[lhs:rhs].decode("utf-16-le") == "greeting_text"
                    lines[line] = raw[:lhs].decode("utf-16-le") + item["newText"] + raw[rhs:].decode("utf-16-le")
                path.write_text("".join(lines))
            assert (main.read_text().count("changed"), helper.read_text().count("changed")) == (2, 1)
        subprocess.run([executable, "check", *args], cwd=root, check=True)
        print("Navigation and checked workspace edits passed", configured)


def shadowing(executable):
    with tempfile.TemporaryDirectory(prefix="lsp shadow ") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, False)
        document = {"uri": main.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            initialized = client.request("initialize", {"capabilities": {
                "workspace": {"workspaceEdit": {"documentChanges": True}}}}, 1)
            # Only Native negotiates versioned edits with the client.
            if initialized.get("serverInfo", {}).get("name") != "TypeRB Native":
                return
            client.send("initialized", {})
            text = ('LIMIT := 3\ndef main()\n row := "x"\n ["y"].each do |row|\n'
                    '  puts(row)\n end\n puts(row)\n puts(LIMIT)\nend\n')
            client.send("textDocument/didOpen", {"textDocument": dict(
                document, version=3, languageId="trb", text=text)})
            assert not client.diagnostics(main.as_uri(), 3)

            def edit(line, col, name):
                return client.request("textDocument/rename", {
                    "textDocument": document, "position": {"line": line, "character": col},
                    "newName": name}, 2)

            def lines(change):
                return [item["range"]["start"]["line"] for item in change["edits"]]

            for selected, column, expected in [(2, 2, [2, 6]), (4, 8, [3, 4])]:
                change, = edit(selected, column, "changed")["documentChanges"]
                assert change["textDocument"] == dict(document, version=3)
                assert lines(change) == expected, change

            symbols = client.request("textDocument/documentSymbol", {"textDocument": document}, 3)
            assert (symbols[0]["name"], symbols[0]["kind"]) == ("LIMIT", 14)
            # A closed helper has no editor version. The alias belongs to main.
            alias = VALID.replace("greeting_text }", "greeting_text as render }").replace(
                "greeting_text(row)", "render(row)")
            client.send("textDocument/didChange", {"textDocument": dict(document, version=4),
                                                   "contentChanges": [{"text": alias}]})
            assert not client.diagnostics(main.as_uri(), 4)
            exported, imported = edit(0, 21, "renamed")["documentChanges"]
            assert exported["textDocument"] == {"uri": helper.as_uri(), "version": None}
            assert lines(exported) == [4] and lines(imported) == [0]
            local, = edit(5, 18, "display")["documentChanges"]
            assert local["textDocument"] == dict(document, version=4)
            assert lines(local) == [0, 5]

            # Leading underscores waive required use, not lexical identity.
            # Renaming the outer parameter must leave both occurrences inside
            # the iterator alone, even if the result would still type-check.
            for version, (header, outer) in enumerate([
                    ("def show(_person: Integer)\n", 0),
                    ("def show()\n _person := 1\n", 1)], 5):
                source = (header + ' ["Ada"].each do |_person|\n  puts(_person)\n end\n'
                          ' puts(_person)\nend\n\ndef main()\nend\n')
                client.send("textDocument/didChange", {"textDocument": dict(document, version=version),
                    "contentChanges": [{"text": source}]})
                assert not client.diagnostics(main.as_uri(), version)
                for selected, expected in [(outer, [outer, outer + 4]), (outer + 4, [outer, outer + 4]),
                                           (outer + 1, [outer + 1, outer + 2]), (outer + 2, [outer + 1, outer + 2])]:
                    column = source.splitlines()[selected].index("_person") + 1
                    changed, = edit(selected, column, "renamed")["documentChanges"]
                    assert changed["textDocument"] == dict(document, version=version)
                    assert lines(changed) == expected, (selected, changed)

            # The capture inside fn points to the iterator, including when
            # an outer function parameter has the same spelling.
            for version, name in enumerate(["person", "_person"], 7):
                source = (f"def show({name}: Integer)\n"
                          f' ["Ada"].each do |{name}|\n'
                          "  label := fn(): String\n"
                          f"   return {name}\n"
                          "  end\n"
                          f"  puts(label() + {name})\n"
                          " end\n"
                          f" puts({name})\n"
                          "end\n\ndef main()\n show(3)\nend\n")
                client.send("textDocument/didChange", {"textDocument": dict(document, version=version),
                    "contentChanges": [{"text": source}]})
                assert not client.diagnostics(main.as_uri(), version)
                for selected in (0, 1, 3, 5, 7):
                    column = source.splitlines()[selected].index(name) + 1
                    changed, = edit(selected, column, "renamed")["documentChanges"]
                    expected = [0, 7] if selected in (0, 7) else [1, 3, 5]
                    assert lines(changed) == expected, (selected, changed)
            assert main.read_text() == VALID
        print("Shadowing, aliases and versioned edits passed")


def checked_rename(executable):
    with tempfile.TemporaryDirectory(prefix="checked rename ") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, True)
        test = main.with_name("helper_test.trb")
        other = main.with_name("other.trb")
        helper.write_text('def greet(): String\n return "hello"\nend\n')
        other.write_text('import { greet } from helper\ndef another(): String\n return greet()\nend\n')
        test.write_text('import { greet } from helper\nimport { describe, test, expect } from trb/std/test\n'
                        'describe("Greeting") do\n test("message") do\n  expect(greet()).to_equal("hello")\n end\nend\n')
        main.write_text('''import { greet } from helper
LIMIT := 3
record Row; text: String; end; record Other; text: String; end
def make(): Row
 return Row.new(text: "ok")
end
class Reader
 @number: Integer
 def initialize(number: Integer)
  @number = number
 end
 def read(): Integer
  return @number
 end
 def self.bonus(*, extra: Integer): Integer
  return extra
 end
 def again(): Integer
  return self.read()
 end
end
def read(): Integer
 return 7
end
def add(a: Integer, *, extra: Integer): Integer
 return a + extra
end
def main()
 name := greet()
 r := make()
 rows := [r]
 puts(Other.new(text: "other").text)
 puts("🍋 #{name} #{r.text}")
 puts(make().text)
 puts(rows[0].text)
 yes := [1].size() == 1
 puts(yes ? LIMIT : 0)
 puts(add(1, extra: 2))
 c := Reader.new(4)
 puts(c.read() + c.again() + read() + Reader.bonus(extra: 1))
end
''')
        paths = [main, helper, other, test]
        documents = {p.as_uri(): p.read_text() for p in paths}
        edits = {uri: [] for uri in documents}
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": {}}, 1)
            if info.get("serverInfo", {}).get("name") != "TypeRB Native":
                return
            client.send("initialized", {})

            def open_file(path, text):
                client.send("textDocument/didOpen", {"textDocument": {
                    "uri": path.as_uri(), "version": 1, "text": text, "languageId": "trb"}})
                assert not client.diagnostics(path.as_uri(), 1)

            def params(needle, name):
                prefix = documents[main.as_uri()].split(needle, 1)[0] + needle.split(name, 1)[0]
                return {"textDocument": {"uri": main.as_uri()}, "position": {
                    "line": prefix.count("\n"),
                    "character": len(prefix.rsplit("\n", 1)[-1].encode("utf-16-le")) // 2}}

            def references(at):
                return client.request("textDocument/references",
                                      dict(at, context={"includeDeclaration": True}), 2)

            open_file(main, documents[main.as_uri()])
            greet = params("name := greet", "greet")
            assert len(references(greet)) == 7
            documents[test.as_uri()] = "# unsaved\n" + test.read_text()
            open_file(test, documents[test.as_uri()])
            for needle, name, replacement, count in [
                ("name := greet", "greet", "welcome", 7),
                ("🍋 #{name", "name", "message", 2),
                ("#{r.text", "text", "label", 5),
                ("? LIMIT", "LIMIT", "BOUND", 2),
                ("extra: 2", "extra", "more", 3),
                ("extra: 1", "extra", "score", 3),
                ("c.read", "read", "fetch", 3),
                ("+ read()", "read", "single", 2),
                ("Reader.bonus", "bonus", "point", 2),
            ]:
                at = params(needle, name)
                found = references(at)
                assert len(found) == count, (name, found)
                result = client.request("textDocument/rename", dict(at, newName=replacement), 3)
                assert result, name
                changes = result["changes"]
                assert sum(map(len, changes.values())) == count
                for item in found:
                    edit = {"range": item["range"], "newText": replacement}
                    assert edit in changes[item["uri"]]
                    edits[item["uri"]].append((name, edit))
            # A collision that exists only in the unsaved test must stop the edit.
            client.send("textDocument/didChange", {
                "textDocument": {"uri": test.as_uri(), "version": 2},
                "contentChanges": [{"text": test.read_text() + 'def welcome(): Integer\n return 1\nend\n'}]})
            assert not client.diagnostics(test.as_uri(), 2)
            rejected_rename(client, greet, "welcome", "Rename rejected:")
            client.send("textDocument/didChange", {
                "textDocument": {"uri": test.as_uri(), "version": 3},
                "contentChanges": [{"text": "def broken("}]})
            rejected_rename(client, greet, "welcome", "Fix the project before renaming:")

        for path in paths:
            lines = documents[path.as_uri()].splitlines(keepends=True)
            def order(pair):
                start = pair[1]["range"]["start"]
                return start["line"], start["character"]
            for old, item in sorted(edits[path.as_uri()], key=order, reverse=True):
                start, end = (item["range"][k] for k in ("start", "end"))
                i = start["line"]
                raw = lines[i].encode("utf-16-le")
                a, b = 2 * start["character"], 2 * end["character"]
                assert raw[a:b].decode("utf-16-le") == old
                lines[i] = raw[:a].decode("utf-16-le") + item["newText"] + raw[b:].decode("utf-16-le")
            path.write_text("".join(lines))
        for command in ("check", "run", "test"):
            result = subprocess.run([executable, command], cwd=root, capture_output=True, text=True, timeout=90)
            assert result.returncode == 0, (command, result.stderr, result.stdout)
            if command == "run":
                assert result.stdout == "other\n🍋 hello ok\nok\nok\n3\n3\n16\n", result.stdout
        print("Checked rename across expressions and test modules passed")


def extension_host(executable, vscode, extension):
    with tempfile.TemporaryDirectory(prefix="trb-editor-host-") as tmp:
        stage = Path(tmp).resolve()
        root = stage / "workspace"
        for name, configured in (("project", True), ("standalone", False)):
            folder = root / name
            folder.mkdir(parents=True)
            fixture(folder, configured)
        project = root / "repl project"
        (project / "src").mkdir(parents=True)
        (project / "trbconfig.jsonc").write_text(json.dumps({
            "name": "example", "mode": "trb", "sourceDir": "src"}))
        (project / "src" / "main.trb").write_text('def main()\n\tputs("run-entry")\nend\n')
        settings = root / ".vscode"
        settings.mkdir()
        (settings / "settings.json").write_text(json.dumps({
            "typerb.server.path": str(executable), "files.autoSave": "off",
            "terminal.integrated.env.osx": {"TRBN_HISTORY": str(root / "history.json")},
            "terminal.integrated.env.linux": {"TRBN_HISTORY": str(root / "history.json")}
        }))
        suite = Path(__file__).with_name("native-lsp-vscode-test.cjs").resolve()
        subprocess.run([vscode, "--new-window", "--disable-gpu", "--skip-welcome",
                        "--disable-workspace-trust", "--disable-updates",
                        "--user-data-dir", str(stage / "profile"),
                        "--extensions-dir", str(stage / "extensions"),
                        f"--extensionDevelopmentPath={extension}", f"--extensionTestsPath={suite}",
                        str(root)], check=True, timeout=120)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--vscode", type=Path, help="VS Code application executable")
    parser.add_argument("--extension", type=Path, help="built official TypeRB extension directory")
    args = parser.parse_args()
    if bool(args.vscode) != bool(args.extension):
        parser.error("--vscode and --extension must be supplied together")
    for configured in (True, False):
        navigation(args.executable.resolve(), configured)
        exercise(args.executable.resolve(), configured)
        semantic_session(args.executable.resolve(), configured)
        member_session(args.executable.resolve(), configured)
    shadowing(args.executable.resolve())
    checked_rename(args.executable.resolve())
    discovery_session(args.executable.resolve())
    if args.vscode:
        extension_host(args.executable.resolve(), args.vscode.resolve(), args.extension.resolve())
