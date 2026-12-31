import csv
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest

from academy.course import Progress
from academy.migrations import migrate
from academy.native_course import read_course
from academy.progress_report import ProgressReport
from academy.ranked_state import RankedState, initialize


class ProgressReportTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        target = Path(workspace.name) / "academy.sqlite"
        migrate(target)
        self.db = sqlite3.connect(target)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.progress = Progress(self.db, read_course(Path("course/v7/manifest.json")))
        self.ranked = RankedState(self.db)
        self.now = 1_780_000_000
        self.ranked.create_profile(self.now - 200_000)

    def result(self, key, start, reason, *, hardcore=False, instrumented=True, failed=0, hints=0):
        item = self.progress.exercises[key]
        skills = self.progress.manifest["competencies"][key]["required"] if instrumented else ()
        self.ranked.start(item, start, hardcore, self.progress.unit_by_exercise[key]["title"], skills=skills)
        if instrumented:
            with self.db:
                self.db.execute("INSERT INTO progress_attempt_observation (exercise, initial_hints, failed, hints) VALUES (?, 0, ?, ?)",
                                (key, failed, hints))
        at = self.ranked.attempt(key)["deadline"] if reason == "expired" else start + 17
        self.assertTrue(self.ranked.settle(key, at, reason,
            captured_at=at if reason == "verified" else None,
            incident="Test incident" if reason == "server fault" else None,
            complete=lambda: self.progress.record_validation(key, True)))

    def report(self, days=0):
        return ProgressReport(self.progress, self.ranked.account(), self.now, days)

    def test_empty_and_mixed_outcomes(self):
        empty = self.report().section("overview", "area", None)
        self.assertEqual(empty["coverage"]["n"], 0)
        self.assertIsNone(empty["timing"]["within"]["rate"])
        keys = list(self.progress.exercises)
        self.progress.validate(keys[0], True)
        with self.db:
            self.db.execute("UPDATE course_events SET recorded_at = datetime(?,'unixepoch')", (self.now - 5000,))
        self.result(keys[1], self.now - 4500, "abandoned", instrumented=False)
        self.result(keys[2], self.now - 4200, "verified", failed=1, hints=2)
        self.result(keys[3], self.now - 3200, "expired")
        with self.db:
            self.db.execute("INSERT INTO evaluated_completion VALUES (?, ?)", (keys[3], self.now - 2000))
            self.progress.record_validation(keys[3], True)
        self.result(keys[20], self.now - 1800, "verified", hardcore=True)
        self.result(keys[21], self.now - 1500, "server fault")
        report = self.report()
        data = report.section("overview", "area", None)
        self.assertEqual(data["account"]["mmr"], "690")
        self.assertEqual(data["coverage"]["n"], 4)
        self.assertEqual(data["timing"]["within"], {"n": 2, "total": 3, "rate": 2 / 3})
        self.assertEqual(data["timing"]["mean"], 17)
        self.assertEqual(data["timing"]["autonomy"]["n"], 1)
        self.assertEqual(data["timing"]["first"]["n"], 1)
        win_keys = (keys[2], keys[20])
        self.assertEqual({item["id"] for item in data["competencies"]},
                         {skill for key in win_keys for skill in self.progress.manifest["competencies"][key]["required"]})
        history = report.history(1, "", "", "asc")["rows"]
        self.assertEqual([row["result"] for row in history], ["Academic verification", "Abandoned", "Within time",
                         "Timed out", "Completed after timeout", "Within time", "Void"])
        self.assertIsNone(history[0]["elapsed"])
        self.assertIsNone(history[1]["hints"])
        self.assertEqual(history[1]["delta"], "0")
        self.assertEqual((history[1]["mmr"], history[1]["nominal"]), ("0", "-270"))
        self.assertEqual(history[2]["failed"], 1)
        self.assertTrue(history[5]["hardcore"])
        self.assertIsNone(history[6]["successful"])
        export = list(csv.DictReader(io.StringIO(report.csv())))
        self.assertEqual(sum(row["Record type"] == "Timed attempt" for row in export), 5)
        self.assertEqual(next(row for row in export if row["Result"] == "Abandoned")["MMR"], "0")
        self.assertEqual(self.ranked.audit(), [])

    def test_periods_filters_and_long_catalog_history(self):
        key = next(iter(self.progress.exercises))
        title = self.progress.exercises[key]["title"]
        with self.db:
            self.db.executemany(
                "INSERT INTO course_events(release, exercise, event, value, recorded_at) VALUES (?, ?, 'validation', ?, datetime(?,'unixepoch'))",
                ((self.progress.release, key, i % 2, self.now - (i * 390)) for i in range(22000)),
            )
        report = self.report(30)
        first = report.history(1, title, "Academic verification", "desc")
        second = report.history(2, title, "Academic verification", "desc")
        self.assertTrue(first["more"])
        self.assertEqual(len(first["rows"]), 15)
        self.assertGreater(first["rows"][-1]["at"], second["rows"][0]["at"])
        self.assertEqual(report.history(1, "no matching title", "", "asc")["rows"], [])
        data = report.section("report", "area", None)
        self.assertGreater(data["validation"]["total"], 6000)
        self.assertLess(data["validation"]["total"], 7000)
        self.assertEqual(data["coverage"]["n"], 0)
