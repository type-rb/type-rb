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
        self.write(packet)

    def write(self, packet):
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


def imported_diagnostics(executable, configured):
    with tempfile.TemporaryDirectory(prefix="trb-imported-diagnostics-") as tmp:
        root = Path(tmp).resolve()
        main, helper, arguments = fixture(root, configured)
        source = ('import { answer } from "./helper.trb"\n\n'
                  'def main()\n\tputs(answer() + 1)\nend\n')
        valid = 'def answer(): Integer\n\treturn 41\nend\n'
        invalid = valid.replace("Integer", "MissingType")
        main.write_text(source)
        helper.write_text(invalid)
        document = {"uri": main.as_uri()}
        imported = {"uri": helper.as_uri()}
        with server([executable, "lsp", *arguments], root) as client:
            client.request("initialize", {"capabilities": {}, "rootUri": root.as_uri()}, 1)
            client.send("initialized", {})

            def opened(file, version, text):
                client.send("textDocument/didOpen", {"textDocument": dict(
                    file, version=version, languageId="trb", text=text)})

            def change(file, version, text):
                client.send("textDocument/didChange", {
                    "textDocument": dict(file, version=version), "contentChanges": [{"text": text}]})

            def write(text, event=2):
                helper.write_text(text)
                client.send("workspace/didChangeWatchedFiles", {"changes": [dict(imported, type=event)]})

            # A closed file has no document version. Version zero is a real buffer.
            opened(document, 1, source)
            errors = client.diagnostics(helper.as_uri(), None, True)
            assert any("MissingType" in item["message"] for item in errors), errors
            write(valid)
            client.diagnostics(helper.as_uri(), None, False)
            write(invalid)
            client.diagnostics(helper.as_uri(), None, True)
            opened(imported, 0, valid)
            client.diagnostics(helper.as_uri(), 0, False)
            client.send("textDocument/didClose", {"textDocument": imported})
            client.diagnostics(helper.as_uri(), None, True)

            if not configured:
                change(document, 2, "def main()\n\tputs(1)\nend\n")
                client.diagnostics(helper.as_uri(), None, False)
                helper.unlink()
                opened(imported, 1, 'def answer(): String\n\treturn "overlay"\nend\n')
                files = client.request("typerb/fileRootFiles", {}, 2)
                assert set(files) == {str(main)}, files
                change(document, 3, source)
                client.diagnostics(main.as_uri(), 3, True)
                files = client.request("typerb/fileRootFiles", {}, 3)
                assert set(files) == {str(main), str(helper)}, files
                change(imported, 2, valid)
                client.diagnostics(main.as_uri(), 3, False)
                assert not helper.exists()
                client.send("textDocument/didClose", {"textDocument": imported})
                client.diagnostics(main.as_uri(), 3, True)
                write(valid, 1)
                client.diagnostics(main.as_uri(), 3, False)

            client.request("shutdown", None, 4)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        print(f"{'configured' if configured else 'standalone'} imported diagnostics passed")


def document_point(text, offset):
    lines = text[:offset].split("\n")
    return {"line": len(lines) - 1, "character": len(lines[-1].encode("utf-16-le")) // 2}


def on_type_session(executable, configured):
    with tempfile.TemporaryDirectory(prefix="trb-indent-") as tmp:
        root = Path(tmp).resolve()
        main, _, args = fixture(root, configured)
        doc = {"uri": main.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": {}}, 1)
            provider = info["capabilities"].get("documentOnTypeFormattingProvider")
            if info.get("serverInfo", {}).get("name") != "TypeRB Native" and not provider:
                return  # The pinned reference does not advertise this method.
            assert provider, info
            assert provider["firstTriggerCharacter"] == "\n", provider
            assert set(provider["moreTriggerCharacter"]) == {")", "]", "}"}, provider
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(doc, version=1, languageId="trb", text=VALID)})

            def check(version, marked, trigger, expected, spaces=True, width=2):
                prefix, suffix = marked.split("‸")
                source = prefix + suffix
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                    "contentChanges": [{"text": source}]})
                params = {"textDocument": doc, "position": document_point(source, len(prefix)), "ch": trigger,
                          "options": {"insertSpaces": spaces, "tabSize": width}}
                actual = client.request("textDocument/onTypeFormatting", params, version)
                wanted = []
                if expected is not None:
                    start = prefix.rfind("\n") + 1
                    body = len(source) - len(source[start:].lstrip(" \t"))
                    wanted.append({"range": {"start": document_point(source, start), "end": document_point(source, body)},
                                   "newText": expected})
                assert actual == wanted, (marked, trigger, actual, wanted)

            check(2, 'def main()\n‸', "\n", "\t", False)
            check(3, 'def main()\r\n\tputs("🍐")\r\n ‸# keep  this\r\nend\r\n', "\n", "    ", True, 4)
            check(4, 'def show(\n  ‸name: String,\n): String', "\n", "    ")
            check(5, 'def show(\nname: String,\n    )‸: String', ")", "  ")
            check(6, 'def main()\n  items := [\n    "Ada",\n]‸\nend', "]", "  ")
            check(7, 'def main()\n  row := {\n    name: "Ada",\n   }‸', "}", "  ")
            check(8, 'def show(ok: Boolean)\nreturn if ok\n‸', "\n", "  ")
            check(9, 'def main()\n name := "a" + # suffix\n‸', "\n", "    ")
            check(10, 'def main()\n  if true\n  puts("x")\n    ‸else', "\n", "  ")
            check(11, 'def main()\n  ‸', "\n", None)
            check(12, 'def main()\n  puts(")")‸', ")", None)
            check(13, 'def main()\n  value := "literal\n     ‸', "\n", None)
            check(14, 'def main()\n   )‸', "]", None)
            check(15, 'def main()\n ‸', "\n", None, True, 0)
            check(16, 'def main()\n‸', "x", None)
            check(17, 'def main()\n  # }‸', "}", None)
            check(18, 'def main()\n  if true\n     ‸', "\n", "\t\t", False)
            check(19, "def main()\n  return <<~SQL\n    ‸", "\n", None)
            check(20, "def main()\n  return <<SQL\n    ‸SELECT 1\nSQL\nend", "\n", None)
            check(21, "def main()\n  query := <<-'SQL'\n    ‸SQL\nend", "\n", None)
            check(22, "def main()\n  query := <<~SQL\n(\"select\")\nSQL\n    ‸puts(query)", "\n", "  ")
            check(23, "def main()\n  text := %q{hello\n    ‸world}", "\n", None)
            check(24, "def main()\n  text := %Q(one (two) \\)\n   ‸three)", "\n", None)
            check(25, "def main()\n  text := %w[hello\n   ‸world]", "\n", None)
            check(26, "def main()\n  text := `message\n     ‸text`", "\n", None)
            check(27, "def main()\n  t := \"hello <<~SQL\"\n   ‸puts(t)", "\n", "  ")
            check(28, "def main()\n  # <<~SQL\n   ‸puts(\"ok\")", "\n", "  ")
            check(29, "def main()\n  t := 3 % 2\n   ‸puts(t)", "\n", "  ")
            check(30, "def main()\n    ‸end", "\n", "")
            client.send("textDocument/didClose", {"textDocument": doc})
            client.request("shutdown", None, 31)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        assert main.read_text(encoding="utf-8") == VALID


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

            def lenses(path, cases):
                nonlocal request_id
                request_id += 1
                got = client.request("textDocument/codeLens", {"textDocument": {"uri": path.as_uri()}}, request_id)
                actions = [("▶ Run Test", "typerb.runTest"), ("Debug Test", "typerb.debugTest")]
                want = [{"range": case["range"], "command": {
                    "title": title, "command": command, "arguments": [path.as_uri(), case["fullName"]]}}
                        for case in cases if case["kind"] == "test" for title, command in actions]
                assert got == want, (got, want)

            one = expected(first, sample, "same")
            verify(one)
            lenses(first, one)
            lenses(first.with_name("decoy_test.trb"), [])
            lenses(sibling.with_name("foreign_test.trb"), [])
            second.write_text(sample)
            watched(1)
            verify(one + expected(second, sample, "same"))
            changed = sample.replace('"same"', '"updated"')
            second.write_text(changed)
            watched(2)
            verify(one + expected(second, changed, "updated"))
            edited = changed.replace('"updated"', '"未保存 🍋"')
            client.send("textDocument/didOpen", {"textDocument": {
                "uri": second.as_uri(), "languageId": "trb", "version": 1, "text": edited}})
            unsaved = expected(second, edited, "未保存 🍋")
            verify(one + unsaved)
            lenses(second, unsaved)
            client.send("textDocument/didClose", {"textDocument": {"uri": second.as_uri()}})
            verify(one + expected(second, changed, "updated"))
            lenses(second, expected(second, changed, "updated"))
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
            lenses(second, rows)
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
        tests = main.with_name("mode_test.trb")
        tests.write_text('import { describe, test, expect } from trb/std/test\n'
                         'describe("A") do\n\ttest("one") { expect(1).to_equal(1) }\nend\n'
                         'describe("B") do\n\ttest("two") { expect(2).to_equal(2) }\nend\n')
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
                rows = client.request("textDocument/codeLens", {"textDocument": {"uri": tests.as_uri()}}, 3)
                if configured and runtime != "browser":
                    assert rows == [{"range": {"start": {"line": 1, "character": 0}, "end": {"line": 3, "character": 3}},
                                     "command": {"title": "▶ Run Test File", "command": "typerb.runTestFile",
                                                 "arguments": [tests.as_uri()]}}], (mode, runtime, rows)
                else:
                    assert rows == [], (mode, runtime, rows)
                client.request("shutdown", None, 4)
                client.send("exit", None)
                assert client.proc.wait(timeout=5) == 0


def project_import_checks(client, main, query):
    src = main.parent
    helper = src / "helper.trb"
    saved = helper.read_text()
    text = saved + "\nrecord LocalDraft\n\tid: Integer\nend\n"
    client.send("textDocument/didOpen", {"textDocument": dict(
        uri=helper.as_uri(), version=1, languageId="trb", text=text)})
    assert not client.diagnostics(helper.as_uri(), 1, nonempty=False)
    (src / "dates.trb").write_text(
        "record Date\n\tday: Integer\nend\n\nrecord Same\n\tx: String\nend\n"
        "\ndef welcome(): String\n\treturn \"Hi\"\nend\n\ndef _internal()\nend\n")
    (src / "other.trb").write_text("record Same\n\ty: String\nend\n")
    (src / "values").mkdir()
    (src / "values/index.trb").write_text("record ValueRow\n\tlabel: String\nend\n")
    (src / "other_test.trb").write_text("record TestOnly\n\tid: Integer\nend\n")
    for body, label, insertion, statement in [
            ("Gree‸", "Greeting", "Greeting", "import { Greeting } from helper"),
            ("Greeting.ne‸", "new", "new", "import { Greeting } from helper"),
            ("Greeting.new(te‸)", "text:", "text: ", "import { Greeting } from helper"),
            ("greeti‸", "greeting_text", "greeting_text", "import { greeting_text } from helper"),
            ("welco‸", "welcome", "welcome()", "import { welcome } from dates"),
            ("welcome().upc‸", "upcase", "upcase()", "import { welcome } from dates"),
            ("LocalDr‸", "LocalDraft", "LocalDraft", "import { LocalDraft } from helper"),
            ("ValueR‸", "ValueRow", "ValueRow", "import { ValueRow } from values")]:
        items = query(body)["items"]
        matches = [item for item in items if item["label"] == label]
        assert len(matches) == 1, (body, items)
        item = matches[0]
        assert item["textEdit"]["newText"] == insertion, item
        assert [edit["newText"] for edit in item["additionalTextEdits"]] == [statement + "\n"], item
    for body, label in [("Da‸", "Date"), ("Date.ne‸", "new"), ("Sam‸", "Same"),
                        ("_inte‸", "_internal"), ("TestOn‸", "TestOnly")]:
        assert label not in {item["label"] for item in query(body)["items"]}, body
    header = "import { Greeting as Row } from helper\n"
    assert not query("Greeting.ne‸", declarations=header)["items"]
    item = next(i for i in query("Row.ne‸", declarations=header)["items"] if i["label"] == "new")
    assert "additionalTextEdits" not in item, item
    client.send("textDocument/didClose", {"textDocument": {"uri": helper.as_uri()}})
    assert not query("LocalDr‸")["items"]
    assert helper.read_text() == saved

    # While moving a module between the two legal root layouts, neither
    # ambiguous export may be offered. Other modules must stay usable.
    index = src / "values/index.trb"
    sibling = src / "values.trb"
    for path, contents in [(index, index.read_text()),
                           (sibling, "record SameRoot\n\tlabel: String\nend\n")]:
        client.send("textDocument/didOpen", {"textDocument": dict(
            uri=path.as_uri(), version=1, languageId="trb", text=contents)})
    conflict = client.receive(lambda msg: msg.get("method") == "textDocument/publishDiagnostics"
        and msg["params"]["uri"] in {index.as_uri(), sibling.as_uri()}
        and msg["params"]["diagnostics"])["params"]["diagnostics"]
    assert conflict[0]["code"] == "TRBN4003" and "same import root" in conflict[0]["message"], conflict

    def unaffected():
        for body, label in [("Gree‸", "Greeting"), ("Greeting.ne‸", "new"),
                            ('name := "Ada"\n\tname.upc‸', "upcase"), ("Date.ne‸", None)]:
            items = query(body)["items"]
            if label is None:
                assert not items, (body, items)
            else:
                assert label in {item["label"] for item in items}, (body, items)
        items = query("", declarations="import { Gree‸ } from helper\n")["items"]
        assert "Greeting" in {item["label"] for item in items}, items

    unaffected()
    for body in ["ValueR‸", "SameR‸"]:
        assert not query(body)["items"], body
    for path in [sibling, index]:
        client.send("textDocument/didClose", {"textDocument": {"uri": path.as_uri()}})
    assert any(i["label"] == "ValueRow" for i in query("ValueR‸")["items"])

    # Retain completed declarations above an unfinished one in a separate
    # editor. Published diagnostics must still report that unfinished code.
    draft = src / "draft.trb"
    broken = "record PendingRow\n\tlabel: String\nend\n\ndef unfinished("
    client.send("textDocument/didOpen", {"textDocument": dict(
        uri=draft.as_uri(), version=1, languageId="trb", text=broken)})
    assert client.diagnostics(draft.as_uri(), 1, nonempty=True)[0]["code"] == "TRBN4002"
    unaffected()
    assert any(i["label"] == "PendingRow" for i in query("PendingR‸")["items"])
    assert any(i["label"] == "new" for i in query("PendingRow.ne‸")["items"])
    client.send("textDocument/didClose", {"textDocument": {"uri": draft.as_uri()}})
    assert not query("PendingR‸")["items"]
    assert not sibling.exists() and not draft.exists()


def import_action_session(executable, configured):
    with tempfile.TemporaryDirectory(prefix="trb-actions-") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, configured)
        doc = {"uri": main.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": {}}, 1)
            if info.get("serverInfo", {}).get("name") != "TypeRB Native":
                return
            assert info["capabilities"]["codeActionProvider"]
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(
                doc, version=1, languageId="trb", text=VALID)})
            client.diagnostics(doc["uri"], 1, nonempty=False)
            version = 1

            def update(text, invalid=True):
                nonlocal version
                version += 1
                changes = [text] if isinstance(text, dict) else [{"text": text}]
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                    "contentChanges": changes})
                return client.diagnostics(doc["uri"], version, nonempty=invalid)

            def actions(selection, diagnostics=(), only=None):
                context = {"diagnostics": diagnostics}
                if only is not None:
                    context["only"] = only
                return client.request("textDocument/codeAction", {
                    "textDocument": doc, "range": selection, "context": context}, 200 + version)

            def point(text, at):
                pos = document_point(text, at)
                return {"start": pos, "end": pos}

            # Applying a member and its inferred import must give the
            # checker exactly the same bindings as the completion query.
            def complete(example, label, insertion, statement):
                before, after = example.split("‸")
                source = before + after
                update(source)
                params = {"textDocument": doc, "position": document_point(source, len(before))}
                result = client.request("textDocument/completion", params, 5000 + version)
                matches = [item for item in result["items"] if item["label"] == label]
                assert len(matches) == 1, (example, result)
                item = matches[0]
                edit = item["textEdit"]
                assert edit["newText"] == insertion, item
                if not statement:
                    assert not item.get("additionalTextEdits"), item
                    return
                needed = {"range": point(source, 0), "newText": statement + "\n"}
                assert item["additionalTextEdits"] == [needed], item
                update({"range": edit["range"], "text": edit["newText"]})
                assert not update({"range": needed["range"], "text": needed["newText"]}, False)
                assert main.read_text() == VALID

            calendar = "import { Date } from trb/std/time"
            for example in (
                    "def display(day: Date)\n\tputs(day.ye‸)\nend\n",
                    "alias Birthday = Date\ndef display(day: Birthday)\n\tputs(day.ye‸)\nend\n",
                    "def display(days: Array<Date>)\n\tputs(days[0].ye‸)\nend\n",
                    "def display(days: Array<Date>)\n\tdays.map { |day| day.ye‸ }\nend\n",
                    "def main()\n\td := Date.new(2025, 1, 2)\n\tday := d\n\tputs(day.ye‸)\nend\n"):
                complete(example, "year", "year()", calendar)
            complete("def display(day: Date)\n\tputs(day.year().to_s().upc‸)\nend\n",
                     "upcase", "upcase()", calendar)
            complete("def today(): Date\n\treturn Date.new(2025, 1, 2)\nend\n"
                     "def main()\n\tputs(today().year().to_s().upc‸)\nend\n",
                     "upcase", "upcase()", calendar)
            complete("def display(out: Process::Output)\n\tputs(out.stdo‸)\nend\n",
                     "stdout", "stdout", "import trb/std/process")
            complete("def display(day: Date, name: String)\n\tputs(name.upc‸)\nend\n",
                     "upcase", "upcase()", "")
            complete('def display(day: Date)\n\t["Ada"].map { |day| day.upc‸ }\nend\n',
                     "upcase", "upcase()", "")
            if configured:
                complete("def display(row: Greeting)\n\tputs(row.te‸)\nend\n",
                         "text", "text", "import { Greeting } from helper")

            def repair(text, target, insertion, at=0, skip_literal=False):
                errors = update(text)
                start = text.rindex(target) if skip_literal else text.index(target)
                if skip_literal:
                    assert not actions(point(text, text.index(target)), errors)
                expected = {"start": document_point(text, start),
                            "end": document_point(text, start + len(target))}
                assert errors[0]["range"] == expected, (text, errors)
                fix, = actions(expected, errors)
                edit = {"range": point(text, at), "text": insertion}
                assert fix == {"title": "Add import for " + target.split("::")[0], "kind": "quickfix",
                    "edit": {"changes": {doc["uri"]: [{"range": edit["range"], "newText": insertion}]}}}, fix
                assert actions(point(text, start + len(target)), only=["quickfix"]) == [fix]
                assert not actions(point(text, start - 1), errors)
                assert not actions(expected, errors, ["source.organizeImports"])
                assert not actions(expected, errors, [])
                assert not update(edit, False)
                assert not actions(expected, errors), "stale diagnostic recreated a resolved import"
                assert main.read_text() == VALID

            repair("def display(out: Process::Output)\n\tputs(out.stdout)\nend\n",
                   "Process::Output", "import trb/std/process\n")
            header = "# calendar\r\n"
            repair(header + 'def main()\r\n\tputs("📆" + Date.new(2025, 1, 2).year().to_s())\r\nend\r\n',
                   "Date", "import { Date } from trb/std/time\r\n", len(header))
            header = "import {\n  TimeOfDay as Clock,\n} from trb/std/time\n"
            repair(header + "def display(day: Date, clock: Clock)\n\tputs(day.year())\nend\n",
                   "Date", ",\n  Date", header.index("Clock,") + len("Clock"))
            repair("def ok(): Result<Integer, String>\n\treturn Result<Integer, String>::Ok(1)\nend\n",
                   "Result", "import trb/std/result\n")
            repair("def display(days: Array<Date>)\n\tputs(days.size())\nend\n",
                   "Date", "import { Date } from trb/std/time\n")
            repair("alias Birthday = Date\ndef main()\nend\n",
                   "Date", "import { Date } from trb/std/time\n")
            repair("alias Output = Process::Output\ndef main()\nend\n",
                   "Process::Output", "import trb/std/process\n")
            repair("def main()\n\tf := now\n\tf()\nend\n", "now", "import { now } from trb/std/time\n")
            for target, method in (("Date", "year"), ("Array<Date>", "size")):
                text = f"alias Local = {target}\ndef inspect(value: Local)\n\tputs(value.{method}())\nend\n"
                errors = update(text)
                fix, = actions(errors[0]["range"])
                assert fix["title"] == "Add import for Date", fix
                assert actions(point(text, text.index("Date") + 1)) == [fix]
                assert not actions(point(text, text.index("Local")))
                edit, = fix["edit"]["changes"][doc["uri"]]
                assert not update({"range": edit["range"], "text": edit["newText"]}, False)
            repair("def main()\n\tnow()\nend\n", "now", "import { now } from trb/std/time\n")
            repair('def main()\n\tputs("Date 🌕 #{Date.new(2025, 1, 2).year().to_s()}")\nend\n',
                   "Date", "import { Date } from trb/std/time\n", skip_literal=True)
            repair('def main()\r\n\tputs("🌕 #{Path.new("file").to_s()}")\r\nend\r\n',
                   "Path", "import trb/std/path\r\n")
            repair('def main()\n\tputs("#{Process.argv().size().to_s()}")\nend\n',
                   "Process", "import trb/std/process\n")
            repair('def main()\n\tout := Process::Output.new(stdout: "ok", stderr: "", status: 0, success: true)\n\tputs(out.stdout)\nend\n',
                   "Process::Output", "import trb/std/process\n")
            for text in ('def main()\n\tputs("upcas".upcas())\nend\n',
                         'def main()\n\tputs("upcas 🌍 #{"Ada".upcas()}")\nend\n'):
                errors = update(text)
                at = text.rindex("upcas")
                assert errors[0]["range"] == {"start": document_point(text, at),
                    "end": document_point(text, at + len("upcas"))}, (text, errors)
                assert not actions(errors[0]["range"], errors)
            errors = update("def read(day: Date, path: Path)\nend\n")
            for name in ("Date", "Path"):
                assert name in errors[0]["message"], errors
                fix, = actions(errors[0]["range"])
                assert fix["title"] == "Add import for " + name, fix
                edit, = fix["edit"]["changes"][doc["uri"]]
                errors = update({"range": edit["range"], "text": edit["newText"]}, name == "Date")
            assert not errors
            source = "def display(day: Date)\n\tmissing(day)\nend\n"
            errors = update(source)
            fix, = actions(errors[0]["range"])
            assert fix["title"] == "Add import for Date", fix
            later = update("import { Date } from trb/std/time\n" + source)
            assert "missing" in later[0]["message"], later
            for invalid in ('def main()\n\tDate.new("Ada")\nend\n',
                            'def main()\n\tputs("🌕 #{Date.new(2025, 1, 2).year()}")\nend\n',
                            'def main()\n\tputs("Date".missing()) # Date\nend\n',
                            "def display(out: Process::Missing)\nend\n",
                            "import { Date as Day } from trb/std/time\ndef f(day: Date)\nend\n"):
                errors = update(invalid)
                assert not actions(errors[0]["range"], errors), (invalid, errors)
            if configured:
                overlay = helper.read_text() + "record Account\n\tid: Integer\nend\n"
                client.send("textDocument/didOpen", {"textDocument": {
                    "uri": helper.as_uri(), "version": 1, "languageId": "trb", "text": overlay}})
                client.diagnostics(helper.as_uri(), 1)
                repair("def display(row: Account)\n\tputs(row.id)\nend\n",
                       "Account", "import { Account } from helper\n")
                assert "Account" not in helper.read_text()
                (main.parent / "another.trb").write_text("record Account\n\tid: Integer\nend\n")
                errors = update("def display(row: Account)\n\tputs(row.id)\nend\n")
                assert not actions(errors[0]["range"], errors), "ambiguous project import"
            client.request("shutdown", None, 999)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        print(("project" if configured else "standalone") + " import quick fixes passed")


def instance_member_checks(query):
    header = """class Profile
    @name: String
    @_secret: String
    def initialize(name: String)
        @name = name
        @_secret = "hidden"
    end
    def greeting(): String
        return @name
    end
    def _join(prefix: String): String
        return prefix + @_secret
    end
    def display(): String
        return EXPRESSION
    end
end
"""

    def ask(expression, method="completion"):
        return query("", method, header.replace("EXPRESSION", expression))

    for expression, name, insertion in [
        ("@na‸", "@name", "@name"),
        ("@_se‸cret", "@_secret", "@_secret"),
        ('"🍐 #{@na‸me}"', "@name", "@name"),
        ("self._sec‸", "_secret", "_secret"),
        ("self._jo‸", "_join", "_join"),
        ("gree‸", "greeting", "greeting()"),
        ("_jo‸in(\"hello\")", "_join", "_join"),
        ("greeting().upc‸", "upcase", "upcase()"),
    ]:
        items = ask(expression)["items"]
        item = next((item for item in items if item["label"] == name), None)
        assert item and item["textEdit"]["newText"] == insertion, (expression, items)
        if name.startswith("@"):
            selection = item["textEdit"]["range"]
            text = header.replace("EXPRESSION", expression.replace("‸", ""))
            at = text.rindex("@")
            assert selection["start"] == document_point(text, at), selection
            original = "@na" if expression == "@na‸" else name
            assert selection["end"] == document_point(text, at + len(original)), selection
    assert {item["label"] for item in ask("@‸")["items"]} == {"@name", "@_secret"}
    for expression, detail in [("@na‸me", "@name: String"), ("self._se‸cret", "_secret: String"),
                               ("gre‸eting()", "greeting(): String"), ('_jo‸in("a")', "_join(prefix: String): String")]:
        answer = ask(expression, "hover")
        assert answer and detail in answer["contents"]["value"], (expression, answer)
    for expression in ['_join(‸"a")', 'self._join(‸"a")']:
        answer = ask(expression, "signatureHelp")
        assert answer and answer["signatures"][0]["label"] == "_join(prefix: String): String", answer
    # An instance of the same type does not confer self's access.
    assert not ask('Profile.new("Ada")._‸')["items"]
    collision = "def greeting(): Integer\n    return 42\nend\n\n" + header.replace("EXPRESSION", "gr‸eeting()")
    target = query("", "definition", collision)
    start = collision.index("greeting(): String")
    assert target["range"]["start"] == document_point(collision, start), target
    callback = "record Call\n    run: (String) -> String\nend\n" + (
        'def show(c: Call): String\n    return c.ru‸n("hi")\nend\n')
    assert "run" in {item["label"] for item in query("", declarations=callback)["items"]}
    assert "run:" in query("", "hover", callback)["contents"]["value"]
    outside = header.replace("EXPRESSION", "greeting()")
    for expression in ['Profile.new("Ada")._‸', '@na‸', '_jo‸']:
        items = query(expression, declarations=outside)["items"]
        assert not any(item["label"] in {"@name", "_join", "_secret"} for item in items), items


def binding_hover_checks(query):
    for body, declaration, expected in [
        ('["🍐"].each { |na‸me| puts(name) }', "", "name: String"),
        ('["A"].map { |na‸me| name.upcase() }', "", "name: String"),
        ('["A"].each.with_index { |_, ro‸w| puts(row) }', "", "row: Integer"),
        ('{"a" => 2}.each { |key, va‸lue| puts(key + value.to_s()) }', "", "value: Integer"),
        ('puts([1, 2].reduce(0) { |su‸m, n| sum + n })', "", "sum: Integer"),
        ('name := 1\n ["A"].each { |na‸me| puts(name) }\n puts(name)', "", "name: String"),
        ('["A"].each { |_na‸me| puts("done") }', "", "_name: String"),
        ('label := fn(na‸me: String): String\n return name\n end\n puts(label("Ada"))',
         "", "name: String"),
        ('outcome := Result<Integer, String>::Ok(7)\n value := outcome catch |pr‸oblem|\n'
         '  puts(problem)\n  9\n end\n puts(value)', "import trb/std/result\n", "problem: String"),
        ("", 'def show(value: Integer | String): String\n case value\n when String(te‸xt)\n'
             '  return text.upcase()\n when Integer(n)\n  return n.to_s()\n end\nend\n', "text: String"),
        ("", 'enum Entry\n Named(text: String)\n Number(n: Integer)\nend\n'
             'def show(value: Entry): String\n case value\n when Entry::Named(te‸xt)\n'
             '  return text.upcase()\n when Entry::Number(n)\n  return n.to_s()\n end\nend\n', "text: String"),
        ("", "import trb/std/file\nimport trb/std/path\nimport trb/std/result\n"
             "import { FileSystemError } from trb/std/errors\n"
             "def read(path: Path): Result<String, FileSystemError>\n return File.open(path) do |fi‸le|\n"
             "  try file.read_text(max_bytes: 32)\n end\nend\n", "file: File"),
        ("", "def show(na‸me: String? = nil)\nend\n", "name: String?"),
        ("", "alias Label = String\ndef show(na‸me: Label)\n puts(name)\nend\n", "name: Label"),
        ("", 'def collect(mut it‸ems: Array<String>)\n items.push("a")\nend\n', "items: Array<String>"),
        ("", "def identity<T>(va‸lue: T): T\n return value\nend\n", "value: T"),
        ("", "def run(tr‸ansform: (Integer) -> String): String\n return transform(1)\nend\n",
         "transform: (Integer) -> String"),
        ("", "def show(\n *,\n va‸lue: Array<Hash<String, Array<Integer>>>,\n)\n puts(value.size())\nend\n",
         "value: Array<Hash<String, Array<Integer>>>"),
        ("", "class Label\n def show(na‸me: String): String\n  return name\n end\nend\n", "name: String"),
    ]:
        answer = query(body, "hover", declaration)
        assert answer and expected in answer["contents"]["value"], (expected, answer)
        source = declaration + "def main()\n\t" + body + "\nend\n"
        name = expected.split(":")[0]
        start = source.index("‸")
        while start and (source[start - 1].isalnum() or source[start - 1] == "_"):
            start -= 1
        source = source.replace("‸", "")
        assert source[start:start + len(name)] == name
        assert answer["range"] == {"start": document_point(source, start),
                                   "end": document_point(source, start + len(name))}, answer
    for body, decl, detail in [
            ('item := {a: 1}\n puts(it‸em.unknown())', "", "item: Hash<String, Integer>"),
            ('item := Row.new(text: "hi")\n puts(it‸em.unknown())',
             "record Row\n text: String\nend\n", "item: Row"),
            ("", "def size(name: String): Integer\n return na‸me.siz\nend\n", "name: String"),
            ("", "def show(n: Integer): String\n return ‸n.to_\nend\n", "n: Integer")]:
        result = query(body, "hover", decl, expect_diagnostic=True)
        assert result and detail in result["contents"]["value"], (body, decl, result)
    assert not query('["Ada"].each { |‸_| puts("ignored") }', "hover")
    assert not query("", "hover", "def show(‸_: String)\nend\n")
    keyword = "def show(*, text: String)\n puts(text)\nend\n"
    hovered = query('text := 1\n show(te‸xt: "Ada")', "hover", keyword)
    assert hovered and "text: String" in hovered["contents"]["value"], hovered
    assert not query('show(unkn‸own: "Ada")', "hover", keyword, expect_diagnostic=True)
    assert not query("", "hover", "def show(te‸xt: )\nend\n", expect_diagnostic=True)


def guarded_transfer_checks(query):
    for guard in [
        'return "yes" if ok',
        'return name.upcase() if ok',
        'return (\n name.upcase()\n ) if ok',
        'while ok\n  break if ok\n end',
        'while ok\n  next if ok\n end',
        'while ok\n  break if ok',
        'if ok\n  return name\n end',
    ]:
        source = "def render(name: String, ok: Boolean): String\n " + guard + "\n return name.upc‸"
        items = query(None, declarations=source, expect_diagnostic=True)["items"]
        assert any(i["label"] == "upcase" and i["textEdit"]["newText"] == "upcase()" for i in items), (source, items)
    for body in ['return if ok\n puts(name.upc‸)', 'value := if ok\n  name.upc‸']:
        source = "def render(name: String, ok: Boolean)\n " + body
        items = query(None, declarations=source, expect_diagnostic=True)["items"]
        assert any(i["label"] == "upcase" for i in items), (source, items)


def multiline_closer_checks(query):
    for value in ['(\n name\n )', '[name][\n 0\n ]', '(\n [name][\n 0\n ]\n )']:
        source = 'def display(name: String): String\n return ' + value + '.upc‸'
        items = query(None, declarations=source, expect_diagnostic=True)["items"]
        assert any(i["label"] == "upcase" for i in items), (source, items)


def unfinished_statement_checks(query):
    header = 'def main()\n\tname := "Ada"\n\tcount := 1\n\tmut tag := "old"\n\t'
    for body in [
        'puts( # )\n\tresult := name.upc‸',
        'puts((\n\tmut result: String := name.upc‸',
        'puts(\n\tresult := name.upc‸)',
        'puts([\n\tresult := [name.upc‸]])',
        'puts(\n\tresult := :end.upc‸)',
        'value := [\n\tresult := {end: name.upc‸}]',
        'value := [\n\tresult := "📚 ] #{name.upc‸}"]',
        'value := [\n\ttag += :count.upc‸',
        'puts("📚",\n\ttag = "🍐 #{name.upc‸}"',
        'puts(; result := :count.upc‸',
        'puts(\n\tvalue := [\n\tresult := {key: name.upc‸}',
        'other :=\n\tresult := name.upc‸',
        'count.\n\tresult := name.upc‸',
        'other := 1 +\n\tresult := name.upc‸',
        'puts(\n\treturn :count.upc‸',
        'values := [\n\t\tcount,\n\t\t# still open\n\tresult := name.upc‸',
        'name := [\n\tresult := :name.upc‸',
        'name := [\n\tresult := ["Ada"].map { |name| name.upc‸ }',
        'name := [\n\tresult := ["Ada"].map do |name|\n\t\t"#{name.upc‸}"\n\tend',
    ]:
        marked = (header + body + '\nend\n').replace('\n', '\r\n')
        result = query(None, declarations=marked, expect_diagnostic=True)
        source = marked.replace("‸", "")
        pos = marked.index("‸")
        expected = {"range": {"start": document_point(source, pos - 3),
                              "end": document_point(source, pos)}, "newText": "upcase()"}
        assert [item["textEdit"] for item in result["items"] if item["label"] == "upcase"] == [expected], (body, result)
    for body in ['puts(\n\tresult := :nam‸', 'value := [\n\ttag = {nam‸: 1}',
                 'puts(\n\tresult := count.upc‸', 'name := [\n\tresult := name.upc‸',
                 'name := [\n\tresult := "🍐 #{name.upc‸}"',
                 'name := [\n\tresult := [1].map { |name| name.upc‸ }',
                 'puts(\n\tresult := {nam‸: 1})',
                 'puts(\n\tresult := :nam‸)',
                 'name := [\n\tresult := [1].map { |name| name }; puts(name.upc‸)']:
        result = query(None, declarations=header + body + '\nend\n', expect_diagnostic=True)
        assert not result["items"], (body, result)
    for before, visible in [('other', True), ('name', False)]:
        body = before + ' := [\n\tresult := true ? ‸ : "ok"\nend\n'
        result = query(None, declarations=header + body, expect_diagnostic=True)
        names = {item["label"] for item in result["items"]}
        assert ("name" in names) == visible and "count" in names, (before, names)

    # Closing the array restores its binding. An ordinary multiline
    # argument still sees the outer binding throughout the initializer.
    for body, method in [('values := [\n\t1\n\t]\n\tvalues[0].pos‸', 'positive?'),
                         ('name := "Ada"\n\tif true\n\t\tname := [\n\t\t\tname.upc‸\n\t\t]\n\tend', 'upcase')]:
        result = query(body, expect_diagnostic=True)
        assert method in {item["label"] for item in result["items"]}, (body, result)

    # A statement repair and an ordinary interpolation both use a
    # projected buffer. Only the repair needs another completion request.
    for body, pending in [('puts(\n\tresult := name.upc‸ase()\n\tputs(result)', True),
                          ('puts("#{name.upc‸ase()}")', False)]:
        result = query('name := "Ada"\n\t' + body, expect_diagnostic=pending)
        assert result["isIncomplete"] == pending, result
        assert [item["textEdit"]["newText"] for item in result["items"]] == ["upcase"], result

    # Signature help uses the same statement boundaries, including for
    # a Symbol receiver. A literal name itself cannot denote a function.
    for body in ['puts(\n\tresult := name.replace_all("a", ‸"b")',
                 'puts(\n\tresult := name.replace_all(")", ‸"b"))',
                 'value := [\n\tresult := name.replace_all("a", ‸"b")\n\t]',
                 'name := [\n\ttag = :name.replace_all("a", ‸"b")']:
        reply = query(None, "signatureHelp", header + body + '\nend\n', expect_diagnostic=True)
        assert reply and reply["activeParameter"] == 1, (body, reply)
        assert reply["signatures"][0]["label"].startswith("replace_all("), reply

    function = ('def show(label: String): String\n\treturn label\nend\n'
                'def identity<T>(input: T): T\n\treturn input\nend\n')
    for literal in [':show', ':puts', '"show"', ':"show"', ':identity<String>', '"identity"<String>']:
        for prefix in ['', 'puts(\n\t']:
            body = prefix + 'result := ' + literal + '(‸)'
            assert not query(body, "signatureHelp", function, expect_diagnostic=True), body
    for body in ['result := true ? "" : show(‸"hello")',
                 'puts(\n\tresult := {label: show(‸"hello")}']:
        reply = query(body, "signatureHelp", function)
        assert reply and reply["signatures"][0]["label"].startswith("show("), (body, reply)
    reply = query('puts(\n\tresult := identity<String>(‸"hello")', "signatureHelp", function, expect_diagnostic=True)
    assert reply and reply["signatures"][0]["label"].startswith("identity<String>("), reply


def unfinished_case_checks(query):
    for header, pattern in [
        ("def show(entry: Integer | String): String\n", "String(label)"),
        ("enum Entry\n Named(text: String)\n Empty\nend\n"
         "def show(entry: Entry): String\n", "Entry::Named(label)"),
    ]:
        # Missing alternatives must still be diagnosed in the editor.
        prefix = header + " case entry\n when " + pattern + "\n  return "
        for expression, name in [("lab‸", "label"), ("label.upc‸", "upcase"),
                                 ('"🍐 #{label.upc‸}"', "upcase")]:
            source = prefix + expression + "\n end\nend\n"
            answer = query("", declarations=source, expect_diagnostic=True)
            item = next((i for i in answer["items"] if i["label"] == name), None)
            assert item and "String" in item["detail"], (source, name, answer)
            assert item["textEdit"]["newText"] == ("label" if name == "label" else "upcase()")
        # An existing else hides the binding.
        source = prefix + 'label\n else\n  return lab‸\n end\nend\n'
        assert "label" not in {item["label"] for item in query("", declarations=source)["items"]}
    prefix = 'choice: Integer | String := "a"\n case choice\n when String(label)\n  '
    for suffix in ["", "\n end", "; end", '\n else\n  puts("default")\n end']:
        result = query(prefix + 'puts(label.upc‸)' + suffix, expect_diagnostic=True)
        assert any(item["label"] == "upcase" for item in result["items"]), result
    for body in [
        'role: "editor" | "reader" := "editor"\n case role\n when "editor"\n  puts(role.upc‸)\n end',
        'lhs: Integer | String := "a"\n rhs: Integer | String := 2\n case lhs\n when String(label)\n'
        '  case rhs\n  when Integer(count)\n   puts(label.upc‸)\n  end\n end',
    ]:
        result = query(body, expect_diagnostic=True)
        assert any(item["label"] == "upcase" for item in result["items"]), result
    mixed = query("choice: Integer | String := 1\n puts(choice.upc‸)")
    assert "upcase" not in {item["label"] for item in mixed["items"]}


def argument_position_checks(query):
    header = ("def first<A, B>(one: A, two: B): A\n return one\nend\n"
              "def take(id: Integer, value: String, *, text: String, last: String): String\n"
              " puts(id)\n return value + text + last\nend\n")
    for expr in ['first<Integer, String>(1, "Ada")', 'first<Integer, Array<String>>(1, ["Ada"])']:
        head = 'puts(take(' + expr + ', '
        premature = query(head + 'te‸))', declarations=header, expect_diagnostic=True)
        assert not any(item["label"] == "text:" for item in premature["items"]), premature
        labels = query(head + '"Ok", te‸))', declarations=header, expect_diagnostic=True)
        assert any(item["label"] == "text:" for item in labels["items"]), labels
        for tail, index in [('‸"A", text: "B", last: "C"', 1),
                            ('"A, (:‸)", text: "B", last: "C"', 1),
                            ('"A", la‸st: "B", text: "C"', 3),
                            ('"A", last: 1 < 2 ? "B" : "C‸", text: "D"', 3),
                            ('"A", last: "B", text‸: "C"', 2)]:
            reply = query(head + tail + '))', "signatureHelp", header)
            assert reply and reply["activeParameter"] == index, (expr, tail, reply)
    comparison = ("Limit := 5\n"
                  "def accept(flag: Boolean, *, label: String)\n puts(label)\nend\n")
    for expr in ["Limit < 6", "Limit < n", "(Limit < n)", "n < Limit"]:
        labels = query("n := 8\n accept(" + expr + ", la‸)", declarations=comparison)
        assert any(item["label"] == "label:" for item in labels["items"]), (expr, labels)
    call = 'puts(take(1, "A", # text: ‸\n last: "B", text: "C"))'
    assert not query(call, "signatureHelp", header)
    assert not query('puts("text: te‸")', "hover", header)
    assert not query('puts("text: te‸")', declarations=header)["items"]


def payload_pattern_checks(query):
    header = ("enum Entry<T>\n Named(id: Integer, *, text: T, old: String)\n"
              " Missing(*, text: String)\nend\n"
              "def show(row: Entry<String>, text: Integer): String\n case row\n")
    first = " when Entry::Named(id, old: prev, text: label)\n  return label.upcase() + prev + id.to_s()\n"
    rest = " when Entry::Missing(text: label)\n  return label + text.to_s()\n end\nend\n"
    for fragment, insertion in [("te‸", "text: "), ("te‸xt: label", "text")]:
        source = header + first.replace("text: label", fragment) + rest
        items = query("", declarations=source)["items"]
        assert len(items) == 1, items
        item = items[0]
        assert item["label"] == "text:" and item["detail"] == "text: String", item
        assert item["textEdit"]["newText"] == insertion, item
    for fragment in ["text: la‸", "text: label, te‸"]:
        source = header + first.replace("text: label", fragment) + rest
        assert not query("", declarations=source)["items"]
    variants = query("", declarations=header + first.replace("Named", "Na‸") + rest)["items"]
    assert any(item["label"] == "Named" and "text: String" in item["detail"]
               for item in variants), variants
    call = "puts(show(Entry<String>::Named(1, old: \"!\", text: \"Ada\"), 2))"
    for at, detail in [("text: T", "text: T"), ("text: label", "text: String"),
                       ("text: \"Ada\"", "text: String"), ("label.upcase", "label: String")]:
        body, decl = call, header + first + rest
        marked = at[:2] + "‸" + at[2:]
        if at in body:
            body = body.replace(at, marked, 1)
        else:
            decl = decl.replace(at, marked, 1)
        result = query(body, "hover", declarations=decl)
        assert result and detail in result["contents"]["value"], (at, result)
    signature = query(call, "signatureHelp", declarations=(
        header + first.replace("text: label", "text: ‸label") + rest))
    assert signature and signature["activeParameter"] == 1, signature
    assert "id: Integer, *, text: String" in signature["signatures"][0]["label"], signature
    for pos in ("‸text", "te‸xt", "text‸"):
        for inside in [True, False]:
            pattern = first.replace("text: label", pos + ": label") if inside else first
            body = call if inside else call.replace("text:", pos + ":")
            reply = query(body, "signatureHelp", declarations=header + pattern + rest)
            assert reply and reply["activeParameter"] == 1, (pos, inside, reply)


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

            def query(body, method="completion", declarations="", expect_diagnostic=False, trigger=None):
                nonlocal version
                version += 1
                marked = declarations if body is None else declarations + "def main()\n\t" + body + "\nend\n"
                prefix, suffix = marked.split("‸")
                source = prefix + suffix
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                    "contentChanges": [{"text": source}]})
                if expect_diagnostic:
                    assert client.diagnostics(doc["uri"], version, nonempty=True)
                params = {"textDocument": doc, "position": document_point(source, len(prefix))}
                if trigger:
                    params["context"] = {"triggerKind": 2, "triggerCharacter": trigger}
                return client.request("textDocument/" + method, params, 100 + version)

            for body in ['name := "Ada"\n\tname.upc‸', '"Ada".upc‸']:
                result = query(body)
                edit = next(item for item in result["items"] if item["label"] == "upcase")
                assert edit["detail"] == "upcase(): String" and edit["kind"] == 2, edit
                assert edit["textEdit"]["newText"] == "upcase()", edit

            # The pinned CLI predates live iteration and index receivers.
            if info.get("serverInfo", {}).get("name") == "TypeRB Native":
                instance_member_checks(query)
                binding_hover_checks(query)
                guarded_transfer_checks(query)
                multiline_closer_checks(query)
                unfinished_statement_checks(query)
                unfinished_case_checks(query)
                payload_pattern_checks(query)
                argument_position_checks(query)
                # Keep an existing argument list and the spacing around it.
                for access, gap in [(".", " "), (" .  ", "\t"), (" .\t", "  ")]:
                    expr = '"Ada"' + access
                    choices = query(expr + "upc‸ase" + gap + "()")["items"]
                    edit = next(item for item in choices if item["label"] == "upcase")["textEdit"]
                    assert edit["newText"] == "upcase", edit
                    assert edit["range"] == {
                        "start": {"line": 1, "character": 1 + len(expr)},
                        "end": {"line": 1, "character": 1 + len(expr) + len("upcase")},
                    }, edit
                choices = query('"Ada" . upc‸\n\t("next")')["items"]
                assert any(i["textEdit"]["newText"] == "upcase()" for i in choices), choices
                triggers = info["capabilities"]["completionProvider"]["triggerCharacters"]
                assert {".", ":", "/", "@"} <= set(triggers), triggers
                assert not query("puts(4 /‸2)", trigger="/")["items"]
                assert not query('puts("trb/std/‸")', trigger="/")["items"]
                for header, expected in [("import trb/std/‸", "trb/std/path"),
                                         ("import { Date } from trb/std/‸", "trb/std/time")]:
                    items = query("", declarations=header + "\n", trigger="/")["items"]
                    assert expected in {item["label"] for item in items}, items
                # While authoring an import, replace the existing name or
                # path in place. No call or second import is appropriate.
                import_cases = [
                    ("import trb/std/pa‸", "trb/std/path", "trb/std/pa"),
                    ("import trb/std/pa‸th as Location", "trb/std/path", "trb/std/path"),
                    ("import trb/std/encoding/ba‸", "trb/std/encoding/base64", "trb/std/encoding/ba"),
                    ("import { Dat‸ } from trb/std/time", "Date", "Dat"),
                    ("import {\n\tDate as Day,\n\tno‸\n} from trb/std/time", "now", "no"),
                    ("import { Date, now } from trb/std/t‸", "trb/std/time", "trb/std/t")]
                if configured:
                    import_cases += [
                        ("import { Gre‸ } from helper", "Greeting", "Gre"),
                        ("import { Greeting } from he‸", "helper", "he")]
                for text, label, old in import_cases:
                    items = query("", declarations=text + "\n")["items"]
                    matches = [item for item in items if item["label"] == label]
                    assert len(matches) == 1, (text, items)
                    item = matches[0]
                    assert "additionalTextEdits" not in item, item
                    line = text[:text.index("‸")].count("\n")
                    column = text.replace("‸", "").splitlines()[line].index(old)
                    assert item["textEdit"] == {"newText": label, "range": {
                        "start": {"line": line, "character": column},
                        "end": {"line": line, "character": column + len(old)}}}, item
                for text in ["import { Date as Da‸ } from trb/std/time", "import trb/std/process as R‸",
                             "import { Date } from trb/std/d‸", "import { IO‸ } from trb/std/io"]:
                    assert not query("", declarations=text + "\n")["items"], text
                for text in [
                        "import { Date, Da‸ } from trb/std/time\n",
                        "import { Date as Day } from trb/std/time\nimport { Da‸ } from trb/std/time\n",
                        "import { Da‸ } from trb/std/time\nimport {\n Date,\n} from trb/std/time\n"]:
                    names = {item["label"] for item in query("", declarations=text)["items"]}
                    assert "Date" not in names and "DateTime" in names, (text, names)
                for header in ["import trb/std/path as Location", "import { Path } from trb/std/path"]:
                    assert not query("", declarations=header + "\nimport trb/std/pa‸\n")["items"], header
                # Only completion gets the temporary import. The additional
                # edit and method edit both address the original document.
                for body, label, insertion, statement in [
                        ("Proce‸", "Process", "Process", "import trb/std/process"),
                        ("exp‸", "expect", "expect", "import { expect } from trb/std/test"),
                        ("no‸", "now", "now()", "import { now } from trb/std/time"),
                        ("no‸()", "now", "now", "import { now } from trb/std/time"),
                        ("Math.sq‸(4.0)", "sqrt", "sqrt", "import trb/std/math"),
                        ("IO.pu‸", "puts", "puts", "import trb/std/io"),
                        ("Process.ar‸", "argv", "argv()", "import trb/std/process"),
                        ("Date.new(2025, 1, 2).ye‸", "year", "year()", "import { Date } from trb/std/time"),
                        ("Digest.sh‸", "sha256", "sha256", "import trb/std/digest"),
                        ("Process::Output.new(stdou‸)", "stdout:", "stdout: ", "import trb/std/process"),
                        ("Result<Integer, String>::O‸", "Ok", "Ok", "import trb/std/result"),
                        ("item: Process::Ou‸", "Output", "Output", "import trb/std/process"),
                        ("item: Proc‸", "Process::Output", "Process::Output", "import trb/std/process"),
                        ('puts("🍎 #{Process.ar‸}")', "argv", "argv()", "import trb/std/process")]:
                    header = "# Sample\nimport trb/std/path\n"
                    result = query(body, declarations=header, expect_diagnostic=True)
                    matches = [item for item in result["items"] if item["label"] == label]
                    assert len(matches) == 1, (body, result)
                    item = matches[0]
                    assert item["textEdit"]["newText"] == insertion, item
                    cursor = document_point("\t" + body, 1 + body.index("‸"))
                    assert item["textEdit"]["range"]["end"] == {**cursor, "line": 3}, item
                    point = {"line": 2, "character": 0}
                    assert item["additionalTextEdits"] == [
                        {"range": {"start": point, "end": point}, "newText": statement + "\n"}], item
                for header, body, reject in [
                        ("import trb/std/process as Runner\n", "Process.ar‸", "argv"),
                        ("import { Date as Day } from trb/std/time\n", "Date.ne‸", "new"),
                        ("module Math\nend\n", "Math.sq‸", "sqrt"),
                        ("record Process\n label: String\nend\n", "Process.ar‸", "argv"),
                        ("", "arg‸", "argv"), ("", "sha‸", "sha1"), ("", "DIG‸", "DIGIT_RANGES"),
                        ("import { Date as Day } from trb/std/time\ndef f(d: Date)\n d.ye‸\nend\n", "", "year"),
                        ("def f(d: Date)\n d := 42\n d.ye‸\nend\n", "", "year"),
                        ("", "Hash.sha‸", "sha256"), ("", "Missing.Process.ar‸", "argv")]:
                    items = query(body, declarations=header)["items"]
                    assert not any(item["label"] == reject for item in items), (body, items)
                for header, body, name in [
                        ("import trb/std/process\n", "Process.ar‸", "argv"),
                        ("import trb/std/process as Runner\n", "Runner.ar‸", "argv"),
                        ("record Date\n stamp: Integer\nend\n", "Date.ne‸", "new")]:
                    item = next(i for i in query(body, declarations=header)["items"] if i["label"] == name)
                    assert "additionalTextEdits" not in item, item
                assert not query("Process.ar‸gv()", method="hover")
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
                        'name := "Ada"\n\tunknown(name)\n\tname.upc‸',
                        'name := "Ada"\n\tunknown({else: 1})\n\tname.upc‸',
                        'name := "Ada"\n\tunknown({(class): 1})\n\tname.upc‸',
                        'if true\n\t name := "Ada"\n\t unknown(:end)\n\t name.upc‸\n\tend',
                        'name := "Ada"\n\tputs(name.missing())\n\tname.upc‸',
                        'name := "Ada"\n\tother := name.missing()\n\tname.upc‸',
                        'name := "Ada"\n\t7%q\n\tname.upc‸',
                        'name := "Ada"\n\t/a/\n\tname.upc‸',
                        'name := "Ada"\n\t"🍐".missing()\n\tname.upc‸',
                        'name := "Ada"\n\tunknown(\n\t\tname\n\t)\n\tname.upc‸',
                        'name := "Ada"\n\tunknown(name)\n\tother()\n\tname.upc‸',
                        'name := "Ada"\n\tother.\n\tname.upc‸',
                        'name := "Ada"\n\tname.upc‸\n\tputs(',
                        'name := "Ada"\n\tname.upc‸\n\tputs("',
                        'name := "Ada"\n\tname.upc‸\n\tother.']:
                    matches = query(body, expect_diagnostic=True)
                    assert matches["isIncomplete"], matches
                    assert [item["textEdit"]["newText"] for item in matches["items"]] == ["upcase()"], (body, matches)
                for body in [
                        'name := "Ada"\n\tname := 42\n\tname.upc‸',
                        'name := "Ada"\n\tname = 42\n\tname.upc‸',
                        'name := "Ada"\n\tunknown(name)\n\tname := 42\n\tname.upc‸',
                        'name := "Ada"\n\tunknown(name)\n\tname = 42\n\tname.upc‸',
                        'name := "Ada"\n\tname := unknown(\n\t\t42\n\t)\n\tname.upc‸',
                        'name := "Ada"\n\tif true\n\t\tname: Integer := "Ada"\n\t\tname.upc‸\n\tend',
                        'name := 42\n\tunknown()\n\tname.upc‸',
                        'name := 42\n\tname.upc‸\n\tputs(']:
                    assert not query(body)["items"], body
                names = 'names := ["Ada", "Grace"]\n\t'
                for body, visible in [
                        ('names.map { |_| ‸ }', set()),
                        ('names.map { |_word| ‸ }', {'_word'}),
                        ('names.each.with_index { |word, i| ‸ }', {'word', 'i'}),
                        ('{"key" => "Ada"}.each { |key, word| ‸ }', {'key', 'word'}),
                        ('names.map { |word| puts("🍐 #{‸}") }', {'word'}),
                        ('(‸)', set()), ('puts((‸))', set()), ('puts(‸, "next")', set())]:
                    choices = query(names + body)["items"]
                    labels = {item["label"] for item in choices}
                    assert visible | {"names"} <= labels, (body, labels)
                    assert not any(not s or s == "_" or "$" in s for s in labels), (body, labels)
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
                scoped = query(None, declarations=(
                    "def identity<Element>(arg: Element)\n _tag := {end: 1}\n"
                    " item: Elem‸ := arg\n puts(item)\nend\n"))
                assert [item["label"] for item in scoped["items"]] == ["Element"], scoped
                edit = query('value: Byt‸es? := nil')["items"][0]["textEdit"]
                assert edit["newText"] == "Bytes" and edit["range"]["end"]["character"] == 13, edit
                entry = query('puts("🍋" + "Ada".upc‸)')["items"][0]
                assert entry["textEdit"]["range"] == {
                    "start": {"line": 1, "character": 19}, "end": {"line": 1, "character": 22}}, entry
                assert not query('number := 42\n\tnumber.upc‸')["items"]
                for body in ['# name.upc‸', '"name.upc‸"', r'"literal \#{name.upc‸}"',
                             "'#{name.upc‸}'", '"#{name} name.upc‸"', ':"#{name.upc‸}"',
                             'puts(:"#{name.upc‸', '"#{ :"#{name.upc‸}" }"']:
                    assert not query('name := "Ada"\n\t' + body)["items"], body
                # Symbols and identifier labels are data, including when the
                # cursor is in the middle of a grouped or interpolated key.
                for body in ['tag := :‸', 'tag := :Str‸', 'puts(:pu‸)', '{na‸me: name}', '{((nam‸)): name}',
                             '{(nam‸ # key\n\t): 1}', 'unfinished :=\n\ttag := :Str‸',
                             'other.\n\tdata := {nam‸: 1}', 'unfinished :=\n\tdata := {nam‸: 1}',
                             'puts("📚 #{ {nam‸: 1}', '"#{ {nam‸: name}.size() }"']:
                    assert not query('name := "Ada"\n\t' + body)["items"], body
                for body in ['{name: nam‸}', '{(nam‸) => 1}', '{(nam‸ # read\n\t) => 1}', 'false ? "" : nam‸']:
                    result = query('name := "Ada"\n\t' + body)
                    assert "name" in {item["label"] for item in result["items"]}, (body, result)
                # An unrelated invalid statement should not hide the values
                # in scope. Keep the diagnostic and avoid stale shadowed names.
                for body in ['unknown()\n\tdata := {name: nam‸}', 'unknown(name)\n\tputs("📕 #{nam‸}")',
                             'bad := unknown()\n\tputs(nam‸)', 'unknown(:end)\n\tputs(nam‸)']:
                    result = query('name := "Ada"\n\t' + body, expect_diagnostic=True)
                    assert result["isIncomplete"] and "name" in {i["label"] for i in result["items"]}, (body, result)
                for slot in ['{name: ‸}', 'puts(na‸)']:
                    result = query('["Ada"].each do |narrow|\n\t unknown()\n\t ' + slot + '\n\tend')
                    assert "narrow" in {i["label"] for i in result["items"]}, (slot, result)
                for slot in ['puts(nam‸)', 'puts(‸)', '{name: nam‸}']:
                    result = query('name := "Ada"\n\tname := unknown()\n\t' + slot)
                    assert "name" not in {i["label"] for i in result["items"]}, (slot, result)
                for body in ['tag := :name.upc‸', 'tag := :end . upc‸', 'true ? :name.upc‸ : ""']:
                    choices = query('name := 2\n\t' + body)["items"]
                    assert [item["textEdit"]["newText"] for item in choices] == ["upcase()"], (body, choices)
                for body in ['{key: "#{name.upc‸}"}', 'puts(false ? "" : "#{name.upc‸}")']:
                    result = query('name := "Ada"\n\t' + body)
                    assert "upcase" in {item["label"] for item in result["items"]}, (body, result)
                for body in ['%q{put‸}', '%w[one\nput‸\n]', '<<~SQL\nput‸\nSQL',
                             '`put‸`', '/put‸/', '/a[b/]put‸/', 'puts %q{put‸}',
                             'puts <<~SQL\nput‸\nSQL', 'yes && /put‸/', 'x + %q{put‸}']:
                    assert not query(body)["items"], body
                for body in ['7 % put‸', '7 / put‸', '7%q\n\tput‸', 'v<<q\n\tput‸', '%q{text}\n\tput‸',
                             '<<~SQL\ntext\nSQL\n\tput‸', '/text/\n\tput‸']:
                    assert "puts" in {item["label"] for item in query(body)["items"]}, body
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
                for declaration in ["TimeOfDay", "TimeOfDay as Clock", "TimeOfDay,"]:
                    header = "import { " + declaration + " } from trb/std/time # keep\n"
                    item = next(i for i in query("Date.ne‸", declarations=header)["items"] if i["label"] == "new")
                    edit, = item["additionalTextEdits"]
                    offset = header.index(declaration) + len(declaration.rstrip(","))
                    point = {"line": 0, "character": offset}
                    assert edit == {"range": {"start": point, "end": point}, "newText": ", Date"}, item
                for newline, indent, name in [("\n", "  ", "TimeOfDay"), ("\r\n", "\t", "TimeOfDay as Clock")]:
                    header = newline.join(["import {", indent + name + ",", "} from trb/std/time", ""])
                    item = next(i for i in query("Date.ne‸", declarations=header)["items"] if i["label"] == "new")
                    point = {"line": 1, "character": len(indent + name)}
                    assert item["additionalTextEdits"] == [{"range": {"start": point, "end": point},
                        "newText": "," + newline + indent + "Date"}], item
                commented = "import {\n  TimeOfDay, # keep\n} from trb/std/time\n"
                item = next(i for i in query("Date.ne‸", declarations=commented)["items"] if i["label"] == "new")
                edit, = item["additionalTextEdits"]
                assert edit["newText"] == "import { Date } from trb/std/time\n", item
                crlf = "# example\r\n\r\nimport trb/std/path\r\n"
                item = next(i for i in query("Digest.sha25‸", declarations=crlf)["items"]
                            if i["label"] == "sha256")
                point = {"line": 3, "character": 0}
                assert item["additionalTextEdits"] == [{"range": {"start": point, "end": point},
                    "newText": "import trb/std/digest\r\n"}], item
                if configured:
                    project_import_checks(client, main, query)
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


def import_definition_session(executable, links):
    with tempfile.TemporaryDirectory(prefix="trb-import-definition-") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, True)
        dest = helper.parent / "models/index.trb"
        dest.parent.mkdir()
        helper.rename(dest)
        content = VALID.replace("from helper", "from models")
        main.write_text(content)
        doc = {"uri": main.as_uri()}
        capabilities = {"textDocument": {"definition": {"linkSupport": links}}}
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": capabilities}, 1)
            if info.get("serverInfo", {}).get("name") != "TypeRB Native":
                return
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(
                doc, version=1, languageId="trb", text=content)})
            assert not client.diagnostics(doc["uri"], 1)
            zero = {"line": 0, "character": 0}
            point = {"start": zero, "end": zero}
            for n, spec in enumerate(("models", "models/index", '"./models.trb"', '"./models/index.trb"'), 2):
                source = content.replace("from models", "from " + spec + " # models")
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=n),
                    "contentChanges": [{"text": source}]})
                assert not client.diagnostics(doc["uri"], n)
                start = source.index(spec)
                end = start + len(spec)
                expected = {"uri": dest.as_uri(), "range": point}
                if links:
                    expected = [{"originSelectionRange": {"start": document_point(source, start),
                        "end": document_point(source, end)}, "targetUri": dest.as_uri(),
                        "targetRange": point, "targetSelectionRange": point}]
                for at in [start, start + len(spec) // 2, end, end + 4]:
                    where = client.request("textDocument/definition", {"textDocument": doc,
                        "position": document_point(source, at)}, 100 * n + at)
                    assert where == (expected if at <= end else None), (spec, at, where)
            source = source.splitlines()[0] + "\n\ndef unfinished("
            client.send("textDocument/didChange", {"textDocument": dict(doc, version=n + 1),
                "contentChanges": [{"text": source}]})
            client.diagnostics(doc["uri"], n + 1, nonempty=True)
            target = client.request("textDocument/definition", {"textDocument": doc,
                "position": document_point(source, start + 1)}, 700)
            assert target == expected, target
            assert main.read_text() == content
        print("Checked project import definitions passed", links)


def inlay_hint_session(executable, configured, refresh):
    with tempfile.TemporaryDirectory(prefix="trb-inlay-") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, configured)
        model = ('record User\n\tname: String\nend\n\n'
                 'def pick(): String\n\treturn "Ada"\nend\n')
        source = """import { User as Author, pick } from helper

record User
	id: Integer
end

Title := "Hello"

def first<T>(items: Array<T>): T
	value := items[0]
	return value
end

def main()
	mut people := []
	people.push(Author.new(name: Title))
	author := first<Author>(people)
	local := User.new(id: 1)
	labels := ["📚", author.name].map { |text| text.upcase() }
	typed: String := labels[0]
	puts(typed)
	puts(local.id)
	choice := pick()
	puts(choice)
end
"""
        helper.write_text(model)
        main.write_text(source)
        doc = {"uri": main.as_uri()}
        dependency = {"uri": helper.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            caps = {"workspace": {"inlayHint": {"refreshSupport": refresh}}}
            info = client.request("initialize", {"capabilities": caps}, 1)
            if not info["capabilities"].get("inlayHintProvider"):
                assert info.get("serverInfo", {}).get("name") != "TypeRB Native", info
                return
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(
                doc, version=1, text=source, languageId="trb")})
            assert not client.diagnostics(main.as_uri(), 1)
            start = document_point(source, 0)
            end = document_point(source, len(source))
            ids = iter(range(2, 100))
            requests = set()

            def hints(left=start, right=end, invalid=False):
                identifier = next(ids)
                region = {"start": left, "end": right}
                client.send("textDocument/inlayHint", {"textDocument": doc, "range": region}, identifier)

                def received(packet):
                    if packet.get("method") == "workspace/inlayHint/refresh":
                        assert refresh and packet["id"] not in requests, packet
                        requests.add(packet["id"])
                        client.write({"jsonrpc": "2.0", "id": packet["id"], "result": None})
                    else:
                        assert packet.get("id") not in requests, packet
                    return packet.get("id") == identifier

                response = client.receive(received)
                if invalid:
                    assert response["error"]["code"] == -32602, response
                else:
                    return response["result"]

            def hint(name, label):
                token = "|" + name + "|" if name == "text" else name + " :="
                offset = source.index(token) + len(name) + int(name == "text")
                return {"position": document_point(source, offset), "label": ": " + label, "kind": 1}

            expected = [hint("Title", "String"), hint("value", "T"), hint("people", "Array<Author>"),
                        hint("author", "Author"), hint("local", "User"), hint("labels", "Array<String>"),
                        hint("text", "String"), hint("choice", "String")]
            assert hints() == expected
            point = expected[-2]["position"]
            assert hints(point, expected[-1]["position"]) == expected[-2:-1]
            assert hints(point, point) == []
            hints(point, start, invalid=True)
            hints({"line": 1}, end, invalid=True)

            client.send("textDocument/didOpen", {"textDocument": dict(
                dependency, version=1, text=model, languageId="trb")})
            assert hints() == expected and not requests
            updated = model.replace('pick(): String\n\treturn "Ada"', 'pick(): Integer\n\treturn 1')
            client.send("textDocument/didChange", {"textDocument": dict(dependency, version=2),
                                                   "contentChanges": [{"text": updated}]})
            assert hints() == expected[:-1] + [hint("choice", "Integer")]
            assert len(requests) == int(refresh)
            client.send("textDocument/didClose", {"textDocument": dependency})
            assert hints() == expected
            assert len(requests) == 2 * int(refresh)

            def change(version, draft, errors=True):
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                                                       "contentChanges": [{"text": draft}]})
                # A change can clear stale diagnostics before analysis of
                # the same version publishes its errors.
                assert bool(client.diagnostics(main.as_uri(), version, nonempty=errors)) == errors
                return hints(start, document_point(draft, len(draft)))

            def at(draft, marker, label):
                return {"position": document_point(draft, draft.index(marker) + len(marker)),
                        "label": ": " + label, "kind": 1}

            draft = 'def main()\n name := "Ada"\n other := missing()\n puts(name.upc)\nend\n'
            assert change(2, draft) == [at(draft, "name", "String")]
            draft = ('def main()\n names := ["Ada"]\n if names.size() > 0\n  names := missing()\n'
                     '  text := "📚 #{names.map { |item| item.upcase() }[0]}"\n  puts(text)\n end\nend\n')
            outer = at(draft, "names", "Array<String>")
            # The string has a known type, but the failed inner binding
            # must not give the iterator the outer array's element type.
            assert change(3, draft) == [outer, at(draft, "text", "String")]
            draft = draft.replace("names := missing", "other := missing")
            assert change(4, draft) == [outer, at(draft, "text", "String"), at(draft, "|item", "String")]
            draft = ('def take(value: Any): Any\n return value\nend\ndef main()\n untyped := take("A")\n'
                     ' collection := [untyped]\n key := {"first": untyped}\n'
                     ' puts(collection[0])\n puts(key["first"])\nend\n')
            assert change(5, draft, errors=False) == []
            assert main.read_text() == source and helper.read_text() == model
            assert client.request("shutdown", None, next(ids)) is None
            client.send("exit", None)
        print("inferred types, ranges and dependency edits passed", configured, refresh)


def type_definition_session(executable, configured, links):
    with tempfile.TemporaryDirectory(prefix="trb-type-definition-") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, configured)
        model = ("record User\n\tname: String\nend\n\n"
                 "record Author\n\tsignature: String\nend\n")
        source = """import { User as Author, Author as Byline } from helper

record User
	id: Integer
end

record Post
	author: Author
end

def post(person: Author): Post
	return Post.new(author: person)
end

def credit(line: Byline): String
	return line.signature
end

module Catalog
	record User
		name: String
	end
	record Credit
		writer: User
	end
end

def display(local: Catalog::User): String
	return local.name
end

record Choice
	option: User | Integer
end

def select_item(candidate: User | Integer): User | Integer
	return candidate
end

alias Writer = Author

def credited(writer: Writer): Writer
	return writer
end

interface Named
	owner(): Author
end

record T
	name: String
end

record Holder<T>
	data: T
end

record Alternative
	choice: Holder<Holder<User>> | User
end

Guest := User.new(id: 3)

def identity<T>(input: T): T
	return input
end

enum Lookup
	Found(*, writer: Author)
	Missing
end

def result(status: Lookup): String
	case status
	when Lookup::Found(writer: contributor)
		return contributor.name
	when Lookup::Missing
		return ""
	end
end

def main()
	author := Author.new(name: "Ada")
	user := User.new(id: 1)
	entry := post(author)
	puts(identity<Author>(author).name)
	puts(result(Lookup::Found(writer: author)))
	puts("📚 #{entry.author.name}")
	[entry].each do |item|
		puts(item.author.name)
	end
	puts(user.id)
end
"""
        helper.write_text(model)
        main.write_text(source)
        uri = main.as_uri()
        with server([executable, "lsp", *args], root) as client:
            caps = {"textDocument": {"definition": {"linkSupport": not links},
                                     "typeDefinition": {"linkSupport": links}}}
            info = client.request("initialize", {"capabilities": caps}, 1)
            if not info["capabilities"].get("typeDefinitionProvider"):
                assert info.get("serverInfo", {}).get("name") != "TypeRB Native", info
                return
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(
                uri=uri, version=1, languageId="trb", text=source)})
            assert not client.diagnostics(uri, 1)
            request_id = 1

            def span(text, i, name):
                return {"start": document_point(text, i), "end": document_point(text, i + len(name))}

            def check(fragment, name, file=None, declaration=None, target=None, *, prefix="record "):
                nonlocal request_id
                request_id += 1
                i = source.index(fragment) + fragment.index(name)
                params = {"textDocument": {"uri": uri}, "position": document_point(source, i + 1)}
                actual = client.request("textDocument/typeDefinition", params, request_id)
                expected = None
                if file:
                    text = target if target is not None else source if file == main else model
                    loc = span(text, text.index(prefix + declaration) + len(prefix), declaration)
                    expected = {"uri": file.as_uri(), "range": loc}
                    if links:
                        expected = [{"originSelectionRange": span(source, i, name),
                                     "targetUri": file.as_uri(), "targetRange": loc, "targetSelectionRange": loc}]
                assert actual == expected, (fragment, name, actual, expected)

            if info["capabilities"].get("inlayHintProvider"):
                def detail(method, fragment, offset):
                    nonlocal request_id
                    request_id += 1
                    params = {"textDocument": {"uri": uri},
                              "position": document_point(source, source.index(fragment) + offset)}
                    return client.request("textDocument/" + method, params, request_id)

                field = "item.author.name"
                hover = detail("hover", field, len("item.a"))
                assert "author: Author" in hover["contents"]["value"], hover
                choices = detail("completion", field, len("item.aut"))
                assert any(item["label"] == "author" and item["detail"] == "Author"
                           for item in choices["items"]), choices
                call = detail("signatureHelp", "post(author)", len("post("))
                assert "person: Author" in call["signatures"][0]["label"], call

            check("User as Author", "Author", helper, "User")
            check("Author as Byline", "Author", helper, "Author")
            check("person: Author", "person", helper, "User")
            check("person: Author", "Author", helper, "User")
            check("author: person", "person", helper, "User")
            check("author: Author", "author", helper, "User")
            check("Post.new(author", "author", helper, "User")
            check("author :=", "author", helper, "User")
            check("post(author)", "post", main, "Post")
            check("entry :=", "entry", main, "Post")
            check("entry.author", "entry", main, "Post")
            check("entry.author", "author", helper, "User")
            check("entry.author.name", "name")
            check("user.id", "user", main, "User")
            check("user.id", "id")
            check("|item|", "item", main, "Post")
            check("item.author", "item", main, "Post")
            check("item.author", "author", helper, "User")
            check("line.signature", "line", helper, "Author")
            check("Ada", "Ada")
            nested = "module Catalog\n\trecord "
            check("display(local", "local", main, "User", prefix=nested)
            check("local: Catalog::User", "User", main, "User", prefix=nested)
            check("local.name", "local", main, "User", prefix=nested)
            check("writer: User", "writer", main, "User", prefix=nested)
            check("writer: User", "User", main, "User", prefix=nested)
            check("option: User", "option")
            check("option: User", "User", main, "User")
            check("candidate: User", "candidate")
            check("select_item", "select_item")
            check("owner(): Author", "owner", helper, "User")
            check("data: T", "data")
            check("data: T", "T")
            check("input: T", "input")
            check("input: T", "T")
            check("choice: Holder", "choice")
            check("choice: Holder", "Holder", main, "Holder")
            check("Guest :=", "Guest", main, "User")
            check("identity<T>", "identity")
            check("identity<Author>", "identity", helper, "User")
            check("Found(*", "Found", main, "Lookup", prefix="enum ")
            check("Lookup::Found", "Found", main, "Lookup", prefix="enum ")
            check("Lookup::Missing", "Missing", main, "Lookup", prefix="enum ")
            check("writer: contributor", "writer", helper, "User")
            check("writer: contributor", "contributor", helper, "User")
            check("Found(writer: author", "writer", helper, "User")
            check("credited(writer", "credited", main, "Writer", prefix="alias ")

            # A partial access must preserve both ends of the link, including
            # the UTF-16 origin after an emoji inside a string.
            saved = source
            for version, (old, draft, receiver) in enumerate([
                ("puts(item.author.name)", "puts(item.author.na)", "item"),
                ("puts(item.author.name)", "puts(item.author.na", "item"),
                ("puts(item.author.name)", "puts((item.author.na))", "item"),
                ("📚 #{entry.author.name}", "📚 #{entry.author.na}", "entry"),
            ], 2):
                source = saved.replace(old, draft)
                client.send("textDocument/didChange", {
                    "textDocument": {"uri": uri, "version": version}, "contentChanges": [{"text": source}]})
                assert client.diagnostics(uri, version, nonempty=True)
                chain = receiver + ".author.na"
                check(chain, receiver, main, "Post")
                check(chain, "author", helper, "User")
                check(chain, "na")
                request_id += 1
                field = source.index(chain) + len(receiver) + 1
                target = client.request("textDocument/definition", {
                    "textDocument": {"uri": uri}, "position": document_point(source, field + 1)}, request_id)
                assert target == {"uri": uri, "range": span(source, source.index("\tauthor: Author") + 1, "author")}, target

            source = saved.replace("puts(item.author.name)", "puts(item.author.na, missing())")
            client.send("textDocument/didChange", {
                "textDocument": {"uri": uri, "version": 6}, "contentChanges": [{"text": source}]})
            assert client.diagnostics(uri, 6, nonempty=True)
            check("item.author.na", "item", main, "Post")
            check("item.author.na", "author", helper, "User")
            check("item.author.na", "na")
            check("missing()", "missing")
            source = saved
            client.send("textDocument/didChange", {
                "textDocument": {"uri": uri, "version": 7}, "contentChanges": [{"text": source}]})
            assert not client.diagnostics(uri, 7)
            if configured:
                moved = "\n\n" + model
                client.send("textDocument/didOpen", {"textDocument": dict(
                    uri=helper.as_uri(), version=1, languageId="trb", text=moved)})
                assert not client.diagnostics(helper.as_uri(), 1)
                check("entry.author", "author", helper, "User", moved)
                changed = moved + "\ndef extra()\n\tmissing()\nend\n"
                client.send("textDocument/didChange", {
                    "textDocument": {"uri": helper.as_uri(), "version": 2},
                    "contentChanges": [{"text": changed}]})
                assert client.diagnostics(helper.as_uri(), 2, nonempty=True)
                check("entry.author", "author", helper, "User", changed)
                client.send("textDocument/didChange", {
                    "textDocument": {"uri": helper.as_uri(), "version": 3},
                    "contentChanges": [{"text": "record User\n"}]})
                assert client.diagnostics(helper.as_uri(), 3, nonempty=True)
                check("entry.author", "author")
            client.request("shutdown", None, 100)
            client.send("exit", None)
            assert client.proc.wait(timeout=5) == 0
        assert main.read_text() == source and helper.read_text() == model
    print("Checked type definitions passed", configured, links)


def implementation_session(executable):
    with tempfile.TemporaryDirectory(prefix="trb-implementations-") as tmp:
        root = Path(tmp).resolve()
        main, contract, args = fixture(root, True)
        content = "interface Labeler\n\tlabel(input: String): String\nend\n"
        contract.write_text(content)
        # Identical names and signatures in separate modules exercise the
        # checked identity, not a global name or a structural match.
        other = contract.with_name("other.trb")
        other.write_text(content)
        usage = ("import { Labeler as Source } from helper\n"
                 "def show(value: Source): String\n\treturn value.label(\"hi\")\nend\n"
                 "def main()\nend\n")
        main.write_text(usage)

        def implementation(name, module):
            return ("import { Labeler as Source } from " + module + "\n"
                    "class " + name + " implements Source\n"
                    "\tdef label(input: String): String\n\t\treturn input\n\tend\nend\n")

        alpha = main.with_name("a.trb")
        beta = main.with_name("b.trb")
        gamma = main.with_name("c.trb")
        alpha.write_text(implementation("First", "helper"))
        beta.write_text(implementation("Second", "helper"))
        gamma.write_text(implementation("Third", "other"))
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": {}}, 1)
            if info.get("serverInfo", {}).get("name") != "TypeRB Native":
                return
            assert info["capabilities"]["implementationProvider"]
            client.send("initialized", {})

            def opened(path, text):
                client.send("textDocument/didOpen", {"textDocument": dict(
                    uri=path.as_uri(), version=1, text=text, languageId="trb")})
                assert not client.diagnostics(path.as_uri(), 1)

            def location(path, name, source=None):
                text = source or path.read_text()
                pos = text.index(name)
                return {"uri": path.as_uri(), "range": {"start": document_point(text, pos),
                    "end": document_point(text, pos + len(name))}}

            sequence = 2

            def request(path, marker, method="implementation"):
                nonlocal sequence
                sequence += 1
                text = path.read_text()
                at = text.index(marker.replace("‸", "")) + marker.index("‸")
                return client.request("textDocument/" + method,
                    {"textDocument": {"uri": path.as_uri()}, "position": document_point(text, at)}, sequence)

            opened(main, usage)
            opened(contract, content)
            types = [location(alpha, "First"), location(beta, "Second")]
            methods = [location(alpha, "label"), location(beta, "label")]
            for path, marker, want in [(contract, "La‸beler", types),
                                       (contract, "lab‸el(", methods),
                                       (main, "value: So‸urce", types),
                                       (main, ".lab‸el(", methods),
                                       (alpha, "implements Sou‸rce", types),
                                       (other, "Lab‸eler", [location(gamma, "Third")]),
                                       (alpha, "Fir‸st", [])]:
                result = request(path, marker)
                assert result == want, (path.name, marker, result)
            assert request(main, "value: Sou‸rce", "definition") == location(contract, "Labeler")
            assert request(main, ".la‸bel(", "definition") == location(contract, "label")
            symbols = client.request("textDocument/documentSymbol",
                {"textDocument": {"uri": contract.as_uri()}}, 100)
            assert symbols[0]["children"][0]["name"] == "label", symbols
            updated = implementation("Moved", "other")
            opened(beta, updated)
            assert request(main, ".lab‸el(") == methods[:1]
            assert request(other, "Lab‸eler") == [location(beta, "Moved", updated), location(gamma, "Third")]
            client.send("textDocument/didClose", {"textDocument": {"uri": beta.as_uri()}})
            assert request(contract, "Lab‸eler") == types
            assert beta.read_text() == implementation("Second", "helper")
            # An uninstantiated generic class still has an authored
            # contract. The same type name outside the module is unrelated.
            nested = ("module Views\n"
                      "\tinterface Labeler<T>\n\t\tlabel(input: T): T\n\tend\n"
                      "\tclass Identity<T> implements Labeler<T>\n"
                      "\t\tdef label(input: T): T\n\t\t\treturn input\n\t\tend\n\tend\nend\n"
                      "def display(value: Views::Labeler<String>): String\n"
                      "\treturn value.label(\"value\")\nend\n")
            view = main.with_name("view.trb")
            view.write_text(nested)
            opened(view, nested)
            assert request(view, "interface La‸beler") == [location(view, "Identity")]
            assert request(view, "Views::Lab‸eler") == [location(view, "Identity")]
            assert request(view, "Views::Lab‸eler", "definition") == location(view, "Labeler")
            actual = request(view, ".la‸bel(")
            at = nested.index("label(input", nested.index("class Identity"))
            assert actual == [{"uri": view.as_uri(), "range": {"start": document_point(nested, at),
                "end": document_point(nested, at + len("label"))}}], actual
            # The generic implementation is never instantiated. An alias can
            # forward its type argument through another module and back.
            forwarding = main.with_name("forwarding.trb")
            forwarding.write_text("alias Forward<T> = T\n")
            aliased = main.with_name("aliased.trb")
            body = ("import { Forward as Link } from forwarding\n"
                    "interface Printable<T>\n\tprint_value(input: T): T\nend\n"
                    "alias Printer<T> = Link<Printable<T>>\n"
                    "class PrinterImpl<T> implements Printer<T>\n"
                    "\tdef print_value(input: T): T\n\t\treturn input\n\tend\nend\n")
            aliased.write_text(body)
            opened(aliased, body)
            assert request(aliased, "interface Prin‸table") == [location(aliased, "PrinterImpl")]
            at = body.index("print_value", body.index("class PrinterImpl"))
            assert request(aliased, "print_‸value(") == [{"uri": aliased.as_uri(),
                "range": {"start": document_point(body, at),
                          "end": document_point(body, at + len("print_value"))}}]
        print("Configured interface and method implementations passed")


def test_document_session(executable):
    with tempfile.TemporaryDirectory(prefix="trb-test-editor-") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, True)
        test = main.with_name("helper_test.trb")
        unrelated = main.with_name("other_test.trb")
        unrelated.write_text("def unfinished(")
        imports = "import { describe, test, expect } from trb/std/test\n"
        record = "import { Greeting } from helper\n"
        calendar = "import { Date } from trb/std/time\n"

        def suite(body, header=""):
            return (header + imports + 'describe("🍋") do\n\ttest("greet") do\n'
                    '\t\tname := "Ada"\n\t\t' + body + "\n\tend\nend\n")

        valid = suite('expect(name).to_equal("Ada")')
        test.write_text(valid)
        doc = {"uri": test.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": {
                "workspace": {"workspaceEdit": {"documentChanges": True}}}}, 1)
            if info.get("serverInfo", {}).get("name") != "TypeRB Native":
                return
            client.send("initialized", {})
            version = 1
            client.send("textDocument/didOpen", {"textDocument": dict(
                doc, version=version, languageId="trb", text=valid)})
            assert not client.diagnostics(doc["uri"], version)

            def change(source):
                nonlocal version
                version += 1
                client.send("textDocument/didChange", {"textDocument": dict(doc, version=version),
                    "contentChanges": [{"text": source}]})
                return client.diagnostics(doc["uri"], version)

            def request(example, method="completion", header=""):
                left, right = suite(example, header).split("‸")
                source = left + right
                diagnostics = change(source)
                if method in ("definition", "hover"):
                    assert not diagnostics, (source, diagnostics)
                params = {"textDocument": doc, "position": document_point(source, len(left))}
                return client.request("textDocument/" + method, params, 100 + version)

            for example, label, expected in [
                    ("name.upc‸", "upcase", ""),
                    ("expect(na‸)", "name", ""),
                    ("Greeting.ne‸", "new", record),
                    ("Date.new(2025, 1, 2).ye‸", "year", calendar)]:
                items = request(example)["items"]
                matches = [i for i in items if i["label"] == label]
                assert len(matches) == 1, (example, items)
                edits = matches[0].get("additionalTextEdits", [])
                assert [edit["newText"] for edit in edits] == ([expected] if expected else []), matches
            assert "name: String" in str(request('expect(na‸me).to_equal("Ada")', "hover"))
            signature = request("name.upcase(‸)", "signatureHelp")
            assert signature["signatures"][0]["label"] == "upcase(): String", signature
            for example, header, target, word in [
                    ('expect(na‸me).to_equal("Ada")', "", test, "name"),
                    ("expect(Gree‸ting.new(text: name).text).to_equal(name)", record, helper, "Greeting"),
                    ("expect(Greeting.new(text: name).te‸xt).to_equal(name)", record, helper, "text")]:
                location = request(example, "definition", header)
                assert location and location["uri"] == target.as_uri(), (example, location)
                contents = valid if target == test else target.read_text()
                at = contents.index(word)
                assert location["range"] == {"start": document_point(contents, at),
                    "end": document_point(contents, at + len(word))}, location

            source = suite('expect(name).to_equal("Ada")\n\t\texpect(Date.new(2025, 1, 2).year()).to_equal(2025)')
            errors = change(source)
            assert len(errors) == 1 and "Date" in errors[0]["message"], errors
            items = client.request("textDocument/codeAction", {"textDocument": doc,
                "range": errors[0]["range"], "context": {"diagnostics": errors}}, 500)
            assert len(items) == 1, items
            edit = items[0]["edit"]
            assert "changes" not in edit, edit
            entry, = edit["documentChanges"]
            assert entry["textDocument"] == dict(doc, version=version), entry
            assert [item["newText"] for item in entry["edits"]] == [calendar], entry
            # A newly requested fix must refer to the new version even when
            # the diagnostic and the proposed import have not moved.
            errors = change(source + "\n")
            refreshed, = client.request("textDocument/codeAction", {"textDocument": doc,
                "range": errors[0]["range"], "context": {"diagnostics": errors}}, 501)
            current, = refreshed["edit"]["documentChanges"]
            assert current == dict(entry, textDocument=dict(doc, version=version)), current
            assert not change(calendar + source)
            assert test.read_text() == valid and main.read_text() == VALID
        print("Configured test document queries and import quick fixes passed")


def rejected_rename(client, params, name, prefix):
    client.send("textDocument/rename", dict(params, newName=name), 70)
    error = client.receive(lambda m: m.get("id") == 70)["error"]
    assert error["code"] == -32803 and error["message"].startswith(prefix), error


def unfinished_navigation(executable, configured):
    with tempfile.TemporaryDirectory(prefix="navigation-edit-") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, configured)
        doc = {"uri": main.as_uri()}
        original = helper.read_text()
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": {}}, 1)
            if info.get("serverInfo", {}).get("name") != "TypeRB Native":
                return
            client.send("initialized", {})
            version = 0

            def edit(text, invalid=True):
                nonlocal version
                version += 1
                if version == 1:
                    client.send("textDocument/didOpen", {"textDocument": dict(
                        doc, version=version, languageId="trb", text=text)})
                else:
                    client.send("textDocument/didChange", {"textDocument": dict(
                        doc, version=version), "contentChanges": [{"text": text}]})
                return client.diagnostics(doc["uri"], version, nonempty=invalid)

            def location(file, text, marker, name):
                at = text.index(marker)
                return {"uri": file.as_uri(), "range": {
                    "start": document_point(text, at), "end": document_point(text, at + len(name))}}

            def at(marker, delta=1):
                return {"textDocument": doc, "position": document_point(src, src.index(marker) + delta)}

            def request(method, marker, delta=1, **options):
                return client.request("textDocument/" + method, dict(at(marker, delta), **options), 108)

            for prefix, tail in [("", "row."), ("", "row.te"), ("", "row.text.upc"),
                                 ("", "puts(row.text.)"), ("", "unknown()"),
                                 ('puts(1 + true)\n\t', ""), ('missing("🍋")\n\t', "")]:
                src = VALID.replace('\tputs("🍋"', "\t" + prefix + 'puts("🍋"').replace(
                    "\nend\n", "\n\t" + tail + "\nend\n").replace("\n", "\r\n")
                edit(src)
                local = location(main, src, "row :=", "row")
                assert request("definition", "row.text") == local, (prefix, tail)
                assert request("definition", "helper")["uri"] == helper.as_uri()
                assert request("definition", "Greeting.new") == location(helper, original, "Greeting", "Greeting")
                assert request("definition", "row.text", 5) == location(helper, original, "text:", "text")
                assert request("definition", "greeting_text(row)") == location(helper, original, "greeting_text(", "greeting_text")
                detail = request("hover", "row.text")
                assert detail and "Greeting" in detail["contents"]["value"], detail
                refs = request("references", "row.text", context={"includeDeclaration": True})
                expected = 4 if "row." in tail else 3
                assert len(refs) == expected and local in refs, (prefix, tail, refs)
                assert len(request("documentHighlight", "row.text")) == expected
                if tail.startswith("row."):
                    assert request("definition", "\t" + tail + "\r\n", 2) == local
                if "row.text" in tail:
                    field = request("definition", "\t" + tail + "\r\n", tail.index("text") + 2)
                    assert field == location(helper, original, "text:", "text"), (tail, field)
                if tail == "row.te":
                    assert request("definition", "row.te\r\n", 5) is None
                rejected_rename(client, at("row.text"), "message", "Fix the project before renaming:")

            def block_info():
                local = location(main, src, "item|", "item")
                assert request("definition", "item.") == local
                assert request("typeDefinition", "item.") == location(helper, original, "Greeting", "Greeting")
                hover = request("hover", "item.")
                assert hover and "item: Notice" in hover["contents"]["value"], hover
                hints = client.request("textDocument/inlayHint", {
                    "textDocument": doc, "range": {"start": document_point(src, 0),
                                                   "end": document_point(src, len(src))}}, 109)
                assert any(h["position"] == local["range"]["end"] and h["label"] == ": Notice"
                           for h in hints), hints
                refs = request("references", "item.", context={"includeDeclaration": True})
                assert refs == [local, location(main, src, "item.", "item")], (src, refs)
                assert request("references", "item|", context={"includeDeclaration": True}) == refs, src
                return hints

            # The inner item shadows the surrounding String. A read-only
            # check can repair the map, but the next interpolation still
            # uses the outer item at the original UTF-16 column.
            block = ('import { Greeting as Notice } from helper\n\n'
                     'def main()\n\trow := Notice.new(text: "hi")\n\titem := "outer"\n'
                     '\tputs("📚 #{[row].map { |item| item.text }[0]} #{item}")\nend\n')
            for member in ["text", "te", "", "text.upc", "text.upc()", "text"]:
                src = block.replace("item.text", "item." + member).replace("\n", "\r\n")
                errors = edit(src, member != "text")
                block_info()
                outer = [location(main, src, "item :=", "item"), location(main, src, "item}", "item")]
                for marker in ["item :=", "item}"]:
                    assert request("references", marker, context={"includeDeclaration": True}) == outer, (src, marker)
                    assert request("definition", marker) == outer[0], (src, marker)
                    hover = request("hover", marker)
                    assert hover and "item: String" in hover["contents"]["value"], (src, marker, hover)
                    assert hover["range"] == location(main, src, marker, "item")["range"]
                    assert request("typeDefinition", marker) is None
                if member != "text":
                    name = {"": ".", "te": "te", "text.upc": "upc", "text.upc()": "upc"}[member]
                    pos = src.index(name, src.index("item.") + len("item"))
                    assert errors[0]["range"] == {"start": document_point(src, pos),
                                                  "end": document_point(src, pos + len(name))}, errors
                    rejected_rename(client, at("item."), "entry", "Fix the project before renaming:")
                if member.startswith("text.upc"):
                    assert request("definition", "item.text", 6) == location(helper, original, "text:", "text")

            # Check the same read outside interpolation. The unfinished
            # expression does not establish an element type for labels.
            for statement in ['labels := [row].map { |item| item. }\n\tputs(labels.join(", "))',
                              '[row].each { |item| puts(item.te) }',
                              'labels := [row].map { |item|\n\t\titem.te\n\t}\n\tputs(labels.join(", "))',
                              'labels := [row].map do |item|\n\t\t"📚 #{item.}"\n\tend\n\tputs(labels.join(", "))',
                              'labels := [row].map do |item|\n\t\t"📚 #{item.te}"\n\tend\n\tputs(labels.join(", "))',
                              '[row].each do |item|\n\t\tputs("📚 #{item.te}")\n\tend',
                              '[row].each { |item|\n\t\tputs(item.text.strip().upc)\n\t}']:
                src = block[:block.index('item :=')] + statement + "\nend\n"
                edit(src)
                hints = block_info()
                if "labels" in src:
                    p = document_point(src, src.index("labels") + len("labels"))
                    assert all(h["position"] != p for h in hints), (statement, hints)
                    assert request("definition", "labels.join") is None
                    assert request("hover", "labels.join") is None

            # A truncated call may leave a record that cannot be printed.
            # Query the declaration as well as the use, even if a field label
            # has the same name or the closing parenthesis is still missing.
            def check_notice(name, markers):
                sites = [location(main, src, marker, name) for marker in markers]
                for marker in markers:
                    assert request("definition", marker) == sites[0], (src, marker)
                    assert request("typeDefinition", marker) == location(helper, original, "Greeting", "Greeting")
                    for include in (True, False):
                        got = request("references", marker, context={"includeDeclaration": include})
                        assert got == (sites if include else sites[1:]), (src, marker, got)
                    highlights = request("documentHighlight", marker)
                    assert [h["range"] for h in highlights] == [s["range"] for s in sites], (src, marker)
                    hover = request("hover", marker)
                    assert hover and name + ": Notice" in hover["contents"]["value"], (src, marker, hover)

            # A Symbol and a Hash key can be spelled like the type.
            # The second Hash uses a computed key, which is a real read.
            src = (block[:block.index("item :=")] +
                   '_keys := {Notice: :Notice, (text): :text, (row): :row}\n'
                   '\t_tag := :"#{Notice}"\n\t_labels := {row.text => row.text}\n'
                   '\tputs("📚 #{ :Notice }")\nend\n')
            edit(src, False)
            for marker, delta in [("Notice:", 1), (":Notice", 2), ("text):", 1), (":text", 2),
                                  ("row):", 1), (":row", 2), (":Notice }", 2), (':"#{Notice}"', 4)]:
                for operation in ("definition", "typeDefinition", "hover", "prepareRename"):
                    assert request(operation, marker, delta) is None, (marker, operation)
                assert not request("references", marker, delta, context={"includeDeclaration": True}), marker
            check_notice("row", ["row :=", "row.text =>", "row.text}"])

            # Even a single dot before the closing brace must not move a
            # later interpolation or let its name bind to the parameter.
            for member in ["", "t", "te", "text.upc"]:
                src = block.replace("item := \"outer\"", 'item := Notice.new(text: "outside")')
                src = src.replace(" { |item| item.text }", "{|item|item." + member + "}")
                src = src.replace("} #{item}", "}#{item.text}")
                edit(src)
                check_notice("item", ["item :=", 'item.text}"'])
                check_notice("item", ["item|", "item." + member + "}"])
                assert request("definition", 'item.text}"', 6) == location(helper, original, "text:", "text")
                rejected_rename(client, at("item :="), "other", "Fix the project before renaming:")

            for field in ["upc", "text"]:
                src = ('import { Greeting as Notice } from helper\n\ndef main()\n'
                       '\ttext := Notice.new(text: "Ada")\n'
                       '\tputs("📚 #{text.text.' + field + '} / #{text.text}")\nend\n').replace("\n", "\r\n")
                errors = edit(src)
                pos = src.index("text.text.") + len("text.text.")
                assert errors[0]["range"] == {"start": document_point(src, pos),
                                              "end": document_point(src, pos + len(field))}, errors
                check_notice("text", ["text :=", "text.text.", 'text.text}"'])
                assert request("definition", "text.text.", 6) == location(helper, original, "text:", "text")
                assert request("definition", "text.text.", 10) is None
                rejected_rename(client, at("text :="), "other", "Fix the project before renaming:")

            for call in ["puts(text.te)", "puts(text.te", "puts(text.", "puts(text.te # )",
                         "puts(text.te\n\tputs(text.text)", "puts(text.te\n\tother := 2\n\tputs(other)"]:
                src = ('import { Greeting as Notice } from helper\n\ndef main()\n'
                       '\ttext := Notice.new(text: "Ada")\n\t' + call + '\nend\n').replace("\n", "\r\n")
                edit(src)
                markers = ["text :=", "text."]
                if "puts(text.text)" in call:
                    markers.append("text.text")
                check_notice("text", markers)
                assert request("definition", "text.", 5) is None
                rejected_rename(client, at("text :="), "other", "Fix the project before renaming:")

            for tail in ["", "\n\t\tputs(item.text)"]:
                src = (block[:block.index("item :=")] + "[row].each do |item|\n\t\tputs(item.te" +
                       tail + "\n\tend\nend\n").replace("\n", "\r\n")
                edit(src)
                check_notice("item", ["item|", "item."] + (["item.text"] if tail else []))
                check_notice("row", ["row :=", "row]"])

            # Grouping, line breaks or a comment can mask the member
            # error. Only the private copy should gain a closing delimiter.
            header = block[:block.index("item :=")].replace(
                "def main()",
                "def upper(s: String): String\n\treturn s.upcase()\nend\n"
                "def join(a: String, b: String): String\n\treturn a + b\nend\ndef main()")

            def with_call(call):
                return (header + "[row].each do |item|\n\t\t" + call + "\n\tend\nend\n").replace("\n", "\r\n")

            for call in ['puts((item.te)', 'puts(((item.))', 'puts([item.][0]',
                         'puts((item.te)\n\t\t# before the terminator\n',
                         'puts( # )\n\t\t\t(item.te # )\n\t\t)',
                         'puts(\n\t\t\titem.te\n\t\t)', 'puts(upper((item.te))',
                         'puts("📚 #{item.te}"', 'puts("📚 #{"駅 #{item.te}"}"']:
                src = with_call(call)
                errors = edit(src)
                assert errors and errors[0]["code"] in ("TRBN4002", "TRBN4004"), (call, errors)
                check_notice("item", ["item|", "item."])
                check_notice("row", ["row :=", "row]"])
                rejected_rename(client, at("item|"), "entry", "Fix the project before renaming:")

            # Keep both statements at their original positions.
            for body, markers, expected in [
                ("[row].each { |item| puts(item.te‸ }", ["item.te"], "text"),
                ("[row].each { |item| puts((item.‸); puts(item.text) }", ["item.)", "item.text"], "text"),
                ("[row].each { |item| puts(item.text); puts((item.te‸) }", ["item.text", "item.te)"], "text"),
                ("[row].each do |item|\n\t\tputs((item.text.upc‸); puts(item.text)\n\tend",
                 ["item.text.upc", "item.text)"], "upcase"),
            ]:
                marked = (header + body + "\nend\n").replace("\n", "\r\n")
                src = marked.replace("‸", "")
                edit(src)
                point = document_point(src, marked.index("‸"))
                items = client.request("textDocument/completion", {"textDocument": doc, "position": point}, 108)
                assert expected in {item["label"] for item in items["items"]}, (body, items)
                check_notice("item", ["item|", *markers])
                if "item.text)" in body:
                    assert request("definition", "item.text)", 6) == location(helper, original, "text:", "text")

            # Closing a call cannot erase an unrelated error or a second broken statement.
            for call in ["puts((item.te]", "puts((item.te)\n\t\tmissing()",
                         "puts((item.te)\n\t\tputs((item.te)", "puts((item.te(missing()))",
                         "puts((item.te)\n\t\t# next line\n\t\tmissing()",
                         "missing((item.)", "puts(missing(item.)", "puts(join(item.)"]:
                src = with_call(call)
                edit(src)
                assert request("definition", "item.") is None, src
                assert not request("references", "item|", context={"includeDeclaration": True}), src

            # Keep adjacent interpolations, including another use of the
            # parameter. Reject the whole draft when a sibling still fails.
            for body in ['[row].each { |item| puts("📚 #{item.} / #{item.text}") }',
                         'puts([row].map { |item| "#{item.text} 📚 #{item.te}" }[0])']:
                src = block[:block.index('item :=')] + body + "\nend\n"
                edit(src)
                expected = [location(main, src, "item|", "item")]
                uses = ["item.}", "item.text}"] if "each" in body else ["item.text}", "item.te}"]
                expected.extend(location(main, src, name, "item") for name in uses)
                for name in ["item|", *uses]:
                    assert request("references", name, context={"includeDeclaration": True}) == expected, src
                assert request("definition", "item.text}", 6) == location(helper, original, "text:", "text")
                src = src.replace("item.text}", "missing()}")
                edit(src)
                assert not request("references", "item|", context={"includeDeclaration": True})

            # The result of the unfinished map cannot determine the type
            # of a parameter in a later block in the same interpolation.
            src = block.replace("item.text }[0]", "item. }.map { |label| label }[0]")
            edit(src)
            hints = block_info()
            assert all(h["position"] != document_point(src, src.index("label|") + len("label"))
                       for h in hints), hints

            for damaged in ["item.te(missing())", "missing(); item.", "item.te + item.text",
                            "item.te + item.te", "item.text.strip(missing()).upc", "item.text.size()"]:
                src = block.replace("item.text", damaged)
                edit(src)
                assert request("definition", "item.") is None, damaged
                assert not request("references", "item.", context={"includeDeclaration": True}), damaged

            # Both map and join are calls. Only upc can be the failed
            # field access on this line, including after an emoji.
            for value in ['names.map { |name| name.upc }.join(", ")',
                          'names.map { |name| name.strip().upc }.join(", ")',
                          'names.map { |name| "📚 #{name.upc}" }.join(", ")',
                          '"📚 #{names.map { |name| name.upc }[0]}"']:
                src = 'def main()\n\tnames := ["Ada"]\n\tputs(' + value + ')\nend\n'
                errors = edit(src)
                assert errors[0]["range"] == location(main, src, "upc", "upc")["range"], errors
                assert request("definition", "name.") == location(main, src, "name|", "name")
                assert "name: String" in request("hover", "name.")["contents"]["value"]
                assert request("typeDefinition", "name.") is None

            # An unfinished interpolation can occur outside a block too.
            # Other expressions in the literal remain live references.
            for statement in ['puts("📚 #{row.} / #{row.text}")',
                              'label := "#{row.te} 📚 #{row.text}"\n\tputs(label)']:
                src = block[:block.index('item :=')] + statement + "\nend\n"
                edit(src)
                expected = [location(main, src, marker, "row") for marker in ("row :=", "row.", "row.text")]
                for use in ("row :=", "row.", "row.text"):
                    assert request("references", use, context={"includeDeclaration": True}) == expected, (use, src)
                assert request("typeDefinition", "row.") == location(helper, original, "Greeting", "Greeting")
                assert request("definition", "row.text", 5) == location(helper, original, "text:", "text")
                rejected_rename(client, at("row."), "entry", "Fix the project before renaming:")

            for chain in ["name.upc", "name.", "name.strip().upc", "names[0].upc", "names[0]."]:
                name = "names" if "[" in chain else "name"
                value = '["Ada"]' if name == "names" else '"Ada"'
                src = 'def main()\n\t' + name + ' := ' + value + '\n\tputs("📚 #{' + chain + '}")\nend\n'
                edit(src)
                decl = location(main, src, name + " :=", name)
                assert request("definition", chain) == decl
                assert request("references", chain, context={"includeDeclaration": True}) == [
                    decl, location(main, src, chain, name)]
                assert len(request("documentHighlight", chain)) == 2

            for other in ["item", "missing()"]:
                src = block[:block.index('item :=')] + 'item := "#{row.} #{' + other + '}"\n\tputs(item)\nend\n'
                edit(src)
                assert not request("references", "row.", context={"includeDeclaration": True})

            # The right-hand side reads the outer local. An annotation
            # and a later use of the inner name must not change that.
            for statement, access in [
                ("if true; name := name.upc; puts(name); end", "name.upc"),
                ("if true; name := (name.strip()).upc; puts(name); end", "name.strip()).upc"),
                ("if true\n\t\tname: Integer := name.\n\t\tputs(name)\n\tend", "name."),
                ("[1].each { |n| puts(n); name := (name.upc); puts(name) }", "name.upc"),
                ('[1].each do |n|\n\t\tname := "📚 #{name.upc}"\n\t\tputs(name); puts(n)\n\tend',
                 "name.upc"),
                ("if true; name: Integer := name.upc.size(); puts(name.positive?()); end", "name.upc"),
                ("if true; name: String? := name.upc; puts(name != nil); end", "name.upc"),
                ("if true; name: Array<Array<String>> := [[name.upc]]; puts(name.size()); end", "name.upc"),
                ("if true\n\t\tname: Integer := (\n\t\t\t# read the outer name\n"
                 "\t\t\tname.upc.size()\n\t\t)\n\t\tputs(name)\n\tend", "name.upc"),
                ("[1].each { |n| puts(n); name := [\n\t\tname.upc\n\t]; puts(name.size()) }", "name.upc"),
            ]:
                src = ('def main()\n\tname := "Ada"\n\tputs("📚"); ' + statement +
                       '\n\tputs(name.downcase())\nend\n').replace("\n", "\r\n")
                edit(src)
                markers = ['name := "Ada"', access, "name.downcase"]
                expected = [location(main, src, marker, "name") for marker in markers]
                for marker in markers:
                    assert request("definition", marker) == expected[0], (statement, marker)
                    assert request("references", marker, context={"includeDeclaration": True}) == expected
                    highlights = request("documentHighlight", marker)
                    assert [h["range"] for h in highlights] == [e["range"] for e in expected]
                    assert "name: String" in request("hover", marker)["contents"]["value"]
                items = request("completion", access, len(access))["items"]
                assert "upcase" in {item["label"] for item in items}, statement
                inner = next((key for key in ["name.positive?", "name.size()", "name != nil"]
                              if key in statement), "name)")
                assert request("definition", inner) != expected[0]
                rejected_rename(client, at(access), "source", "Fix the project before renaming:")

            # A duplicate binding does not give the outer one any more
            # references after the initializer. The edit stays invalid.
            for value in ["name.", "name.upc", "name.upcase().size()", "(\n\t\tname.upc\n\t)"]:
                src = ('def main()\n\tname := "Ada"\n\tname: Integer := ' + value +
                       '\n\tputs(name)\nend\n')
                edit(src)
                markers = ['name := "Ada"', "name.upc" if "\n" in value else value]
                expected = [location(main, src, marker, "name") for marker in markers]
                for marker in markers:
                    assert request("definition", marker) == expected[0], (src, marker)
                    assert request("references", marker, context={"includeDeclaration": True}) == expected
                for marker in ["name: Integer", "name)"]:
                    assert request("definition", marker) is None, (src, marker)
                    assert not request("references", marker, context={"includeDeclaration": True})
                rejected_rename(client, at(markers[1]), "source", "Fix the project before renaming:")

            # A bare newline after := does not group the following line.
            # Neither name may acquire uses from the other scope.
            src = ('def main()\n\tname := "Ada"\n\tif true\n\t\tname :=\n\t\tname.upc\n'
                   '\t\tputs(name)\n\tend\n\tputs(name.downcase())\nend\n')
            edit(src)
            for marker in ["name.upc", "name)"]:
                assert request("definition", marker) is None
                assert not request("references", marker, context={"includeDeclaration": True})
                assert not request("documentHighlight", marker)
            rejected_rename(client, at("name.upc"), "source", "Fix the project before renaming:")

            # A second open buffer can move a target during recovery.
            shifted = "# unsaved\n\n" + original
            client.send("textDocument/didOpen", {"textDocument": dict(
                uri=helper.as_uri(), version=1, languageId="trb", text=shifted)})
            src = VALID.replace("\nend\n", "\n\trow.\nend\n")
            edit(src)
            assert request("definition", "Greeting.new") == location(helper, shifted, "Greeting", "Greeting")

            # A record cannot be interpolated by value. Even so, the
            # receiver belongs to the outer binding until the string ends.
            for name, access in [("row", "."), ("row", ".te"), ("𠀋row", ".te")]:
                src = (VALID.split("\tputs(", 1)[0] +
                       '\tif true; row := "📚 #{row' + access + '}!"; puts(row.size()); end\n'
                       '\tputs(row.text)\n\tputs(greeting_text(row))\nend\n')
                src = src.replace("row", name).replace("\n", "\r\n")
                edit(src)
                markers = [name + suffix for suffix in [" := Greeting", access + "}", ".text)", "))"]]
                expected = [location(main, src, marker, name) for marker in markers]
                for marker in markers:
                    assert request("definition", marker) == expected[0], (src, marker)
                    assert request("typeDefinition", marker) == location(helper, shifted, "Greeting", "Greeting")
                    assert request("references", marker, context={"includeDeclaration": True}) == expected
                for marker in [name + ' := "', name + ".size"]:
                    assert request("definition", marker) is None, (src, marker)
                    assert not request("references", marker, context={"includeDeclaration": True})
                rejected_rename(client, at(markers[1]), "other", "Fix the project before renaming:")

            # A partial field is still a read of the old record, even
            # when its eventual String value is used on the next line.
            for name, expr, use, read in [
                ("row", "row.", "row", "row.;"),
                ("row", "(row.te)", "row.upcase()", "row.te)"),
                ("row", "[row.te][0]", "row.upcase()", "row.te]"),
                ("𠀋row", '{by: row.te}["by"]', "row.upcase()", "row.te}"),
                ("row", "Greeting.new(text: row.text).te", "row.upcase()", "row.text).te"),
            ]:
                src = (VALID.split("\tputs(", 1)[0] +
                       '\tif true; puts("📚"); row := ' + expr + '; puts(' + use + '); end\n'
                       '\tputs("outer " + row.text)\n\tputs(greeting_text(row))\nend\n')
                src = src.replace("row", name).replace("\n", "\r\n")
                markers = [name + ' := Greeting', read.replace("row", name), name + ".text)\r\n", name + "))"]
                edit(src)
                expected = [location(main, src, marker, name) for marker in markers]
                for marker in markers:
                    assert request("definition", marker) == expected[0], (src, marker)
                    assert request("typeDefinition", marker) == location(helper, shifted, "Greeting", "Greeting")
                    assert request("references", marker, context={"includeDeclaration": True}) == expected
                inner = use.replace("row", name) + ");"
                assert request("definition", inner) is None
                assert request("typeDefinition", inner) is None
                assert not request("references", inner, context={"includeDeclaration": True})
                rejected_rename(client, at(markers[1]), "other", "Fix the project before renaming:")

            for output in ["puts(other)", "puts(row.upcase(other))", "puts(row.upcase()); missing()",
                           'puts("#{row.upcase()} #{bad()}")', "puts(row, bad())"]:
                src = (VALID.split("\tputs(", 1)[0] +
                       '\tif true; row := row.te; ' + output + '; end\n'
                       '\tputs("outer " + row.text)\n\tputs(greeting_text(row))\nend\n')
                edit(src)
                assert not request("references", "row.te;", context={"includeDeclaration": True}), output
                rejected_rename(client, at("row.te;"), "other", "Fix the project before renaming:")

            for body in ["{ |n| puts(n); row := row.te; puts(row) }",
                         "do |n|\n\t\tputs(n); row := row.te; puts(row)\n\tend"]:
                src = (VALID.split("\tputs(", 1)[0] +
                       '\tcopy := [1].map ' + body + '\n\tputs(copy.size())\n'
                       '\tputs("outer " + row.text)\n\tputs(greeting_text(row))\nend\n')
                edit(src)
                assert not request("references", "row.te;", context={"includeDeclaration": True}), body

            # Only the final member is unfinished. The field and function
            # in the initializer still have definitions in the open helper.
            for expr, read, target, declared, name in [
                ("row.text.upc", "row.text.upc", "text.upc", "text:", "text"),
                ("(row.text).", "row.text).", "text).", "text:", "text"),
                ("greeting_text(row).upc", "row).upc", "greeting_text(row)", "greeting_text(", "greeting_text"),
                ('"📚 #{greeting_text(row).}"', "row).}", "greeting_text(row)", "greeting_text(", "greeting_text"),
            ]:
                src = (VALID.split("\tputs(", 1)[0] +
                       '\tif true; puts("📚"); row := ' + expr + '; puts(row.size()); end\n'
                       '\tputs("outer " + row.text)\n\tputs(greeting_text(row))\nend\n').replace("\n", "\r\n")
                edit(src)
                markers = ["row := Greeting", read, "row.text)\r\n", "row))"]
                expected = [location(main, src, marker, "row") for marker in markers]
                for marker in markers:
                    assert request("definition", marker) == expected[0], (expr, marker)
                    assert request("typeDefinition", marker) == location(helper, shifted, "Greeting", "Greeting")
                    assert request("references", marker, context={"includeDeclaration": True}) == expected
                member = location(helper, shifted, declared, name)
                assert request("definition", target) == member, expr
                assert member in request("references", target, context={"includeDeclaration": True})
                assert request("definition", "row.text)\r\n", 5) == location(helper, shifted, "text:", "text")
                assert request("definition", "row.size") != expected[0]
                assert request("typeDefinition", "row.size") is None
                rejected_rename(client, at(target), "other", "Fix the project before renaming:")

            # An editor uses the file list to decide which open buffers to
            # share. Keep complete imports visible even if the body stops
            # parsing. Removing or replacing the import must still take effect.
            if not configured:
                def files():
                    return set(client.request("typerb/fileRootFiles", {}, 110))

                body = ('def main()\n\trows := [Notice.new(text: "hi")]\n'
                        '\trows.each do |item|\n\t\tputs("📚 #{item.} / #{item.text}")\n\tend\nend\n')
                header = '# 📚\nimport {\n\tGreeting as Notice,\n} from "./helper.trb"\n\n'
                src = (header + body).replace("\n", "\r\n")
                problem = edit(src)
                assert problem[0]["code"] == "TRBN4002", problem
                assert files() == {str(main), str(helper)}, files()
                assert request("typeDefinition", "item.") == location(helper, shifted, "Greeting", "Greeting")
                assert files() == {str(main), str(helper)}, files()
                rejected_rename(client, at("item."), "other", "Fix the project before renaming:")

                sibling = main.with_name("other.trb")
                sibling.write_text(original)
                src = src.replace("helper.trb", "other.trb")
                edit(src)
                assert files() == {str(main), str(sibling)}, files()
                src = '# import { Greeting } from helper\n' + body
                edit(src)
                assert files() == {str(main)}, files()
                src = header + body
                edit(src)
                assert files() == {str(main), str(helper)}, files()

                # A quote stops lexing before any statements are parsed.
                # Keep complete imports, never an unfinished or removed path.
                for tail in ['def main()\n\tputs("📚 #{row.', 'import { Text } from "./oth']:
                    src = (header + tail).replace("\n", "\r\n")
                    problem = edit(src)
                    assert problem[0]["code"] == "TRBN4001", problem
                    assert files() == {str(main), str(helper)}, files()
                src = 'import { Greeting } from "./helper.trb'
                edit(src)
                assert files() == {str(main)}, files()

                # A missing second import must not hide the first one's helpers.
                sibling.write_text('import { Greeting } from "./helper.trb"\n')
                src = 'import { Greeting } from "./other.trb"\nimport { Text } from "./missing.trb"\n'
                problem = edit(src)
                assert problem[0]["code"] == "TRBN4003", problem
                assert files() == {str(main), str(sibling), str(helper)}, files()
                sibling.unlink()
            client.send("textDocument/didClose", {"textDocument": {"uri": helper.as_uri()}})

            # Leave the entire receiver in place while the rightmost
            # member is unfinished. Names removed by the projection and
            # unverified edits must stay unavailable.
            method = "def display(person: String): String\n return person.upc\nend\n"
            for body, declaration, use in [
                    (method, "person:", "person.upc"),
                    (method.replace("display(", "display<T>("), "person:", "person.upc"),
                    ("class Speaker\n" + method.replace("display", "self.display") + "end\n",
                     "person:", "person.upc"),
                    (method.replace(".upc", "."), "person:", "person."),
                    (method.split("end")[0], "person:", "person.upc"),
                    ("def display(person: String)\n puts(person.upc)\nend\n", "person:", "person.upc"),
                    ("def display(person: String)\n puts(person.upc\nend\n", "person:", "person.upc"),
                    ("def display(person: String)\n puts(person.upcase().missing())\nend\n",
                     "person:", "person.upcase"),
                    ("def display(person: String)\n puts(person + unknown)\nend\n", "person:", "person +"),
                    ("def display(item: Integer | String, person: Integer)\n case item\n"
                     " when String(person)\n  puts(person.unknown())\n when Integer(_n)\n"
                     "  puts(person)\n end\nend\n", "person)", "person.unknown")]:
                src = VALID + "\n" + body.replace("\n", "\r\n")
                edit(src)
                local = location(main, src, declaration, "person")
                assert request("definition", use) == local, body
                refs = request("references", use, context={"includeDeclaration": True})
                assert len(refs) == 2 and local in refs, (body, refs)
                assert len(request("documentHighlight", use)) == 2
                result = request("hover", use)
                assert result and "String" in result["contents"]["value"], (body, result)
                if "person.upc\r" in src:
                    assert request("definition", "person.upc", 8) is None
                rejected_rename(client, at(use), "other", "Fix the project before renaming:")

            # An unused generic body is checked on the template fork.
            # Its authored references are the same after specialization.
            template = ("def choose<T>(person: T): T\n local := person\n return local\nend\n")
            calls = 'def demo()\n puts(choose<String>("Ada"))\n puts(choose<Integer>(1))\nend\n'
            for uses in ["", calls]:
                src = VALID + "\n" + template + uses
                edit(src, False)
                for name, first, second in [("person", "person:", "person\n return"),
                                            ("local", "local :=", "local\nend")]:
                    expected = [location(main, src, m, name) for m in (first, second)]
                    assert request("definition", second) == expected[0]
                    assert request("references", second, context={"includeDeclaration": True}) == expected
                    change = request("rename", first, newName="revised")
                    edits = change["changes"][main.as_uri()]
                    assert [op["range"] for op in edits] == [e["range"] for e in expected]
                    assert all(op["newText"] == "revised" for op in edits)

            # Never reuse an older binding or omit a conflicting declaration.
            # Two independent errors still prevent navigation.
            for damaged in ["row := 42", "row = 42", "unknown()\n\trow.", "if true", "missing(); row := 1"]:
                src = VALID.replace('\tputs("🍋"', "\t" + damaged + '\n\tputs("🍋"')
                edit(src)
                assert request("definition", "row.text") is None, damaged
                assert not request("references", "row.text", context={"includeDeclaration": True}), damaged
            # Import paths are resolved during loading. The symbol can still
            # be unused or followed by a declaration that does not parse.
            for suffix in ["", "\ndef broken(", '\ndef unfinished()\n\tputs("']:
                src = VALID.splitlines()[0] + "\n" + suffix
                edit(src)
                target = request("definition", "helper")
                assert target and target["uri"] == helper.as_uri(), (suffix, target)
            src = VALID.replace("from helper", "from absent")
            edit(src)
            assert request("definition", "absent") is None
            src = VALID
            edit(src, False)
            assert request("definition", "row.text") == location(main, src, "row :=", "row")
            assert client.request("textDocument/prepareRename", at("row.text"), 301)

            # Moving a complete signature in a broken dependency should still
            # navigate to that signature, not to a stale line or a similar name.
            imported = {"uri": helper.as_uri()}
            broken = "\n\n" + original.replace("return row.text", "return missing(row)") + "gre\n"
            client.send("textDocument/didOpen", {"textDocument": dict(
                imported, version=1, languageId="trb", text=broken)})
            client.diagnostics(helper.as_uri(), 1, True)
            target = location(helper, broken, "greeting_text(", "greeting_text")
            pos = {"textDocument": imported, "position": target["range"]["start"]}
            header = client.request("textDocument/hover", pos, 302)
            assert header and "greeting_text" in header["contents"]["value"], header
            assert request("definition", "greeting_text(row)") == target
            rejected_rename(client, at("greeting_text(row)"), "describe_row", "Fix the project before renaming:")

            def change_caller(text):
                nonlocal src, version
                src, version = text, version + 1
                client.send("textDocument/didChange", {
                    "textDocument": dict(doc, version=version), "contentChanges": [{"text": src}]})

            alias = VALID.replace("greeting_text }", "greeting_text as describe }").replace(
                "greeting_text(row)", "describe(row)")
            change_caller(alias)
            assert request("definition", "describe(row)") == target
            change_caller(alias.replace("\trow :=", "\tdescribe := 1\n\trow :="))
            assert request("definition", "describe(row)") is None
            change_caller(alias)

            for revision, replacement in enumerate([
                    broken.replace("greeting_text", "other"),
                    broken.split("def greeting_text")[0] + "gre\n",
                    broken.replace("gre\n", "def greeting_text(n: Integer): Integer\n return n\nend\n")
            ], start=2):
                client.send("textDocument/didChange", {
                    "textDocument": dict(imported, version=revision), "contentChanges": [{"text": replacement}]})
                assert request("definition", "describe(row)") is None, replacement
                change_caller(VALID)
                assert request("definition", "greeting_text(row)") is None, replacement
                change_caller(alias)
            client.send("textDocument/didChange", {
                "textDocument": dict(imported, version=5), "contentChanges": [{"text": broken}]})
            assert request("definition", "describe(row)") == target
            change_caller(VALID.replace("\trow :=", "\tgreeting_text := 1\n\trow :="))
            assert request("definition", "greeting_text(row)") is None
            assert main.read_text() == VALID and helper.read_text() == original
        print("Read-only navigation during an incomplete edit passed", configured)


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


def payload_navigation(executable):
    with tempfile.TemporaryDirectory(prefix="trb-pattern-") as tmp:
        root = Path(tmp).resolve()
        main, helper, args = fixture(root, True)
        helper.write_text("enum Entry<T>\n Named(id: Integer, *, text: T, old: String)\n"
                          " Missing(*, text: String)\nend\n")
        source = ("import { Entry as Item } from helper\n"
                  "def show(row: Item<String>): String\n case row\n"
                  " when Item::Named(id, old: prev, text: text)\n"
                  "  return text.upcase() + prev + id.to_s()\n"
                  " when Item::Missing(text: text)\n  return text\n end\nend\n"
                  "def main()\n puts(show(Item<String>::Named(1, old: \"!\", text: \"Ada\")))\nend\n")
        main.write_text(source)
        doc = {"uri": main.as_uri()}
        with server([executable, "lsp", *args], root) as client:
            info = client.request("initialize", {"capabilities": {}}, 1)
            if info.get("serverInfo", {}).get("name") != "TypeRB Native":
                return
            client.send("initialized", {})
            client.send("textDocument/didOpen", {"textDocument": dict(
                doc, languageId="trb", version=1, text=source)})
            assert not client.diagnostics(doc["uri"], 1)
            for needle, new_name, markers, definition in [
                    ("Named(id", "Titled", ["Named(id", "Named(1"], "Named(id"),
                    ("text: text", "title", ["text: text", 'text: "Ada"'], "text: T"),
                    ('text: "Ada"', "caption", ["text: text", 'text: "Ada"'], "text: T"),
                    ("text.upcase", "value", ["text)\n  return text.upcase", "text.upcase"], ""),
                    ("text)\n  return text\n", "value", ["text)\n  return text\n", "text\n end"], "")]:
                at = {"textDocument": doc, "position": document_point(source, source.index(needle) + 1)}
                expected = {main.as_uri(): [source.index(s) for s in markers]}
                if definition:
                    expected[helper.as_uri()] = [helper.read_text().index(definition)]
                target = client.request("textDocument/definition", at, 2)
                path = helper if definition else main
                first = expected[path.as_uri()][0]
                assert target and target["uri"] == path.as_uri(), (needle, target)
                assert target["range"]["start"] == document_point(path.read_text(), first), target
                refs = client.request("textDocument/references", dict(
                    at, context={"includeDeclaration": True}), 3)
                change = client.request("textDocument/rename", dict(at, newName=new_name), 4)
                assert change and set(change["changes"]) == set(expected), (needle, change)
                assert len(refs) == sum(map(len, expected.values())), refs
                for uri, offsets in expected.items():
                    content = source if uri == main.as_uri() else helper.read_text()
                    edits = change["changes"][uri]
                    assert [e["range"]["start"] for e in edits] == [
                        document_point(content, offset) for offset in offsets], (needle, edits)
                    assert all(e["newText"] == new_name for e in edits)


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

            # "type" is a legal binding. The declaration keywords remain reserved.
            typed, = edit(2, 2, "type")["documentChanges"]
            assert lines(typed) == [2, 6] and all(e["newText"] == "type" for e in typed["edits"])
            for reserved in ("alias", "newtype"):
                client.send("textDocument/rename", {"textDocument": document, "position": {"line": 2, "character": 2},
                                                     "newName": reserved}, 2)
                assert client.receive(lambda m: m.get("id") == 2)["error"]["code"] == -32602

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
 readonly @number: Integer
 @_offset: Integer
 def initialize(number: Integer)
  @number = number
  @_offset = 2
 end
 def number(): Integer
  return self.number + @_offset
 end
 def read(): Integer
  return @number
 end
 def self.bonus(*, extra: Integer): Integer
  return extra
 end
 def again(): Integer
  return self.read() + number()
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
 puts("name")
 puts('name')
 puts("message")
 puts("📚" + " " + name)
 puts("📚 #{ "name" } #{ "#{name}" }")
 _quoted := :"#{greet()}"
 _labels := {name: name, (greet): :greet, "text" => :name}
 _values := {"name" => name, name => "message"}
 puts(make().text)
 puts(rows[0].text)
 yes := [1].size() == 1
 puts(yes ? LIMIT : 0)
 puts(add(1, extra: 2))
 c := Reader.new(4)
 puts("🍐 #{c.number.to_s()} #{c.number().to_s()}")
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
                errors = client.diagnostics(path.as_uri(), 1)
                assert not errors, errors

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
            # Matching text in a string, Symbol or Hash label is data.
            # Only the value expressions and the inner interpolation refer
            # to the variable. Check the old and new spellings before edits.
            for marker, name in [('puts("name")', 'name'), ("puts('name')", 'name'),
                                 ('puts("message")', 'message'), ('#{ "name"', 'name'),
                                 (':"#{greet()}"', 'greet'), ('{name:', 'name'),
                                 ('(greet):', 'greet'), (':greet', 'greet'),
                                 ('"text" => :name', 'name'), ('{"name" =>', 'name')]:
                site = params(marker, name)
                assert not references(site), marker
                assert client.request("textDocument/prepareRename", site, 33) is None, marker
            # Instance markers belong to the syntax. The method number()
            # and the initializer parameter number have separate identities.
            field = params("@number:", "number")
            declaration = {"uri": main.as_uri(), "range": {"start": field["position"],
                "end": dict(field["position"], character=field["position"]["character"] + len("number"))}}
            for needle in ("@number =", "return @number", "self.number +", "🍐 #{c.number.to_s"):
                at = params(needle, "number")
                assert client.request("textDocument/definition", at, 4) == declaration, needle
                prepare = client.request("textDocument/prepareRename", at, 5)
                assert prepare["placeholder"] == "number" and prepare["range"]["start"] == at["position"]
                assert len(client.request("textDocument/documentHighlight", at, 6)) == 5
            for needle, name, replacement, count in [
                ("name := greet", "greet", "welcome", 7),
                ("🍋 #{name", "name", "message", 7),
                ("#{r.text", "text", "label", 5),
                ("? LIMIT", "LIMIT", "BOUND", 2),
                ("extra: 2", "extra", "more", 3),
                ("extra: 1", "extra", "score", 3),
                ("c.read", "read", "fetch", 3),
                ("@number =", "number", "value", 5),
                ("@_offset:", "_offset", "_extra", 3),
                ("+ number()", "number", "adjusted", 3),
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
                assert result.stdout == "other\n🍋 hello ok\nname\nname\nmessage\n📚 hello\n📚 name hello\nok\nok\n3\n3\n🍐 4 6\n22\n", result.stdout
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
        second = stage / "second"
        (second / ".vscode").mkdir(parents=True)
        (second / ".vscode" / "settings.json").write_text(json.dumps({
            "typerb.standalone.mode": "ruby"}))
        (second / "main.trb").write_text('def main()\n\tputs("original")\nend\n')
        workspace = stage / "editor.code-workspace"
        workspace.write_text(json.dumps({
            "folders": [{"path": root.name}, {"path": second.name}],
            "settings": {
                "typerb.server.path": str(executable), "typerb.standalone.mode": "go",
                "files.autoSave": "off",
                "terminal.integrated.env.osx": {"TRBN_HISTORY": str(root / "history.json")},
                "terminal.integrated.env.linux": {"TRBN_HISTORY": str(root / "history.json")}
            }
        }))
        suite = Path(__file__).with_name("native-lsp-vscode-test.cjs").resolve()
        subprocess.run([vscode, "--new-window", "--disable-gpu", "--skip-welcome",
                        "--disable-workspace-trust", "--disable-updates",
                        "--user-data-dir", str(stage / "profile"),
                        "--extensions-dir", str(stage / "extensions"),
                        f"--extensionDevelopmentPath={extension}", f"--extensionTestsPath={suite}",
                        str(workspace)], check=True, timeout=120)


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
        unfinished_navigation(args.executable.resolve(), configured)
        exercise(args.executable.resolve(), configured)
        imported_diagnostics(args.executable.resolve(), configured)
        for refresh in (True, False):
            inlay_hint_session(args.executable.resolve(), configured, refresh)
        semantic_session(args.executable.resolve(), configured)
        member_session(args.executable.resolve(), configured)
        on_type_session(args.executable.resolve(), configured)
        import_action_session(args.executable.resolve(), configured)
    shadowing(args.executable.resolve())
    payload_navigation(args.executable.resolve())
    checked_rename(args.executable.resolve())
    test_document_session(args.executable.resolve())
    implementation_session(args.executable.resolve())
    for links in (False, True):
        import_definition_session(args.executable.resolve(), links)
        for configured in (True, False):
            type_definition_session(args.executable.resolve(), configured, links)
    discovery_session(args.executable.resolve())
    if args.vscode:
        extension_host(args.executable.resolve(), args.vscode.resolve(), args.extension.resolve())
