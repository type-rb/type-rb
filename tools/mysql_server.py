"""Run a disposable MySQL server for the integration tests."""
from contextlib import contextmanager
import secrets
import subprocess
import time

IMAGE = "mysql@sha256:32e5836cf9530d670b55a27114f647c7d6bca27efacb87b47f83b41e7362c378"


def run(cmd, root, env, failure=None, sql=None):
    result = subprocess.run(cmd, cwd=root, env=env, text=True, input=sql, capture_output=True, timeout=180)
    for key in ("MYSQL_ROOT_PASSWORD", "DATABASE_URL", "JOBS_DATABASE_URL"):
        if env.get(key) and env[key] in result.stdout + result.stderr:
            raise AssertionError("database source leaked to process output")
    if failure is not None:
        assert result.returncode and failure in result.stderr, result.stderr
    elif result.returncode:
        raise AssertionError(f"{cmd[0]} exited {result.returncode}: {result.stderr[-1600:]} {result.stdout[-900:]}")
    return result.stdout


@contextmanager
def server(root, offline_env, database, options=()):
    """Yield the environment, port, password, client command and query function."""
    password = secrets.token_hex(24)
    env = dict(offline_env, MYSQL_ROOT_PASSWORD=password, MYSQL_PWD=password)
    name = "trb-mysql-" + database + "-" + secrets.token_hex(8)
    container = run(["docker", "run", "--rm", "-d", "--name", name,
                     "--label", "org.type-rb.fixture=" + name, "-p", "127.0.0.1::3306",
                     "--tmpfs", "/var/lib/mysql:rw,size=768m", "-e", "MYSQL_ROOT_PASSWORD",
                     "-e", "MYSQL_ROOT_HOST=%", "-e", "MYSQL_DATABASE=" + database, IMAGE, *options], root, env).strip()
    try:
        port = run(["docker", "port", container, "3306/tcp"], root, env).strip().removeprefix("127.0.0.1:")
        assert port.isdigit()
        client = ["docker", "exec", "-i", "-e", "MYSQL_PWD", container, "mysql",
                  "-uroot", "-h127.0.0.1", "--default-character-set=utf8mb4", "-N", "-B", "-n", database]

        def query(sql):
            return run(client, root, env, sql=sql).strip()

        for _ in range(100):
            ready = subprocess.run(client, input="SELECT VERSION();", text=True, env=env,
                                   timeout=10, capture_output=True)
            if ready.returncode == 0:
                break
            time.sleep(1)
        assert ready.returncode == 0 and ready.stdout.startswith("8.4.13")
        yield env, port, password, client, query
    finally:
        owner = run(["docker", "inspect", "--format", '{{index .Config.Labels "org.type-rb.fixture"}}',
                     container], root, env).strip()
        assert owner == name
        run(["docker", "stop", "--time", "5", container], root, env)
