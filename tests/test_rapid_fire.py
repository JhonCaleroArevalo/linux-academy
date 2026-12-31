from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from pathlib import Path
import tempfile
import unittest

from academy.migrations import migrate
from academy.rapid_fire import AWARDS, BANK, QUOTAS, RapidFire, load_bank
from academy.ranked_state import RankedState, initialize as initialize_ranked, transaction


def bank_fixture():
    return tuple({"id": f"RF-{index:04d}", "category": f"category-{index % 7}",
                  "difficulty": ("foundational", "intermediate", "advanced")[index % 3],
                  "prompt": f"Test question {index}", "options": ["key", "b", "c", "d"],
                  "answer": 0, "explanation": "Test-only key."} for index in range(30))


class RapidFireTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "account.sqlite"
        migrate(self.path)
        self.now = 50_000
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.rapid = self.engine(self.db)

    def connect(self):
        db = sqlite3.connect(self.path)
        initialize_ranked(db)
        return db

    def engine(self, db):
        return RapidFire(RankedState(db), bank_fixture(), clock=lambda: self.now)

    def answer(self, round_view, index, correct=True, version=0):
        option = next(item["id"] for item in round_view["questions"][index]["options"]
                      if (item["text"] == "key") == correct)
        return self.rapid.update(round_view["round"], answer=(index, option, version))

    def test_current_schema_keeps_award_and_claim_edges(self):
        self.rapid.rewards.issue("daily", "0.sign_in", "Daily Login", 1, 1)
        self.db.commit()
        with transaction(self.db):
            self.rapid.rewards.claim("daily-claim", 1, 2)
        self.db.execute("PRAGMA foreign_keys = OFF")
        with self.db:
            self.db.execute("""CREATE TABLE award_before_rapid AS
                SELECT id, source, identity, label, earned_at, units, pending FROM reward_award""")
            self.db.execute("DROP TABLE reward_award")
            self.db.execute("ALTER TABLE award_before_rapid RENAME TO reward_award")
            self.db.execute("PRAGMA user_version = 13")
        migrate(self.path)
        with closing(self.connect()) as reopened:
            self.assertEqual(reopened.execute("PRAGMA foreign_key_check").fetchall(), [])
            original = self.engine(reopened).rewards.awards("daily", claimed=True)["awards"]
            self.assertEqual([(award["id"], award["pending"]) for award in original], [(1, 0)])
            self.assertEqual(reopened.execute("SELECT award, units FROM reward_allocation").fetchall(), [(1, 1)])

    def test_editorial_sample_cannot_be_used_as_the_published_bank(self):
        sample = Path("curriculum-audit/rapid-fire-sample.json")
        self.assertEqual(len(load_bank(sample, certified=False)), 30)
        with self.assertRaises(ValueError):
            load_bank(sample)

    def test_published_bank_rotates_and_restarts(self):
        from collections import Counter
        import json

        bank = load_bank(BANK)
        self.assertEqual(Counter(q["category"] for q in bank), QUOTAS)
        self.assertEqual(Counter(q["difficulty"] for q in bank),
                         {"foundational": 400, "intermediate": 400, "advanced": 200})
        metadata = {q["id"]: q for q in bank}
        rapid = RapidFire(RankedState(self.db), bank, clock=lambda: self.now)
        seen, final_questions = set(), set()
        predecessor = ""
        for index in range(200):
            view = rapid.start(predecessor)
            predecessor = view["round"]
            snapshot = json.loads(self.db.execute(
                "SELECT question_data FROM rapid_round WHERE id = ?", (predecessor,)
            ).fetchone()[0])
            identities = {q["id"] for q in snapshot}
            self.assertEqual(len(identities), 5)
            self.assertFalse(seen & identities)
            if index < 100:
                self.assertEqual(len({metadata[q]["category"] for q in identities}), 5)
                self.assertIn("advanced", {metadata[q]["difficulty"] for q in identities})
            seen.update(identities)
            if index >= 196:
                final_questions.update(identities)
            self.assertEqual(rapid.update(predecessor)["score"], 0)
        self.assertEqual(seen, set(metadata))
        replay = rapid.start(predecessor)
        snapshot = json.loads(self.db.execute(
            "SELECT question_data FROM rapid_round WHERE id = ?", (replay["round"],)
        ).fetchone()[0])
        self.assertFalse(final_questions & {question["id"] for question in snapshot})

    def test_scores_revisions_and_once_only_awards(self):
        predecessor = ""
        for score, expected in enumerate(AWARDS):
            view = self.rapid.start(predecessor)
            identifier = view["round"]
            self.assertEqual(view["remaining_ms"], 40_000)
            self.assertTrue(all("answer" not in q and "explanation" not in q for q in view["questions"]))
            self.answer(view, 0, correct=False)
            if score:
                self.answer(view, 0, version=1)
                for index in range(1, score):
                    self.answer(view, index)
            result = self.rapid.update(identifier)
            self.assertEqual((result["score"], result["shields"]), (score, expected))
            self.assertEqual(self.rapid.update(identifier), result)
            self.assertEqual(self.rapid.start(predecessor), result)
            self.assertEqual(self.rapid.rewards.inventory(), 0)
            predecessor = identifier
        self.assertEqual(self.db.execute("SELECT score, units FROM reward_award ORDER BY id").fetchall(),
                         [(2, 1), (3, 2), (4, 2), (5, 3)])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM ranked_result").fetchone(), (0,))

    def test_expiry_restore_and_stale_optional_change(self):
        view = self.rapid.start("")
        self.answer(view, 0)
        self.now += 39_999
        self.answer(view, 1)
        with self.assertRaisesRegex(ValueError, "changed"):
            self.answer(view, 0, correct=False)
        with closing(self.connect()) as reopened:
            engine = self.engine(reopened)
            self.assertEqual(engine.status()["remaining_ms"], 1)
            self.now += 1
            engine.expire()
            result = engine.update(view["round"], answer=(2, view["questions"][2]["options"][0]["id"], 0))
            self.assertEqual((result["score"], result["duration_ms"], result["shields"]), (2, 40_000, 1))
            self.assertIsNone(result["questions"][2]["selected"])

    def test_concurrent_starts_and_rotation(self):
        def start():
            with closing(self.connect()) as connection:
                return self.engine(connection).start("")["round"]

        with ThreadPoolExecutor(max_workers=2) as threads:
            identifiers = list(threads.map(lambda _: start(), range(2)))
        self.assertEqual(len(set(identifiers)), 1)
        self.rapid.update(identifiers[0])
        predecessor = identifiers[0]
        for index in range(11):
            view = self.rapid.start(predecessor)
            predecessor = view["round"]
            self.rapid.update(predecessor)
        seen = self.db.execute("SELECT cycle, COUNT(*) FROM rapid_rotation GROUP BY cycle").fetchall()
        self.assertEqual(seen, [(2, 30)])

    def test_issuance_and_round_rollback_together(self):
        view = self.rapid.start("")
        self.answer(view, 0)
        self.answer(view, 1)
        with self.db:
            self.db.execute("""CREATE TRIGGER reject_award BEFORE INSERT ON reward_award
                BEGIN SELECT RAISE(ABORT, 'forced failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "forced failure"):
            self.rapid.update(view["round"])
        self.assertIsNone(self.rapid.status()["score"])
        with self.db:
            self.db.execute("DROP TRIGGER reject_award")
        self.assertEqual(self.rapid.update(view["round"])["shields"], 1)
        with transaction(self.db):
            self.assertEqual(self.rapid.rewards.claim("test-token", None, 50)["moved"], 1)
        self.assertEqual(self.rapid.rewards.awards("rapid_fire", claimed=True)["awards"][0]["score"], 2)
