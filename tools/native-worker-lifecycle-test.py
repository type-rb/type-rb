#!/usr/bin/env python3
"""Exercise SQLite Jobs through the public Native CLI and real child processes."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import tempfile
import time


MAIN = '''import { OrderNumber, OtherJob, SampleJob } from jobs/sample
import trb/std/process

def main()
    release := Process.environment("JOBS_PROBE_RELEASE")
    if release == nil
        return
    end
    receipt := SampleJob.perform_later(release, OrderNumber.new(42), 2.75, true) catch |error|
        puts(error.message)
        return
    end
    puts(receipt.id)
    if Process.environment("JOBS_PROBE_OTHER") != nil
        other := OtherJob.perform_later() catch |error|
            puts(error.message)
            return
        end
        puts(other.id)
    end
end
'''
JOBS = '''import { Job, queue, priority } from trb/jobs
import { File, FileMode } from trb/std/file
import trb/std/path
import trb/std/process
import trb/std/result

def release_exists(path: String): Boolean
    value := File.open(Path.new(path)) do |file|
        try file.read_text(max_bytes: 16)
    end
    case value
    when Result::Ok(text)
        return text == "release"
    when Result::Err(_error)
        return false
    end
end

newtype OrderNumber = Integer

class SampleJob < Job
    queue("mail")
    priority(10)

    def perform(path: String, order: OrderNumber, cost: Float, enabled: Boolean)
        marked := File.open(Path.new(path + ".started"), mode: FileMode::Write) do |file|
            try file.write_text(order.value().to_s() + ":" + cost.to_s() + ":" + enabled.to_s())
        end
        case marked
        when Result::Ok(_unit)
        when Result::Err(error)
            puts(error.message)
            return
        end
        while !release_exists(path)
        end
    end
end

def descend(depth: Integer): Integer
    return descend(depth + 1) + 1
end

class OtherJob < Job
    def perform()
        if Process.environment("JOBS_PROBE_RECURSE") != nil
            puts(descend(0))
        end
        puts("other")
    end
end
'''
# The Go fixture uses an independent SQLite database to observe the
# handler and release it. This also checks ORM reads in the child process.
GO_JOBS = '''import { Job, priority, queue } from trb/jobs
import models/notice

def released(): Boolean
    notice := Notice.find(2) catch |_error|
        return false
    end
    return notice != nil
end

newtype OrderNumber = Integer

class SampleJob < Job
    queue("mail")
    priority(10)

    def perform(path: String, order: OrderNumber, cost: Float, enabled: Boolean)
        _notice := Notice.create(id: 1, message: order.value().to_s() + ":" + cost.to_s() + ":" + enabled.to_s() + ":" + path) catch |error|
            puts(error.message)
            return
        end
        while !released()
        end
    end
end

class OtherJob < Job
    def perform()
        puts("other")
    end
end
'''
SCHEMA = "CREATE TABLE notices(id INTEGER PRIMARY KEY, message TEXT NOT NULL);"


def go_fixture(root, config):
    (root / "src/models").mkdir()
    (root / "src/models/notice.trb").write_text("import { Model } from trb/orm\nclass Notice < Model\nend\n")
    (root / "db").mkdir()
    (root / "db/schema.sql").write_text(SCHEMA)
    table = {"columns": {"id": {"type": "Integer", "primaryKey": True}, "message": {"type": "String"}},
             "uniqueConstraints": {"primary:id": {"primary": True, "columns": ["id"]}}}
    (root / "db/schema.lock.json").write_text(json.dumps({
        "formatVersion": 1, "adapter": "sqlite", "tables": {"notices": table},
    }))
    db = {"adapter": "sqlite", "database": {"environment": "JOBS_PROBE_NOTICES"}}
    config.update(mode="go", go={"module": "example.com/jobs"}, packageOptions={"trb/orm": db},
                  db=dict(db, schema="db/schema.sql", lock="db/schema.lock.json"))


CONFIG = '''import { JobAdapter } from trb/jobs
import { SQLAdapter } from trb/jobs/sql
import { Duration } from trb/std/time

JOBS_ADAPTER: JobAdapter := SQLAdapter.new(
    source_environment: "JOBS_PROBE_DB",
    poll_interval: Duration.milliseconds(80),
    lease_timeout: Duration.seconds(6),
)
'''
JOBS_WITH_RESULTS = '''
import { Job, JobError, JobResult } from trb/jobs
import trb/std/unit

newtype OrderNumber = Integer

class SampleJob < Job
    def perform(path: String, order: OrderNumber, cost: Float, enabled: Boolean): JobResult
        if enabled && path != ""
            return JobResult::Err(JobError.new(message: "fixture rejected " + order.value().to_s() + ":" + cost.to_s()))
        end
        return JobResult::Ok(Unit.new())
    end
end

class OtherJob < Job
    def perform(): JobResult
        return JobResult::Ok(Unit.new())
    end
end
'''


def checked(command, root, env, timeout=60):
    result = subprocess.run(command, cwd=root, env=env, text=True, capture_output=True, timeout=timeout)
    assert result.returncode == 0 and result.stderr == "", (command, result)
    return result.stdout


def poll(observe, seconds, description):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = observe()
        if value:
            return value
        time.sleep(0.04)
    raise AssertionError(description)


def process_table():
    result = subprocess.check_output(["ps", "-ax", "-o", "pid=,ppid="], text=True)
    return {int(pid): int(parent) for pid, parent in map(str.split, result.splitlines())}


def ensure_reaped(*pids):
    for pid in pids:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        raise AssertionError(("owned process remains", pid))


class Fixture:
    def __init__(self, root, binary, go=False):
        self.go = go
        self.jobs = GO_JOBS if go else JOBS
        self.root = root
        self.binary = binary
        (root / "src/config").mkdir(parents=True)
        (root / "src/jobs").mkdir()
        (root / "src/main.trb").write_text(MAIN)
        (root / "src/jobs/sample.trb").write_text(self.jobs)
        (root / "src/config/jobs.trb").write_text(CONFIG)
        config = {
            "name": "jobs-lifecycle", "mode": "trb", "sourceDir": "src",
            "jobs": {"configuration": "config/jobs"},
        }
        if go:
            go_fixture(root, config)
        (root / "trbconfig.jsonc").write_text(json.dumps(config))
        self.program = root / "enqueue"
        env = dict(os.environ, TERM="dumb", NO_COLOR="1")
        env.pop("JOBS_PROBE_RELEASE", None)
        checked([binary, "check"], root, env)
        built_at = time.monotonic()
        checked([binary, "build", "--compile", "--outfile", self.program], root, env)
        build_seconds = time.monotonic() - built_at
        started_at = time.monotonic()
        checked([self.program], root, env)
        startup_seconds = time.monotonic() - started_at
        self.observations = {
            "enqueue": {"bytes": self.program.stat().st_size, "buildSeconds": build_seconds,
                        "startupWithoutEnqueueSeconds": startup_seconds},
            "workers": [],
            "cases": [],
        }
        driver = b"modernc.org/sqlite" if go else b"TRBN-SQLITE-V1\0"
        assert driver in self.program.read_bytes()
        standalone_root = root / "control"
        (standalone_root / "src").mkdir(parents=True)
        (standalone_root / "trbconfig.jsonc").write_text(
            json.dumps({"name": "control", "mode": config["mode"], "sourceDir": "src",
                        **({"go": config["go"]} if go else {})})
        )
        source = standalone_root / "src/main.trb"
        source.write_text('import trb/std/process\ndef main()\nvalue := Process.environment("JOBS_PROBE_RELEASE")\nif value != nil\nputs(value)\nend\nend\n')
        plain = standalone_root / "plain"
        built_at = time.monotonic()
        checked([binary, "build", "--compile", "--outfile", plain], standalone_root, env)
        build_seconds = time.monotonic() - built_at
        started_at = time.monotonic()
        checked([plain], standalone_root, env)
        self.observations["processControl"] = {
            "bytes": plain.stat().st_size, "buildSeconds": build_seconds,
            "startupSeconds": time.monotonic() - started_at,
        }
        assert driver not in plain.read_bytes()

    def case(self, name, other=False):
        directory = self.root / name
        directory.mkdir()
        self.database = directory / "queue.sqlite"
        self.release = directory / "release"
        self.marker = directory / "release.started"
        self.scratch = directory / "temp"
        self.scratch.mkdir()
        self.env = dict(os.environ, TMPDIR=str(self.scratch), NO_COLOR="1",
                        JOBS_PROBE_DB=str(self.database), JOBS_PROBE_RELEASE=str(self.release))
        if self.go:
            self.notices = directory / "notices.sqlite"
            with sqlite3.connect(self.notices) as connection:
                # Marker polling must not block the handler's first commit.
                mode = connection.execute("PRAGMA journal_mode=WAL").fetchone()
                assert mode == ("wal",), mode
                connection.execute(SCHEMA)
            self.env["JOBS_PROBE_NOTICES"] = str(self.notices)
            self.env["TRBN_QBE"] = str(directory / "absent")
        self.env.pop("JOBS_PROBE_OTHER", None)
        if other:
            self.env["JOBS_PROBE_OTHER"] = "1"
        identifiers = checked([self.program], self.root, self.env).splitlines()
        assert len(identifiers) == (2 if other else 1) and all(re.fullmatch("[a-f0-9]{32}", i) for i in identifiers), identifiers
        self.job = identifiers[0]
        with sqlite3.connect(self.database) as connection:
            assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
            row = connection.execute("SELECT payload, queue_name, priority, payload_version FROM trb_jobs WHERE id=?", (self.job,)).fetchone()
            assert (json.loads(row[0]), *row[1:]) == ([str(self.release), 42, 2.75, True], "mail", 10, 1), row

    def row(self):
        with sqlite3.connect(self.database) as connection:
            return connection.execute("SELECT state, claimed_by, claimed_at, attempts FROM trb_jobs WHERE id=?", (self.job,)).fetchone()

    def marker_text(self):
        if not self.go:
            return self.marker.read_text() if self.marker.exists() else None
        with sqlite3.connect(self.notices) as db:
            row = db.execute("SELECT message FROM notices WHERE id=1").fetchone()
        if row is None:
            return None
        assert row[0].endswith(":" + str(self.release)), row
        return row[0].removesuffix(":" + str(self.release))

    def release_handler(self):
        if self.go:
            with sqlite3.connect(self.notices) as db:
                db.execute("INSERT OR REPLACE INTO notices VALUES(2, 'release')")
        self.release.write_text("release")

    def admin(self, *args, error=None, env=None, root=None):
        scratch_before = set(self.scratch.iterdir())
        result = subprocess.run([self.binary, "jobs", *args], cwd=root or self.root,
                                env=self.env if env is None else env, capture_output=True,
                                text=True, timeout=45)
        if error is None:
            assert (result.returncode, result.stderr) == (0, ""), (args, result)
        else:
            assert result.returncode != 0 and not result.stdout and error in result.stderr, (args, result)
        assert set(self.scratch.iterdir()) == scratch_before
        return result.stdout

    def once(self):
        checked([self.binary, "jobs", "start", "--once", "--queue", "mail"], self.root, self.env, timeout=45)
        assert not list(self.scratch.iterdir()), list(self.scratch.iterdir())

    @contextmanager
    def start(self):
        with tempfile.TemporaryFile() as log:
            started_at = time.monotonic()
            cli = subprocess.Popen([self.binary, "jobs", "start", "--queue=mail"], cwd=self.root,
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=self.env, start_new_session=True)
            held = False
            try:
                def ready():
                    if cli.poll() is not None:
                        raise AssertionError(f"worker exited before handler start (status {cli.returncode})")
                    row = self.row()
                    if not row or row[0] != "running" or self.marker_text() is None:
                        return None
                    worker = int(row[1].split("-")[1])
                    tree = process_table()
                    handler = next((pid for pid, parent in tree.items() if parent == worker), None)
                    if tree.get(worker) == cli.pid and handler is not None and self.marker_text() == "42:2.75:true":
                        return worker, handler, row
                    return None

                try:
                    worker, handler, row = poll(ready, 35, "handler never entered the held state")
                    held = True
                except AssertionError as error:
                    # Read without moving the worker's shared output offset.
                    output = os.pread(log.fileno(), os.fstat(log.fileno()).st_size, 0).decode(errors="replace")
                    with sqlite3.connect(self.database) as connection:
                        connection.row_factory = sqlite3.Row
                        job = connection.execute("SELECT * FROM trb_jobs WHERE id=?", (self.job,)).fetchone()
                    raise AssertionError(
                        f"{error}; job {self.job}: {dict(job) if job else None}; worker output: {output!r}"
                    ) from error
                program, = self.scratch.glob("trbn-jobs-*/worker")
                self.observations["workers"].append({
                    "case": self.scratch.parent.name, "bytes": program.stat().st_size,
                    "buildAndStartSeconds": time.monotonic() - started_at,
                    "cliPid": cli.pid, "workerPid": worker, "handlerPid": handler,
                })
                yield cli, worker, handler, row, log
            finally:
                if cli.poll() is None:
                    # A failed marker write can also block the release write.
                    if held:
                        self.release_handler()
                    cli.send_signal(signal.SIGTERM)
                    try:
                        cli.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        # Kill only still-linked descendants of this fixture's CLI.
                        tree = process_table()
                        for child, parent in tree.items():
                            if tree.get(parent) == cli.pid:
                                os.kill(child, signal.SIGKILL)
                        for child, parent in tree.items():
                            if parent == cli.pid:
                                os.kill(child, signal.SIGKILL)
                        cli.kill()
                        cli.wait(timeout=5)

    def finish(self, cli, worker, handler, log, diagnostic="", timeout=8):
        status = cli.wait(timeout=timeout)
        log.seek(0)
        output = log.read().decode()
        assert (status != 0) == bool(diagnostic) and diagnostic in output, (status, output, diagnostic)
        ensure_reaped(worker, handler)
        self.observations["workers"][-1]["exitStatus"] = status
        self.observations["workers"][-1]["childrenReaped"] = True
        assert not list(self.scratch.iterdir()), list(self.scratch.iterdir())

    def passed(self, observation):
        self.observations["cases"].append(self.scratch.parent.name)
        print(observation, flush=True)


def verify_administration(fixture):
    fixture.case("queue-administration", other=True)
    with sqlite3.connect(fixture.database) as db:
        db.execute("UPDATE trb_jobs SET created_at='2000-01-02', maximum_attempts=3")
        db.execute("UPDATE trb_jobs SET id=?, state='failed', attempts=3, last_error='handler failed', "
                   "claimed_by='old', claimed_at='2000-01-01', run_at='2099-01-01' WHERE id=?",
                   ("failed'id", fixture.job))
        db.execute("UPDATE trb_jobs SET id='ready' WHERE job_name='OtherJob'")
        db.execute("INSERT INTO trb_jobs SELECT 'z-first',queue_name,job_name,payload,payload_version,"
                   "priority,run_at,state,attempts,maximum_attempts,claimed_by,claimed_at,last_error,"
                   "'2000-01-01',updated_at FROM trb_jobs WHERE id='ready'")
    assert fixture.admin("list", "--config", str(fixture.root / "trbconfig.jsonc"), root=fixture.scratch) == (
        "z-first\tready\tOtherJob\t0/3\t\n"
        "failed'id\tfailed\tSampleJob\t3/3\thandler failed\n"
        "ready\tready\tOtherJob\t0/3\t\n")
    for command, diagnostic in (("retry", "failed job not found"),
                                ("discard", "job not found or currently running")):
        fixture.admin(command, error="requires a job ID")
        fixture.admin(command, "absent", error=diagnostic)
    fixture.admin("retry", "ready", error="failed job not found")
    with sqlite3.connect(fixture.database) as db:
        db.execute("CREATE TABLE discard_audit(id TEXT)")
        db.execute("CREATE TRIGGER keep_ready BEFORE DELETE ON trb_jobs WHEN old.id='ready' "
                   "BEGIN INSERT INTO discard_audit VALUES(old.id); SELECT RAISE(IGNORE); END")
    fixture.admin("discard", "ready", error="job not found or currently running")
    with sqlite3.connect(fixture.database) as db:
        assert db.execute("SELECT id FROM discard_audit").fetchall() == [("ready",)]
        db.execute("DROP TRIGGER keep_ready")
    assert fixture.admin("discard", "ready") == ""
    assert fixture.admin("discard", "z-first") == ""
    assert fixture.admin("retry", "failed'id") == ""
    with sqlite3.connect(fixture.database) as db:
        assert db.execute("SELECT state, attempts, claimed_by, claimed_at, last_error, "
                          "run_at <= CURRENT_TIMESTAMP, updated_at >= run_at FROM trb_jobs").fetchall() == [
                              ("ready", 0, None, None, None, 1, 1)]
    assert fixture.marker_text() is None
    fixture.release_handler()
    fixture.once()
    assert fixture.marker_text() == "42:2.75:true"
    assert fixture.admin("list") == ""
    fresh_db = fixture.database.with_name("empty.sqlite")
    assert fixture.admin("list", env=dict(fixture.env, JOBS_PROBE_DB=str(fresh_db),
                                          TRB_JOBS_WORKER="1", TRB_JOBS_COMMAND="discard")) == ""
    assert fresh_db.is_file()
    fixture.admin("list", env=dict(fixture.env, JOBS_PROBE_DB=str(fixture.scratch)), error="open")
    fixture.admin("handle", "ready", "parent", error="unknown jobs command")
    fixture.admin("list", "--once", error="unknown jobs list option")
    fixture.admin("list", env=dict(fixture.env, JOBS_PROBE_DB=""), error="is not set or empty")
    for command in (("list",), ("retry", "id"), ("discard", "id")):
        fixture.admin(*command, root=fixture.root / "control", error="jobs.configuration")
    fixture.passed("ordered queue listing, failed-job reset and execution, discard, and admin errors")


def verify(fixture, quick):
    fixture.case("filtered-once", other=True)
    fixture.release_handler()
    fixture.once()
    assert fixture.row() is None
    with sqlite3.connect(fixture.database) as connection:
        assert connection.execute("SELECT queue_name, state, attempts FROM trb_jobs").fetchall() == [("default", "ready", 0)]
    fixture.passed("queue-filtered one-shot executed and acknowledged")
    if quick:
        return

    verify_administration(fixture)

    if not fixture.go:
        fixture.case("handler-stack-overflow", other=True)
        result = subprocess.run([fixture.binary, "jobs", "start", "--once", "--queue", "default"], cwd=fixture.root,
                                env=dict(fixture.env, JOBS_PROBE_RECURSE="1"), capture_output=True, text=True, timeout=45)
        assert "panic: stack overflow\n" in result.stderr and not result.stdout, result
        with sqlite3.connect(fixture.database) as connection:
            assert connection.execute("SELECT attempts, last_error FROM trb_jobs WHERE job_name='OtherJob'").fetchall() == [
                (1, "handler process exited with status 2")]
        fixture.passed("handler stack exhaustion reported as a panic")

    for group in (False, True):
        fixture.case("foreground-stop" if group else "targeted-stop")
        with fixture.start() as (cli, worker, handler, row, log):
            if group:
                os.killpg(cli.pid, signal.SIGINT)
            else:
                cli.send_signal(signal.SIGTERM)
            time.sleep(0.25)
            assert cli.poll() is None and process_table().get(handler) == worker
            fixture.release_handler()
            fixture.finish(cli, worker, handler, log)
            assert fixture.row() is None
        fixture.passed(f"graceful {'foreground group' if group else 'targeted'} stop joined its worker and handler")

    fixture.case("repeated-stop")
    with fixture.start() as (cli, worker, handler, row, log):
        cli.send_signal(signal.SIGTERM)
        time.sleep(0.2)
        cli.send_signal(signal.SIGTERM)
        fixture.finish(cli, worker, handler, log, "forced to stop (repeated stop request)")
        assert fixture.row()[:2] == row[:2]
    fixture.passed("repeated stop reaped the active handler and retained the lease")

    fixture.case("idle-snapshot")
    with sqlite3.connect(fixture.database) as observer:
        if fixture.go:
            observer.execute("ATTACH DATABASE ? AS probe", (str(fixture.notices),))
        observer.execute("BEGIN")
        if fixture.go:
            # Hold the marker read across startup to exercise concurrent publication.
            assert observer.execute("SELECT count(*) FROM probe.notices").fetchone() == (0,)
        assert observer.execute("SELECT state FROM trb_jobs").fetchone() == ("ready",)
        with fixture.start() as (cli, worker, handler, row, log):
            fixture.release_handler()
            poll(lambda: fixture.row() is None, 6, "worker did not acknowledge")
            cli.send_signal(signal.SIGINT)
            fixture.finish(cli, worker, handler, log)
        assert observer.execute("SELECT state FROM trb_jobs").fetchone() == ("ready",)
    fixture.passed("idle worker joined with another connection retaining the original snapshot")

    fixture.case("heartbeat")
    with fixture.start() as (cli, worker, handler, row, log):
        def heartbeat():
            current = fixture.row()
            return current and current[:2] == row[:2] and current[2] > row[2]
        poll(heartbeat, 5, "lease did not advance during the held handler")
        if fixture.go:
            # An old or mismatched handler must never dispatch the running row.
            program, = fixture.scratch.glob("trbn-jobs-*/worker")
            for key, owner in ((fixture.job, "worker-stale"), ("missing", row[1])):
                result = subprocess.run([program, "handle", key, owner], cwd=fixture.root, env=fixture.env,
                                        capture_output=True, text=True, timeout=6)
                assert result.returncode != 0 and "no longer claimed" in result.stderr, result
            args = subprocess.check_output(["ps", "-ww", "-p", str(handler), "-o", "args="], text=True)
            assert fixture.job in args and row[1] in args and str(fixture.release) not in args
        listing = fixture.admin("list").rstrip("\n").split("\t")
        assert listing[:3] == [fixture.job, "running", "SampleJob"] and listing[3].startswith("1/") and listing[4:] == [""], listing
        fixture.admin("retry", fixture.job, error="failed job not found")
        fixture.admin("discard", fixture.job, error="job not found or currently running")
        current = fixture.row()
        assert current[:2] == row[:2] and current[3] == 1
        assert process_table().get(handler) == worker and not fixture.release.exists()
        fixture.release_handler()
        cli.send_signal(signal.SIGTERM)
        fixture.finish(cli, worker, handler, log)
    fixture.passed("lease advanced while the independently observed handler stayed held")

    fixture.case("grace-expiry")
    with fixture.start() as (cli, worker, handler, row, log):
        started = time.monotonic()
        cli.send_signal(signal.SIGTERM)
        fixture.finish(cli, worker, handler, log, "grace period expired; active claim retained", timeout=38)
        assert time.monotonic() - started >= 29.5 and fixture.row()[:2] == row[:2]
    with sqlite3.connect(fixture.database) as connection:
        if fixture.go:
            with sqlite3.connect(fixture.notices) as markers:
                markers.execute("DELETE FROM notices WHERE id=1")
        connection.execute("UPDATE trb_jobs SET claimed_at='2000-01-01 00:00:00' WHERE id=?", (fixture.job,))
    fixture.release_handler()
    fixture.once()
    assert fixture.row() is None
    fixture.passed("grace expiry joined the child and a later worker recovered its lease")

    fixture.case("typed-failure")
    (fixture.root / "src/jobs/sample.trb").write_text(JOBS_WITH_RESULTS)
    with sqlite3.connect(fixture.database) as connection:
        connection.execute("UPDATE trb_jobs SET maximum_attempts=1 WHERE id=?", (fixture.job,))
    fixture.once()
    with sqlite3.connect(fixture.database) as connection:
        failed = connection.execute(
            "SELECT state, attempts, claimed_by, last_error FROM trb_jobs WHERE id=?", (fixture.job,)
        ).fetchone()
    assert failed == ("failed", 1, None, "fixture rejected 42:2.75"), failed
    assert fixture.admin("list") == f"{fixture.job}\tfailed\tSampleJob\t1/1\tfixture rejected 42:2.75\n"
    (fixture.root / "src/jobs/sample.trb").write_text(fixture.jobs)
    assert fixture.admin("retry", fixture.job) == ""
    fixture.release_handler()
    fixture.once()
    assert fixture.row() is None and fixture.marker_text() == "42:2.75:true"
    fixture.passed("typed JobResult failure was listed, retried and acknowledged by the repaired handler")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--go", action="store_true")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="native-jobs-lifecycle-") as directory:
        fixture = Fixture(Path(directory), args.native.resolve(), args.go)
        try:
            verify(fixture, args.quick)
        finally:
            if args.report:
                args.report.write_text(json.dumps(fixture.observations, indent=2) + "\n")


if __name__ == "__main__":
    main()
