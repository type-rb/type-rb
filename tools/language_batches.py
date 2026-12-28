"""Local, resumable execution for the ordinary language case harness."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile
import time


RUNNER_YIELD_SECONDS = 0.5


def parse_args(parser):
    parser.add_argument("--batch-dir", type=Path, help="resume a complete local two-compiler run here")
    parser.add_argument("--batch-size", type=int, help="maximum cases per batch (default 200)")
    parser.add_argument("--merge-only", action="store_true", help="require all batches without running cases")
    parser.add_argument("--batch-runner", nargs=argparse.REMAINDER,
                        help="command prefix for each batch, given last")
    parser.add_argument("--batch-index", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--batch-stage", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if (args.batch_index is None) != (args.batch_stage is None):
        parser.error("incomplete batch worker arguments")
    if args.batch_dir:
        if (not args.native or not args.reference or not args.reference_ast or args.case
                or args.feature_table or args.check_feature_table or args.pages_data or args.check_pages_data
                or args.batch_size is not None and args.batch_size < 1 or args.batch_runner == []
                or sum((args.merge_only, args.batch_runner is not None, args.batch_index is not None)) > 1):
            parser.error("batches require both compilers, the reference AST and the complete registry")
        args.batch_size = args.batch_size or 200
    elif args.batch_size is not None or args.merge_only or args.batch_runner is not None or args.batch_index is not None:
        parser.error("batch options require --batch-dir")
    return args


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode()


def toolchain(native):
    # Fingerprint the selected Go toolchain as well as the launcher on PATH.
    go = json.loads(subprocess.check_output(
        ["go", "env", "-json", "GOROOT", "GOTOOLDIR", "GOVERSION", "GOARCH", "GOOS", "GOFLAGS",
         "CGO_ENABLED", "CC", "CXX", "GOEXPERIMENT"], timeout=30))
    cc = os.environ.get("TRBN_CC") or "/usr/bin/cc"
    qbe = Path(os.environ.get("TRBN_QBE") or native.parent / "qbe")
    tools = [Path(sys.executable), Path(shutil.which("go")), Path(go["GOROOT"]) / "bin/go",
             *(Path(go["GOTOOLDIR"]) / tool for tool in ("compile", "link", "asm", "cgo")),
             Path(cc), qbe]
    for family in ("crypto", "network", "compression", "oidc"):
        directory = Path(os.environ.get(f"TRBN_{family.upper()}_LIB_DIR") or qbe.parent / family)
        for pattern in ("*.a", "*.o"):
            tools.extend(sorted(directory.glob(pattern)))
    for name in (shlex.split(go["CC"])[0], "ld", "ld.lld"):
        if path := shutil.which(name):
            tools.append(Path(path))
    env = {key: value for key, value in sorted(os.environ.items())
           if key.startswith(("GO", "CGO_", "TRBN_", "LC_", "DYLD_", "LD_"))
           or key in ("PATH", "CC", "CXX", "SDKROOT", "MACOSX_DEPLOYMENT_TARGET",
                      "DEVELOPER_DIR", "LANG", "TZ", "CPATH", "LIBRARY_PATH")}
    # A wrapper may supply the location of the content-addressed build cache.
    env.pop("GOCACHE", None)
    # Do not write host paths, environment variables or tool output into the checkpoint.
    return sha(encode([sys.version, env, go, subprocess.check_output([cc, "--version"], timeout=30).hex(),
                       [(str(path), sha(path.read_bytes()) if path.is_file() else None) for path in tools]]))


def identity(args, registry, native, reference):
    ast = args.reference_ast
    return {
        "native": sha(native.read_bytes()), "reference": sha(reference.read_bytes()),
        "revision": sha((registry.parent.parent / "TYPE_RB_REVISION").read_bytes()),
        "registry": sha(registry.read_bytes()),  # Includes project mode and every attached file.
        "ast": sha(encode([ast.name, sha(ast.read_bytes()),
                           [(path.name, sha(path.read_bytes())) for path in sorted(ast.parent.glob("*.go"))
                            if not path.name.endswith("_test.go")]])),
        "harness": [sha(path.read_bytes()) for path in (registry.with_name("native-language-coverage.py"),
                                                       Path(__file__))],
        "host": [platform.system(), platform.release(), platform.version(), platform.machine()],
        "toolchain": toolchain(native),
        "options": [args.jobs, args.batch_size, args.observe, args.require_parity],
    }


def atomic_write(path, data):
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".writing-", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            stream.write(encode(data))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def retryable(observation):
    return "launchError" in observation or "error" in observation or any(
        result and result.get("timedOut") for role in ("native", "reference")
        for result in observation.get(role, {}).values())


def load_part(path, key, cases):
    part = json.loads(path.read_bytes())
    # The sequence, not just a count or a set, must match the validated registry.
    if (not isinstance(part, dict) or part.get("key") != key
            or not isinstance(part.get("rows"), list)
            or part.get("sha256") != sha(encode(part["rows"]))
            or [row.get("id") for row in part["rows"] if isinstance(row, dict)] != [case["id"] for case in cases]
            or len(part["rows"]) != len(cases)):
        raise ValueError(f"invalid, missing or duplicate observations in {path.name}")
    observations = {}
    for row in part["rows"]:
        result = row.get("observations")
        if not isinstance(result, dict) or set(result) not in ({"error"}, {"launchError"}, {"native", "reference"}):
            raise ValueError(f"incomplete observations for {row['id']}")
        for role in ("native", "reference"):
            if role not in result:
                continue
            paths = result[role]
            if (not isinstance(paths, dict) or set(paths) != {"check", "build", "execute", "repl"}
                    or any(not isinstance(value, dict) or type(value.get("code")) is not int
                           or not all(isinstance(value.get(stream), str) for stream in ("stdout", "stderr"))
                           for name, value in paths.items() if name != "execute" or value is not None)
                    or (paths["execute"] is None) != (paths["build"]["code"] != 0)):
                raise ValueError(f"incomplete paths for {row['id']}")
        observations[row["id"]] = result
    return observations


def pending(cases, observations):
    return [case for case in cases if case["id"] not in observations or retryable(observations[case["id"]])]


def record_failures(directory, results):
    # Keep first failures separately from the replaceable observations. This
    # compact log survives a successful retry and is never read as a result.
    failures = {}
    for case, result in results:
        if "error" in result or "launchError" in result:
            failures[case["id"]] = result
            continue
        for role, paths in result.items():
            timed_out = {name: value for name, value in paths.items() if value and value.get("timedOut")}
            if timed_out:
                failures.setdefault(case["id"], {})[role] = timed_out
    if failures:
        log = directory / "first-failures.json"
        if log.exists():
            failures.update(json.loads(log.read_bytes()))
        atomic_write(log, failures)


def wrapped_batch(args, index, path, key, group):
    # A worker can finish before its wrapper does. Publish only after both
    # succeeded, including any checks the runner performs on exit.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".writing-", delete=False) as stream:
        stage = Path(stream.name)
    try:
        command = sys.argv[:sys.argv.index("--batch-runner")]
        subprocess.run([*args.batch_runner, sys.executable, *command,
                        "--batch-stage", stage.name, "--batch-index", str(index)],
                       stdout=sys.stderr, check=True)
        load_part(stage, key, group)
        stage.replace(path)
    finally:
        stage.unlink(missing_ok=True)


def run(args, registry, cases, native, reference, report, run_cases, finish_report):
    directory = args.batch_dir
    parts = [(directory / f"batch-{i // args.batch_size}.json", cases[i:i + args.batch_size])
             for i in range(0, len(cases), args.batch_size)]
    manifest = directory / "inputs.json"
    if directory.is_symlink():
        raise ValueError("batch directory cannot be a symlink")
    if args.batch_index is None and not args.merge_only:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Only one coordinator may schedule work or clean up this private directory.
    fd = os.open(directory, os.O_RDONLY)
    try:
        if args.batch_index is None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        allowed = {manifest, directory / "first-failures.json", *(path for path, _ in parts)}
        for path in directory.iterdir():
            if path.is_symlink() or not path.is_file() or (path not in allowed and not path.name.startswith(".writing-")):
                raise ValueError("unexpected file in batch directory")
        inputs = identity(args, registry, native, reference)
        if (inputs["registry"], inputs["native"], inputs["reference"]) != (
                report["registrySha256"], report["nativeSha256"], report["referenceSha256"]):
            raise ValueError("inputs changed during setup")
        if not manifest.exists():
            if args.merge_only or args.batch_index is not None or any(directory.iterdir()):
                raise ValueError("missing batch inputs; start in a fresh directory")
            atomic_write(manifest, inputs)
        if json.loads(manifest.read_bytes()) != inputs:
            raise ValueError("batch inputs changed; use a fresh directory")
        key = sha(encode(inputs))

        def verify_inputs():
            if identity(args, registry, native, reference) != inputs:
                raise ValueError("batch inputs changed during execution")

        def collect_part(path, group, destination):
            previous = load_part(path, key, group) if path.exists() else {}
            results = run_cases(pending(group, previous), native, reference, args.jobs, resumable=True)
            record_failures(directory, results)
            verify_inputs()
            previous.update((case["id"], observations) for case, observations in results)
            rows = [{"id": case["id"], "observations": previous[case["id"]]} for case in group]
            atomic_write(destination, {"key": key, "rows": rows, "sha256": sha(encode(rows))})

        if args.batch_index is not None:
            if not 0 <= args.batch_index < len(parts):
                raise ValueError("unknown batch")
            if Path(args.batch_stage).name != args.batch_stage or not args.batch_stage.startswith(".writing-"):
                raise ValueError("invalid batch staging name")
            collect_part(*parts[args.batch_index], directory / args.batch_stage)
            return 0

        if not args.merge_only:
            ran = False
            for index, (path, group) in enumerate(parts):
                if path.exists() and not pending(group, load_part(path, key, group)):
                    continue
                if args.batch_runner:
                    if ran:
                        # Give already waiting processes time to acquire the
                        # runner's lock. POSIX lock wakeups need not be FIFO.
                        time.sleep(RUNNER_YIELD_SECONDS)
                    wrapped_batch(args, index, path, key, group)
                    ran = True
                else:
                    collect_part(path, group, path)

        # Always read back every published batch, even the ones just produced.
        results = []
        for path, group in parts:
            observations = load_part(path, key, group)
            results.extend((case, observations[case["id"]]) for case in group)
        verify_inputs()
        status = finish_report(report, results, args)
        log = directory / "first-failures.json"
        if log.exists():
            affected = sorted(json.loads(log.read_bytes()))
            print(f"Earlier language case failures ({', '.join(affected)}): {log.resolve()}", file=sys.stderr)
        if status == 0:
            for path, _ in parts:
                path.unlink()
            manifest.unlink()
            for staged in directory.glob(".writing-*"):
                staged.unlink()
            if not any(directory.iterdir()):
                directory.rmdir()
        return status
    finally:
        os.close(fd)
