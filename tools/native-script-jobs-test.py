#!/usr/bin/env python3
"""Check SQL queue effects from generated applications and their test runners."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile

native = Path(sys.argv[1]).resolve()


def run(project, env, args, status=0):
    result = subprocess.run(args, cwd=project, env=env, text=True, capture_output=True, timeout=120)
    assert result.returncode == status, (args, result)
    return result

def job_project(root, runtime):
    src = root / "src"
    (src / "config").mkdir(parents=True)
    config = {"name": "delivery", "sourceDir": "src", "outDir": "dist",
              "jobs": {"configuration": "config/jobs"}}
    if runtime == "ruby":
        config.update(mode="ruby", ruby={"loader": "require_relative",
            "version": (Path(__file__).resolve().parents[1] / ".ruby-version").read_text().strip()})
    else:
        config.update(mode="typescript", typescript={"runtime": runtime, "moduleType": "module"})
    (root / "trbconfig.jsonc").write_text(json.dumps(config))
    (src / "config/jobs.trb").write_text('''import { JobAdapter } from trb/jobs
import { SQLAdapter, SQLDialect } from trb/jobs/sql
JOBS_ADAPTER: JobAdapter := SQLAdapter.new(dialect: SQLDialect::SQLite, source_environment: "JOBS_DATABASE_URL")
''')
    # Two modules declare the same newtype name with different payloads.
    (src / "letters").mkdir()
    (src / "letters/number.trb").write_text("alias Whole = Integer\nnewtype Code = Whole\n")
    (src / "letters/label.trb").write_text("newtype Code = String\nnewtype Amount = Float\nnewtype Ready = Boolean\n")
    (src / "deliver.trb").write_text('''import { Job, maximum_attempts, priority, queue } from trb/jobs
import { Code as Number } from letters/number
import { Amount, Code, Ready } from letters/label
import { Duration, Instant } from trb/std/time
class DeliveryJob < Job
 queue("notices")
 priority(3)
 maximum_attempts(5)
 def perform(number: Number, name: Code, amount: Amount, ready: Ready)
  puts(number.value().to_s() + name.value() + amount.value().to_s() + ready.value().to_s())
 end
end

def submit(number: Integer): String
 receipt := DeliveryJob.perform_later(Number.new(number), Code.new("通知💌"), Amount.new(2.75), Ready.new(true)) catch |error|
  return error.message
 end
 return receipt.job_name
end

def scheduled(): String
 deadline := Instant.now().add(Duration.seconds(7200))
 receipt := DeliveryJob.perform_at(deadline, Number.new(99), Code.new("at"), Amount.new(0.00000025), Ready.new(true)) catch |_error|
  return "declined"
 end
 return receipt.job_name
end

def delayed(seconds: Integer): String
 receipt := DeliveryJob.perform_in(Duration.seconds(seconds), Number.new(85), Code.new("later"), Amount.new(2.0), Ready.new(false)) catch |_error|
  return "declined"
 end
 return receipt.job_name
end
''')
    (src / "main.trb").write_text('''import { delayed, scheduled, submit } from deliver
def main()
 puts(submit(42))
 puts(delayed(3600))
 puts(scheduled())
 puts(delayed(-1))
end
''')
    (src / "deliver_test.trb").write_text('''import { delayed, scheduled, submit } from deliver
import { describe, expect, test } from trb/std/test
describe("Jobs") do
 test("serializes the payload and submits to the queue") do
  expect(submit(42)).to_equal("DeliveryJob")
  expect(delayed(3600)).to_equal("DeliveryJob")
  expect(scheduled()).to_equal("DeliveryJob")
  expect(delayed(-1)).to_equal("declined")
 end
end
''')


def verify_queue(path):
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT id, queue_name, priority, job_name, state, payload_version,"
                          " attempts, maximum_attempts, payload, unixepoch(run_at)-unixepoch('now')"
                          " FROM trb_jobs ORDER BY run_at").fetchall()
    assert len(rows) == 3, rows
    for row in rows:
        assert re.fullmatch("[a-f0-9]{32}", row[0]), row
        assert row[1:8] == ("notices", 3, "DeliveryJob", "ready", 1, 0, 5), row
    assert len({row[0] for row in rows}) == 3
    assert json.loads(rows[0][8]) == [42, "通知💌", 2.75, True]
    assert json.loads(rows[1][8]) == [85, "later", 2.0, False]
    assert json.loads(rows[2][8]) == [99, "at", 0.00000025, True]
    assert 7080 <= rows[2][9] <= 7202, rows
    assert -120 <= rows[0][9] <= 2, rows
    assert 3480 <= rows[1][9] <= 3602, rows


with tempfile.TemporaryDirectory(prefix="script jobs ") as td:
    for runtime in ("ruby", "bun", "node", "browser"):
        project = Path(td).resolve() / runtime
        job_project(project, runtime)
        env = dict(os.environ, NO_COLOR="1")
        env.pop("JOBS_DATABASE_URL", None)
        if runtime in ("node", "browser"):
            for package in ("jobs", "orm"):
                if package == "orm":
                    # The ORM diagnostic precedes the Jobs check in mixed applications.
                    (project / "src/report.trb").write_text(
                        "import { Model } from trb/orm\nclass Report < Model\nend\n")
                for cmd in ("check", "build", "test"):
                    result = run(project, env, [native, cmd], 1)
                    if runtime == "browser" and cmd == "test":
                        assert 'browser test execution is not available' in result.stderr, result
                    else:
                        expected = f'trb/{package} in mode: typescript currently requires typescript.runtime: "bun"'
                        assert expected in result.stderr, result
                assert not (project / "dist").exists()
            continue
        run(project, env, [native, "check"])
        run(project, env, [native, "build"])
        suffix = "rb" if runtime == "ruby" else "ts"
        entry = project / "dist/trb/entry/application" / ("main." + suffix)
        if runtime == "bun":
            modules = sorted((project / "dist").rglob("*.ts"))
            assert entry in modules
            run(project, env, ["tsc", "--noEmit", "--allowImportingTsExtensions", "--strict", "--target", "esnext", "--module", "esnext", *modules])
        else:
            run(project, env, ["ruby", "-c", entry])
        missing = run(project, env, [runtime, entry])
        assert "JOBS_DATABASE_URL is not set or empty" in missing.stdout, missing
        for step, command in enumerate(([runtime, entry], [native, "run"], [native, "test", "src/deliver_test.trb"])):
            path = project / f"outgoing {step}.db"
            result = run(project, dict(env, JOBS_DATABASE_URL=str(path)), command)
            if step < 2:
                assert result.stdout.splitlines() == ["DeliveryJob", "DeliveryJob", "DeliveryJob", "declined"], result
            else:
                assert "1 test(s), 0 failure(s)" in result.stdout, result
            verify_queue(path)
        # An existing queue may reject a write. Neither the pending row nor
        # the trigger's side effect may survive the failed transaction.
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE trace(job TEXT);
                CREATE TRIGGER decline BEFORE INSERT ON trb_jobs BEGIN
                  INSERT INTO trace VALUES(NEW.job_name);
                  SELECT RAISE(FAIL, 'reject job');
                END;
            """)
        blocked = run(project, dict(env, JOBS_DATABASE_URL=str(path)), [runtime, entry])
        assert blocked.stdout.splitlines() == ["constraint failed", "declined", "declined", "declined"], blocked
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM trace").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM trb_jobs").fetchone() == (3,)
        # Decoding cannot call a private constructor or build a collection.
        label = project / "src/letters/label.trb"
        accepted = label.read_text()
        for rejected in ("newtype Code = String do\nprivate new\nend", "newtype Text = String\nnewtype Code = Text", "newtype Code = Array<String>"):
            label.write_text(accepted.replace("newtype Code = String", rejected))
            refused = run(project, env, [native, "check"], 1)
            assert "DeliveryJob has an unsupported payload parameter name" in refused.stderr, refused
        label.write_text(accepted)
        unsupported = run(project, env, [native, "jobs", "start", "--once"], 1)
        assert "is not available for mode" in unsupported.stderr, unsupported
        # Keep the declarations and database identical. Only the worker's
        # configuration changes to select the Native executable.
        worker = {"name": "delivery", "sourceDir": "src", "mode": "trb",
                  "jobs": {"configuration": "config/jobs"}}
        (project / "trbconfig.jsonc").write_text(json.dumps(worker))
        incoming = project / "outgoing 0.db"
        # The payload has the scalar form, so jobs queued before a parameter
        # became a newtype remain readable.
        handled = run(project, dict(env, JOBS_DATABASE_URL=str(incoming)),
            [native, "jobs", "start", "--queue", "notices", "--once"])
        assert "42通知💌2.75true" in handled.stdout, handled
        with closing(sqlite3.connect(incoming)) as db:
            pending = db.execute("SELECT payload, state, attempts FROM trb_jobs ORDER BY run_at").fetchall()
        assert len(pending) == 2 and json.loads(pending[0][0]) == [85, "later", 2.0, False], pending
        assert json.loads(pending[1][0]) == [99, "at", 0.00000025, True], pending
        assert all(record[1:] == ("ready", 0) for record in pending), pending
        print(runtime, "SQL Jobs submission, scheduling, tests, rollback and Native handoff passed")
