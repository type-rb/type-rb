"""Run generated Go jobs on a disposable MySQL server in another time zone."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

from mysql_server import run, server

FIXTURE = Path(__file__).resolve().parent / "fixtures/mysql-jobs"
LOST = "job claim was lost before "
COUNT = "SELECT COUNT(*) FROM trb_jobs;"


def poll(observe, seconds, description):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = observe()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError(description)


def offline(cli, project, env):
    """Choose the driver during checking, without a database."""
    run([cli, "check"], project, env)
    config = project / "trbconfig.jsonc"
    settings = json.loads(config.read_text())
    for mode, extra in (("trb", {}), ("ruby", {}), ("typescript", {"typescript": {"runtime": "bun"}})):
        other = {key: value for key, value in settings.items() if key != "go"}
        config.write_text(json.dumps(dict(other, mode=mode, **extra)))
        run([cli, "check"], project, env, failure="trb/jobs MySQL requires mode: go")
    config.write_text(json.dumps(settings))
    adapter = project / "src/config/jobs.trb"
    original = adapter.read_text()
    dialect = "SQLDialect::MySQL"
    for replacement, failure in (("SQLDialect::PostgreSQL", "does not support SQLDialect::PostgreSQL"),
                                 ("selected", "dialect must be a SQLDialect member"),
                                 ("true ? SQLDialect::MySQL : SQLDialect::SQLite", "dialect must be a SQLDialect member")):
        text = original.replace(dialect, replacement)
        if replacement == "selected":
            text = text.replace("JOBS_ADAPTER:", "selected: SQLDialect := SQLDialect::MySQL\nJOBS_ADAPTER:", 1)
        adapter.write_text(text)
        run([cli, "check"], project, env, failure=failure)
    adapter.write_text(original)
    binary = project / "enqueue"
    run([cli, "build", "--compile", "--outfile", binary], project, env)
    manifest = (project / "out/go.mod").read_text() if (project / "out/go.mod").exists() else ""
    assert "modernc.org" not in manifest, manifest
    # The driver's functions belong to the adapter package, not to their names.
    source = project / "src/main.trb"
    main = source.read_text()
    source.write_text(main + "\ndef mysql_query(value: Integer): Integer\n\treturn value + 1\nend\n"
                      "\ndef transaction(value: Integer): Integer\n\treturn mysql_query(value) + 1\nend\n")
    run([cli, "check"], project, env)
    source.write_text(main)
    print("Offline dialect selection and diagnostics passed", flush=True)
    return binary


class Worker:
    def __init__(self, cli, project, env, *arguments):
        self.process = subprocess.Popen([cli, "jobs", "start", *arguments], cwd=project, env=env, text=True,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)

    def stop(self):
        self.process.send_signal(signal.SIGTERM)
        out, err = self.process.communicate(timeout=40)
        return self.process.returncode, out, err

    def kill(self):
        os.killpg(self.process.pid, signal.SIGKILL)
        self.process.communicate(timeout=20)


def descendants(pid):
    table = subprocess.check_output(["ps", "-ax", "-o", "pid=,ppid="], text=True)
    parents = {int(a): int(b) for a, b in map(str.split, table.splitlines())}
    found, changed = {pid}, True
    while changed:
        more = {child for child, parent in parents.items() if parent in found} - found
        found |= more
        changed = bool(more)
    return found


def operations(cli, project, binary, env, query):
    def enqueue(operation):
        out = run([binary], project, dict(env, JOBS_TEST_OPERATION=operation)).split()
        assert all(re.fullmatch("[0-9a-f]{32}", line) for line in out), out
        return out

    def once(*arguments, failure=None):
        return run([cli, "jobs", "start", "--once", *arguments], project, env, failure=failure)

    # The first enqueue creates the table. The server's zone is not UTC.
    job, = enqueue("record")
    row = query("SELECT queue_name,job_name,payload,payload_version,priority,state,attempts,maximum_attempts,"
                "ABS(TIMESTAMPDIFF(SECOND,run_at,UTC_TIMESTAMP(6)))<60,ABS(TIMESTAMPDIFF(SECOND,created_at,UTC_TIMESTAMP(6)))<60 "
                "FROM trb_jobs;").split("\t")
    assert row[:2] == ["default", "RecordJob"] and json.loads(row[2]) == ["見本 'x' ?", 42, 2.0, True], row
    assert row[3:] == ["1", "10", "ready", "0", "2", "1", "1"], row
    assert run([cli, "jobs", "list"], project, env) == f"{job}\tready\tRecordJob\t0/2\t\n"
    assert once() == "record 見本 'x' ? 42 2.0 true\n"
    assert query(COUNT) == "0" and once() == ""

    # Priority comes first. A queue name matches exactly.
    enqueue("mixed")
    assert once("--queue", "MAIL") == "" and once("--queue", "default").startswith("record first")
    enqueue("mixed")
    assert once() == "mail second\n" and once() == "mail second\n" and once().startswith("record first")
    assert query(COUNT) == "0"

    enqueue("later")
    due = time.monotonic() + 3
    worker = Worker(cli, project, env)
    poll(lambda: query(COUNT) == "0", 40, "delayed job did not run")
    assert time.monotonic() >= due - 0.2, "delayed job ran early"
    assert worker.stop() == (0, "record later 1 0.5 false\n", "")

    # Failures back off, stop after the last attempt, and can be retried.
    job, = enqueue("fail")
    assert once() == ""
    assert query("SELECT state,attempts,last_error,claimed_by IS NULL,run_at>updated_at FROM trb_jobs;") == "ready\t1\t失敗\t1\t1"
    poll(lambda: query("SELECT run_at<=UTC_TIMESTAMP(6) FROM trb_jobs;") == "1", 5, "retry was not scheduled")
    once()
    assert run([cli, "jobs", "list"], project, env) == f"{job}\tfailed\tFailingJob\t2/2\t失敗\n"
    run([cli, "jobs", "retry", job], project, env)
    assert query("SELECT state,attempts,last_error IS NULL FROM trb_jobs;") == "ready\t0\t1"
    run([cli, "jobs", "retry", job], project, env, failure="failed job not found")
    query("UPDATE trb_jobs SET state='running',claimed_by='other',claimed_at=UTC_TIMESTAMP(6);")
    run([cli, "jobs", "retry", job], project, env, failure="failed job not found")
    run([cli, "jobs", "discard", job], project, env, failure="not found or currently running")
    query("UPDATE trb_jobs SET state='ready';")
    # The table's collation treats these as the same ID.
    for other in {job.upper(), job + "\u0301"} - {job}:
        run([cli, "jobs", "discard", other], project, env, failure="not found or currently running")
    run([cli, "jobs", "discard", job], project, env)
    enqueue("long")
    once()
    assert query("SELECT state,attempts,CHAR_LENGTH(last_error) FROM trb_jobs;") == "ready\t1\t16000"
    query("DELETE FROM trb_jobs;")
    print("Enqueue, queues, delay, retry and administration passed", flush=True)
    return enqueue, once


def ownership(cli, project, env, query, client, enqueue, once):
    # Two workers share a queue. The slow job outlives its lease, which heartbeats renew.
    slow, = enqueue("slow")
    batch = enqueue("batch")
    workers = [Worker(cli, project, env), Worker(cli, project, env)]
    poll(lambda: query("SELECT COUNT(DISTINCT claimed_by) FROM trb_jobs WHERE state='running';") == "1" or
         query(COUNT) == "0", 40, "no worker claimed a job")
    poll(lambda: query(COUNT) == "0", 60, "workers left jobs in the queue")
    results = [worker.stop() for worker in workers]
    assert all(code == 0 and err == "" for code, _out, err in results), results
    lines = sorted(line for _code, out, _err in results for line in out.splitlines())
    assert lines == sorted([f"mail batch{n}" for n in range(len(batch))] + ["start a", "finish a"]), (slow, lines)

    # A row that another connection holds does not block the next one.
    first, second = enqueue("mixed")
    query("UPDATE trb_jobs SET priority=0;")
    holder = subprocess.Popen(client, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    holder.stdin.write(f"START TRANSACTION; SELECT id FROM trb_jobs WHERE id='{first}' FOR UPDATE;\n")
    holder.stdin.flush()
    assert holder.stdout.readline().strip() == first
    assert once() == "mail second\n" and once() == ""
    holder.communicate("ROLLBACK;\n", timeout=20)
    assert once().startswith("record first")

    # A claim that fails after it locked the row leaves the job as it was.
    job, = enqueue("record")
    query("DELIMITER //\nCREATE TRIGGER refuse_claim BEFORE UPDATE ON trb_jobs FOR EACH ROW BEGIN\n"
          "IF NEW.state='running' THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='private detail'; END IF; END//\nDELIMITER ;")
    result = subprocess.run([cli, "jobs", "start", "--once"], cwd=project, env=env, text=True, capture_output=True, timeout=60)
    assert result.returncode == 1 and result.stderr == "trbn jobs: claim: MySQL operation failed\n", result
    assert query("SELECT state,attempts,claimed_by IS NULL FROM trb_jobs;") == "ready\t0\t1"
    query("DROP TRIGGER refuse_claim;")
    assert once().startswith("record")

    # Another worker took over: the first one can no longer change the job.
    for operation, message in (("short", "acknowledge: " + LOST + "acknowledgement"),
                               ("fail", "record failure: " + LOST + "failure recording")):
        job, = enqueue(operation)
        if operation == "fail":
            # The handler is quick, so move the claim in the statement that makes it.
            query("CREATE TRIGGER take_over BEFORE UPDATE ON trb_jobs FOR EACH ROW "
                  "SET NEW.claimed_by=IF(OLD.state='ready' AND NEW.state='running','other',NEW.claimed_by);")
            result = subprocess.run([cli, "jobs", "start", "--once"], cwd=project, env=env, text=True,
                                    capture_output=True, timeout=60)
            assert "job is no longer claimed by this worker" in result.stderr, result.stderr
            query("DROP TRIGGER take_over;")
        else:
            worker = Worker(cli, project, env, "--once")
            assert worker.process.stdout.readline() == "start b\n"
            owner = query("SELECT claimed_by FROM trb_jobs WHERE state='running';")
            assert re.fullmatch("worker-[0-9]+-[0-9a-f]{32}", owner), owner
            query("UPDATE trb_jobs SET claimed_by='other';")
            _out, err = worker.process.communicate(timeout=40)
            assert message in err, err
        assert query("SELECT id,state,claimed_by,attempts FROM trb_jobs;") == f"{job}\trunning\tother\t1"
        query("DELETE FROM trb_jobs;")

    # The lease returns a job after its worker disappears. No enqueued job is lost.
    job, = enqueue("short")
    worker = Worker(cli, project, env)
    assert worker.process.stdout.readline() == "start b\n"
    owner = query("SELECT claimed_by FROM trb_jobs WHERE state='running';")
    owned = descendants(worker.process.pid)
    for pid in owned:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    worker.process.communicate(timeout=20)
    assert query("SELECT id,state,claimed_by FROM trb_jobs;") == f"{job}\trunning\t{owner}"
    query("UPDATE trb_jobs SET claimed_at=UTC_TIMESTAMP(6)+INTERVAL 1 HOUR;")
    assert once() == "", "a live lease was recovered"
    query("UPDATE trb_jobs SET claimed_at=UTC_TIMESTAMP(6)-INTERVAL 3 SECOND;")
    assert once() == "start b\nfinish b\n"
    assert query(COUNT) == "0"
    print("Concurrent claims, locked rows, lost ownership and lease recovery passed", flush=True)


def connections(cli, project, binary, env, port, query, enqueue, once):
    # An application may lack the privilege to create the existing table.
    password = env["MYSQL_ROOT_PASSWORD"]
    limited = {}
    for user, grants in (("producer", "INSERT"), ("worker", "SELECT,UPDATE,DELETE")):
        query(f"CREATE USER '{user}'@'%' IDENTIFIED BY '{password}'; GRANT {grants} ON jobs.trb_jobs TO '{user}'@'%';")
        limited[user] = dict(env, JOBS_DATABASE_URL=f"mysql://{user}:{password}@127.0.0.1:{port}/jobs?allowPublicKeyRetrieval=true")
    run([binary], project, limited["producer"])
    assert "\tready\t" in run([cli, "jobs", "list"], project, limited["worker"])
    assert run([cli, "jobs", "start", "--once"], project, limited["worker"]).startswith("record")
    # A rejected insert runs once. A worker can create the missing table too.
    query("CREATE TABLE attempts(n INT) ENGINE=MyISAM;\nDELIMITER //\n"
          "CREATE TRIGGER refuse_insert BEFORE INSERT ON trb_jobs FOR EACH ROW BEGIN INSERT INTO attempts VALUES (1);\n"
          "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='private detail'; END//\nDELIMITER ;")
    assert run([binary], project, env) == "error: MySQL operation failed\n"
    assert query("SELECT COUNT(*) FROM attempts;") == "1"
    query("DROP TABLE trb_jobs;")
    assert once() == "" and query(COUNT) == "0"
    adapter = project / "src/config/jobs.trb"
    original = adapter.read_text()
    adapter.write_text(original.replace("lease_timeout: Duration.seconds(2)", "lease_timeout: Duration.milliseconds(900)"))
    once(failure="lease_timeout of at least one second")
    adapter.write_text(original)
    for source, expected in ((None, "error: jobs database environment JOBS_DATABASE_URL is not set or empty\n"),
                             (f"mysql://root:wrong-secret@127.0.0.1:{port}/jobs", "error: MySQL connection failed\n"),
                             ("mysql://root@127.0.0.1:1/jobs", "error: MySQL connection failed\n")):
        broken = {key: value for key, value in env.items() if key != "JOBS_DATABASE_URL"}
        if source is not None:
            broken["JOBS_DATABASE_URL"] = source
        assert run([binary], project, broken) == expected
        result = subprocess.run([cli, "jobs", "start", "--once"], cwd=project, env=broken, text=True, capture_output=True, timeout=60)
        assert result.returncode == 1 and expected[7:].strip() in result.stderr and "wrong-secret" not in result.stderr, result.stderr
    assert query(COUNT) == "0"
    assert query("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE DB='jobs' AND ID!=CONNECTION_ID();") == "0"


ORM_MAIN = """import { MailJob } from jobs/sample
import models/report
import { DbResult } from trb/orm

def save(): DbResult<Integer>
	_report := try Report.create(title: "見本")
	return Report.count()
end

def main()
	count := save() catch |error|
		puts(error.message)
		return
	end
	puts("reports " + count.to_s())
	receipt := MailJob.perform_later("both") catch |error|
		puts(error.message)
		return
	end
	puts("job " + receipt.id.size().to_s())
end
"""


def combinations(cli, directory, env, query):
    """The ORM and the queue choose their databases independently."""
    query("CREATE TABLE reports(id BIGINT PRIMARY KEY AUTO_INCREMENT, title VARCHAR(100) NOT NULL);")
    for orm, jobs in (("sqlite", "MySQL"), ("mysql", "SQLite"), ("mysql", "MySQL")):
        project = directory / f"{orm}-{jobs}"
        shutil.copytree(FIXTURE, project)
        config = project / "trbconfig.jsonc"
        settings = json.loads(config.read_text())
        settings["packageOptions"] = {"trb/orm": {"adapter": orm, "schemaLock": "schema.json",
                                                  "database": {"environment": "DATABASE_URL"}}}
        config.write_text(json.dumps(settings))
        table = {"columns": {"id": {"type": "Integer", "primaryKey": True, "generated": True}, "title": {"type": "String"}},
                 "uniqueConstraints": {"primary:id": {"primary": True, "columns": ["id"]}}}
        (project / "schema.json").write_text(json.dumps({"formatVersion": 1, "adapter": orm, "tables": {"reports": table}}))
        (project / "src/models").mkdir()
        (project / "src/models/report.trb").write_text("import { Model } from trb/orm\n\nclass Report < Model\nend\n")
        (project / "src/main.trb").write_text(ORM_MAIN)
        adapter = project / "src/config/jobs.trb"
        adapter.write_text(adapter.read_text().replace("SQLDialect::MySQL", "SQLDialect::" + jobs))
        both = dict(env, DATABASE_URL=env["JOBS_DATABASE_URL"])
        if orm == "sqlite":
            import sqlite3
            both["DATABASE_URL"] = str(project / "reports.sqlite")
            with sqlite3.connect(both["DATABASE_URL"]) as db:
                db.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, title TEXT NOT NULL)")
        if jobs == "SQLite":
            both["JOBS_DATABASE_URL"] = str(project / "jobs.sqlite")
        query("TRUNCATE reports;")
        assert run([cli, "run"], project, both) == "reports 1\njob 32\n"
        assert query("SELECT COUNT(*) FROM reports;") == ("0" if orm == "sqlite" else "1")
        assert query(COUNT) == ("1" if jobs == "MySQL" else "0")
        assert run([cli, "jobs", "start", "--once"], project, both) == "mail both\n"
    print("Independent ORM and queue databases passed", flush=True)


def interoperate(cli, reference, project, env, query):
    """Share one queue with the reference, whose sessions use the server's zone."""
    query("SET GLOBAL time_zone='+00:00';")
    for writer, reader in ((reference, cli), (cli, reference)):
        for operation, expected in (("record", "record 見本 'x' ? 42 2.0 true\n"), ("fail", "")):
            run([writer, "run"], project, dict(env, JOBS_TEST_OPERATION=operation))
            out = run([reader, "jobs", "start", "--once"], project, env)
            assert out.replace(" 2 true", " 2.0 true") == expected, out
        assert query("SELECT state,attempts,last_error FROM trb_jobs;") == "ready\t1\t失敗"
        query("UPDATE trb_jobs SET run_at='2020-01-01',payload_version=2;")
        run([reader, "jobs", "start", "--once"], project, env)
        state = query("SELECT state,last_error FROM trb_jobs;")
        assert state.startswith("failed\t") and "payload version" in state, state
        query("DELETE FROM trb_jobs;")
    print("Jobs shared with the reference passed", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--offline-only", action="store_true")
    args = parser.parse_args()
    cli = args.native.resolve()
    env = dict(os.environ, GOWORK="off", CGO_ENABLED="0")
    for key in ["DATABASE_URL", "JOBS_DATABASE_URL", "MYSQL_ROOT_PASSWORD", "MYSQL_PWD"]:
        env.pop(key, None)
    with tempfile.TemporaryDirectory(prefix="trb-mysql-jobs-") as directory:
        project = Path(directory) / "app"
        shutil.copytree(FIXTURE, project)
        binary = offline(cli, project, env)
        if args.offline_only:
            return
        with server(project, env, "jobs", ["--default-time-zone=+09:00"]) as (env, port, password, client, query):
            env["JOBS_DATABASE_URL"] = f"mysql://root:{password}@127.0.0.1:{port}/jobs?allowPublicKeyRetrieval=true"
            enqueue, once = operations(cli, project, binary, env, query)
            ownership(cli, project, env, query, client, enqueue, once)
            connections(cli, project, binary, env, port, query, enqueue, once)
            combinations(cli, Path(directory), env, query)
            if args.reference:
                interoperate(cli, args.reference.resolve(), project, env, query)
    print("MySQL jobs in generated Go passed")


if __name__ == "__main__":
    main()
