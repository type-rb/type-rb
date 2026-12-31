"""Run the same regression groups that the PR planner recognizes."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


TOOLS = Path(__file__).resolve().parent
GROUPS = json.loads((TOOLS / "ci-cli-regressions.json").read_text())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def scripts(group):
    names = GROUPS[group]
    if not names or any(not re.fullmatch(r"native-[a-z0-9-]+-test\.py", name) for name in names):
        raise ValueError(f"invalid CLI regression group: {group}")
    return [TOOLS / name for name in names]


def run_group(group, binary, receipts=None):
    binary = binary.resolve()
    if receipts is not None:
        receipts.mkdir(parents=True, exist_ok=True)
        output = receipts / (group + ".json")
        output.unlink(missing_ok=True)
        result = {"compiler": digest(binary), "passed": {}}
    flags = ["--native"] if group in ("sqlite", "mysql") else []
    for script in scripts(group):
        identity = digest(script)
        subprocess.run([sys.executable, str(script), *flags, str(binary)], check=True)
        if receipts is not None:
            result["passed"][script.name] = identity
    if receipts is not None:
        output.write_text(json.dumps(result))


def verify(binary, receipts):
    compiler = digest(binary)
    for group in GROUPS:
        observed = json.loads((receipts / (group + ".json")).read_text())
        expected = {path.name: digest(path) for path in scripts(group)}
        if observed != {"compiler": compiler, "passed": expected}:
            raise ValueError(f"incomplete or stale CLI regressions: {group}")
        print(f"{group}: {len(GROUPS[group])} passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", choices=[*GROUPS, "verify"])
    parser.add_argument("binary", type=Path)
    parser.add_argument("receipts", type=Path)
    args = parser.parse_args()
    if args.group == "verify":
        verify(args.binary, args.receipts)
    else:
        run_group(args.group, args.binary, args.receipts)
