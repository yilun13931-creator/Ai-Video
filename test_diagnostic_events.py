"""Run offline with python -m unittest test_diagnostic_events."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import diagnostic_events as api


def example(**changes):
    row = {"event": "diagnostic", "v": 1, "ts": "2026-12-23T12:30:00.654321+08:00",
           "mode": None, "error_class": "ADB-004", "elapsed_ms": 1200,
           "details": {"version": "1.5.34", "stage": "initial_home", "outcome": "failure"}}
    row.update(changes)
    return row


class Clean(unittest.TestCase):
    def test_utc_and_no_mutation(self):
        row = example()
        before = deepcopy(row)
        result = api.clean_diagnostic(row)
        self.assertEqual(result, example(ts="2026-12-23T04:30:00.654321+00:00"))
        self.assertEqual(api.clean_diagnostic(result), result)
        result["details"].clear()
        self.assertEqual(row, before)

    def test_allowlist(self):
        for stage in ("initial_home", "initial_desktop", "initial_open", "initial_package",
                      "initial_verify", "initial_probe", "stop_adb", "import", "sync_verify"):
            for outcome in ("failure", "warning", "skipped", "retry", "recovered"):
                row = example(ts="2026-12-23T00:00:00Z", elapsed_ms=0)
                row["details"].update(stage=stage, outcome=outcome)
                self.assertIsNotNone(api.clean_diagnostic(row))
        self.assertIsNotNone(api.clean_diagnostic(example(elapsed_ms=10**12, error_class="SYS-001")))

    def test_missing_extra_invalid_or_personal_fields(self):
        for value in (None, False, [], 1, "bad", {}, example(install_id="id"), example(product_ref="abcd")):
            self.assertIsNone(api.clean_diagnostic(value))
        for name in example():
            row = example()
            del row[name]
            self.assertIsNone(api.clean_diagnostic(row))
        for name, bad in (("event", "error"), ("mode", 8), ("details", []), ("v", True), ("v", 1.0),
                          ("error_class", []), ("error_class", "internal"), ("error_class", "ADB-999"),
                          ("elapsed_ms", False), ("elapsed_ms", -1), ("elapsed_ms", 0.0),
                          ("elapsed_ms", 10**12 + 1)):
            self.assertIsNone(api.clean_diagnostic(example(**{name: bad})))
        for name, bad in (("stage", "not_registered"), ("stage", {}), ("version", "1.2.3\n"),
                          ("version", "1.2.3-private"), ("version", "1.2.000001"),
                          ("outcome", "success"), ("outcome", []), ("account", "private")):
            row = example()
            row["details"][name] = bad
            self.assertIsNone(api.clean_diagnostic(row))

    def test_dates(self):
        for stamp in ("2026-02-30T01:00:00Z", "2026-01-01T01:00:00", "2026-01-01T01:00:00+00:60",
                      "2026-01-01T01:00:00Z\nprivate", "0001-01-01T00:00:00+01:00", None):
            self.assertIsNone(api.clean_diagnostic(example(ts=stamp)))


class Report(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.today = datetime.now(timezone.utc).date()

    def write(self, *values, offset=0):
        name = "logs-" + (self.today - timedelta(days=offset)).isoformat() + ".jsonl"
        target = self.folder / name
        target.write_bytes(b"".join((v if type(v) is bytes else json.dumps(v).encode()) + b"\n"
                                    for v in values))
        return target

    def test_days_and_empty(self):
        for days in (0, 31, 1.0, True, "7", None):
            with self.assertRaises(ValueError):
                api.diagnostic_summary(self.folder, days)
        self.assertEqual(api.diagnostic_summary(self.folder),
                         {"days": 7, "groups": [], "partial": False, "total": 0})
        for offset in (-1, 0, 6, 7, 29, 30):
            self.write(example(), offset=offset)
        self.assertEqual(api.diagnostic_summary(self.folder)["total"], 2)
        self.assertEqual(api.diagnostic_summary(self.folder, 1)["total"], 1)
        self.assertEqual(api.diagnostic_summary(self.folder, 30)["total"], 4)

    def test_counts_not_people(self):
        other = example()
        other["details"]["outcome"] = "recovered"
        path = self.write(example(install_id="private-user-a"), other,
                          example(elapsed_ms=300, install_id="private-user-b"),
                          {"event": "subtitle_done", "details": {"text": "private"}})
        before = path.read_bytes()
        result = api.diagnostic_summary(self.folder)
        self.assertFalse(result["partial"])
        self.assertEqual(result["total"], 3)
        self.assertEqual(len(result["groups"]), 2)
        self.assertEqual(result["groups"][0],
                         {"version": "1.5.34", "stage": "initial_home", "error_class": "ADB-004",
                          "outcome": "failure", "count": 2, "avg_elapsed_ms": 750})
        self.assertNotRegex(str(result), r"private|install_id|2026|user|summary|\.jsonl")
        self.assertEqual(path.read_bytes(), before)

    def test_bad_rows_never_return_raw_data(self):
        self.write(b"\xff", b'{"event":"diagnostic","event":"duplicate"}',
                   b"x" * (api._MAX_LINE + 1), example(), example(error_class="private"),
                   example(phone="private"), example(product_ref="private"), b'{"unfinished":')
        result = api.diagnostic_summary(self.folder)
        self.assertTrue(result["partial"])
        self.assertEqual(result["total"], 1)
        self.assertNotIn("private", str(result))

    def test_hardlinks_and_nonfiles_excluded(self):
        path = self.write(example())
        (self.folder / "other").hardlink_to(path)
        target = self.write(example(), offset=1)
        target.unlink()
        target.mkdir()
        result = api.diagnostic_summary(self.folder)
        self.assertTrue(result["partial"])
        self.assertEqual(result["total"], 0)

    def test_rejected_directory(self):
        path = self.write(example())
        self.assertTrue(api.diagnostic_summary(path)["partial"])
        with patch.object(api, "_linked", return_value=True):
            self.assertEqual(api.diagnostic_summary(self.folder)["total"], 0)

    def test_newest_rows_and_bounded_groups(self):
        older = example()
        older["details"]["stage"] = "sync_read"
        self.write(older, example())
        for field, value in (("_MAX_BYTES", len(json.dumps(example())) + 8), ("_MAX_GROUPS", 1)):
            with patch.object(api, field, value):
                result = api.diagnostic_summary(self.folder)
            self.assertTrue(result["partial"])
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["groups"][0]["stage"], "initial_home")


if __name__ == "__main__":
    unittest.main()
