from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from academy.course import Progress, read_manifest
from academy.migrations import MIGRATIONS, migrate, require_idle_ranked
from academy.ranked_state import RankedState, initialize


class MigrationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "academy.sqlite"
        db = sqlite3.connect(self.path)
        with db:
            db.execute("CREATE TABLE learner (id INTEGER)")
            db.execute("INSERT INTO learner VALUES (42)")
        db.close()

    def test_backup_and_idempotency(self):
        migrate(self.path)
        migrate(self.path)
        backups = list((self.path.parent / "schema-backups").glob("*.sqlite"))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as original, closing(sqlite3.connect(self.path)) as migrated:
            self.assertEqual(original.execute("PRAGMA user_version").fetchone(), (0,))
            self.assertEqual(migrated.execute("PRAGMA user_version").fetchone(), (len(MIGRATIONS),))
            self.assertEqual(migrated.execute("SELECT * FROM learner").fetchall(), [(42,)])

    def test_unexpected_layout_rolls_back(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE distribution_state_v1 (invalid INTEGER)")
        with self.assertRaisesRegex(RuntimeError, "Unexpected layout"):
            migrate(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (0,))
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name = 'distribution_rank_sets'").fetchone())
            self.assertEqual(db.execute("SELECT * FROM learner").fetchall(), [(42,)])

    def test_existing_schema_two_preserves_progress_and_sessions(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            for step, migration in enumerate(MIGRATIONS[:2], 1):
                migration(db)
                db.execute(f"PRAGMA user_version = {step}")
            db.execute("CREATE TABLE course_completions (release TEXT, exercise TEXT)")
            db.execute("INSERT INTO course_completions VALUES ('foundation-v7', 'site-record')")
            db.execute("CREATE TABLE sessions (token TEXT PRIMARY KEY, expires INTEGER)")
            db.execute("INSERT INTO sessions VALUES ('test-session', 123)")
        migrate(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM course_completions").fetchall(),
                             [("foundation-v7", "site-record")])
            self.assertEqual(db.execute("SELECT * FROM sessions").fetchall(), [("test-session", 123)])
            self.assertEqual(db.execute("SELECT * FROM campaign_identities").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))


    def test_schema_six_keeps_legacy_progress_preferences_and_ledger(self):
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                for step, migration in enumerate(MIGRATIONS[:6], 1):
                    migration(db)
                    db.execute(f"PRAGMA user_version = {step}")
            manifest = read_manifest(Path("course/v4/manifest.json"))
            progress = Progress(db, manifest)
            progress.record("site-record", "hint", 1)
            progress.validate("site-record", True)
            initialize(db)
            ranked = RankedState(db)
            ranked.create_profile(1)
            ranked.start({"id": "second", "content_revision": "legacy",
                          "evaluation": {"position": 2, "difficulty": "Difficult", "base_seconds": 300}}, 2)
            self.assertTrue(ranked.settle("second", 3, "verified", captured_at=3))
            with db:
                db.execute("UPDATE ranked_attempt SET version = 1")
                db.execute("UPDATE workspace_session SET exercise = 'third', auto_next = 1, finish = 1, session = 4")
            tables = ("course_completions", "course_events", "course_enrollment", "course_rank_history",
                      "ranked_account", "ranked_attempt", "ranked_result", "evaluated_session")
            before = {table: db.execute(f"SELECT * FROM {table}").fetchall() for table in tables}

        migrate(self.path)
        migrate(self.path)
        backups = list((self.path.parent / "schema-backups").glob("schema-6-*.sqlite"))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as backup:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone(), (6,))
            self.assertEqual(backup.execute("SELECT * FROM ranked_result").fetchall(), before["ranked_result"])
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (len(MIGRATIONS),))
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("SELECT * FROM workspace_session").fetchone(), (1, "third", 1, 1, 4, 0, 0, None, None, 0, None))
            self.assertEqual({table: db.execute(f"SELECT * FROM {table}").fetchall() for table in tables}, before)
            self.assertEqual(RankedState(db).audit(), [])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE workspace_session SET auto_start = 2")

    def test_schema_seven_keeps_automation_choices(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            for step, migration in enumerate(MIGRATIONS[:7], 1):
                migration(db)
                db.execute(f"PRAGMA user_version = {step}")
            db.execute("UPDATE workspace_session SET auto_start = 1, auto_next = 0, finish = 1")
        migrate(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT auto_start, auto_next, finish, hardcore, advance, exited FROM workspace_session")
            self.assertEqual(row.fetchone(), (1, 0, 1, 0, None, 0))
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))

    def test_schema_eight_retains_uninstrumented_attempts(self):
        with closing(sqlite3.connect(self.path)) as db:
            with db:
                for step, migration in enumerate(MIGRATIONS[:8], 1):
                    migration(db)
                    db.execute(f"PRAGMA user_version = {step}")
            initialize(db)
            ranked = RankedState(db)
            ranked.create_profile(1)
            ranked.start({"id": "legacy", "content_revision": "r1",
                          "evaluation": {"position": 1, "difficulty": "Normal", "base_seconds": 300}}, 2)
            self.assertTrue(ranked.settle("legacy", 3, "verified", captured_at=3))
            before = db.execute("SELECT * FROM ranked_result").fetchall()
        migrate(self.path)
        migrate(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (len(MIGRATIONS),))
            self.assertEqual(db.execute("SELECT * FROM ranked_result").fetchall(), before)
            self.assertEqual(db.execute("SELECT * FROM progress_attempt_observation").fetchall(), [])
            self.assertEqual(db.execute("SELECT * FROM course_replay").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
        backups = list((self.path.parent / "schema-backups").glob("schema-8-*.sqlite"))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as backup:
            self.assertEqual(backup.execute("PRAGMA user_version").fetchone(), (8,))
            self.assertEqual(backup.execute("SELECT * FROM ranked_result").fetchall(), before)

    def test_updates_require_settled_ranked_state(self):
        with closing(sqlite3.connect(self.path)) as db:
            require_idle_ranked(db)
            db.execute("CREATE TABLE ranked_attempt (result TEXT)")
            db.execute("CREATE TABLE ranked_submission (token TEXT)")
            db.execute("INSERT INTO ranked_attempt VALUES (NULL)")
            with self.assertRaisesRegex(RuntimeError, "Finish active timed attempts"):
                require_idle_ranked(db)
            db.execute("UPDATE ranked_attempt SET result = 'Win'")
            db.execute("INSERT INTO ranked_submission VALUES ('capture')")
            with self.assertRaisesRegex(RuntimeError, "pending captures"):
                require_idle_ranked(db)
            db.execute("DELETE FROM ranked_submission")
            require_idle_ranked(db)
