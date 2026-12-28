#!/usr/bin/env python3
"""Check, test and run one typed Web, ORM and jobs application in Go mode."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import sqlite3
from contextlib import closing
import subprocess
import tempfile

FIXTURE = Path(__file__).resolve().parent / "fixtures/go-application"


def run(command, root, environment):
    result = subprocess.run(list(map(str, command)), cwd=root, env=environment,
                            capture_output=True, text=True, timeout=240)
    assert result.returncode == 0, (command, result.returncode, result.stdout, result.stderr)
    return result.stdout


def exercise(compiler, root):
    shutil.copytree(FIXTURE, root)
    data, queue = root / "library.sqlite", root / "queue.sqlite"
    environment = dict(os.environ, DATABASE_URL=str(data), QUEUE_URL=str(queue),
                       CGO_ENABLED="0", GOWORK="off")
    with closing(sqlite3.connect(data)) as database:
        database.executescript((FIXTURE / "schema.sql").read_text())
    run([compiler, "check"], root, environment)
    tested = root / "tested.sqlite"
    events = [json.loads(line) for line in
              run([compiler, "test", "--reporter", "json"], root,
                  dict(environment, QUEUE_URL=str(tested))).splitlines()]
    assert events[-1] == {"type": "test_summary", "total": 5, "failed": 0}, events
    with closing(sqlite3.connect(tested)) as database:
        assert database.execute("SELECT state FROM trb_jobs").fetchall() == [("ready",)] * 2

    binary = root / "application"
    run([compiler, "build", "--compile", "--outfile", binary], root, environment)
    text = b"Maps"
    digests = [hashlib.new(name, text).hexdigest() for name in ("sha256", "md5", "sha1", "sha512")]
    assert run([binary], root, environment).splitlines() == [
        *digests, "true", "false", hmac.new(b"library", b"ada", "sha512").hexdigest(), "true",
        "Birds:3,Maps:2,Tides:4=9/2"]

    # The newtype argument survives the queue and reaches the handler.
    run([compiler, "jobs", "start", "--once"], root, environment)
    with closing(sqlite3.connect(data)) as database:
        rows = database.execute("SELECT id, receipt FROM loans ORDER BY id").fetchall()
    assert rows == [(1, digests[0]), (2, ""), (3, "")], rows
    with closing(sqlite3.connect(queue)) as database:
        assert database.execute("SELECT COUNT(*) FROM trb_jobs").fetchone() == (0,)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, nargs="?")
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    if not (args.binary or args.reference):
        parser.error("select a compiler")
    with tempfile.TemporaryDirectory(prefix="native-go-application-") as directory:
        for name, compiler in (("native", args.binary), ("reference", args.reference)):
            if compiler:
                exercise(compiler.resolve(), Path(directory).resolve() / name)
    print("Go application: requests, digests, models and jobs passed")


if __name__ == "__main__":
    main()
