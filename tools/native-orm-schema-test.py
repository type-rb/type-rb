"""Build a lock-derived SQLite model offline and compare its runtime query results."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
import runpy
import shutil
import sqlite3
import time
from pathlib import Path
import subprocess
import tempfile


def run(command, root, environment, error=None):
    result = subprocess.run(command, cwd=root, env=environment, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if error is None:
        if result.returncode:
            raise AssertionError(f"{command}: {result.stderr} {result.stdout[:1500]}")
    elif result.returncode == 0 or error not in result.stderr:
        raise AssertionError(f"expected {error!r} from {command}, got {result.returncode}: {result.stderr}")
    return result.stdout


def expect_output(binary, root, environment, expected):
    actual = run(application_command(binary), root, environment)
    if actual != expected:
        raise AssertionError(f"{binary}: expected {expected!r}, got {actual!r}")


def check_aggregates(app, root, environment):
    database = root / (app.name + "-aggregates.sqlite")
    env = dict(environment, DATABASE_URL=str(database), ORM_TEST_OPERATION="aggregate-errors")
    expect_output(app, root, env, "Query\n" * 4)
    missing = env.copy()
    del missing["DATABASE_URL"]
    expect_output(app, root, missing, "Connection\n" * 4)
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE observations(id INTEGER PRIMARY KEY, label TEXT NOT NULL, score INTEGER, weight REAL, day DATE);
            INSERT INTO observations VALUES
                (1,'prod',8,1.5,'2024-02-01'), (2,'prod',NULL,NULL,NULL),
                (3,'other',40,4.5,'2024-03-01'), (4,'prod',4,3.0,'2024-01-01'),
                (5,'prod',2,5.5,'2024-05-01');
        """)
    expect_output(app, root, dict(env, ORM_TEST_OPERATION="aggregates"),
                  "4\ntrue\ntrue\ntrue\ntrue\n2024-01-01\ntrue\ntrue\ntrue\n0\ntrue\ntrue\n0\ntrue\ntrue\ntrue\n"
                  "true\ndatabase aggregate query failed\n60\n")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT score FROM observations WHERE label = 'tx'").fetchall() == [(6,)]
        connection.execute("INSERT INTO observations(label, score, day) VALUES ('bad', 9007199254740991, 'z')")
    expect_output(app, root, dict(env, ORM_TEST_OPERATION="aggregate-data-errors"),
                  "true\ndatabase Integer is outside the portable range\ntrue\n")


def check_model_rows(cli, reference, root, config, environment):
    src = root / "src"
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-operations"
    for module in (fixture / "src").glob("*.trb"):
        shutil.copyfile(module, src / module.name)
    shutil.copyfile(fixture / "application.schema.json", root / "application.schema.json")
    source = (src / "main.trb").read_text()
    entry = src / "main.trb"
    database = root / "lookup.sqlite"
    environment = dict(environment, DATABASE_URL=str(database))
    environment.pop("ORM_TEST_OPERATION", None)
    binaries = []
    for mode, tool in [("trb", cli), ("go", reference)]:
        if not tool:
            continue
        cfg = dict(config, mode=mode)
        if mode == "go":
            cfg["go"] = {"module": "example.com/orm-lookup"}
        (root / "trbconfig.jsonc").write_text(json.dumps(cfg))
        for original, invalid in [
                ('Report.create(title: "first")', 'Report.create(title: "first", id: nil)'),
                ('Report.create(title: "first")', 'Report.create()'),
                ('original.with(title: "ready")', 'original.with(id: 7)'),
                ('Tag.find("reader\'s copy")', 'Tag.find(1)'),
                ('report := Report.new()', 'report := Report.new(1, "title")')]:
            entry.write_text(source.replace(original, invalid))
            run([str(tool), "check"], root, environment, "error[")
        entry.write_text(source)
        queries = src / "queries.trb"
        query_source = queries.read_text()
        for invalid in ['base.where("missing", ">", 1)', 'base.where("id", ">", "one")',
                        'base.where("title", "unknown", "x")', 'base.where("id", "LIKE", "1")',
                        'base.where("note", ">", nil)', 'base.where(id: "x")',
                        'base.order(missing: :asc)', 'base.order(id: :sideways)']:
            queries.write_text(query_source.replace('base.where("id", ">", 1)', invalid))
            run([str(tool), "check"], root, environment, "error[")
        for invalid in ['Reading.find(1)', 'Vote.find("sam")']:
            queries.write_text(query_source.replace('Reading.where(label: "level").order(score: :desc).all()', invalid))
            run([str(tool), "check"], root, environment,
                "unknown class method find" if mode == "trb" else "has no member find")
        queries.write_text(query_source)
        projections = src / "projections.trb"
        projection_source = projections.read_text()
        for original, invalid in [
                ("page.pluck(:note)", "page.pluck(:missing)"),
                ("page.pluck(:note)", "page.pluck(:title, :note)"),
                ("page.pick(\"note\")", "page.pick(notes[0])"),
                ("page.ids()", "Reading.ids()"),
                ('try q.exists?()', 'try tags.exists?(code: "temporary")'),
                ('page.exists?()', 'page.exists?(id: 3)'),
                ('Report.find_by(id: 3, title: "release")', 'Report.find_by()'),
                ('Report.find_by(id: 3, title: "release")', 'Report.find_by(id: false)')]:
            projections.write_text(projection_source.replace(original, invalid))
            run([str(tool), "check"], root, environment, "error[")
        projections.write_text(projection_source)
        predicates = src / "predicates.trb"
        predicate_source = predicates.read_text()
        for invalid in ['Report.where(note: 1..4)', 'Report.where(id: Tag.select(:code))',
                        'Report.where(:id, ">", Report.select(:id))', 'Report.where(id: Report.select(:missing))']:
            predicates.write_text(predicate_source.replace('Report.where(id: 5..2)', invalid))
            run([str(tool), "check"], root, environment, "error[")
        predicates.write_text(predicate_source)
        aggregates = src / "aggregates.trb"
        aggregate_source = aggregates.read_text()
        for invalid in ['page.sum(:label)', 'page.average(:day)', 'page.maximum(:missing)',
                        'page.minimum(:id, :score)', 'page.sum(Observation.new().label)']:
            aggregates.write_text(aggregate_source.replace('page.sum(:score)', invalid, 1))
            run([str(tool), "check"], root, environment, "error[")
        aggregates.write_text(aggregate_source)
        run([str(tool), "check"], root, environment)
        app = root / ("lookup-" + mode)
        run([str(tool), "build", "--compile", "--outfile", str(app)], root, environment)
        binaries.append(app)
    verify_model_rows(binaries, root, database, environment)


def application_command(path):
    if path.suffix == ".rb":
        return ["ruby", str(path)]
    if path.suffix == ".ts":
        return ["bun", str(path)]
    return [str(path)]


def check_script_models(cli, root, runtime):
    repository = Path(__file__).resolve().parents[1]
    fixture = repository / "fixtures/projects/sqlite-model-operations"
    shutil.copytree(fixture / "src", root / "src")
    shutil.copyfile(fixture / "application.schema.json", root / "application.schema.json")
    config = {"name": "reporting", "sourceDir": "src", "outDir": "dist",
              "db": {"adapter": "sqlite"},
              "packageOptions": {"trb/orm": {"adapter": "sqlite", "schemaLock": "application.schema.json",
                                             "database": {"environment": "DATABASE_URL"}}}}
    if runtime == "ruby":
        config.update(mode="ruby", ruby={"loader": "require_relative",
                                       "version": (repository / ".ruby-version").read_text().strip()})
    else:
        config.update(mode="typescript", typescript={"runtime": "bun", "moduleType": "module"})
    (root / "trbconfig.jsonc").write_text(json.dumps(config))
    environment = dict(os.environ, NO_COLOR="1")
    environment.pop("DATABASE_URL", None)
    environment.pop("ORM_TEST_OPERATION", None)
    run([cli, "check"], root, environment)
    run([cli, "build"], root, environment)
    entry = root / "dist/trb/entry/application" / ("main.rb" if runtime == "ruby" else "main.ts")
    if runtime == "ruby":
        run(["ruby", "-c", entry], root, environment)
    else:
        run(["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext",
             *sorted((root / "dist").rglob("*.ts"))], root, environment)
    database = root / "reports.sqlite"
    environment["DATABASE_URL"] = str(database)
    verify_model_rows([entry], root, database, environment)
    with sqlite3.connect(database) as db:
        db.executescript("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT, note TEXT);"
                         "INSERT INTO reports VALUES (1, 'alpha', NULL), (2, 'beta', '日本語')")
    assert run([cli, "run"], root, environment) == "1\nalpha\n2\nbeta\n日本語\nmissing\n"
    # A process exit can hide an abandoned transaction. Catch a failure inside
    # a savepoint, then immediately acquire a new writer in the same process.
    if runtime == "ruby":
        caller = root / "resume.rb"
        caller.write_text("""require_relative 'dist/main'
begin
  __trb_start
  raise 'expected a transaction scope mismatch'
rescue RuntimeError => error
  raise unless error.message.include?('ORM subquery transaction scope must match')
end
ENV['ORM_TEST_OPERATION'] = 'blocked_commit'
__trb_start
""")
    else:
        caller = root / "resume.ts"
        caller.write_text("""import { __trb_start } from './dist/main.ts';
try {
  __trb_start();
  throw new Error('expected a transaction scope mismatch');
} catch (error) {
  if (!String(error).includes('ORM subquery transaction scope must match')) throw error;
}
process.env.ORM_TEST_OPERATION = 'blocked_commit';
__trb_start();
""")
    assert run(application_command(caller), root, dict(environment, ORM_TEST_OPERATION="savepoint-mismatch")) == "3\n"
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT title FROM reports WHERE id = 3").fetchall() == [("blocked",)]
    (root / "src/report_test.trb").write_text("""import { Report } from models
import { Database, DbResult } from trb/orm
import { describe, expect, test } from trb/std/test

def count_inside_savepoint(): DbResult<Integer>
    return Database.transaction() do |tx|
        outer := Report.using(tx)
        try tx.transaction() do |child|
            _row := try Report.using(child).create(title: "nested")
            try outer.count()
        end
    end
end

describe("Persisted reports") do
    test("loads rows in a compiled test") do
        size := Report.where(title: "beta").count() catch |_error|
            -1
        end
        expect(size).to_equal(1)
        total := count_inside_savepoint() catch |_error|
            -1
        end
        expect(total).to_equal(4)
    end
end
""")
    assert "1 test(s), 0 failure(s)" in run([cli, "test"], root, environment)
    print(runtime, "SQLite model operations, transaction cleanup, application and tests passed", flush=True)


def verify_model_rows(binaries, root, database, environment):
    assert not database.exists()
    for app in binaries:
        check_aggregates(app, root, environment)
        expect_output(app, root, dict(environment, ORM_TEST_OPERATION="empty"), "0\n\n")
        assert not database.exists()
        pages = root / (app.name + "-pages.sqlite")
        query_env = dict(environment, DATABASE_URL=str(pages), ORM_TEST_OPERATION="queries")
        with sqlite3.connect(pages) as connection:
            connection.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT NOT NULL, note TEXT)")
            connection.executemany("INSERT INTO reports VALUES (?, ?, ?)", [
                (1, "reader's copy", None), (2, "else", None), (3, "reader's copy", "ok"),
                (4, "reader's copy", None), (5, "reader's copy", "ok")])
        with sqlite3.connect(pages) as connection:
            connection.executescript("CREATE TABLE tags(code TEXT PRIMARY KEY); INSERT INTO tags VALUES ('ok')")
        predicate_env = dict(environment, DATABASE_URL=str(pages), ORM_TEST_OPERATION="predicates")
        expect_output(app, root, predicate_env, "3\n2\n0\n0\n5\n0\n1\n3\n2\n2\n0\n2\n1\n")
        for operation in ("scope-mismatch", "savepoint-mismatch"):
            run(application_command(app), root, dict(predicate_env, ORM_TEST_OPERATION=operation),
                "ORM subquery transaction scope must match the base query")
        expect_output(app, root, query_env,
                      "5\n4\n1\n1\ntrue\n4\n3\n4\n0\ntrue\n0\ntrue\n0\n2\n4\n5\n4\n"
                      "4\n2\n1\n5\n3\n2\n2\n2\n1\n0\ndatabase insert failed\n0\n"
                      "Query\ndatabase query failed\nQuery\ndatabase query failed\nQuery\ndatabase count failed\n")
        with sqlite3.connect(pages) as connection:
            assert connection.execute("SELECT count(*) FROM reports").fetchone() == (5,)
            connection.execute("DROP TABLE reports")
        expect_output(app, root, query_env, "Query\ndatabase query failed\n")
        projected = root / (app.name + "-projections.sqlite")
        with sqlite3.connect(projected) as connection:
            connection.executescript("""
                CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT, note TEXT);
                INSERT INTO reports VALUES (1,'release','first'),(2,'other','middle'),
                                           (3,'release',NULL),(4,'release','last');
                CREATE TABLE tags(code TEXT PRIMARY KEY);
                INSERT INTO tags VALUES ('a'),('z');
                CREATE TABLE readings(label TEXT, score INTEGER);
                CREATE TABLE metrics(id INTEGER PRIMARY KEY, passed BOOLEAN, rating REAL, payload BLOB);
                INSERT INTO metrics VALUES (1,'invalid',1.0,NULL),(2,'invalid',1.0,X''),(3,'invalid',1.0,X'FF00');
                CREATE TABLE events(id INTEGER PRIMARY KEY, on_date TEXT);
                INSERT INTO events VALUES (1,'2024-02-29'),(9007199254740992,'invalid-date');
            """)
        expect_output(app, root, dict(environment, DATABASE_URL=str(projected), ORM_TEST_OPERATION="projections"),
                      "NULL\nlast\ntrue\n3\n4\ntrue\nfalse\ntrue\nfalse\n3\ntrue\nz\na\nfalse\n"
                      "NULL\n0\n2\n255\n0\n1\ntrue\ntrue\ntrue\ndatabase Integer is outside the portable range\ntrue\n1\ntemporary\n1\ntrue\ntrue\nfalse\n" + "Query\n" * 5 + "2\n")
        with sqlite3.connect(projected) as connection:
            assert connection.execute("SELECT code FROM tags ORDER BY code").fetchall() == [("a",), ("z",)]
        missing_table = root / (app.name + "-no-tag-table.sqlite")
        missing_table.touch()
        error_env = dict(environment, DATABASE_URL=str(missing_table), ORM_TEST_OPERATION="projection-errors")
        expect_output(app, root, error_env, "Query\n" * 5)
        error_env.pop("DATABASE_URL")
        expect_output(app, root, error_env, "Connection\n" * 5)
        keyless = root / (app.name + "-without-single-key.sqlite")
        with sqlite3.connect(keyless) as connection:
            connection.executescript("CREATE TABLE readings(label TEXT, score INTEGER);"
                                     "INSERT INTO readings VALUES ('level', 2), ('other', 9), ('level', 4);"
                                     "CREATE TABLE votes(reader TEXT, topic TEXT, points INTEGER, PRIMARY KEY(reader, topic));"
                                     "INSERT INTO votes VALUES ('sam', 'one', 1), ('sam', 'two', 3), ('lee', 'two', 8);")
        expect_output(app, root, dict(environment, DATABASE_URL=str(keyless), ORM_TEST_OPERATION="without_single_key"),
                      "4\n2\ntwo\n2\n")
        scan = root / (app.name + "-scan.sqlite")
        scan_env = dict(environment, DATABASE_URL=str(scan), ORM_TEST_OPERATION="scan")
        payloads = [None if i % 4 == 0 else bytes([i % 251]) * (0 if i % 4 == 1 else 2048)
                    for i in range(512)]
        with sqlite3.connect(scan) as connection:
            connection.execute("CREATE TABLE metrics(id INTEGER PRIMARY KEY, passed BOOLEAN, rating REAL, payload BLOB)")
            connection.executemany("INSERT INTO metrics VALUES(?, 1, 1.25, ?)", enumerate(payloads, 1))
        checksum = sum(len(payload) + payload[0] for payload in payloads if payload)
        expect_output(app, root, scan_env, f"512\n{checksum}\n")
        times = root / (app.name + "-times.sqlite")
        with sqlite3.connect(times) as connection:
            connection.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, on_date DATE NOT NULL, at_time TIME NOT NULL,"
                               " local_at DATETIME NOT NULL, exact_at TIMESTAMPTZ NOT NULL, optional_at DATETIME)")
        expect_output(app, root, dict(environment, DATABASE_URL=str(times), ORM_TEST_OPERATION="times"),
                      "true\n2025-03-08\n12:34:56.123456\n2025-03-08T12:34:56.123456\n"
                      "2025-03-08T03:34:56.123456789Z\n2025-03-10T04:05:06.000007\ntrue\n1\n")
        with sqlite3.connect(times) as connection:
            assert connection.execute("SELECT on_date, at_time, local_at, exact_at, optional_at FROM events").fetchone() == (
                "2025-03-08", "12:34:56.123456", "2025-03-08 12:34:56.123456", "2025-03-08 03:34:56.123456789 +0000 UTC", None)
        metrics = root / (app.name + "-metrics.sqlite")
        with sqlite3.connect(metrics) as connection:
            connection.execute("CREATE TABLE metrics(id INTEGER PRIMARY KEY, passed BOOLEAN DEFAULT 1, rating REAL, payload BLOB)")
            connection.execute("INSERT INTO metrics VALUES(42, 'True', 4, X'FF0080')")
        expect_output(app, root, dict(environment, DATABASE_URL=str(metrics), ORM_TEST_OPERATION="metrics"),
                      "true\ntrue\nfalse\n2.75\n4\n0\n255\ntrue\ntrue\ntrue\n43\n")
        with sqlite3.connect(metrics) as connection:
            assert connection.execute("SELECT passed, rating, payload FROM metrics ORDER BY id").fetchall() == [
                ("True", 4.0, None), (0, 2.75, b"A\x00" + "β".encode())]
        transactions = root / (app.name + "-transactions.sqlite")
        with sqlite3.connect(transactions) as connection:
            connection.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT NOT NULL UNIQUE, note TEXT)")
        expect_output(app, root, dict(environment, DATABASE_URL=str(transactions), ORM_TEST_OPERATION="transactions"),
                      "0\n1\ndatabase insert failed\n0\n1\ntrue\n2\n2\ndatabase insert failed\n0\n")
        with sqlite3.connect(transactions) as connection:
            assert connection.execute("SELECT id, title, note FROM reports ORDER BY id").fetchall() == [
                (1, "root", "saved"), (2, "kept", None)]
        blocked = dict(environment, DATABASE_URL=str(transactions), ORM_TEST_OPERATION="blocked_commit")
        with sqlite3.connect(transactions) as reader:
            reader.execute("BEGIN")
            assert reader.execute("SELECT count(*) FROM reports").fetchone() == (2,)
            expect_output(app, root, blocked, "database transaction failed to commit\n")
            reader.rollback()
            assert reader.execute("SELECT count(*) FROM reports").fetchone() == (2,)
        expect_output(app, root, blocked, "3\n")
        inserts = root / (app.name + "-creates.sqlite")
        with sqlite3.connect(inserts) as connection:
            connection.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT NOT NULL, note TEXT DEFAULT 'from database')")
        expect_output(app, root, dict(environment, DATABASE_URL=str(inserts), ORM_TEST_OPERATION="insert"),
                      "1\nfirst\nfrom database\n42\ntrue\nConstraint\ndatabase insert failed\n")
        with sqlite3.connect(inserts) as connection:
            assert connection.execute("SELECT id, title, note FROM reports ORDER BY id").fetchall() == [
                (1, "first", "from database"), (42, "second", None)]
        expect_output(app, root, dict(environment, DATABASE_URL=str(inserts), ORM_TEST_OPERATION="update"),
                      "first\nready\nseparate edit\n1\ntrue\nfirst\ndatabase update requires at least one value\n")
        with sqlite3.connect(inserts) as connection:
            assert connection.execute("SELECT title, note FROM reports WHERE id = 1").fetchone() == ("ready", None)
        expect_output(app, root, dict(environment, DATABASE_URL=str(inserts), ORM_TEST_OPERATION="save_missing"),
                      "InvalidData\ndatabase update target was not found\n")
        with sqlite3.connect(inserts) as connection:
            assert connection.execute("SELECT id FROM reports").fetchall() == [(42,)]
        path = root / (app.name + "-tags.sqlite")
        with sqlite3.connect(path) as connection:
            connection.executescript("CREATE TABLE tags(code TEXT PRIMARY KEY);"
                                     "CREATE TRIGGER protect_tag BEFORE DELETE ON tags BEGIN SELECT RAISE(ABORT, 'protected'); END;")
            connection.executemany("INSERT INTO tags VALUES (?)", [("reader's copy",), ("spare",)])
        remove = dict(environment, DATABASE_URL=str(path), ORM_TEST_OPERATION="delete")
        expect_output(app, root, remove, "reader's copy\nConstraint\ndatabase delete failed\n")
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT COUNT(*) FROM tags").fetchone() == (2,)
            connection.execute("DROP TRIGGER protect_tag")
        expect_output(app, root, remove, "reader's copy\ntrue\nfalse\n")
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT code FROM tags").fetchall() == [("spare",)]
        expect_output(app, root, remove, "missing tag\n")
    with sqlite3.connect(database) as connection:
        connection.executescript("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT, note TEXT);"
                                 "INSERT INTO reports VALUES (1, 'alpha', NULL), (2, 'beta', '日本語')")
    for app in binaries:
        expect_output(app, root, environment, "1\nalpha\n2\nbeta\n日本語\nmissing\n")
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE reports SET title = NULL WHERE id = 1")
    for app in binaries:
        expect_output(app, root, environment, "InvalidData\ndatabase row was invalid\n2\nbeta\n日本語\nmissing\n")
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TABLE reports")
    for app in binaries:
        expect_output(app, root, environment, "Query\ndatabase query failed\n" * 3)
        no_url = dict(environment)
        no_url.pop("DATABASE_URL")
        expect_output(app, root, no_url, "Connection\ndatabase connection failed\n" * 3)


def check_model_worker(cli, reference, root, go_submission=False):
    src = root / "src"
    (src / "config").mkdir(parents=True)
    (src / "models.trb").write_text("import { Model } from trb/orm\nclass Report < Model\nend\n")
    (src / "config/jobs.trb").write_text("""import { JobAdapter } from trb/jobs
import { SQLAdapter } from trb/jobs/sql
JOBS_ADAPTER: JobAdapter := SQLAdapter.new(source_environment: "QUEUE_DB")
""")
    (src / "publish.trb").write_text("""import { Report } from models
import { Job, JobResult, JobError } from trb/jobs
import trb/std/unit

class PublishJob < Job
    def perform(id: Integer): JobResult
        report := Report.find(id) catch |error|
            return JobResult::Err(JobError.new(message: error.message))
        end
        if report == nil
            return JobResult::Err(JobError.new(message: "report missing"))
        end
        _ready := report.with(status: "ready").save() catch |error|
            return JobResult::Err(JobError.new(message: error.message))
        end
        return JobResult::Ok(Unit.new())
    end
end
""")
    (src / "main.trb").write_text("""import { Report } from models
import { PublishJob } from publish
import { Database, DbResult } from trb/orm

def create_report(): DbResult<Integer>
    return Database.transaction() do |outer|
        row := try Report.using(outer).create(status: "pending")
        found := try outer.transaction() do |inner|
            copy := try Report.using(inner).find(row.id)
            if copy != nil
                copy.id
            else
                0
            end
        end
        found
    end
end

def abort_report()
    _value := Database.transaction() do |outer|
        _row := try Report.using(outer).create(status: "abandoned")
        empty: Array<Integer> := []
        empty.first()
    end catch |_error|
        return
    end
end

def main()
    id := create_report() catch |error|
        puts(error.message)
        return
    end
    receipt := PublishJob.perform_later(id) catch |error|
        puts(error.message)
        return
    end
    puts(receipt.id)
end
""")
    schema = {"formatVersion": 1, "adapter": "sqlite", "tables": {"reports": {
        "columns": {"id": {"type": "Integer", "primaryKey": True, "generated": True},
                    "status": {"type": "String"}},
        "uniqueConstraints": {"primary:id": {"primary": True, "columns": ["id"]}}}}}
    (root / "lock.json").write_text(json.dumps(schema))
    submitters = [("go", cli)] if go_submission else [("trb", cli), ("go", reference)]
    for mode, tool in submitters:
        if not tool:
            continue
        queue = root / (mode + "-queue.sqlite")
        data = root / (mode + "-data.sqlite")
        environment = dict(os.environ, QUEUE_DB=str(queue), DATABASE_URL=str(data))
        config = {"name": "worker-model", "mode": mode, "sourceDir": "src",
                  "db": {"adapter": "sqlite"}, "jobs": {"configuration": "config/jobs"},
                  "packageOptions": {"trb/orm": {"adapter": "sqlite", "schemaLock": "lock.json",
                                                 "database": {"environment": "DATABASE_URL"}}}}
        if mode == "go":
            config["go"] = {"module": "example.com/worker-model"}
        (root / "trbconfig.jsonc").write_text(json.dumps(config))
        binary = root / ("submit-" + mode)
        run([str(tool), "check"], root, environment)
        run([str(tool), "build", "--compile", "--outfile", str(binary)], root, environment)
        assert not data.exists() and not queue.exists()
        with sqlite3.connect(data) as connection:
            connection.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, status TEXT NOT NULL)")
        job = run([str(binary)], root, environment).strip()
        with sqlite3.connect(queue) as connection:
            assert connection.execute("SELECT state FROM trb_jobs WHERE id = ?", (job,)).fetchone() == ("ready",)
        with sqlite3.connect(data) as connection:
            assert connection.execute("SELECT id, status FROM reports").fetchall() == [(1, "pending")]
        if go_submission:
            # The production worker consumes the same persisted queue protocol.
            config.pop("go")
            config["mode"] = "trb"
            (root / "worker.jsonc").write_text(json.dumps(config))
            run([cli, "jobs", "start", "--once", "--config", str(root / "worker.jsonc")], root, environment)
        else:
            run([str(tool), "jobs", "start", "--once"], root, environment)
        with sqlite3.connect(data) as connection:
            assert connection.execute("SELECT id, status FROM reports").fetchall() == [(1, "ready")]
        with sqlite3.connect(queue) as connection:
            assert connection.execute("SELECT state FROM trb_jobs WHERE id = ?", (job,)).fetchone() is None
        if go_submission:
            run([cli, "build"], root, environment)
            module = root / "build"
            published = {file: file.read_bytes() for file in module.rglob("*") if file.is_file()}
            # The same CLI can start a Go worker without touching application output.
            other = root / "go-worker.sqlite"
            another_queue = root / "go-worker-queue.sqlite"
            go_env = dict(environment, QUEUE_DB=str(another_queue), DATABASE_URL=str(other), CGO_ENABLED="0",
                          TRBN_QBE=str(root / "no-native-toolchain"))
            with sqlite3.connect(other) as db:
                db.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, status TEXT NOT NULL)")
            key = run([str(binary)], root, go_env).strip()
            assert run([cli, "jobs", "list"], root, go_env).startswith(key + "\tready\tPublishJob\t")
            run([cli, "jobs", "start", "--once"], root, go_env)
            assert run([cli, "jobs", "list"], root, go_env) == ""
            with sqlite3.connect(other) as db:
                assert db.execute("SELECT id, status FROM reports").fetchall() == [(1, "ready")]
            assert {file: file.read_bytes() for file in module.rglob("*") if file.is_file()} == published
            probe = Path(__file__).resolve().parent / "fixtures/go-sqlite/transaction_test.go"
            shutil.copy(probe, module / "trb/application/transaction_test.go")
            run(["go", "test", "-mod=readonly", "./trb/application"], module,
                dict(environment, CGO_ENABLED="0", GOWORK="off"))


def check_model_associations(cli, root, mode, *, diagnostics=True):
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-associations"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    if mode != "trb":
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/associations"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    check = [cli, "check"]
    if diagnostics:
        user = root / "src/models/user.trb"
        source = user.read_text()
        for old, new, expected in [
                ("has_many(Post)", "has_many(Missing)", "name Missing is not declared or imported"),
                ("has_many(Post)", "has_many(Post, foreign_key: :other_id)", "missing schema foreign key"),
                ("published: true", "unknown: true", "unknown scope column"),
                ("published: true", 'published: "true"', "Boolean literal"),
                ("id: :desc", "id: :other", "expected :asc or :desc"),
                ("name: :published_posts", "name: :posts", "duplicate association member")]:
            user.write_text(source.replace(old, new))
            line = next(i for i, text in enumerate(source.splitlines(), 1) if old in text)
            result = subprocess.run(check, cwd=root, env=environment, text=True, capture_output=True, timeout=60)
            assert result.returncode != 0 and f"{user}:{line}:" in result.stderr and expected in result.stderr, result.stderr
        aliased = source.replace("import publishing/post", "import publishing/post as Article").replace("has_many(Post", "has_many(Article")
        user.write_text(aliased)
        run(check, root, environment)
        user.write_text(aliased + "\ndef ordinary_count(): Integer\n    return Post.new().id\nend\n")
        run(check, root, environment, "Post")
        user.write_text(source)
        post = root / "src/publishing/post.trb"
        original = post.read_text()
        for old, new, expected in [
                ("belongs_to(Owner)", "belongs_to(Unknown)", "name Unknown is not declared or imported"),
                ("belongs_to(Owner)", "belongs_to(User)", "name User is not declared or imported"),
                ("belongs_to(Owner)", 'belongs_to("User")', "expects a model type as its first argument"),
                (":reviewer_id", ":missing_id", "missing schema foreign key"),
                ("name: :editor", "name: :user", "duplicate association member"),
                ("name: :editor", "name: :published", "duplicate association member")]:
            post.write_text(original.replace(old, new))
            line = next(i for i, text in enumerate(original.splitlines(), 1) if old in text)
            result = subprocess.run(check, cwd=root, env=environment, text=True, capture_output=True, timeout=60)
            assert result.returncode != 0 and f"{post}:{line}:" in result.stderr and expected in result.stderr, result.stderr
        direct = original.replace("models/user as Owner", "models/user").replace("(Owner", "(User")
        post.write_text(direct)
        run(check, root, environment)
        # User is already loaded by the entry module. That does not bind it in Post.
        post.write_text(direct.replace("import models/user\n", ""))
        run(check, root, environment, "name User is not declared or imported")
        profile = root / "src/models/profile.trb"
        profile.write_text("class Profile\nend\n")
        post.write_text("import models/profile\n" + original)
        run(check, root, environment, "unused import Profile")
        post.write_text(direct.replace("import models/user", "import { Profile as User } from models/profile"))
        for declaration in ["class Profile", "record Profile"]:
            profile.write_text(declaration + "\nend\n")
            run(check, root, environment, "requires a model, got User")
        profile.unlink()
        post.write_text(original)
        lock = root / "schema.json"
        schema = json.loads(lock.read_text())
        schema["tables"]["posts"]["columns"]["reviewer_id"]["type"] = "String"
        lock.write_text(json.dumps(schema))
        run(check, root, environment, "incompatible key columns")
        shutil.copyfile(fixture / "schema.json", lock)
        duplicate = root / "src/publishing/user.trb"
        duplicate.write_text("import { Model } from trb/orm\nclass User < Model\nend\n")
        main = root / "src/main.trb"
        entry = main.read_text()
        second = "import publishing/user as AnotherUser\n"
        for text in (second + entry, entry.replace("import models/user\n", "import models/user\n" + second)):
            main.write_text(text)
            run(check, root, environment, "model User is declared more than once")
        duplicate.unlink()
        main.write_text(entry)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "read-posts"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    assert not database.exists(), "compilation must use the schema lock offline"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY);
            CREATE TABLE posts(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                               published BOOLEAN NOT NULL, reviewer_id INTEGER REFERENCES users(id));
            INSERT INTO users VALUES (1), (2), (3), (4);
            INSERT INTO posts VALUES (1,1,1,4), (2,1,0,NULL), (3,1,1,NULL), (4,2,1,NULL), (5,99,1,NULL);
        """)
    expect_output(binary, root, environment, "3\n3\n1\ntrue\n2\n1\n2\n1\n4\n1\n0\n0\n"
                  "1\n4\ntrue\n4\n0\ntrue\n0\ntrue\n0\n1\n")
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT id FROM users ORDER BY id").fetchall() == [(1,), (2,), (3,)]


def check_web_reads(cli, root):
    """Read across requests, including uncommitted and failed standalone reads."""
    network = runpy.run_path(str(Path(__file__).with_name("native-web-network-test.py")))
    port = network["free_port"]()
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-operations"
    routes = root / "src/routes"
    routes.mkdir(parents=True)
    for name in ("trbconfig.jsonc", "application.schema.json"):
        shutil.copyfile(fixture / name, root / name)
    (root / "src/main.trb").write_text(f"""import {{ Report }} from models
import {{ Database, DbResult }} from trb/orm
import trb/std/process
import trb/web
def serve_inside(): DbResult<Boolean>
    return Database.transaction() do |tx|
        _count := try Report.using(tx).count()
        Web.serve(Web::ServerConfig.new(host: "127.0.0.1", port: {port}))
        true
    end
end
def main()
    _before := Report.count() catch |_error|
        0
    end
    if Process.argv().size() > 0
        _served := serve_inside() catch |_error|
            false
        end
        return
    end
    Web.serve(Web::ServerConfig.new(host: "127.0.0.1", port: {port}))
end
""")
    (root / "src/models.trb").write_text("""import { Model } from trb/orm
class Report < Model
end
""")
    (routes / "index.trb").write_text("""import { Report } from models
import { Database, DbResult } from trb/orm
import { Context, Response } from trb/web
def get(_context: Context): Response
    report := Report.find(1) catch |_error|
        return Response.text("unavailable", 503)
    end
    if report == nil
        return Response.text("missing", 404)
    end
    return Response.text(report.title)
end

def counts(): DbResult<String>
    return Database.transaction() do |tx|
        reports := Report.using(tx)
        _added := try reports.create(title: "inside")
        scoped := try reports.count()
        independent := try Report.count()
        scoped.to_s() + "/" + independent.to_s()
    end
end

def post(_context: Context): Response
    result := counts() catch |_error|
        return Response.text("unavailable", 503)
    end
    return Response.text(result)
end
""")
    database = root.resolve() / "reports.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    binary = root / "server"
    run([cli, "build", "--config", root / "trbconfig.jsonc", "--compile", "--outfile", binary],
        root, environment)
    def stop(server):
        server.terminate()
        try:
            stdout, stderr = server.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
            raise
        assert server.returncode == 0, (stdout, stderr)

    with closing(sqlite3.connect(database, timeout=0)) as writer:
        writer.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT NOT NULL, note TEXT)")
        server = network["run_server"](binary, port, environment)
        try:
            def request(status, body, method=b"GET"):
                with network["Wire"](port) as wire:
                    wire.send(method + b" / HTTP/1.1\r\nHost: localhost\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                    actual, _, data = wire.response()
                    assert (actual, data) == (status, body), (actual, data)

            request(404, b"missing")
            writer.execute("INSERT INTO reports VALUES(1, 'first', NULL)")
            writer.commit()
            request(200, b"first")
            # The handle sees the pending insert. A standalone read must
            # continue to see only committed rows, even with a warm reader.
            request(200, b"2/1", b"POST")
            writer.execute("UPDATE reports SET title='second'")
            request(200, b"first")
            writer.commit()
            request(200, b"second")
            writer.execute("BEGIN EXCLUSIVE")
            request(503, b"unavailable")
            writer.rollback()
            request(200, b"second")
            writer.execute("DROP TABLE reports")
            request(503, b"unavailable")
            writer.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT NOT NULL, note TEXT)")
            request(404, b"missing")
            # A database replaced at the same path must invalidate an idle reader.
            def replacement(title):
                path = database.with_name(f"{title}.sqlite")
                with closing(sqlite3.connect(path)) as other:
                    other.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT NOT NULL, note TEXT)")
                    other.execute("INSERT INTO reports VALUES(1, ?, NULL)", (title,))
                    other.commit()
                return path

            replacement("replacement").replace(database)
            request(200, b"replacement")
            # An overwrite in place keeps the inode. SQLite's own cache check
            # sees no change when the header counters and size also match.
            inode, before = database.stat().st_ino, database.read_bytes()
            after = replacement("overwritten").read_bytes()
            assert len(after) == len(before) and after[24:40] == before[24:40]
            time.sleep(0.05)
            with database.open("r+b") as target:
                target.write(after)
            assert database.stat().st_ino == inode
            request(200, b"overwritten")
            request(200, b"overwritten")
        finally:
            stop(server)
        # Workers open their own connections. A transaction cannot be shared.
        grouped = dict(environment, TYPE_RB_WEB_PROCESSES="3")
        held = subprocess.run([binary, "inside"], env=grouped, capture_output=True, timeout=10)
        assert held.returncode != 0 and b"while a database transaction is open" in held.stderr, held
        server = network["run_server"](binary, port, grouped)
        try:
            with ThreadPoolExecutor(6) as pool:
                for result in [pool.submit(request, 200, b"overwritten") for _ in range(60)]:
                    result.result()
            for count in range(2, 8):
                request(200, f"{count}/{count - 1}".encode(), b"POST")
            # The writer above still holds the database replaced earlier.
            with closing(sqlite3.connect(database)) as current:
                assert current.execute("SELECT count(*) FROM reports").fetchone() == (7,)
        finally:
            stop(server)


def check_model_enums(cli, root, mode, *, diagnostics=True):
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-enums"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    if mode != "trb":
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/enums"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    status = "enum_column(:status, OrderStatus)"
    filtered = "mine.where(status: OrderStatus::Pending)"
    rejected = {
        "src/models/order.trb": [
            (status, "enum_column(:missing, OrderStatus)", "has no column missing"),
            (status, "enum_column(:status, Missing)", "unknown enum Missing"),
            (status, "enum_column(:status, Priority)", "uses Integer storage, but the schema column is String"),
            (status, status + "\n\t" + status, "maps column status more than once"),
            (status, "enum_column(:status)", "expected ,"),
            (status, "enum_column(:status, OrderStatus, 1)", "expected )"),
            ("\tPendingReview\n", "\tPendingReview(note: String)\n", "only payloadless members"),
            ("enum FulfillmentPhase\n\tPendingReview\n\tReadyToShip\n\tHTTPFailed\n",
             "enum FulfillmentPhase<T>\n\tPendingReview(value: T)\n",
             "must not be generic"),
            ("\tHTTPFailed\n", "\tHTTPFailed\n\tHttpFailed\n", "storage value http_failed more than once")],
        "src/main.trb": [
            (filtered, 'mine.where(status: "PENDING")', "expected OrderStatus, found String"),
            (filtered, "mine.where(status: nil)", "expected OrderStatus, found Nil"),
            ('"!=", OrderStatus::Pending', '">", OrderStatus::Pending', "unsupported comparison"),
            ('"!=", OrderStatus::Pending', '"LIKE", "P%"', "unsupported comparison"),
            (filtered + ".count()", "mine.minimum(:status)", "unknown minimum column status"),
            (filtered + ".count()", "mine.sum(:priority)", "unknown sum column priority"),
            ("status: OrderStatus::Completed)", 'status: "PENDING")', "expected OrderStatus, found String"),
            (".select(:status)", ".select(:phase)", "Subquery<FulfillmentPhase>")],
        "src/models/shop.trb": [
            ("OrderStatus::Completed", "OrderStatus::Missing", "expected a OrderStatus literal for status"),
            ("OrderStatus::Completed", '"PENDING"', "expected a OrderStatus literal for status")]}
    for name, cases in rejected.items() if diagnostics else []:
        source = root / name
        original = source.read_text()
        for old, new, expected in cases:
            assert old in original, old
            source.write_text(original.replace(old, new, 1))
            run([cli, "check"], root, environment, expected)
        source.write_text(original)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "process-orders"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    assert not database.exists(), "compilation must use the schema lock offline"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE shops(id INTEGER PRIMARY KEY);
            CREATE TABLE orders(id INTEGER PRIMARY KEY, shop_id INTEGER NOT NULL REFERENCES shops(id),
                                status TEXT NOT NULL, priority INTEGER, phase TEXT NOT NULL DEFAULT 'pending_review');
            CREATE TABLE history(status TEXT, priority INTEGER, phase TEXT);
            INSERT INTO shops VALUES (1), (2);
            INSERT INTO orders VALUES (100,2,'UNKNOWN',2,'pending_review'), (101,2,'PENDING',7,'pending_review'),
                                      (102,2,'PENDING',NULL,'PendingReview');
            CREATE TRIGGER record_order AFTER INSERT ON orders
            BEGIN INSERT INTO history VALUES (NEW.status, NEW.priority, NEW.phase); END;
        """)
    expect_output(binary, root, environment,
                  "pending\n" + "true\n" * 4 + "1\n" * 4 + "pending\ncompleted\nfalse\ntrue\ntrue\n1\n2\n1\n"
                  "completed\n" + "true\n" * 4 + "2\ntrue\n1\n105\n" + "true\n" * 3)
    completed = 'it\'s "done"'
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT * FROM history ORDER BY rowid").fetchall() == [
            ("PENDING", -1, "http_failed"), (completed, None, "pending_review"), ("PENDING", 2, "pending_review")]
        assert db.execute("SELECT id, status, priority, phase FROM orders WHERE shop_id = 1 ORDER BY id").fetchall() == [
            (103, completed, None, "ready_to_ship"), (104, completed, None, "pending_review"),
            (105, "PENDING", 2, "pending_review")]
    if diagnostics:
        # Generated modules already import DbErrorKind. A model can map it too.
        schema_file = root / "schema.json"
        schema = json.loads(schema_file.read_text())
        schema["tables"]["failures"] = {"columns": {
            "id": {"type": "Integer", "primaryKey": True, "generated": True}, "kind": {"type": "String"}},
            "uniqueConstraints": {"primary:id": {"primary": True, "columns": ["id"]}}}
        schema_file.write_text(json.dumps(schema))
        (root / "src/main.trb").write_text("""import { DbErrorKind, DbResult, Model, enum_column } from trb/orm

class Failure < Model
	enum_column(:kind, DbErrorKind)
end

def check_failure(): DbResult<Boolean>
	failure := try Failure.create(kind: DbErrorKind::InvalidData)
	found := try Failure.find(failure.id)
	return DbResult<Boolean>::Ok(found != nil && found.kind == DbErrorKind::InvalidData)
end

def main()
	matched := check_failure() catch |error|
		puts(error.message)
		return
	end
	puts(matched)
end
""")
        with sqlite3.connect(database) as db:
            db.execute("CREATE TABLE failures(id INTEGER PRIMARY KEY, kind TEXT NOT NULL)")
        assert run([cli, "run"], root, environment) == "true\n"
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT kind FROM failures").fetchall() == [("invalid_data",)]


def check_model_preloads(cli, root, mode, *, diagnostics=True):
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-preloads"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    if mode != "trb":
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/preloads"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    target = "Post.where(published: false)"
    repeated = "Post.where(id: [1, 1, 2])"
    written = "has_one(Profile, name: :written_profile, foreign_key: :user_id, references: :id)"
    rejected = {
        "src/main.trb": [
            ("User.preload(:profile).all()", "User.preload(:missing).all()", "unknown preload association missing"),
            ("User.preload(:profile).all()", "User.preload().all()", "one literal association name"),
            ("User.preload(:profile).all()", "User.preload(:profile)._preloads", "private class field"),
            ("User.preload(:profile).all()", "User.preload(:profile, Profile.all()).all()", "found Result<"),
            (target, "Comment.order(id: :asc)", "expected "),
            (target, target + ", 1", "expected )"),
            (repeated, 'Post.where(id: ["1"])', "expected Integer, found Array<String>"),
            (repeated, "Post.where(id: [1, nil])", "expected Integer, found Array<"),
            (repeated, 'Post.where("id", "=", [1, 2])', "expected Integer, found Array<Integer>")],
        "src/models/user.trb": [
            ("import models/profile\n", "", "name Profile is not declared or imported"),
            (written, "has_one(Missing)", "name Missing is not declared or imported"),
            (written, "has_one(Profile)", "duplicate association member profile"),
            (written, "has_one(Post, foreign_key: :title)", "missing schema foreign key"),
            (written, "has_one(Profile, through: :posts)", "unsupported or repeated option through")]}
    for name, cases in rejected.items() if diagnostics else []:
        source = root / name
        original = source.read_text()
        for old, replacement, expected in cases:
            assert old in original, old
            source.write_text(original.replace(old, replacement, 1))
            run([cli, "check"], root, environment, expected)
        source.write_text(original)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "read-users"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    assert not database.exists(), "compilation must use the schema lock offline"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE profiles(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), bio TEXT);
            CREATE TABLE posts(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                               reviewer_id INTEGER REFERENCES users(id), title TEXT NOT NULL, published BOOLEAN NOT NULL);
            CREATE TABLE comments(id INTEGER PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES posts(id), body TEXT NOT NULL);
            INSERT INTO users VALUES (1,'ann'), (2,'bob'), (3,'cid'), (4,'dee');
            INSERT INTO profiles VALUES (10,1,'written'), (30,3,'written'), (31,3,NULL);
            INSERT INTO posts VALUES (1,1,2,'a',1), (2,1,NULL,'b',0), (3,1,3,'it''s',1), (4,2,2,'d',1);
            INSERT INTO comments VALUES (1,1,'x'), (2,1,'y'), (3,4,'z');
        """)
    several = "invalid: database has_one association returned multiple rows\n"
    paged = "invalid: ORM preload query does not accept limit, offset, or lock\n"
    people, unreviewed = "bob/ann -/ann cid/ann bob/bob\n", "-\n"
    expected = ("profile = 10\nprofile = -\nprofile = " + several + "profile = missing\n"
                "scoped = 10 of 1\nscoped = 30 of 2\nnested = [ann 3: 1:yx][bob 4:z][dee]\n"
                "single = truefalse1010 truefalse--\nduplicate = " + several + "people = " + people +
                "unreviewed = " + unreviewed + "replaced = 1,2\nlimit = " + paged + "offset = " + paged +
                "unloaded = 4anntrue\narrays = 0,2,2,3,3falsefalse\ntransaction = newdee\n"
                "target scope = invalid: ORM preload query must not have a transaction scope; "
                "scope the base query instead\nreload = " + several + "cache = falsetrue1010 334\n")
    if mode == "ruby":
        # All outputs share these generated query plans. Ruby can report each
        # statement without changing the application or its database.
        trace = root / "trace.rb"
        statements = root / "statements.txt"
        trace.write_text("""log = File.open(ENV.fetch("ORM_TRACE"), "w")
at_exit { log.close }
TracePoint.new(:call) do |event|
  log.puts(event.binding.local_variable_get(:sql)) if event.method_id == :sqlite_query
end.enable
""")
        environment.update(ORM_TRACE=str(statements), RUBYOPT="-r" + str(trace))
    expect_output(binary, root, environment, expected)
    if mode == "ruby":
        lines = statements.read_text().splitlines()
        nested = next(index for index, line in enumerate(lines) if "\"comments\"" in line)
        assert ['"users"' in lines[nested - 2], '"posts"' in lines[nested - 1], '"comments"' in lines[nested]] == [True] * 3
        assert [line.count("?") for line in lines[nested - 2:nested + 1]] == [3, 4, 3], lines[nested - 2:nested + 1]
        assert "INSERT INTO" in lines[nested + 1], "nested reads must not query again for each owner"


def check_model_keys(cli, root, mode):
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-keys"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    config["mode"] = mode
    if mode != "trb":
        config[mode] = {"go": {"module": "example.com/keys"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
    config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE teams(id INTEGER PRIMARY KEY, code TEXT, flag BOOLEAN, rate REAL, day DATE,
                               at TIMESTAMP NOT NULL, kind TEXT NOT NULL, level INTEGER, data BLOB NOT NULL);
            CREATE TABLE members(id INTEGER PRIMARY KEY, team_code TEXT, team_flag BOOLEAN, team_rate REAL, team_day DATE);
            INSERT INTO teams VALUES
                (1,'x',1,1.5,'2026-01-02','2026-01-02 03:04:05 +0000 UTC','R',2,X'6162'),
                (2,'it''s',0,2.0,NULL,'2026-01-03 03:04:05 +0000 UTC','B',NULL,X'00'),
                (3,NULL,NULL,NULL,NULL,'2026-01-03 03:04:05 +0000 UTC','B',1,X'00');
            INSERT INTO members VALUES
                (1,'x',1,1.5,NULL), (2,'x',0,2,NULL), (3,NULL,NULL,NULL,NULL), (4,'it''s',1,9.5,NULL);
        """)
    result = subprocess.run([cli, "run"], cwd=root, env=environment, text=True, capture_output=True, timeout=180)
    assert result.returncode == 0, result.stderr
    # Team 3 and member 3 have only null keys, which never match each other.
    assert result.stdout == "1:12|41|1;2:4|2|2;3:||-;\n111;122;---;\n3,1,1,1,1,1\n", result.stdout
    # A collation may match keys that differ exactly; never cache a partial result.
    with sqlite3.connect(database) as db:
        db.executescript("""
            ALTER TABLE teams RENAME TO old_teams;
            CREATE TABLE teams(id INTEGER PRIMARY KEY, code TEXT COLLATE NOCASE, flag BOOLEAN, rate REAL, day DATE,
                               at TIMESTAMP NOT NULL, kind TEXT NOT NULL, level INTEGER, data BLOB NOT NULL);
            INSERT INTO teams SELECT * FROM old_teams;
            UPDATE members SET team_code = upper(team_code);
        """)
    result = subprocess.run([cli, "run"], cwd=root, env=environment, text=True, capture_output=True, timeout=180)
    assert result.returncode == 0, result.stderr
    differs = "database preload returned a key that differs from its owner; association keys require exact comparison\n"
    assert result.stdout.startswith(differs), result.stdout


def check_model_newtypes(cli, root, mode, *, diagnostics=True):
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-newtypes"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    if mode != "trb":
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/newtypes"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    source = root / "src/main.trb"
    original = source.read_text()
    single = "Product.where(id: id).all()"
    # Page sizes and ordinary functions stay nominal, and a newtype never
    # changes to another representation.
    rejected = [
        (single, "Product.limit(id).all()", "expected Integer, found ProductId"),
        (single, "Product.offset(id).all()", "expected Integer, found ProductId"),
        (single, 'Product.where(id: code("a")).all()', "expected Integer, found Code"),
        (single, 'Product.where(price: code("a")).all()', "found Code"),
        (single, "Product.limit(root == nil ? [1] : [2]).all()", "expected Integer, found Array<Integer>"),
        (single, "Product.where(id: [parent]).all()", "found Array<ProductId?>"),
        (single, "Product.limit(root == nil ? id : ProductId.new(1)).all()", "expected Integer, found ProductId"),
        (single, "Product.where(parent_id: root == nil ? id : nil).all()", "incompatible types"),
        (single, 'Product.where(id: root == nil ? id : code("a")).all()', "expected Integer, found Code"),
        ("Product.find(ProductId.new(2))", 'Product.find(code("a"))', "expected Integer, found Code"),
        ("price: Price.new(1.5)", "price: Listed.new(true)", "found Listed"),
        ("price: Price.new(1.5)", "price: parent_price()", "found Price?"),
        ("found.code", "code(code(found.code))", "expected String, found Code")]
    for old, replacement, expected in rejected if diagnostics else []:
        assert old in original, old
        changed = original.replace(old, replacement, 1)
        if "parent_price" in replacement:
            changed += "\ndef parent_price(): Price?\n\treturn nil\nend\n"
        source.write_text(changed)
        run([cli, "check"], root, environment, expected)
    source.write_text(original)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "newtype-rows"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE products(id INTEGER PRIMARY KEY, code TEXT NOT NULL, price REAL NOT NULL,"
                   " listed BOOLEAN NOT NULL DEFAULT 1, parent_id INTEGER REFERENCES products(id), note TEXT)")
    expected = ("create = 1,2,3,4\nrows = A1.5f- B2.5t1 c3.5t- D4.5t2\nfind = B,none,A,true\n"
                "select = B|c,D|A,B|B|A,c|B|A,c|B,D|0|B|D|A,c|B,c|A,c|B|2\nchange = F,1,1\n"
                "rows = A1.5f- B9.5t- c3.5f2 D4.5t2 F6.5f2\n")
    expect_output(binary, root, environment, expected)
    with sqlite3.connect(database) as db:
        rows = db.execute("SELECT id, code, price, listed, parent_id, note, typeof(id), typeof(parent_id) FROM products ORDER BY id").fetchall()
    assert rows == [(1, "A", 1.5, 0, None, None, "integer", "null"), (2, "B", 9.5, 1, None, None, "integer", "null"),
                    (3, "c", 3.5, 0, 2, None, "integer", "integer"), (4, "D", 4.5, 1, 2, None, "integer", "integer"),
                    (5, "F", 6.5, 0, 2, None, "integer", "integer")], rows


def check_model_stored_bytes(cli, root, mode):
    """Column affinity keeps a BLOB, so its text supplies String and Integer values."""
    (root / "src").mkdir(parents=True)
    config = {"name": "stored-bytes", "version": "0.1.0", "mode": mode, "sourceDir": "src", "outDir": "dist",
              "packageOptions": {"trb/orm": {"adapter": "sqlite", "database": {"environment": "DATABASE_URL"},
                                             "schemaLock": "schema.json"}}}
    if mode != "trb":
        config[mode] = {"go": {"module": "example.com/cells"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
    (root / "trbconfig.jsonc").write_text(json.dumps(config))
    names = {"plain": "String", "number": "Integer", "phase": "String", "rank": "Integer"}
    columns = {name: {"type": kind, "nullable": True} for name, kind in names.items()}
    def table(primary, columns, foreign_keys=None):
        return {"columns": columns, "foreignKeys": foreign_keys or {},
                "uniqueConstraints": {"primary:" + primary: {"primary": True, "columns": [primary]}}}
    integer, text = {"type": "Integer", "primaryKey": True}, {"type": "String", "nullable": True}
    code = {"column": "team_code", "referencedTable": "teams", "referencedColumn": "code"}
    (root / "schema.json").write_text(json.dumps({"formatVersion": 1, "adapter": "sqlite", "tables": {
        "cells": table("id", {"id": integer, **columns}),
        "tags": table("name", {"name": {"type": "String", "primaryKey": True}, "label": text}),
        "teams": table("id", {"id": integer, "code": text}),
        "members": table("id", {"id": integer, "team_code": text}, {"team_code->teams.code": code})}}))
    projections = "".join(f"""
def {name}(id: Integer): String
	values := Cell.where(id: id).pluck(:{name}) catch |error|
		return error.message.include?("projection") ? "invalid" : error.message
	end
	return values.map {{ |value| value == nil ? "nil" : ({shown}) }}.join("")
end
""" for name, shown in {"plain": 'value + "#" + value.size().to_s()', "number": "value.to_s()",
                        "phase": 'value == Phase::Open ? "open" : "closed"',
                        "rank": 'value == Rank::First ? "first" : "last"'}.items())
    cells = [
        # stored value, plain, number, phase, rank
        ("CAST('open' AS BLOB)", "open#4", "invalid", "open", "invalid"),
        ("CAST('日本' AS BLOB)", "日本#2", "invalid", "invalid", "invalid"),
        ("CAST('1' AS BLOB)", "1#1", "1", "invalid", "first"),
        ("CAST('-2' AS BLOB)", "-2#2", "-2", "invalid", "last"),
        ("CAST('+007' AS BLOB)", "+007#4", "7", "invalid", "invalid"),
        ("CAST('-9007199254740991' AS BLOB)", "-9007199254740991#17", "-9007199254740991", "invalid", "invalid"),
        ("CAST('9007199254740992' AS BLOB)", "9007199254740992#16", "invalid", "invalid", "invalid"),
        ("CAST('99999999999999999999' AS BLOB)", "99999999999999999999#20", "invalid", "invalid", "invalid"),
        ("CAST(' 5' AS BLOB)", " 5#2", "invalid", "invalid", "invalid"),
        ("CAST('5.0' AS BLOB)", "5.0#3", "invalid", "invalid", "invalid"),
        ("CAST('1_0' AS BLOB)", "1_0#3", "invalid", "invalid", "invalid"),
        ("CAST('-' AS BLOB)", "-#1", "invalid", "invalid", "invalid"),
        ("x''", "#0", "invalid", "invalid", "invalid"),
        ("x'FF61'", "invalid", "invalid", "invalid", "invalid"),
        ("NULL", "nil", "nil", "nil", "nil")]
    (root / "src/main.trb").write_text(f"""import {{ DbResult, Model, belongs_to, enum_column, has_many }} from trb/orm

enum Phase
	Open
	Closed
end

enum Rank
	First = 1
	Last = -2
end

class Cell < Model
	enum_column(:phase, Phase)
	enum_column(:rank, Rank)
end

class Tag < Model
end

class Team < Model
	has_many(Member, foreign_key: :team_code, references: :code)
end

class Member < Model
	belongs_to(Team, foreign_key: :team_code, references: :code)
end
{projections}
# A key read as text would select the other row, whose key is text.
def delete_tag(label: String): DbResult<String>
	tag := try Tag.find_by(label: label)
	if tag == nil
		return DbResult<String>::Ok("missing")
	end
	deleted := try tag.delete()
	return DbResult<String>::Ok(deleted.to_s())
end

def members(id: Integer): DbResult<String>
	team := try Team.find(id)
	if team == nil
		return DbResult<String>::Ok("missing")
	end
	related := try team.members
	return DbResult<String>::Ok(related.size().to_s())
end

def team(id: Integer): DbResult<String>
	member := try Member.find(id)
	if member == nil
		return DbResult<String>::Ok("missing")
	end
	related := try member.team
	return DbResult<String>::Ok((related != nil).to_s())
end

def show(result: DbResult<String>)
	value := result catch |error|
		error.message
	end
	puts(value)
end

def main()
	show(delete_tag("blob"))
	show(delete_tag("text"))
	show(members(1))
	show(team(1))
	show(members(2))
	show(team(2))
	mut id := 1
	while id <= {len(cells)}
		puts([plain(id), number(id), phase(id), rank(id)].join("|"))
		id += 1
	end
	cell := Cell.find({len(cells) + 1}) catch |error|
		puts(error.message)
		return
	end
	if cell != nil
		words := cell.plain
		count := cell.number
		phase := cell.phase
		rank := cell.rank
		if words != nil && count != nil && phase != nil && rank != nil
			puts([words, count.to_s(), (phase == Phase::Open).to_s(), (rank == Rank::Last).to_s()].join(","))
		end
	end
	broken := Cell.find(1) catch |error|
		puts(error.message)
		return
	end
	puts(broken == nil)
end
""")
    database = root / "data.sqlite"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE cells(id INTEGER PRIMARY KEY, plain TEXT, number INTEGER, phase TEXT, rank INTEGER)")
        for value, *_ in cells:
            db.execute(f"INSERT INTO cells(plain, number, phase, rank) VALUES ({', '.join([value] * 4)})")
        db.execute("INSERT INTO cells(plain, number, phase, rank) VALUES (CAST('open' AS BLOB), CAST('7' AS BLOB),"
                   " CAST('open' AS BLOB), CAST('-2' AS BLOB))")
        db.executescript("""
            CREATE TABLE tags(name TEXT PRIMARY KEY, label TEXT);
            INSERT INTO tags VALUES (x'41', 'blob'), ('A', 'text'), ('B', 'other');
            CREATE TABLE teams(id INTEGER PRIMARY KEY, code TEXT UNIQUE);
            INSERT INTO teams VALUES (1, x'41'), (2, 'A');
            CREATE TABLE members(id INTEGER PRIMARY KEY, team_code TEXT REFERENCES teams(code));
            INSERT INTO members VALUES (1, x'41'), (2, 'A'), (3, 'A');
        """)
        assert db.execute("SELECT DISTINCT typeof(number) FROM cells ORDER BY 1").fetchall() == [("blob",), ("null",)]
    keys = "database row was invalid\ntrue\n" + "database row was invalid\n" * 2 + "2\ntrue\n"
    expected = keys + "".join("|".join(row[1:]) + "\n" for row in cells) + "open,7,true,true\ndatabase row was invalid\n"
    actual = run([cli, "run"], root, dict(os.environ, DATABASE_URL=str(database)))
    assert actual == expected, (mode, actual)
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT label FROM tags ORDER BY label").fetchall() == [("blob",), ("other",)]


def check_model_writes(cli, root, mode, *, diagnostics=True):
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-writes"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    if mode != "trb":
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/writes"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    source = root / "src/main.trb"
    original = source.read_text()
    update = 'Item.where(name: "missing").update_all(score: 9)'
    either = "Item.where(score: 1).or(Item.where(score: 3))"
    rejected = [
        (update, "Item.where(score: 1).update_all()", "update_all expects at least one named column"),
        (update, "Item.update_all(id: 9)", "unknown named argument id"),
        (update, "Item.update_all(doubled: 9)", "unknown named argument doubled"),
        (update, "Item.update_all(score: nil)", "found Nil"),
        (update, 'Item.update_all(score: "9")', "found String"),
        (update, "Item.update_all(9)", "must be supplied by name"),
        (either, "Item.where(score: 1).or(Log.where(size: 3))", "or expects one query of the same model"),
        (either, "Item.where(score: 1).or()", "or expects one query of the same model"),
        (either, "Item.or(Item.where(score: 3))", "unknown class method or"),
        ("Item.using(tx).update_all(score: 4)", "Item.using(tx).or(Item.using(tx)).count()", "unknown class method or")]
    for old, replacement, expected in rejected if diagnostics else []:
        assert old in original, old
        source.write_text(original.replace(old, replacement, 1))
        run([cli, "check"], root, environment, expected)
    source.write_text(original)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "write-rows"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    assert not database.exists(), "compilation must use the schema lock offline"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE items(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, score INTEGER NOT NULL, note TEXT,
                               active BOOLEAN NOT NULL DEFAULT 1, doubled INTEGER GENERATED ALWAYS AS (score * 2));
            CREATE TABLE marks(item_id INTEGER NOT NULL REFERENCES items(id), label TEXT NOT NULL, size INTEGER NOT NULL,
                               PRIMARY KEY(item_id, label));
            CREATE TABLE logs(kind TEXT NOT NULL, size INTEGER NOT NULL);
            INSERT INTO items(id, name, score, note, active) VALUES
                (1,'a',1,NULL,1), (2,'b',2,NULL,1), (3,'c',3,'n',1), (4,'d',1,'m',0), (5,'e',2,'k',1);
            INSERT INTO marks VALUES (1,'x',1), (1,'y',2), (2,'x',3), (3,'z',9), (3,'y',1);
            INSERT INTO logs VALUES ('a',1), ('a',1), ('b',2);
            CREATE TRIGGER item_changes AFTER UPDATE ON items BEGIN
                INSERT INTO logs VALUES ('u', new.score); INSERT INTO logs VALUES ('u', new.score);
            END;
            CREATE TRIGGER score_limit BEFORE UPDATE ON items WHEN new.score = 99 BEGIN
                SELECT RAISE(ROLLBACK, 'score limit');
            END;
        """)
    combining = "ORM or requires "
    for operation, message in {
            "empty": combining + "conditions on both queries",
            "modified": combining + "unmodified predicate queries",
            "preloaded": combining + "unmodified predicate queries",
            "scope": combining + "queries from the same transaction scope"}.items():
        run(application_command(binary), root, dict(environment, ORM_TEST_OPERATION=operation), message)
    modifiers = " does not accept distinct, joins, order, limit, offset, lock, or preload\n"
    rejected_delete, rejected_update = "invalid: database bulk delete" + modifiers, "invalid: database bulk update" + modifiers
    initial = "a1-t2 b2-t4 c3nt6 d1mf2 e2kt4\n"
    # Every update adds two rows to logs through a trigger. Counts exclude them.
    expected = ("grouping = 1,3|4,2,1|1,2,3|4|0\ndistinct = 1,2,3|2,3|6|2.0|2|1|2|empty|tf\n"
                "order = " + rejected_delete + "limit = " + rejected_delete + "offset = " + rejected_update +
                "distinct = " + rejected_update + "preload = " + rejected_delete + "unchanged = " + initial +
                "none = 0\none = 1\nnull = 1\nmany = 3\nrows = a7-t14 b2-f4 c3nt6 d1mf2 e2kf4\n"
                "unique = constraint: database bulk update failed\ncomposite = 2\nassociated = 2\nowner = 1\n"
                "no values = 0\nmarks = 2\nseveral = 2\nrows = b2-f4 c3nt6\nremoved = 17 left 0\n"
                "rolled back = database bulk update failed\nnested = -1\nscoped = 4\naborting = 15\n"
                "aborted = constraint: stop\nstopped = database bulk update failed\n"
                "inside = database transaction is closed\noutside = database transaction is closed\n"
                "ended = other: database transaction failed to commit\nrows = b4-f8 c4nt8\nlogs = 15\nall = 15\n")
    expect_output(binary, root, environment, expected)
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT id, name, score, note, active FROM items ORDER BY id").fetchall() == [
            (2, "b", 4, None, 0), (3, "c", 4, "n", 1)]
        assert db.execute("SELECT * FROM marks ORDER BY item_id, label").fetchall() == [
            (1, "y", 5), (3, "y", 6), (3, "z", 6)]
        assert db.execute("SELECT count(*) FROM logs").fetchall() == [(0,)]


DRAFT_OUTPUT = """saving = 0 a:-:1:-:t:2 b:b@x:2:n:f:4 c:-:3:-:t:6
again = constraint: database insert failed
seats = 1 held - 2
absent new = true
absent same = false
absent both = false
absent other = constraint: database insert failed
absent null = true
absent null other = constraint: database insert failed
absent check = constraint: database insert failed
absent missing = invalid: unique_by columns must be present in the draft
upsert new = g:-:6:-:t:12
upsert same = g:-:7:new:t:14
upsert both = g:-:8:new:t:16
upsert other = constraint: database upsert failed
upsert taken = constraint: database upsert failed
upsert missing = invalid: upsert update columns must be present in the draft
upsert key = invalid: upsert cannot update unique_by columns
upsert id = A:-:10:-:t:20
rows = A:-:10:-:t:20 b:b@x:2:n:f:4 c:-:3:-:t:6 d:-:4:-:t:8 e:-:5:-:t:10 g:-:8:new:t:16
insert none = 0
insert same = 2
insert mixed = 3
insert failed = constraint: database bulk insert failed
insert repeated = constraint: database bulk insert failed
insert defaults = 3
insert skipped = constraint: database bulk insert failed
insert many = 12000
upsert none = 0
upsert all = 3
upsert failed = constraint: database bulk upsert failed
upsert absent = invalid: upsert update columns must be present in the draft
in scope = false
same row = true
batch = database bulk insert failed
partial = constraint: database bulk insert failed
notes = 3
mixed scopes = invalid: ORM drafts must use the same transaction scope
updated = s:-:3:again:t:6
scoped = 0
abandoned = constraint: database insert failed
closed insert = invalid: database transaction is closed
closed absent = invalid: database transaction is closed
closed upsert = invalid: database transaction is closed
closed upsert one = invalid: database transaction is closed
closed = invalid: database transaction is closed
rows = A:-:10:-:t:20 b:b@x:2:n:f:4 c:-:3:-:t:6 d:-:4:-:t:8 e:-:5:-:t:10 g:-:8:new:t:16 h:-:5:-:t:10 i:-:2:-:t:4 j:-:1:-:t:2 k:-:2:-:f:4 l:-:3:-:t:6 o:-:7:first:t:14 s:-:4:again:t:8 w:-:5:-:t:10
seats = 12002
"""


def check_model_drafts(cli, root, mode, *, diagnostics=True):
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-drafts"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    if mode != "trb":
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/drafts"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    source = root / "src/main.trb"
    original = source.read_text()
    build = 'Item.build(name: "a", score: 1).save()'
    absent = 'Item.insert_if_absent(Item.build(name: "f", score: 5), unique_by: [:email])'
    single = 'Item.build(name: "g", score: 6).upsert(unique_by: [:name], update: [:score])'
    every = "Item.upsert_all([], unique_by: [:name], update: [:score])"
    choices = "unique_by must be one of [:id], [:email], [:name]"
    columns = "update must list distinct columns from [:active, :email, :name, :note, :score]"
    rejected = [
        (build, 'Item.build(name: "a").save()', "call argument count does not match"),
        (build, 'Item.build(name: "a", score: 1, other: 2).save()', "unknown named argument other"),
        (build, 'Item.build(name: "a", score: nil).save()', "found Nil"),
        (build, 'Item.build("a", 1).save()', "must be supplied by name"),
        (absent, absent.replace("[:email]", "[:score]"), choices),
        (absent, absent.replace("[:email]", "[:email, :name]"), choices),
        (absent, absent.replace("[:email]", "[]"), choices),
        (absent, absent.replace("[:email]", 'text("x", rows())'), choices),
        (absent, absent.replace("[:email]", "[:email], update: [:score]"), "unknown named argument update"),
        (absent, absent.replace(", unique_by: [:email]", ""), "insert_if_absent requires unique_by"),
        (absent, "Item.insert_if_absent(unique_by: [:email])", "insert_if_absent expects one draft first"),
        (absent, "Item.insert_if_absent(Note.build(), unique_by: [:email])", "expected"),
        (absent, absent.replace("Item.insert", "Item.where(score: 1).insert"), "unknown class method insert_if_absent"),
        (single, single.replace("[:score]", "[]"), columns),
        (single, single.replace("[:score]", "[:id]"), columns),
        (single, single.replace("[:score]", "[:doubled]"), columns),
        (single, single.replace("[:score]", "[:score, :score]"), columns),
        (single, single.replace(", update: [:score]", ""), "upsert requires update"),
        (single, single.replace("unique_by: [:name]", "[:name]"), "upsert options must be supplied by name"),
        (every, every.replace("[:name]", "[:name], unique_by: [:id]"), "duplicate upsert_all argument unique_by"),
        (every, "Item.upsert_all(unique_by: [:name], update: [:score])", "upsert_all expects an Array of drafts first"),
        (every, every.replace("[]", '[Note.build(label: "x")]'), "expected"),
        (single, 'Item.build(name: "g", score: 6)._draft', "private"),
        (single, 'Item.build(name: "g", score: 6).score', "unknown class field"),
        (single, 'Item.build(name: "g", score: 6).orm_upsert_u0("x")', "unknown class method orm_upsert_u0"),
        (single, 'NoteDraft.new(nil)', "NoteDraft"),
        ("unique_by: [:number, :row], update: [:state, :held_on]", 'unique_by: ["number,row"], update: [:state]',
         "unique_by must be one of [:id], [:number, :row]"),
        ("Seat.build(number: number,", 'Seat.build(number: "1",', "found String")]
    for old, replacement, expected in rejected if diagnostics else []:
        assert old in original, old
        source.write_text(original.replace(old, replacement, 1))
        run([cli, "check"], root, environment, expected)
    source.write_text(original)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "write-drafts"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    assert not database.exists(), "compilation must use the schema lock offline"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE items(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, email TEXT UNIQUE ON CONFLICT IGNORE,
                               score INTEGER NOT NULL CHECK(score >= 0), note TEXT, active BOOLEAN NOT NULL DEFAULT 1,
                               doubled INTEGER GENERATED ALWAYS AS (score * 2));
            CREATE TABLE seats(id INTEGER PRIMARY KEY, number INTEGER NOT NULL, row TEXT NOT NULL, state TEXT NOT NULL,
                               held_on DATE, UNIQUE(number, row));
            CREATE TABLE notes(id INTEGER PRIMARY KEY, label TEXT NOT NULL DEFAULT 'none');
            CREATE TRIGGER keep_partial BEFORE INSERT ON notes WHEN new.label = 'fail' BEGIN
                SELECT RAISE(FAIL, 'keeps the rows before this one');
            END;
            CREATE TRIGGER skip_row BEFORE INSERT ON notes WHEN new.label = 'skip' BEGIN
                SELECT RAISE(IGNORE);
            END;
        """)
    expect_output(binary, root, environment, DRAFT_OUTPUT)
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT label, count(*) FROM notes GROUP BY label").fetchall() == [("none", 2), ("own", 1)]
        assert db.execute("SELECT count(*), count(DISTINCT number) FROM seats WHERE row = 'z'").fetchall() == [(12000, 12000)]


DESTROY_OUTPUT = """levels = true
  rooms 2,3,4,5,6,7
  books 3,5,7,8,9
  pages 2,4,5,6
  covers 3,4,5
  loose notes 1,3
restricted = constraint: dependent association restricts destroy
  rooms 2,3,4,5,6,7
  books 3,5,7,8,9
  pages 2,4,5,6
  covers 3,4,5
  loose notes 1,3
continued = 204
renamed = 1
closed = invalid: database transaction is closed
kept by a trigger = constraint: database destroy did not remove the row
  rooms 2,3,4,5,6,7
  books 3,5,7,8,9
  pages 2,4,5,6
  covers 3,4,5
  loose notes 1,3
removed by a trigger = false
  rooms 2,3,4,5,6,7
  books 3,5,8,9
  pages 2,4,5
  covers 3,4
  loose notes 1,3
moved ticket = true
  rooms 2,3,4,5,7
  books 3,5,8,9
  pages 2,4,5
  covers 3,4
  loose notes 1,3
missing = false
limited = 1
  rooms 2,3,4,5,7
  books 3,5,8
  pages 2,4,5
  covers 3,4
  loose notes 1,3
discarded = invalid: discarded 1
circle = true
  people 4,5,6,7
counted once = 3
loans = 2
all or none = constraint: database destroy did not remove the row
  rooms 2,3,4,5,7
  books 3,5,8
  pages 2,4,5
  covers 3,4
  loose notes 1,3
selected = 2
  rooms 3,5,7
  books 5
  pages 2,5
  covers 4
  loose notes 1,2,3
kept related = constraint: database destroy did not change every related row
  tickets 2
kept memo = constraint: database destroy did not change every related row
  folders 0,1,2
  loose memos\x20
moved parcel = true
  depots 1
delete first = true
restrict first = constraint: dependent association restricts destroy
  coins 2
unsaved = invalid: database operation requires a saved model
unsaved delete = invalid: database operation requires a saved model
  folders 0,1,2
bad preload = invalid: ORM preload query does not accept limit, offset, or lock
preload = 1
read text asset = invalid: database row was invalid
read bytes lamp = invalid: database row was invalid
text asset = 1
assets = 1
bytes lamp = 1
assets left = 1
lamps left = 1
text circle = true
nameless = invalid: database destroy requires a primary key value
tags left = 2
points = 2
visited = first
related query = 2
  events 2,3,4,5
selected moment = 1
  events 2,3,4,5
  visits 2
one moment = true
  events 2,4,5
closings = 1
  marks 2
ledgers = invalid: database Integer is outside the portable range
ledgers left = 2
"""


def check_model_destroy(cli, root, mode, *, diagnostics=True):
    """Dependent rules change every related row, or none of them."""
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-destroy"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    if mode != "trb":
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/destroy"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    source = root / "src/models/library.trb"
    original = source.read_text()
    lock = root / "schema.json"
    schema = lock.read_text()
    choices = "dependent must be destroy, delete, nullify, or restrict"
    pages = "has_many(Page, dependent: :delete)"
    leader = "belongs_to(Person, name: :leader, dependent: :destroy)"
    rejected = [
        (pages, "has_many(Page, dependent: :remove)", choices),
        (pages, "has_many(Page, dependent: true)", "expected a literal"),
        (pages, "has_many(Page, dependent: :delete, dependent: :destroy)", "unsupported or repeated option dependent"),
        (pages, "has_many(Page, dependent: :nullify)", "dependent nullify requires nullable column pages.book_id"),
        (leader, leader.replace(":destroy", ":nullify"), "belongs_to does not support dependent nullify")]
    for old, replacement, expected in rejected if diagnostics else []:
        assert old in original, old
        source.write_text(original.replace(old, replacement, 1))
        run([cli, "check"], root, environment, expected)
    source.write_text(original)
    if diagnostics:
        for table, expected in [("covers", "dependent destroy requires one primary key on Cover"),
                                ("tickets", "dependent requires one primary key on Ticket")]:
            changed = json.loads(schema)
            del changed["tables"][table]["columns"]["id"]["primaryKey"]
            lock.write_text(json.dumps(changed))
            run([cli, "check"], root, environment, expected)
        lock.write_text(schema)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "destroy-rows"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    assert not database.exists(), "compilation must use the schema lock offline"
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE rooms(id INTEGER PRIMARY KEY, name TEXT NOT NULL);
            CREATE TABLE books(id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL REFERENCES rooms(id));
            CREATE TABLE pages(id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL REFERENCES books(id), draft BOOLEAN NOT NULL);
            CREATE TABLE covers(id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL REFERENCES books(id));
            CREATE TABLE notes(id INTEGER PRIMARY KEY, book_id INTEGER REFERENCES books(id));
            CREATE TABLE loans(id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL REFERENCES books(id), returned BOOLEAN NOT NULL);
            CREATE TABLE tickets(id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL REFERENCES rooms(id));
            CREATE TABLE persons(id INTEGER PRIMARY KEY, leader_id INTEGER REFERENCES persons(id));
            CREATE TRIGGER keep_room BEFORE DELETE ON rooms WHEN old.name = 'kept' BEGIN
                SELECT RAISE(IGNORE);
            END;
            CREATE TRIGGER remove_book AFTER DELETE ON covers WHEN old.book_id = 7 BEGIN
                DELETE FROM books WHERE id = 7;
            END;
            CREATE TABLE folders(id INTEGER PRIMARY KEY);
            CREATE TABLE memos(id INTEGER PRIMARY KEY, folder_id INTEGER REFERENCES folders(id));
            CREATE TABLE depots(id INTEGER PRIMARY KEY);
            CREATE TABLE parcels(id INTEGER PRIMARY KEY, depot_id INTEGER NOT NULL REFERENCES depots(id));
            CREATE TABLE audits(id INTEGER PRIMARY KEY, parcel_id INTEGER NOT NULL REFERENCES parcels(id));
            CREATE TABLE purses(id INTEGER PRIMARY KEY);
            CREATE TABLE safes(id INTEGER PRIMARY KEY);
            CREATE TABLE coins(id INTEGER PRIMARY KEY, purse_id INTEGER REFERENCES purses(id), safe_id INTEGER REFERENCES safes(id));
            CREATE TABLE assets(id BLOB PRIMARY KEY, label TEXT NOT NULL);
            CREATE TABLE lamps(id BOOLEAN PRIMARY KEY, label TEXT NOT NULL);
            CREATE TABLE tags(id TEXT PRIMARY KEY, label TEXT NOT NULL, parent_id TEXT REFERENCES tags(id));
            CREATE TABLE points(id REAL PRIMARY KEY, origin_id REAL REFERENCES points(id));
            CREATE TABLE moments(id DATETIME PRIMARY KEY, label TEXT NOT NULL, opened DATETIME NOT NULL UNIQUE);
            CREATE TABLE visits(id INTEGER PRIMARY KEY, opened DATETIME NOT NULL REFERENCES moments(opened));
            CREATE TABLE events(id INTEGER PRIMARY KEY, moment_id DATETIME NOT NULL REFERENCES moments(id), state TEXT NOT NULL);
            CREATE TABLE windows(id INTEGER PRIMARY KEY, opened DATETIME NOT NULL UNIQUE, opened_ DATETIME NOT NULL UNIQUE,
                                 _orm_stored_1 DATETIME NOT NULL, _orm_stored_opened DATETIME NOT NULL);
            CREATE TABLE marks(id INTEGER PRIMARY KEY, opened DATETIME NOT NULL REFERENCES windows(opened),
                               closed DATETIME NOT NULL REFERENCES windows(opened_));
            INSERT INTO windows VALUES (1,'2025-05-01T00:00:00','2025-05-02T00:00:00','2025-05-03T00:00:00','2025-05-03T00:00:00'),
                                       (2,'2025-05-02T00:00:00','2025-05-01T00:00:00','2025-05-03T00:00:00','2025-05-03T00:00:00');
            INSERT INTO marks VALUES (1,'2025-05-01T00:00:00','2025-05-02T00:00:00'), (2,'2025-05-02T00:00:00','2025-05-01T00:00:00');
            CREATE TABLE ledgers(id INTEGER PRIMARY KEY);
            INSERT INTO moments VALUES ('2025-03-08T12:34:56.123456','first','2025-04-01T00:00:00'),
                                       ('2025-03-08 12:34:56.123456','second','2025-04-01 00:00:00'),
                                       ('2025-03-09T12:34:56','third','2025-04-02T00:00:00'),
                                       ('2025-03-09 12:34:56','fourth','2025-04-02 00:00:00');
            INSERT INTO visits VALUES (1,'2025-04-01T00:00:00'), (2,'2025-04-01 00:00:00');
            INSERT INTO events VALUES (1,'2025-03-08T12:34:56.123456','open'), (2,'2025-03-08 12:34:56.123456','open'),
                                      (3,'2025-03-09T12:34:56','open'), (4,'2025-03-09 12:34:56','open'),
                                      (5,'2025-03-09T12:34:56','closed'), (6,'2025-03-08T12:34:56.123456','closed');
            INSERT INTO ledgers VALUES (1), (9007199254740993);
            CREATE TRIGGER keep_memo BEFORE UPDATE ON memos WHEN old.id = 1 BEGIN
                SELECT RAISE(IGNORE);
            END;
            CREATE TRIGGER move_parcel AFTER DELETE ON audits BEGIN
                UPDATE parcels SET depot_id = 2 WHERE id = old.parcel_id;
            END;
            INSERT INTO folders VALUES (0), (1), (2);
            INSERT INTO memos VALUES (1,1), (2,1), (3,2);
            INSERT INTO depots VALUES (1), (2);
            INSERT INTO parcels VALUES (1,1);
            INSERT INTO audits VALUES (1,1);
            INSERT INTO purses VALUES (1);
            INSERT INTO safes VALUES (1);
            INSERT INTO coins VALUES (1,1,NULL), (2,NULL,1);
            INSERT INTO assets VALUES ('A','text'), (X'41','other'), (X'00FF','bytes');
            INSERT INTO lamps VALUES (X'31','bytes'), (1,'number');
            INSERT INTO tags VALUES ('a','1','b'), ('b','2','a'), ('c','3',NULL), (NULL,'4',NULL);
            INSERT INTO points VALUES (0.0,-0.0), (1.5,0.0), (2.5,2.5);
            INSERT INTO rooms VALUES (1,'a'), (2,'b'), (3,'kept'), (4,'d'), (5,'e'), (6,'f'), (7,'g');
            INSERT INTO books VALUES (1,1), (2,1), (3,2), (5,3), (7,7), (8,4), (9,4);
            INSERT INTO pages VALUES (1,1,1), (2,1,0), (3,2,1), (4,3,1), (5,5,1), (6,7,1);
            INSERT INTO covers VALUES (1,1), (2,1), (3,3), (4,5), (5,7);
            INSERT INTO notes VALUES (1,1), (2,3), (3,NULL), (4,5);
            INSERT INTO loans VALUES (1,3,0), (2,1,1);
            INSERT INTO tickets VALUES (1,5), (2,3);
            INSERT INTO persons VALUES (1,NULL), (2,1), (3,2), (4,4), (5,6), (6,5), (7,NULL);
        """)
    expect_output(binary, root, environment, DESTROY_OUTPUT)
    with sqlite3.connect(database) as db:
        # Each equal-looking key belongs to a row that was not selected.
        assert db.execute("SELECT id, label FROM assets").fetchall() == [(b"A", "other")]
        assert db.execute("SELECT id, label FROM lamps").fetchall() == [(1, "number")]
        assert db.execute("SELECT label FROM moments ORDER BY id").fetchall() == [("second",), ("fourth",)]


# Reviews can outlive their book, so a joined destroy meets one book twice.
JOIN_ROWS = """
CREATE TABLE authors(id INTEGER PRIMARY KEY, name TEXT NOT NULL, mentor_id INTEGER REFERENCES authors(id));
CREATE TABLE books(id INTEGER PRIMARY KEY, author_id INTEGER REFERENCES authors(id), title TEXT NOT NULL,
                   price INTEGER NOT NULL, active BOOLEAN NOT NULL);
CREATE TABLE reviews(id INTEGER PRIMARY KEY, book_id INTEGER NOT NULL, stars INTEGER NOT NULL);
INSERT INTO authors VALUES (1,'ann',NULL), (2,'bob',1), (3,'cid',1), (4,'dee',3);
INSERT INTO books VALUES (1,1,'a1',10,1), (2,1,'a2',20,1), (3,2,'b1',5,0), (4,NULL,'lost',30,1), (5,3,'c1',8,1);
INSERT INTO reviews VALUES (1,1,5), (2,1,3), (3,2,1), (4,3,4);
"""
JOIN_PEOPLE = "with students = 1,3\nwithout students = 2,4\nwith mentor = 2,3\nmentor of = 1,3\nrenamed = 2\nmentors = 1,3\n"
JOIN_LABELS = """label join = 2
label exists = 2
label missing = 1
sticker join = 1
sticker label =\x20
label key = 1
label destroy = 1
labels = 1
"""
JOIN_OUTPUT = """join = 1,1,2,3
join predicate = 1,1,3
join base = 1
left join = 1,1,2,3,4
left predicate = 1,2,3,4
several = 1,1
belongs to = 1,2,3,5
scope = 1,1,3
scope predicate = 1
distinct = 1,2,3
page = 1,2
mentor = 2,3
students = 1,3
subquery = 4
nested predicate = 1
exists = 1,2,3
exists predicate = 1,2,3
missing = 4
missing predicate = 2,4
missing owner = 4
scoped exists = 1,3
combined = 1,2,3,4
both = 2
not = 3
not text = 2,4,5
not nil = 1,2,3,5
not range = 1,5
not many = 2,3,4
not subquery = 4,5
not null key = 3,5
count = 4 3
any = true false
sum = 45 35
names = ann,ann,bob,cid
first = cid
loaded = ann a1,a2
loaded = cid\x20
association = 3
transaction = 2
scoped = 1
joined delete = invalid: database bulk delete does not accept distinct, joins, order, limit, offset, lock, or preload
joined update = invalid: database bulk update does not accept distinct, joins, order, limit, offset, lock, or preload
reviewed = 1
unreviewed = 2
books = 1,2,3
joined destroy = 1
distinct destroy = 1
reviews = 1,2,3
"""


def check_model_joins(cli, root, mode, *, diagnostics=True, reference=False):
    """Joins and existence conditions select rows by their related rows."""
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-joins"
    shutil.copytree(fixture, root)
    config_file = root / "trbconfig.jsonc"
    config = json.loads(config_file.read_text())
    if mode != "trb":
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/joins"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    database = root / "data.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(database))
    source = root / "src/main.trb"
    original = source.read_text()
    old = "Author.join(:books).order(id: :asc).ids()"
    negated = "Book.not(active: true)"
    rejected = [
        (old, "Author.join(:missing).ids()", "unknown join association missing"),
        (old, "Author.left_join().ids()", "left_join expects one literal association name"),
        (old, 'Author.join("bo" + "oks").ids()', "join expects one literal association name"),
        (old, "Author.where_exists(:books, Author.where(id: 1)).ids()", "expected "),
        (old, "Author.where_not_exists(:books, Book.where(active: true), 1).ids()", "expected )"),
        (negated, "Book.not()", "not expects one named column"),
        (negated, "Book.not(active: true, price: 1)", "not expects one named column"),
        (negated, 'Book.not("price", ">", 1)', "not expects named columns"),
        (negated, "Book.not(missing: 1)", "unknown not column")]
    for before, replacement, expected in rejected if diagnostics else []:
        assert before in original, before
        source.write_text(original.replace(before, replacement, 1))
        run([cli, "check"], root, environment, expected)
    source.write_text(original)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "read-joins"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    with sqlite3.connect(database) as db:
        db.executescript(JOIN_ROWS)
        db.executescript("""
            CREATE TABLE labels(id INTEGER PRIMARY KEY, trb_key TEXT NOT NULL UNIQUE);
            CREATE TABLE stickers(id INTEGER PRIMARY KEY, label_key TEXT NOT NULL COLLATE NOCASE);
            INSERT INTO labels VALUES (1,'a'), (2,'A');
            INSERT INTO stickers VALUES (1,'A');
        """)
    predicate = "ORM association predicate query "
    unmodified = predicate + "accepts only where, not, and or"
    for operation, message in {
            "scope": predicate + "must not have a transaction scope", "order": unmodified, "limit": unmodified,
            "distinct": unmodified, "preload": unmodified, "join": unmodified, "exists": unmodified,
            "or": "ORM or requires unmodified predicate queries"}.items():
        run(application_command(binary), root, dict(environment, ORM_TEST_OPERATION=operation), message)
    expect_output(binary, root, environment, JOIN_OUTPUT)
    if not reference:
        # The pinned reference compares the inner table with itself for people.
        # Its joins and existence conditions use different collations for labels.
        expect_output(binary, root, dict(environment, ORM_TEST_OPERATION="people"), JOIN_PEOPLE)
        expect_output(binary, root, dict(environment, ORM_TEST_OPERATION="labels"), JOIN_LABELS)


# The program is the same for both databases. Only the collations differ, so the
# rows of 'A' belong to the first owner in one of them only.
COLLATION_OUTPUTS = {
    ("BINARY", "NOCASE"): """volumes = 1
cached volumes = 1
new slips = 1
holders = 1
owners = 1:1;2:2;3:3;
preloaded owners = 1:1;2:2;3:3;
preload = 1:1/1;2:1/1;3:1/1;
subquery = 1
combined = 1,3
joined = 1
update = 1
seen = 1
delete = 1
other holders = 2,3
restrict = destroyed
locks = 1
destroy = destroyed
other volumes = 2,3
other slips = 2,3
other notes = 2,3
removed = 1
left = 3
missing owners = 2:2;3:-;
""",
    ("NOCASE", "BINARY"): """volumes = 1,2
cached volumes = 1,2
new slips = 2,1
holders = 1,2
owners = 1:1;2:1;3:3;
preloaded owners = database preload returned a key that differs from its owner; association keys require exact comparison
preload = database preload returned a key that differs from its owner; association keys require exact comparison
subquery = 1,2
combined = 1,2,3
joined = 1,1
update = 2
seen = 1,2
delete = 2
other holders = 3
restrict = dependent association restricts destroy
locks = 1
destroy = destroyed
other volumes = 3
other slips = 3
other notes = 3
removed = 1
left = 3
missing owners = 3:-;
"""}


def check_model_collations(cli, root, mode):
    """Associations compare text keys as the foreign key does, for both collation orders."""
    fixture = Path(__file__).resolve().parents[1] / "fixtures/projects/sqlite-model-collations"
    shutil.copytree(fixture, root)
    if mode != "trb":
        config_file = root / "trbconfig.jsonc"
        config = json.loads(config_file.read_text())
        config["mode"] = mode
        config[mode] = {"go": {"module": "example.com/collations"}, "typescript": {"runtime": "bun"}, "ruby": {}}[mode]
        config["outDir"] = "dist"
        config_file.write_text(json.dumps(config))
    environment = dict(os.environ)
    if mode in ("ruby", "typescript"):
        run([cli, "build"], root, environment)
        binary = root / "dist/trb/entry/application" / ("main.rb" if mode == "ruby" else "main.ts")
    else:
        binary = root / "collations"
        run([cli, "build", "--compile", "--outfile", str(binary)], root, environment)
    for (owner, related), expected in COLLATION_OUTPUTS.items():
        database = root / f"{owner}.sqlite"
        owners = "(1,'a'), (3,'b')" if owner == "NOCASE" else "(1,'a'), (2,'A'), (3,'b')"
        with sqlite3.connect(database) as db:
            for table in ("racks", "badges"):
                db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, code TEXT NOT NULL COLLATE {owner} UNIQUE)")
                db.execute(f"INSERT INTO {table} VALUES " + (owners if table == "racks" else owners.replace(", (3,'b')", "")))
            db.execute(f"CREATE TABLE crates(id INTEGER PRIMARY KEY, code TEXT NOT NULL COLLATE {owner} UNIQUE)")
            db.execute("INSERT INTO crates VALUES (1,'a')")
            for table, column in {"volumes": "rack_code", "slips": "rack_code", "notes": "rack_code",
                                  "holders": "badge_code"}.items():
                db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, {column} TEXT COLLATE {related}, seen INTEGER NOT NULL)")
                db.execute(f"INSERT INTO {table} VALUES (1,'a',0), (2,'A',0), (3,'b',0)")
            db.execute(f"CREATE TABLE locks(id INTEGER PRIMARY KEY, crate_code TEXT NOT NULL COLLATE {related}, seen INTEGER NOT NULL)")
            db.execute("INSERT INTO locks VALUES (1,'A',0)")
        expect_output(binary, root, dict(environment, DATABASE_URL=str(database)), expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", required=True, type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--scripts", action="store_true", help="run the same model operations in Ruby and Bun")
    parser.add_argument("--go-submission", action="store_true",
                        help="submit from generated Go and consume with the Native worker")
    args = parser.parse_args()
    cli = str(args.native.resolve())
    reference = str(args.reference.resolve()) if args.reference else None
    if args.scripts:
        for runtime in ["ruby", "bun"]:
            with tempfile.TemporaryDirectory(prefix="trbn-script-models-") as directory:
                check_script_models(cli, Path(directory), runtime)
                mode = "typescript" if runtime == "bun" else runtime
                check_model_associations(cli, Path(directory) / "associations", mode, diagnostics=False)
                check_model_enums(cli, Path(directory) / "enums", mode, diagnostics=False)
                check_model_preloads(cli, Path(directory) / "preloads", mode, diagnostics=False)
                check_model_keys(cli, Path(directory) / "keys", mode)
                check_model_writes(cli, Path(directory) / "writes", mode, diagnostics=False)
                check_model_drafts(cli, Path(directory) / "drafts", mode, diagnostics=False)
                check_model_destroy(cli, Path(directory) / "destroy", mode, diagnostics=False)
                check_model_joins(cli, Path(directory) / "joins", mode, diagnostics=False)
                check_model_collations(cli, Path(directory) / "collations", mode)
                check_model_newtypes(cli, Path(directory) / "newtypes", mode, diagnostics=False)
                check_model_stored_bytes(cli, Path(directory) / "stored-bytes", mode)
        return
    if args.go_submission:
        with tempfile.TemporaryDirectory(prefix="trbn-go-reports-") as directory:
            check_model_worker(cli, None, Path(directory), go_submission=True)
            check_model_associations(cli, Path(directory) / "associations", "go")
            check_model_enums(cli, Path(directory) / "enums", "go", diagnostics=False)
            check_model_preloads(cli, Path(directory) / "preloads", "go", diagnostics=False)
            check_model_keys(cli, Path(directory) / "keys", "go")
            check_model_writes(cli, Path(directory) / "writes", "go", diagnostics=False)
            check_model_drafts(cli, Path(directory) / "drafts", "go", diagnostics=False)
            check_model_destroy(cli, Path(directory) / "destroy", "go", diagnostics=False)
            check_model_joins(cli, Path(directory) / "joins", "go", diagnostics=False)
            check_model_collations(cli, Path(directory) / "collations", "go")
            check_model_newtypes(cli, Path(directory) / "newtypes", "go", diagnostics=False)
            check_model_stored_bytes(cli, Path(directory) / "stored-bytes", "go")
        print("Generated Go report transactions, SQLite submission and both Go and Native worker consumption passed")
        return
    with tempfile.TemporaryDirectory(prefix="trbn-orm-lock-") as directory:
        root = Path(directory)
        src = root / "src"
        src.mkdir()
        lock = root / "application.schema.json"
        database = root / "absent.sqlite"
        environment = dict(os.environ, DATABASE_URL=str(database))
        config = {"name": "orm-lock", "mode": "trb", "sourceDir": "src",
                  "db": {"adapter": "sqlite"},
                  "packageOptions": {"trb/orm": {"adapter": "sqlite", "schemaLock": lock.name,
                                                 "database": {"environment": "DATABASE_URL"}}}}
        (root / "trbconfig.jsonc").write_text(json.dumps(config))
        columns = {"id": {"type": "Integer", "primaryKey": True, "generated": True},
                   "name": {"type": "String"}, "price": {"type": "Float", "nullable": True},
                   "updated_at": {"type": "DateTime", "nullable": True}}
        schema = {"formatVersion": 1, "adapter": "sqlite", "tables": {"categories": {
            "columns": columns, "uniqueConstraints": {"primary:id": {"primary": True, "columns": ["id"]}}}}}
        lock.write_text(json.dumps(schema))
        source = """import { Model } from trb/orm
import { DateTime } from trb/std/time

class Category < Model
end

def read_updated_at(category: Category): DateTime?
    return category.updated_at
end

def read_price(category: Category): Float?
    return category.price
end

def read_name(category: Category): String
    return category.name
end

def main()
    puts("locked")
end
"""
        entry = src / "main.trb"
        entry.write_text(source)
        check = [cli, "check", "--config", "trbconfig.jsonc"]
        run(check, root, environment)
        unconfigured = dict(environment)
        unconfigured.pop("DATABASE_URL")
        run(check, root, unconfigured)
        binary = root / "sample"
        run([cli, "build", "--compile", "--config", "trbconfig.jsonc", "--outfile", str(binary)], root, environment)
        expect_output(binary, root, environment, "locked\n")
        entry.write_text(source.replace("return category.name", "return category.unknown_column"))
        run(check, root, environment, "unknown class field")
        entry.write_text("import { OrmSql } from trb/internal/orm/sql\n" + source)
        run(check, root, environment, "reserved for the verified model provider")
        other_model = src / "other.trb"
        other_model.write_text("import { Model } from trb/orm\nclass Category < Model\nend\n")
        entry.write_text("import { Category as OtherCategory } from other\n" + source +
                         "\ndef other_name(item: OtherCategory): String\n    return item.name\nend\n")
        run(check, root, environment, "is declared more than once")
        other_model.unlink()
        entry.write_text(source)
        options = config["packageOptions"]["trb/orm"]
        default_lock = root / "db/schema.lock.json"
        default_lock.parent.mkdir()
        lock.rename(default_lock)
        del options["schemaLock"]
        (root / "trbconfig.jsonc").write_text(json.dumps(config))
        run(check, root, unconfigured)
        options["schemaLock"] = lock.name
        (root / "trbconfig.jsonc").write_text(json.dumps(config))
        default_lock.rename(lock)
        schema["tables"]["others"] = schema["tables"].pop("categories")
        lock.write_text(json.dumps(schema))
        run(check, root, environment, "expects table categories")
        lock.unlink()
        run(check, root, environment, "schema lock")
        assert not database.exists()
        schema["tables"]["cé_categories"] = schema["tables"].pop("others")
        lock.write_text(json.dumps(schema, ensure_ascii=False))
        entry.write_text(source.replace("Category", "CÉCategory").replace(
            "import { Model }", "import { DbErrorKind, DbResult, Model }").replace(
            '    puts("locked")',
            '    case CÉCategory.count()\n    when DbResult::Ok(value)\n        puts(value)\n'
            '    when DbResult::Err(error)\n        case error.kind\n'
            '        when DbErrorKind::Connection\n            puts("Connection")\n'
            '        when DbErrorKind::Query\n            puts("Query")\n'
            '        else\n            puts("unexpected error kind")\n'
            '        end\n        puts(error.message)\n    end'))
        run(check, root, environment)
        run([cli, "build", "--compile", "--config", "trbconfig.jsonc", "--outfile", str(binary)], root, environment)
        assert not database.exists()
        assert b"TRBN-SQLITE-V1\0" in binary.read_bytes(), "missing pinned SQLite build identity"
        binaries = [binary]
        if reference:
            reference_config = dict(config, mode="go", go={"module": "example.com/orm-lock"})
            (root / "trbconfig.jsonc").write_text(json.dumps(reference_config))
            go_binary = root / "go-sample"
            run([reference, "check", "--config", "trbconfig.jsonc"], root, environment)
            run([reference, "build", "--compile", "--outfile", str(go_binary)], root, environment)
            assert not database.exists()
            binaries.append(go_binary)
        with sqlite3.connect(database) as connection:
            connection.executescript("CREATE TABLE cé_categories(id INTEGER PRIMARY KEY, name TEXT, price REAL, updated_at DATETIME);"
                                     "INSERT INTO cé_categories(name) VALUES ('one'), ('two')")
        for app in binaries:
            expect_output(app, root, environment, "2\n")
        with sqlite3.connect(database) as connection:
            connection.execute("DELETE FROM cé_categories")
        for app in binaries:
            expect_output(app, root, environment, "0\n")
        with sqlite3.connect(database) as connection:
            connection.execute("DROP TABLE cé_categories")
        for app in binaries:
            expect_output(app, root, environment, "Query\ndatabase count failed\n")
        for app in binaries:
            expect_output(app, root, unconfigured, "Connection\ndatabase connection failed\n")
            fresh = root / (app.name + "-fresh.sqlite")
            expect_output(app, root, dict(environment, DATABASE_URL=str(fresh)),
                          "Query\ndatabase count failed\n")
            assert fresh.is_file(), "the runtime should open or create the configured database"
            unavailable = root / "missing-directory" / "database.sqlite"
            expect_output(app, root, dict(environment, DATABASE_URL=str(unavailable)),
                          "Connection\ndatabase connection failed\n")
        check_model_associations(cli, root / "associations", "trb")
        check_model_enums(cli, root / "enums", "trb")
        check_model_preloads(cli, root / "preloads", "trb")
        check_model_keys(cli, root / "keys", "trb")
        check_model_writes(cli, root / "writes", "trb")
        check_model_drafts(cli, root / "drafts", "trb")
        check_model_destroy(cli, root / "destroy", "trb")
        check_model_joins(cli, root / "joins", "trb")
        check_model_collations(cli, root / "collations", "trb")
        check_model_newtypes(cli, root / "newtypes", "trb")
        check_model_stored_bytes(cli, root / "stored-bytes", "trb")
        if reference:
            check_model_associations(reference, root / "reference-associations", "go", diagnostics=False)
            check_model_enums(reference, root / "reference-enums", "go", diagnostics=False)
            check_model_preloads(reference, root / "reference-preloads", "go", diagnostics=False)
            check_model_joins(reference, root / "reference-joins", "go", diagnostics=False, reference=True)
        check_model_rows(cli, reference, root, config, environment)
        check_web_reads(cli, root / "web-reads")
        check_model_worker(cli, reference, root / "worker-project")
    print("SQLite ORM lock-only builds, typed projections, named lookups and page aggregates, counts, create/find/update/delete, nine column types, deferred saves, transaction isolation, nested rollback, failed commit cleanup and worker updates passed")


if __name__ == "__main__":
    main()
