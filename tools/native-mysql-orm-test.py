"""Compile a portable model offline, then verify its Go output against a disposable MySQL."""
import argparse
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import tempfile
import time

FIXTURE = Path(__file__).resolve().parent / "fixtures/mysql-reports"
IMAGE = "mysql@sha256:32e5836cf9530d670b55a27114f647c7d6bca27efacb87b47f83b41e7362c378"
EXPECTED = "見本\ntrue\n1\nO'Brien ? 予定\n確定 ✓\n確定 ✓\ntrue\nConstraint\n0\n2\n0\n1\n2\n2\n"
DRAFTS = """save = a:-:1:none
nil = b:b@x:2:own
absent new = true
absent same = false
absent both = false
absent other = constraint: database insert failed
absent null = constraint: database insert failed
absent check = constraint: database insert failed
upsert new = d:-:4:none
upsert both = a:-:5:none
upsert equal = a:-:5:none
upsert other = constraint: database upsert failed
upsert taken = constraint: database upsert failed
upsert check = constraint: database upsert failed
upsert renamed = d2:-:4:rename
insert all = 3
insert failed = constraint: database bulk insert failed
upsert all = 3
later = 0 false late:-:1:none late:-:3:none
batch = constraint: database bulk insert failed
batch upsert = constraint: database bulk upsert failed
kept = 10
rows = a:-:5:none b:b@x:2:own c:-:3:none d2:-:4:rename e:-:1:none f:-:1:none g:-:1:own i:-:2:none late:-:3:none kept:-:1:none
"""
DESTROY = """levels = true
rows = 3221
restricted = constraint: dependent association restricts destroy
referenced = constraint: database bulk delete failed
rows = 3221
later = true
rows = 2112
cascade = false
tasks = 0
projects = 0
holds = 1
limited = 1
all = 1
rows = 3
rounded = invalid: database destroy requires an exact association key
rounded subquery = invalid: database destroy requires an exact association key
rounded delete = invalid: database bulk delete requires an exact association key
rounded delete subquery = invalid: database bulk delete requires an exact association key
rounded update = invalid: database bulk update requires an exact association key
rounded update subquery = invalid: database bulk update requires an exact association key
rounded existence = invalid: database bulk delete requires an exact association key
rounded join = invalid: database destroy requires an exact association key
unchanged = 2
changed = 2
offers = 2
"""
SEED = "TRUNCATE reports; INSERT INTO reports(title) VALUES ('見本');"


def run(cmd, root, env, failure=None, sql=None):
    result = subprocess.run(cmd, cwd=root, env=env, text=True, input=sql, capture_output=True, timeout=180)
    for key in ("MYSQL_ROOT_PASSWORD", "DATABASE_URL"):
        if env.get(key) and env[key] in result.stdout + result.stderr:
            raise AssertionError("database source leaked to process output")
    if failure is not None:
        assert result.returncode and failure in result.stderr, result.stderr
    elif result.returncode:
        raise AssertionError(f"{cmd[0]} exited {result.returncode}: {result.stderr[-1600:]} {result.stdout[-900:]}")
    return result.stdout


def offline(cli, project, env):
    config = project / "trbconfig.jsonc"
    lock = project / "db/schema.lock.json"
    original = lock.read_bytes()
    assert hashlib.sha256(original).hexdigest() == "cb56be3f4b972f6206a9134aba626a445be7cd855efe0cfe943cb1dd07d64993"
    run([cli, "check"], project, env)
    run([cli, "build"], project, env)
    module = project / "out"
    manifest = (module / "go.mod").read_text()
    package = FIXTURE.parents[2] / "vendor/type-rb/official/packages/trb/orm/trbpackage.json"
    driver = json.loads(package.read_text())["nativeDependenciesByOption"]["go"]["adapter"]["mysql"]
    assert "github.com/go-sql-driver/mysql " + driver["github.com/go-sql-driver/mysql"] in manifest
    assert "modernc.org" not in manifest
    sums = module / "go.sum"
    pins = sums.read_text()
    assert len(pins.splitlines()) == 4
    sums.write_text(pins.replace("h1:", "h1:changed", 1))
    run([cli, "build"], project, env, failure="checksum differs")
    sums.write_text(pins)
    run([cli, "build"], project, env)
    assert sums.read_text() == pins
    # Materialize just the generated module's verified dependencies before disconnecting Go.
    run(["go", "mod", "download"], module, env)
    env["GOPROXY"] = "off"
    binary = project / "program"
    run([cli, "build", "--compile", "--outfile", binary], project, env)
    assert run([binary], project, env) == "true\n"
    for field, value, failure in (("adapter", "sqlite", "expected MySQL schema lock"),
                                  ("formatVersion", 42, "unsupported schema lock formatVersion"),
                                  ("type", "Integer", "Integer")):
        schema = json.loads(original)
        if field == "type":
            schema["tables"]["reports"]["columns"]["title"]["type"] = value
        else:
            schema[field] = value
        lock.write_text(json.dumps(schema))
        run([cli, "check"], project, env, failure=failure)
    lock.unlink()
    run([cli, "check"], project, env, failure="readable MySQL schema lock")
    lock.write_bytes(original)
    settings = json.loads(config.read_text())
    literal = copy.deepcopy(settings)
    literal["packageOptions"]["trb/orm"]["database"] = "mysql://example.invalid/reports"
    config.write_text(json.dumps(literal))
    run([cli, "check"], project, env, failure="requires database.environment")
    native = dict(settings, mode="trb")
    del native["go"]
    config.write_text(json.dumps(native))
    run([cli, "build"], project, env, failure="requires mode: go")
    config.write_text(json.dumps(settings))
    print("Offline lock, generated module, checksums and diagnostics passed", flush=True)
    return binary


def interrupted(binary, project, env, query, disconnect):
    # A nontransactional counter records every insert attempt, including rolled back attempts.
    query(SEED + """
        CREATE TABLE attempts (n INT) ENGINE=MyISAM;
        DELIMITER //
        CREATE TRIGGER observe_attempt BEFORE INSERT ON reports FOR EACH ROW
        BEGIN
            INSERT INTO attempts VALUES (1);
            DO SLEEP(40);
        END//
        DELIMITER ;
    """)
    with subprocess.Popen([binary], cwd=project, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True) as process:
        try:
            session = ""
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                session = query("SELECT ID FROM information_schema.PROCESSLIST WHERE DB='reports' "
                                "AND ID != CONNECTION_ID() AND STATE='User sleep';")
                if session.isdigit():
                    break
                assert process.poll() is None
                time.sleep(0.15)
            else:
                raise AssertionError("did not observe the in-flight write")
            if disconnect:
                query("KILL CONNECTION " + session)
            else:
                process.send_signal(signal.SIGINT)
            out, err = process.communicate(timeout=15)
            assert env["MYSQL_ROOT_PASSWORD"] not in out + err
            if disconnect:
                assert process.returncode == 0 and out == "見本\ntrue\n1\ntrue\n"
            else:
                assert process.returncode != 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            # The server can continue a stored routine after the client has gone away.
            if session.isdigit() and query("SELECT ID FROM information_schema.PROCESSLIST WHERE "
                                           f"ID={session} AND DB='reports' AND STATE='User sleep';"):
                query("KILL CONNECTION " + session)
    query("DROP TRIGGER observe_attempt;")
    assert query("SELECT COUNT(*) FROM attempts;") == "1"
    assert query("SELECT title FROM reports;") == "見本"
    query("DROP TABLE attempts;")


def drafts(cli, project, env, query, client):
    """Conflicts change only the row that unique_by names, whatever a snapshot shows."""
    shutil.copytree(FIXTURE.parent / "mysql-drafts", project)
    query((project / "db/schema.sql").read_text())
    binary = project / "program"
    run([cli, "build", "--compile", "--outfile", binary], project, env)
    out = run([binary], project, env)
    assert out == DRAFTS, out
    # Competing writers of one key can deadlock. The ORM's own transaction starts again.
    def compete(*operations):
        writers = [subprocess.Popen([binary], cwd=project, env=dict(env, DRAFT_OPERATION=operation),
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                   for operation in operations]
        return [writer.communicate(timeout=120)[0] for writer in writers]

    results = compete(*(f"guard{index}" for index in range(4)))
    assert results == ["done\nguard = 1\n"] * 4, results
    assert query("SELECT COUNT(*) FROM entries WHERE code LIKE 'guard%';") == "4"
    assert query("SELECT COUNT(*), MAX(score) < 25 FROM entries WHERE code = 'shared';") == "1\t1"
    # An application's transaction is lost as a whole, even when it ignores the failure.
    results = compete("swallow", "reverse", "swallow", "reverse")
    assert "some\n" in results and set(results) <= {"some\n", "none\n"}, results
    assert query("SELECT COUNT(*), COUNT(DISTINCT score) FROM entries WHERE code IN ('left', 'right');") == "2\t1"
    # So is one that waited too long for a lock.
    query("SET GLOBAL innodb_lock_wait_timeout = 1;")
    holder = subprocess.Popen(client, env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        holder.stdin.write("BEGIN; SELECT id FROM entries WHERE code = 'b' FOR UPDATE;\n")
        holder.stdin.flush()
        assert holder.stdout.readline().strip().isdigit()
        assert compete("waiting") == ["waiting = other: database transaction failed to commit\n"]
    finally:
        holder.communicate("ROLLBACK;\n", timeout=30)
    assert query("SELECT COUNT(*) FROM entries WHERE code IN ('early', 'after') OR score = 9;") == "0"


def destroy(cli, project, env, query):
    """Dependent rules see current rows and start again after a deadlock."""
    shutil.copytree(FIXTURE.parent / "mysql-destroy", project)
    # DECIMAL is read as a Float, which can round two keys to the same value.
    lock = project / "db/schema.lock.json"
    original = lock.read_text()
    rounded = json.loads(original)
    rounded["tables"]["teams"]["columns"]["id"]["type"] = "Float"
    for table in ("members", "holds"):
        rounded["tables"][table]["columns"]["team_id"]["type"] = "Float"
    lock.write_text(json.dumps(rounded))
    run([cli, "check"], project, env, "MySQL Float column teams.id can round it")
    lock.write_text(original)
    query((project / "db/schema.sql").read_text())
    binary = project / "program"
    run([cli, "build", "--compile", "--outfile", binary], project, env)
    out = run([binary], project, env)
    assert out == DESTROY, out
    # Each session starts from the other partner of every pair.
    deadlocks = "SELECT COUNT FROM information_schema.INNODB_METRICS WHERE NAME = 'lock_deadlocks';"
    before = int(query(deadlocks))
    for _ in range(5):
        pairs = ", ".join(f"({row}, NULL), ({row + 1}, NULL)" for row in range(1, 200, 2))
        query(f"INSERT INTO partners VALUES {pairs};"
              "UPDATE partners SET other_id = IF(id % 2 = 1, id + 1, id - 1);")
        sessions = [subprocess.Popen([binary], cwd=project, env=dict(env, DESTROY_OPERATION=side),
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    for side in ("odd", "even")]
        results = [session.communicate(timeout=120)[0] for session in sessions]
        assert results == ["done\n"] * 2, results
        assert query("SELECT COUNT(*) FROM partners;") == "0"
        if int(query(deadlocks)) > before:
            break
    else:
        raise AssertionError("the sessions never met in a deadlock")


def joins(cli, project, env, query):
    """The SQLite join program selects the same rows from MySQL."""
    root = FIXTURE.parents[2]
    shutil.copytree(root / "fixtures/projects/sqlite-model-joins", project)
    location = importlib.util.spec_from_file_location("schema_test", root / "tools/native-orm-schema-test.py")
    shared = importlib.util.module_from_spec(location)
    location.loader.exec_module(shared)
    config = json.loads((project / "trbconfig.jsonc").read_text())
    config.update(mode="go", outDir="out", go={"module": "example.com/joins"})
    config["packageOptions"]["trb/orm"]["adapter"] = "mysql"
    (project / "trbconfig.jsonc").write_text(json.dumps(config))
    schema = json.loads((project / "schema.json").read_text())
    schema["adapter"] = "mysql"
    (project / "schema.json").write_text(json.dumps(schema))
    query(shared.JOIN_ROWS)
    binary = project / "program"
    run([cli, "build", "--compile", "--outfile", binary], project, env)
    out = run([binary], project, env)
    assert out == shared.JOIN_OUTPUT, out
    out = run([binary], project, dict(env, ORM_TEST_OPERATION="people"))
    assert out == shared.JOIN_PEOPLE, out


def integration(cli, project, binary, offline_env):
    password = secrets.token_hex(24)
    env = dict(offline_env, MYSQL_ROOT_PASSWORD=password, MYSQL_PWD=password)
    name = "trb-mysql-orm-" + secrets.token_hex(8)
    container = run(["docker", "run", "--rm", "-d", "--name", name,
                     "--label", "org.type-rb.fixture=" + name, "-p", "127.0.0.1::3306",
                     "--tmpfs", "/var/lib/mysql:rw,size=768m", "-e", "MYSQL_ROOT_PASSWORD",
                     "-e", "MYSQL_ROOT_HOST=%", "-e", "MYSQL_DATABASE=reports", IMAGE], project, env).strip()
    try:
        port = run(["docker", "port", container, "3306/tcp"], project, env).strip().removeprefix("127.0.0.1:")
        assert port.isdigit()
        client = ["docker", "exec", "-i", "-e", "MYSQL_PWD", container, "mysql",
                  "-uroot", "-h127.0.0.1", "--default-character-set=utf8mb4", "-N", "-B", "-n", "reports"]

        def query(sql):
            return run(client, project, env, sql=sql).strip()

        for _ in range(100):
            ready = subprocess.run(client, input="SELECT VERSION();", text=True, env=env,
                                   timeout=10, capture_output=True)
            if ready.returncode == 0:
                break
            time.sleep(1)
        assert ready.returncode == 0 and ready.stdout.startswith("8.4.13")
        query((project / "db/schema.sql").read_text())
        dsn = f"root:{password}@tcp(127.0.0.1:{port})/reports?parseTime=true"
        url = f"mysql://root:{password}@127.0.0.1:{port}/reports?allowPublicKeyRetrieval=true&timeout=3s"
        for source, command in [(dsn, [binary]), (url, [cli, "run"])]:
            env["DATABASE_URL"] = source
            query(SEED)
            out = run(command, project, env)
            assert out == EXPECTED, out
            assert query("SELECT id,title FROM reports ORDER BY id;") == "1\t見本\n2\t確定 ✓"
        assert "0 failure" in run([cli, "test"], project, env)
        drafts(cli, project.parent / "drafts", env, query, client)
        destroy(cli, project.parent / "destroy", env, query)
        joins(cli, project.parent / "joins", env, query)
        module = project / "out"
        shutil.copy(FIXTURE.parent / "mysql-session_test.go", module / "trb/application/session_test.go")
        run(["go", "test", "-mod=readonly", "-count=1", "./trb/application"], module, env)
        for bad in (url.replace("=true", "=maybe"), dsn + "&unknownOption=true", "mysql:///reports"):
            assert run([binary], project, dict(env, DATABASE_URL=bad)) == "true\n"
        assert query("SELECT COUNT(*) FROM reports;") == "2"
        run([cli, "build"], project, env)
        for path in (project / "out").rglob("*"):
            if path.is_file():
                assert password.encode() not in path.read_bytes()
        for disconnect in (True, False):
            interrupted(binary, project, env, query, disconnect)
        assert query("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE "
                     "DB='reports' AND ID != CONNECTION_ID();") == "0"
        print("MySQL 8.4.13 DSN, URL, CRUD, drafts, destroy, joins, rollback, disconnect and interrupted write passed")
    finally:
        owner = run(["docker", "inspect", "--format", '{{index .Config.Labels "org.type-rb.fixture"}}',
                     container], project, env).strip()
        assert owner == name
        run(["docker", "stop", "--time", "5", container], project, env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--offline-only", action="store_true")
    args = parser.parse_args()
    cli = args.native.resolve()
    env = dict(os.environ, GOWORK="off", CGO_ENABLED="0")
    for key in ["DATABASE_URL", "MYSQL_ROOT_PASSWORD", "MYSQL_PWD", "TRB_TEST_MYSQL_DATABASE"]:
        env.pop(key, None)
    with tempfile.TemporaryDirectory(prefix="trb-mysql-orm-") as directory:
        project = Path(directory) / "app"
        shutil.copytree(FIXTURE, project)
        binary = offline(cli, project, env)
        if not args.offline_only:
            integration(cli, project, binary, env)


if __name__ == "__main__":
    main()
