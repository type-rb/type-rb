from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import publish


def snapshot(at, number):
    return {"at": at, "runUrl": f"https://github.com/type-rb/type-rb/actions/runs/{number}"}


class PublicationTests(unittest.TestCase):
    def test_current_result_and_history_survive_with_only_older_distinct_runs_added(self):
        old, current, later = snapshot("2026-01-01", 1), snapshot("2026-02-01", 2), snapshot("2026-03-01", 3)
        data = {"latest": current, "history": [current], "attempt": None}
        result = publish.retain_history(data, {"latest": later, "history": [old, current, later]})
        self.assertEqual(result["history"], [old, current])
        self.assertEqual(result["latest"], current)

    def test_retained_history_has_the_same_limit_as_the_daily_state(self):
        old = [snapshot(f"2026-01-{day:02}", day) for day in range(1, 31)]
        current = [snapshot(f"2026-03-{day:02}", 40 + day) for day in range(1, 32)]
        result = publish.retain_history({"latest": current[-1], "history": current},
                                        {"latest": old[-1], "history": old})
        self.assertEqual(result["history"], old[1:] + current)

    def test_artifact_with_only_new_failure_keeps_old_snapshot_and_new_attempt(self):
        old = snapshot("2026-01-01", 1)
        failure = {"at": "2026-03-01", "status": "infrastructure-failure"}
        result = publish.retain_history({"latest": None, "history": [], "attempt": failure},
                                        {"latest": old, "history": [old], "attempt": {"at": "2026-01-01"}})
        self.assertEqual(result["latest"], old)
        self.assertEqual(result["attempt"], failure)

    def test_failure_without_recoverable_result_does_not_replace_the_live_site(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(publish.state, "restore", side_effect=OSError("unavailable")), \
                patch.object(publish, "published", return_value=publish.state.empty()):
            path = Path(directory) / "weekly.json"
            with self.assertRaisesRegex(OSError, "unavailable"):
                publish.restore_tier("weekly", path)
            self.assertFalse(path.exists())

    def test_trigger_belongs_to_the_canonical_measurement(self):
        run = {"id": 8, "head_sha": "a" * 40, "conclusion": "failure", "event": "workflow_dispatch",
               "head_repository": {"full_name": "type-rb/type-rb"}}
        with patch.object(publish.state, "gh", return_value={"workflow_runs": [run]}):
            result = publish.latest_attempt("weekly", "type-rb/type-rb")
            self.assertEqual(result["TRIGGER_HEAD_SHA"], run["head_sha"])
            run["event"] = "pull_request"
            with self.assertRaises(ValueError):
                publish.latest_attempt("weekly", "type-rb/type-rb")

    def test_short_artifact_cannot_replace_unavailable_public_history(self):
        revision = "a" * 40
        roles = {role: {"revision": revision} for role in ("native", "previous", "baseline", "typerb-go")}
        latest = {**snapshot("2026-02-01", 2), "revision": revision, "roles": roles,
                  "rows": [{"case": "example", "role": role, "status": "timeout"} for role in roles]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "daily.json"
            publish.state.write(path, {**publish.state.empty(), "latest": latest, "history": [latest]})
            with patch.object(publish.state, "restore"), patch.object(publish, "published", side_effect=OSError("unavailable")):
                with self.assertRaisesRegex(OSError, "unavailable"):
                    publish.restore_tier("daily", path)
