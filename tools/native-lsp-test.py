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
        settings = root / ".vscode"
        settings.mkdir()
        (settings / "settings.json").write_text(json.dumps({
            "typerb.server.path": str(executable), "files.autoSave": "off"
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
    shadowing(args.executable.resolve())
    checked_rename(args.executable.resolve())
    discovery_session(args.executable.resolve())
    if args.vscode:
        extension_host(args.executable.resolve(), args.vscode.resolve(), args.extension.resolve())
