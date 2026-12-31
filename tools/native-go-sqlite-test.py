#!/usr/bin/env python3
"""Exercise a schema-backed report route and a Go caller of the same model."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

NATIVE = Path(sys.argv[1]).resolve()
REFERENCE = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else None
MODULE = "example.com/reports"
TITLE = "月報 'Q1'"
SCHEMA = "CREATE TABLE reports (id INTEGER PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL);"

ROUTE = '''import models/report
import { Context, Response } from trb/web
record Params
 id: Integer
end
record Input
 params: Params
end
record Output
 title: String
 status: String
end
def get(context: Context): Response
 input := context.bind<Input>() catch |_error|
  return Response.empty(400)
 end
 report := Report.find(input.params.id) catch |_error|
  return Response.empty(500)
 end
 if report == nil
  return Response.empty(404)
 end
 return Response.json(Output.new(title: report.title, status: report.status))
end
'''

LOOKUP = '''import { Body, Headers, HttpMethod } from trb/http
import { Request, Response } from trb/web
import { dispatch } from trb/web/testing
def lookup(path: String): Response
 return dispatch(Request.new(method: HttpMethod.get(), path: path, query_string: "", headers: Headers.new([]), body: Body.empty()))
end
'''

TESTS = r'''import trb/std/json
import { lookup } from lookup
import { describe, expect, expect_ok, test } from trb/std/test
import { DbResult } from trb/orm
import models/report
def change_report(): DbResult<String>
 created := try Report.create(title: "quoted 'value'", status: "new")
 changed := try created.update(status: "sent")
 rows := try Report.where(status: "sent").order(id: :desc).all()
 expect(rows.size()).to_equal(1)
 expect(try changed.delete()).to_equal(true)
 return DbResult<String>::Ok(rows[0].title)
end
describe("Stored reports") do
 test("reads a persisted report") do
  response := lookup("/reports/1")
  expect(response.status).to_equal(200)
  expect(JSON.parse(response.body.to_s())).to_equal(JSON.parse("{\"title\":\"月報 'Q1'\",\"status\":\"pending\"}"))
 end
 test("returns not found for an absent row") do
  expect(lookup("/reports/42").status).to_equal(404)
 end
 test("rejects an invalid id") do
  expect(lookup("/reports/bad").status).to_equal(400)
 end
 test("creates, filters, updates and deletes a report") do
  expect(expect_ok(change_report())).to_equal("quoted 'value'")
 end
end
'''

def run(root, env, *args, success=True):
    result = subprocess.run(args, cwd=root, env=env, text=True, capture_output=True, timeout=240)
    assert (result.returncode == 0) == success, (args, result.returncode, result.stdout, result.stderr)
    return result


def fixture(root):
    src = root / "src"
    (src / "models").mkdir(parents=True)
    (src / "routes/reports").mkdir(parents=True)
    (src / "models/report.trb").write_text("import { Model } from trb/orm\nclass Report < Model\nend\n")
    (src / "routes/reports/[id].trb").write_text(ROUTE)
    (src / "lookup.trb").write_text(LOOKUP)
    (src / "lookup_test.trb").write_text(TESTS)
    (src / "report_title.trb").write_text('''import models/report
def report_title(id: Integer): String
 row := Report.find(id) catch |error|
  return error.message
 end
 if row == nil
  return "missing"
 end
 return row.title
end
''')
    (src / "main.trb").write_text("import { report_title } from report_title\ndef main()\n puts(report_title(1))\nend\n")
    database = {"environment": "DATABASE_URL"}
    config = {"name": "reports", "mode": "go", "sourceDir": "src", "outDir": "generated",
              "packageOptions": {"trb/orm": {"adapter": "sqlite", "database": database}},
              "db": {"adapter": "sqlite", "database": database,
                     "schema": "db/schema.sql", "lock": "db/schema.lock.json"}, "go": {"module": MODULE}}
    (root / "trbconfig.jsonc").write_text(json.dumps(config))
    columns = {"id": {"type": "Integer", "primaryKey": True, "generated": True, "hasDefault": True},
               "title": {"type": "String"}, "status": {"type": "String"}}
    (root / "db").mkdir()
    (root / "db/schema.sql").write_text(SCHEMA)
    (root / "db/schema.lock.json").write_text(json.dumps({
        "formatVersion": 1, "adapter": "sqlite", "tables": {"reports": {"columns": columns,
            "uniqueConstraints": {"primary:id": {"primary": True, "columns": ["id"]}}}}}))
    return config


def tests_ok(result):
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert events[-1] == {"type": "test_summary", "total": 4, "failed": 0}, events


def exercise(root):
    config = fixture(root)
    database = root / "stored reports.sqlite"
    env = dict(os.environ, DATABASE_URL=str(database), CGO_ENABLED="0", GOWORK="off")
    output = root / "generated"
    run(root, env, NATIVE, "check")
    run(root, env, NATIVE, "build")
    manifest = output / "go.mod"
    sums = output / "go.sum"
    source = output / "trb/application/application.go"
    package = Path(__file__).resolve().parents[1] / "vendor/type-rb/official/packages/trb/orm/trbpackage.jsonc"
    adapter = json.loads(package.read_text())["nativeDependenciesByOption"]["go"]["adapter"]["sqlite"]
    assert "modernc.org/sqlite " + adapter["modernc.org/sqlite"] in manifest.read_text()
    assert not database.exists()
    binary = root / "reports"
    run(output, env, "go", "build", "-mod=readonly", "-o", binary, "./trb")
    assert not database.exists()

    with sqlite3.connect(database) as db:
        db.execute(SCHEMA)
        db.execute("INSERT INTO reports (id,title,status) VALUES (1,?,?)", (TITLE, "pending"))
    assert run(root.parent, env, binary).stdout == TITLE + "\n"

    probe = Path(__file__).resolve().parent / "fixtures/go-sqlite/query_test.go"
    (source.parent / "query_test.go").write_bytes(probe.read_bytes())
    run(output, env, "go", "test", "-mod=readonly", "./trb/application")

    consumer = root / "client"
    consumer.mkdir()
    (consumer / "go.mod").write_text(f"module example.com/client\n\ngo 1.27\n\nrequire {MODULE} v0.0.0\n"
                                     f"replace {MODULE} => ../generated\n")
    (consumer / "reports_test.go").write_text('''package client
import ("testing"; reports "example.com/reports/trb/application")
func TestLookup(t *testing.T) {
 if got := reports.ReportTitle(1); got != "月報 'Q1'" { t.Fatal(got) }
 if got := reports.ReportTitle(42); got != "missing" { t.Fatal(got) }
}
''')
    run(consumer, env, "go", "test", "-mod=mod", "./...")
    # Protect caller-owned module data if an incremental publication cannot finish.
    prior = sums.read_text()
    extra = "example.com/extra v1.0.0 h1:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\n"
    sums.write_text(prior + extra)
    run(root, env, NATIVE, "build")
    assert sums.read_text() == prior + extra
    sums.write_text(prior.replace("modernc.org/sqlite v1.53.0 h1:", "modernc.org/sqlite v1.53.0 h1:x"))
    original = (manifest.read_bytes(), source.read_bytes(), sums.read_bytes())
    assert "checksum differs" in run(root, env, NATIVE, "build", success=False).stderr
    assert (manifest.read_bytes(), source.read_bytes(), sums.read_bytes()) == original

    # Keep the listening application entry in the project. A route test starts
    # at its generated runner and reaches the database through dispatch.
    (root / "src/main.trb").write_text(
        'import trb/web\ndef main()\n Web.serve(Web::ServerConfig.new(host: "127.0.0.1", port: 3000))\nend\n')
    selected = ("test", "--reporter", "json", "src/lookup_test.trb")
    tests_ok(run(root, env, NATIVE, *selected))
    debug = root / "debug-tests"
    run(root, env, NATIVE, "test", "--compile", "--debug", "--outfile", debug)
    tests_ok(run(root.parent, dict(env, TRB_TEST_REPORTER="json"), debug))
    if REFERENCE:
        tests_ok(run(root, env, REFERENCE, *selected))
        config["mode"] = "trb"
        del config["go"]
        (root / "trbconfig.jsonc").write_text(json.dumps(config))
        tests_ok(run(root, env, NATIVE, *selected))
    config.update(mode="go", go={"module": MODULE})
    (root / "trbconfig.jsonc").write_text(json.dumps(config))
    (root / "src/broken_test.trb").write_text('''import { lookup } from lookup
import { describe, expect, test } from trb/std/test
describe("Unavailable schema") do
 test("returns a server error") do
  expect(lookup("/reports/1").status).to_equal(500)
 end
end
''')
    broken = dict(env, DATABASE_URL=str(root / "empty.sqlite"))
    for compiler in filter(None, (NATIVE, REFERENCE)):
        result = run(root, broken, compiler, "test", "--reporter", "json", "src/broken_test.trb")
        assert json.loads(result.stdout.splitlines()[-1]) == {"type": "test_summary", "total": 1, "failed": 0}
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT id,title,status FROM reports").fetchall() == [(1, TITLE, "pending")]


with tempfile.TemporaryDirectory(prefix="go sqlite reports ") as temp:
    exercise(Path(temp).resolve())
print("Generated Go SQLite module, imported API, persisted routes, CRUD and compiled tests passed")
