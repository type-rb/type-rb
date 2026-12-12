#!/usr/bin/env python3
"""Compare structured request logs and the original responses across Web outputs."""
import argparse
import datetime
import http.client
import json
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time


def write(root, name, source):
    path = root / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


MIDDLEWARE = '''import { Context, Next, Response } from trb/web
import trb/web/middleware/logger
import { LoggerOptions } from trb/web/middleware/logger

def call(context: Context, next_handler: Next): Response
    options := LoggerOptions.new(stderr: false, exclude_paths: ["/health"])
    return Logger.call(context, next_handler, options).with_header("x-observed", "yes")
end
'''
DISPATCH = '''import { Body, Headers, HttpMethod } from trb/http
import { Context, Next, Request, Response } from trb/web
import { dispatch } from trb/web/testing
import { Middleware, compose } from trb/web/middleware
import trb/web/middleware/logger
import { LoggerOptions } from trb/web/middleware/logger

class Accepted implements Middleware
    def call(context: Context, next_handler: Next): Response
        return next_handler.call(context).with_status(202)
    end
end

class ObservedHandler implements Next
    def call(_context: Context): Response
        puts("called")
        return Response.text("retained", 201)
    end
end

def request(method: HttpMethod, path: String): Request
    return Request.new(method: method, path: path, query_string: "unused=example", headers: Headers.new(), body: Body.empty())
end

def main()
    defaults := Logger.default_options()
    puts(defaults.stderr)
    puts(defaults.exclude_paths.size())
    ["/logged", "/health", "/missing", "/health/missing", "/failure"].each do |path|
        response := dispatch(request(HttpMethod.get(), path))
        puts(response.status)
    end
    puts(dispatch(request(HttpMethod.post(), "/logged")).status)
    handler := ObservedHandler.new()
    context := Context.new(request: request(HttpMethod.get(), "/direct\\"line\\n"), path_parameters: {})
    observed := Logger.middleware(LoggerOptions.new(stderr: true, exclude_paths: [])).call(context, handler)
    puts(observed.status)
    puts(observed.body.to_s())
    ordered := Context.new(request: request(HttpMethod.get(), "/café"), path_parameters: {})
    response := compose(ordered, handler, [Logger.middleware(), Accepted.new(), Logger.middleware()])
    puts(response.status)
end
'''


def checked(command, root):
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, (command, result.stdout, result.stderr)
    return result


def record(line):
    row = json.loads(line)
    assert set(row) == {"event", "method", "path", "level", "status", "duration_ms", "timestamp"}, row
    assert row["event"] == "http_request", row
    assert row["level"] == ("error" if row["status"] >= 500 else "info"), row
    assert type(row["duration_ms"]) in (int, float) and row["duration_ms"] >= 0, row
    stamp = datetime.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00"))
    assert stamp.utcoffset() == datetime.timedelta(0), row
    return row["method"], row["path"], row["status"]


def compile_project(root, compiler, mode, source):
    write(root, "main.trb", source)
    (root / "trbconfig.jsonc").write_text(json.dumps({
        "name": "request-log", "mode": mode, "sourceDir": "src", "outDir": "out",
        "go": {"module": "example.com/request-log"},
    }))
    checked([compiler, "check"], root)
    exe = root / "logger-example"
    checked([compiler, "build", "--compile", "--outfile", exe], root)
    return exe


def dispatch(root, compiler, mode):
    result = checked([compile_project(root, compiler, mode, DISPATCH)], root)
    ordinary = []
    logs = []
    for line in result.stdout.splitlines():
        if line.startswith("{"):
            logs.append(record(line))
        else:
            ordinary.append(line)
    assert ordinary == ["false", "0", "204", "204", "404", "404", "500", "405", "called", "201", "retained", "called", "202"], result
    assert logs == [("GET", "/logged", 204), ("GET", "/missing", 404),
                    ("GET", "/health/missing", 404), ("GET", "/failure", 500),
                    ("POST", "/logged", 405),
                    ("GET", "/café", 201), ("GET", "/café", 202)], logs
    assert [record(line) for line in result.stderr.splitlines()] == [
        ("GET", "/failure", 500), ("GET", '/direct"line\n', 201)], result


def check_private_import(root, compiler):
    write(root, "main.trb", "import trb/internal/web/logger\n\ndef main()\n return\nend\n")
    result = subprocess.run([compiler, "check"], cwd=root, capture_output=True, text=True, timeout=60)
    assert result.returncode != 0 and "TRBN4003" in result.stderr and "reserved" in result.stderr, result


def serve(root, compiler, mode):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    program = compile_project(root, compiler, mode, f'''import trb/web
def main()
    Web.serve(Web::ServerConfig.new(host: "127.0.0.1", port: {port}))
end
''')
    server = subprocess.Popen([program], cwd=root, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 15
        while True:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.connect()
                break
            except ConnectionRefusedError:
                conn.close()
                assert server.poll() is None and time.monotonic() < deadline
                time.sleep(.05)
        try:
            for path, expected in (("/health", 204), ("/logged?ignored=1", 204), ("/absent", 404)):
                conn.request("GET", path)
                response = conn.getresponse()
                assert response.status == expected and response.getheader("x-observed") == "yes"
                response.read()
        finally:
            conn.close()
    finally:
        server.send_signal(signal.SIGTERM)
        try:
            out, err = server.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
            server.communicate()
            raise
    assert server.returncode == 0, (server.returncode, out, err)
    logs = [record(line) for line in out.splitlines() if line.startswith("{")]
    assert logs == [("GET", "/logged", 204), ("GET", "/absent", 404)], (out, err)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--reference-only", action="store_true")
    args = parser.parse_args()
    if args.reference_only and args.reference is None:
        parser.error("--reference-only requires --reference")
    with tempfile.TemporaryDirectory(prefix="web request log ") as temporary:
        root = Path(temporary).resolve()
        for path in ("logged", "health"):
            write(root, "routes/" + path + ".trb", "import { Context, Response } from trb/web\n"
                  "def get(_context: Context): Response\n return Response.empty()\nend\n")
        write(root, "routes/_middleware.trb", MIDDLEWARE)
        write(root, "routes/failure.trb", '''import { Context, Next, Response } from trb/web
import trb/web/middleware/logger
import { LoggerOptions } from trb/web/middleware/logger

class FailingHandler implements Next
    def call(_context: Context): Response
        return Response.text("bad".to_i().to_s())
    end
end

def get(context: Context): Response
    return Logger.call(context, FailingHandler.new(), LoggerOptions.new(stderr: true, exclude_paths: []))
end
''')
        if args.reference:
            dispatch(root, args.reference.resolve(), "go")
            print("Reference request logger passed", flush=True)
        if not args.reference_only:
            for mode in ("trb", "go"):
                dispatch(root, args.binary.resolve(), mode)
                print(mode + " request logger passed", flush=True)
                serve(root, args.binary.resolve(), mode)
                print(mode + " HTTP server request logs passed", flush=True)
            check_private_import(root, args.binary.resolve())
