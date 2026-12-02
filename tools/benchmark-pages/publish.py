"""Compose the three public reports from their verified main-branch measurement artifacts."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/daily-performance"))
import state

SITE = "https://type-rb.github.io"
RUN_URL = re.compile(r"https://github\.com/type-rb/type-rb(?:-native)?/actions/runs/[0-9]+")
LIMIT = 8_000_000


def checked(data, tier):
    state.validate(data)
    for snapshot in [data["latest"], *data["history"]]:
        if snapshot is None:
            continue
        if snapshot.get("profile") != (None if tier == "daily" else "weekly"):
            raise ValueError(f"Unexpected {tier} measurement profile")
        if not RUN_URL.fullmatch(snapshot["runUrl"]):
            raise ValueError("Unrecognized measurement producer")
    return data


def published(tier):
    for prefix in ("", "/type-rb-native"):
        url = f"{SITE}{prefix}/benchmarks/{tier}-state.json"
        try:
            with urllib.request.urlopen(url, timeout=25) as response:
                raw = response.read(LIMIT + 1)
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            error.close()
            continue
        if len(raw) > LIMIT:
            raise ValueError("Published performance state exceeds its limit")
        data = checked(json.loads(raw), tier)
        if data.get("latest"):
            return data
    return state.empty()


def retain_history(current, previous):
    if not previous["latest"]:
        return current
    if not current["latest"]:
        result = dict(previous)
        attempt = current["attempt"]
        if attempt and (not result["attempt"] or attempt["at"] >= result["attempt"]["at"]):
            result["attempt"] = attempt
        return result
    history = current["history"] or [current["latest"]]
    seen = {entry["runUrl"] for entry in history}
    older = [entry for entry in previous["history"] if entry["at"] < history[0]["at"] and entry["runUrl"] not in seen]
    return {**current, "history": (older + history)[-60:]}


def restore_tier(tier, path):
    artifact_failure = None
    try:
        state.restore(path, workflow=f"{tier}-performance.yml", artifact_name=f"{tier}-performance-state",
                      validator=lambda value: checked(value, tier))
        current = checked(state.read(path), tier)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        artifact_failure = error
        current = state.empty()
    if not current["latest"] or len(current["history"]) < 60:
        try:
            current = retain_history(current, published(tier))
        except (OSError, ValueError, KeyError, TypeError):
            if not current["latest"]:
                raise
            current["publicationWarning"] = "Earlier published history could not be retrieved."
    if artifact_failure:
        if not current["latest"]:
            raise artifact_failure
        current["publicationWarning"] = "Artifact retrieval failed. Showing the last published measurement."
    state.write(path, checked(current, tier))


def latest_attempt(tier, repository):
    # A push or several completed measurements can share one pending Pages run.
    # Resolve the newest outcome for each report, including runs with no artifact.
    workflow = f"{tier}-performance.yml"
    rows = state.gh(f"repos/{repository}/actions/workflows/{workflow}/runs?branch=main&status=completed&per_page=1")["workflow_runs"]
    if not rows:
        return {}
    run, = rows
    if run["head_repository"]["full_name"] != repository or run["event"] not in ("workflow_dispatch", "schedule"):
        raise ValueError(f"Unexpected producer for {workflow}")
    return {"TRIGGER_RUN_ID": str(run["id"]), "TRIGGER_HEAD_SHA": run["head_sha"], "TRIGGER_CONCLUSION": run["conclusion"]}


def publish(directory):
    repository = os.environ["GITHUB_REPOSITORY"]
    if repository != "type-rb/type-rb":
        raise ValueError("Unexpected canonical publication repository")
    with tempfile.TemporaryDirectory() as tmp:
        for tier in ("daily", "weekly", "representative"):
            path = Path(tmp) / f"{tier}.json"
            output = directory / f"{tier}-state.json"
            command = [sys.executable, ROOT / "tools/daily-performance/state.py"]
            options = ["--tier", tier]
            if tier == "representative":
                command = [sys.executable, ROOT / "tools/representative-performance/publication.py"]
                options = []
                output = directory / "application/representative-state.json"
                subprocess.run([*command, "restore", "--state", path], check=True)
            else:
                restore_tier(tier, path)
            env = {**os.environ, **latest_attempt(tier, repository)}
            subprocess.run([*command, "site", *options, "--state", path, "--output", output], env=env, check=True)


if __name__ == "__main__":
    publish(Path(sys.argv[1]))
