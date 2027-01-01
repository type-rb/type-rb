"""Check exported bytes, catalog counts and block widths against the recovery decoder bounds."""

from pathlib import Path
import json
import re
import sys


def decoder_limit(decoder: Path, name: str) -> int:
    matches = re.findall(
        rf"^{re.escape(name)} := ([0-9]+)$",
        decoder.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if len(matches) != 1 or int(matches[0]) <= 0:
        raise ValueError(f"expected one positive decoder limit for {name}")
    return int(matches[0])


def compiler_input_limit(decoder: Path) -> int:
    return decoder_limit(decoder, "COMPILER_RECOVERY_MAX_INPUT_BYTES")


def check_size(snapshot: Path, decoder: Path) -> tuple[int, int]:
    limit = compiler_input_limit(decoder)
    size = snapshot.stat().st_size
    if size == 0 or size > limit:
        raise ValueError(f"compiler recovery snapshot has {size} bytes; expected 1..{limit}")
    return size, limit


def check_counts(snapshot: dict, decoder: Path) -> dict[str, tuple[int, int]]:
    if not isinstance(snapshot, dict) or snapshot.get("format") != "type-rb-bootstrap-snapshot" or snapshot.get("version") != 4:
        raise ValueError("expected a version 4 compiler recovery snapshot")
    result = {}
    for field, constant in (
        ("sources", "COMPILER_RECOVERY_MAX_SOURCES"),
        ("types", "MANAGED_RECOVERY_SNAPSHOT_MAX_TYPES"),
        ("functions", "COMPILER_RECOVERY_MAX_FUNCTIONS"),
    ):
        values = snapshot.get(field)
        if not isinstance(values, list):
            raise ValueError(f"compiler recovery snapshot {field} must be an array")
        limit = decoder_limit(decoder, constant)
        count = len(values)
        if count > limit:
            raise ValueError(f"compiler recovery snapshot has {count} {field}; limit is {limit}")
        result[field] = (count, limit)
    return result


def read_catalog(source, decoder: Path) -> dict:
    parameter_limit = decoder_limit(decoder, "MANAGED_RECOVERY_MAX_PARAMETERS")
    argument_limit = decoder_limit(decoder, "MANAGED_RECOVERY_MAX_ARGUMENTS")

    def block_error(block):
        edge = block["terminator"]
        fields = [("parameters", block.get("parameters"), parameter_limit)]
        if edge:
            keys = ("arguments",) if edge["op"] == "jump" else ("trueArguments", "falseArguments")
            for key in keys:
                fields.append((key, edge.get(key), argument_limit))
        for field, values, limit in fields:
            if not isinstance(values, list):
                return f"block {block['id']} {field} must be an array"
            if len(values) > limit:
                return f"block {block['id']} {field} has {len(values)} entries, limit is {limit}"
        return None

    # JSON objects arrive bottom-up. Keep terminators until their block and
    # only oversized block diagnostics until the enclosing function is named.
    # Array construction instructions have a separate, larger argument limit.
    def summarize(obj):
        if obj.get("op") in ("jump", "branch"):
            return obj
        if "terminator" in obj:
            return block_error(obj)
        if "blocks" in obj:
            for problem in obj["blocks"]:
                if problem:
                    raise ValueError(f"function {obj['name']}, {problem}")
        if "format" in obj:
            return obj
        return None

    return json.load(source, object_hook=summarize)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: bootstrap_snapshot_size.py SNAPSHOT", file=sys.stderr)
        return 2
    decoder = Path(__file__).resolve().parent.parent / "recovery/src/managed/snapshot.trb"
    try:
        size, limit = check_size(Path(sys.argv[1]), decoder)
        with Path(sys.argv[1]).open(encoding="utf-8") as source:
            counts = check_counts(read_catalog(source, decoder), decoder)
    except (OSError, ValueError) as error:
        print(f"bootstrap snapshot: {error}", file=sys.stderr)
        return 1
    print(f"bootstrap snapshot: {size} bytes / {limit} byte input limit")
    print("bootstrap snapshot catalogs: " + ", ".join(
        f"{count}/{bound} {name}" for name, (count, bound) in counts.items()
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
