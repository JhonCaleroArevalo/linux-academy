import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from academy.migrations import MIGRATIONS, migrate
from academy.ranked_analytics import DAY
from academy.ranked_state import RankedState, initialize


class RankedAnalyticsTest(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "academy.sqlite"
        migrate(self.path)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        initialize(self.db)
        self.state = RankedState(self.db)
        self.state.create_profile(1)
        self.now = 100 * DAY

    def report(self, section="overview", offset=0, days=0, session=0):
        return self.state.analytics(section, self.now, offset, days, session, {"files": ["Review file layouts"]})

    def attempt(self, key, date, outcome, *, hardcore=False, session=1, difficulty="Normal"):
        exercise = {"id": key, "title": key, "content_revision": "rc3",
                    "evaluation": {"position": 21, "difficulty": difficulty, "base_seconds": 600}}
        self.state.start(exercise, date, hardcore, "Shell", skills=("files", "files", "shell"),
                         session=session, record_session=True)
        if outcome == "Win":
            self.state.settle(key, date + 100, "verified", captured_at=date + 87)
        elif outcome == "Void":
            self.state.settle(key, date + 100, "server fault", incident="Test incident")
        else:
            self.state.settle(key, date + 100, "abandoned")

    def test_empty_sparse_and_decayed(self):
        self.assertEqual(self.report()["overview"]["assessments"], 0)
        self.assertIsNone(self.report()["consistency"])
        self.assertEqual(self.report("evolution")["rows"], [])
        self.attempt("win", self.now - 40 * DAY, "Win", hardcore=True)
        self.state.apply_decay(self.now)
        self.attempt("void", self.now - DAY, "Void", difficulty="Difficult")
        self.attempt("loss", self.now - DAY + 150, "Loss", difficulty="Difficult")
        overview = self.report()["overview"]
        self.assertEqual((overview["assessments"], overview["wins"], overview["losses"], overview["voids"]), (3, 1, 1, 1))
        self.assertEqual(overview["average_seconds"], 87)
        self.assertEqual(self.report()["modes"][2]["wins"], 1)
        self.assertEqual(self.report()["recommendations"], [])
        self.assertEqual(self.report("competencies")["rows"][0]["assessments"], 2)
        self.assertEqual({row["result"] for row in self.report("evolution")["rows"]},
                         {"Win", "Loss", "Void", "Decay"})
        self.assertNotIn("Win", {row["result"] for row in self.report("evolution", days=30)["rows"]})

    def test_recommendations_trends_consistency_and_sessions(self):
        for week in range(8):
            for index in range(4):
                when = self.now - (56 - 7 * week) * DAY + index * DAY
                self.attempt(f"week-{week}-{index}", when, "Win" if index < week % 3 else "Loss",
                             session=week + 1, hardcore=index == 0)
        self.assertIsNotNone(self.report()["consistency"])
        skill = self.report("competencies")["rows"][0]
        self.assertEqual(skill["assessments"], 32)
        self.assertGreater(skill["recent"]["losses"], 2)
        self.assertEqual(self.report()["recommendations"][0]["reviews"], ["Review file layouts"])
        self.assertEqual(self.report()["overview"]["assessments"], 32)
        self.assertEqual(len(self.report("sessions")["rows"]), 8)
        self.assertEqual(len(self.report("activities", session=1)["rows"]), 4)
        self.assertIsNone(self.report("sessions")["rows"][-1]["elapsed"])
        self.db.execute("UPDATE evaluated_session SET ended = started + 150 WHERE session = 1")
        self.assertEqual(self.report("sessions")["rows"][-1]["elapsed"], 150)

    def test_rc3_migration_keeps_ledger_without_inventing_session_boundaries(self):
        with closing(sqlite3.connect(Path(self.directory.name) / "rc3.sqlite")) as old:
            for migration in MIGRATIONS[:4]:
                migration(old)
            old.execute("PRAGMA user_version = 4")
            initialize(old)
            state = RankedState(old)
            state.create_profile(1)
            state.start({"id": "kept", "content_revision": "rc3",
                         "evaluation": {"position": 21, "difficulty": "Normal", "base_seconds": 600}}, 10)
            state.settle("kept", 11, "verified", captured_at=11)
            before = (state.account(), state.history())
            old.commit()
            migrate(Path(self.directory.name) / "rc3.sqlite")
            self.assertEqual((state.account(), state.history()), before)
            self.assertIsNone(state.analytics("sessions", 100, 0, 0, 0, {})["rows"][0]["started"])
            self.assertEqual(len(list((self.path.parent / "schema-backups").glob("schema-4-*.sqlite"))), 1)

    def test_long_history_pages_use_real_transactions(self):
        for index in range(201):
            self.attempt(str(index), index * 200 + 2, "Win", session=index + 1)
        first = self.report("evolution")
        second = self.report("evolution", offset=100)
        third = self.report("evolution", offset=200)
        self.assertEqual([len(part["rows"]) for part in (first, second, third)], [100, 100, 1])
        self.assertFalse(third["more"])
        self.assertTrue(set(row["sequence"] for row in first["rows"]).isdisjoint(
            row["sequence"] for row in second["rows"]))
        self.assertTrue(any(row["rank_change"] for row in first["rows"]))
        self.assertEqual(len(self.report("sessions")["rows"]), 25)
