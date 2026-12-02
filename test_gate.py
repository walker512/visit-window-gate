import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import gate

EXAMPLE = Path(__file__).with_name("example.json")
CHECKED = "2026-12-02T08:00-05:00"


class VisitWindowTests(unittest.TestCase):
    def setUp(self):
        self.doc = gate.load(EXAMPLE)

    def check(self, local, duration=30, checked=CHECKED):
        return gate.check(self.doc, local, duration, checked)

    def test_exact_last_entry_and_exact_finish_are_valid(self):
        row = self.check("2026-12-02T14:00-05:00", 60)
        self.assertEqual((row["status"], row["rule"], row["finish"]),
                         ("fits", "exception", "2026-12-02T15:00-05:00"))

    def test_exception_replaces_but_does_not_extend_weekly(self):
        row = self.check("2026-12-02T14:05-05:00")
        self.assertEqual(row["reason"], "after_last_entry")
        self.assertIn("early close B", row["source"])

    def test_admission_and_full_duration_are_separate(self):
        self.assertEqual(self.check("2026-12-02T14:00-05:00", 61)["reason"],
                         "duration_exceeds_window")

    def test_closure_override_does_not_inherit_routine(self):
        row = self.check("2026-12-03T11:00-05:00")
        self.assertEqual((row["status"], row["rule"], row["reason"]),
                         ("blocked", "exception", "closed_for_day"))

    def test_null_exception_is_distinct_from_closed_and_replaces_routine(self):
        self.doc["exceptions"]["2026-12-03"]["windows"] = None
        row = self.check("2026-12-03T11:00-05:00")
        self.assertEqual((row["status"], row["rule"], row["reason"]),
                         ("unknown", "exception", "hours_unconfirmed"))

    def test_visit_cannot_bridge_lunch_break(self):
        self.doc["weekly"]["fri"] = [
            {"open": "09:00", "last_entry": "11:50", "close": "12:00"},
            {"open": "13:00", "last_entry": "16:00", "close": "17:00"},
        ]
        row = self.check("2026-12-04T11:30-05:00", 120)
        self.assertEqual(row["reason"], "duration_exceeds_window")
        self.assertEqual(self.check("2026-12-04T12:10-05:00")["reason"],
                         "arrival_outside_opening_windows")

    def test_missing_knowledge_is_not_closure(self):
        self.assertEqual(self.check("2026-12-05T11:00-05:00")["status"], "unknown")

    def test_regular_hours_after_last_entry(self):
        self.assertEqual(self.check("2026-12-04T16:01-05:00")["reason"], "after_last_entry")

    def test_validity_of_evidence_is_not_assumed_at_future_arrival(self):
        checked = "2026-12-07T00:00-05:00"
        self.assertEqual(self.check("2026-12-07T08:00-05:00", checked=checked)["reason"], "source_is_stale")
        self.assertEqual(self.check("2026-12-07T08:00-05:00")["reason"],
                         "visit_extends_beyond_source_validity")
        self.assertEqual(self.check("2026-12-02T11:00-05:00", checked="2026-12-01T11:59-05:00")["reason"],
                         "source_verification_is_after_check")

    def test_historical_arrival_does_not_pass_current_check(self):
        self.assertEqual(self.check("2026-12-02T07:59-05:00")["reason"], "arrival_precedes_check")

    def test_exact_zone_offset_required_but_check_may_be_utc(self):
        self.assertEqual(self.check("2026-12-02T14:00-04:00")["reason"],
                         "arrival_offset_does_not_match_venue_timezone")
        self.assertEqual(self.check("2026-12-02T14:00-05:00", checked="2026-12-02T13:00Z")["status"],
                         "fits")

    def test_spring_forward_missing_boundary(self):
        self.doc.update(verified_at="2026-03-07T00:00Z", valid_until="2026-03-10T00:00Z",
                        exceptions={"2026-03-08": {"source": "March notice",
                            "windows": [{"open": "00:00", "last_entry": "02:30", "close": "04:00"}]}})
        row = self.check("2026-03-08T01:45-05:00", checked="2026-03-07T04:00Z")
        self.assertEqual(row["reason"], "ambiguous_or_nonexistent_schedule_boundary")

    def test_spring_forward_elapsed_duration_not_wall_clock_subtraction(self):
        self.doc.update(verified_at="2026-03-07T00:00Z", valid_until="2026-03-10T00:00Z",
                        exceptions={"2026-03-08": {"source": "March notice",
                            "windows": [{"open": "00:00", "last_entry": "01:30", "close": "04:00"}]}})
        row = self.check("2026-03-08T01:30-05:00", duration=90, checked="2026-03-07T04:00Z")
        self.assertEqual((row["status"], row["finish"]), ("fits", "2026-03-08T04:00-04:00"))
        self.assertEqual(self.check("2026-03-08T01:30-05:00", duration=91,
                                    checked="2026-03-07T04:00Z")["reason"], "duration_exceeds_window")

    def test_fall_back_later_arrival_is_a_different_instant(self):
        self.doc.update(verified_at="2026-10-30T00:00Z", valid_until="2026-11-04T00:00Z",
                        exceptions={"2026-11-01": {"source": "November notice",
                            "windows": [{"open": "00:00", "last_entry": "02:00", "close": "03:00"}]}})
        early = self.check("2026-11-01T01:30-04:00", 100, checked="2026-10-31T00:00Z")
        late = self.check("2026-11-01T01:30-05:00", 100, checked="2026-10-31T00:00Z")
        self.assertEqual((early["status"], late["reason"]), ("fits", "duration_exceeds_window"))

    def test_bad_windows_and_unknown_zone_rejected(self):
        self.doc["weekly"]["mon"] = [{"open": "21:00", "last_entry": "22:30", "close": "01:00"}]
        with self.assertRaises(gate.Invalid):
            gate.parse(self.doc)
        self.doc["weekly"]["mon"] = []
        self.doc["timezone"] = "Area/Unknown"
        with self.assertRaises(gate.Invalid):
            gate.parse(self.doc)

    def test_duplicate_and_oversize_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "data")
            for body in ('{"schema":1,"schema":1}', " " * (gate.LIMIT + 1)):
                path.write_text(body, encoding="utf-8")
                with self.assertRaises(gate.Invalid):
                    gate.load(path)

    def test_actual_cli_outputs_json_exit_codes(self):
        for arrival, duration, expected in (
            ("2026-12-02T14:00-05:00", 30, (0, "fits")),
            ("2026-12-02T14:00-05:00", 61, (1, "blocked")),
            ("2026-12-02T14:00", 30, (2, "invalid")),
            ("2026-12-05T11:00-05:00", 30, (3, "unknown")),
        ):
            run = subprocess.run([sys.executable, str(EXAMPLE.with_name("gate.py")), str(EXAMPLE),
                                  "--arrival", arrival, "--minutes", str(duration), "--checked-at", CHECKED],
                                 capture_output=True, text=True, check=False)
            self.assertEqual(run.stderr, "")
            self.assertEqual((run.returncode, json.loads(run.stdout)["status"]), expected)


if __name__ == "__main__":
    unittest.main()
