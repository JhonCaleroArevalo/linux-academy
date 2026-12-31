from contextlib import closing
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
import unittest

from academy.ranked_rules import RULE_VERSION, decay_intervals, reward, shield_reduction, standing, terms
from academy.ranked_state import RankedState, initialize
from academy.validator import check, execute


class RankedStateTest(unittest.TestCase):
    def test_settlement_and_technical_void(self):
        with closing(sqlite3.connect(":memory:")) as db:
            initialize(db)
            ranked = RankedState(db)
            ranked.create_profile(0)
            exercise = {"id": "fixture", "content_revision": "test",
                        "evaluation": {"position": 21, "difficulty": "Normal", "base_seconds": 60}}
            ranked.start(exercise, 10, hardcore=True)
            self.assertTrue(ranked.settle("fixture", 45, "verified", captured_at=39))
            self.assertFalse(ranked.settle("fixture", 45, "abandoned"))
            ranked.start(exercise | {"id": "second"}, 47)
            self.assertFalse(ranked.settle("second", 48, "server fault"))
            self.assertTrue(ranked.settle("second", 48, "server fault", incident="Test validator fault"))
            self.assertEqual(db.execute("SELECT mmr, streak FROM ranked_account").fetchone(), ("440", 1))
            self.assertEqual(ranked.audit(), [])
            db.execute("UPDATE ranked_result SET effective = '1' WHERE result = 'Void'")
            self.assertTrue(ranked.audit())

    def test_economy_boundaries(self):
        self.assertEqual([reward(600, n, version=1) for n in (1, 10, 11, 20, 50, 100)],
                         [600, 600, 660, 1200, 3000, 6000])
        self.assertEqual([reward(440, n) for n in (1, 10, 11, 20, 50, 100)],
                         [440, 440, 484, 880, 2200, 4400])
        for difficulty, win, loss in (("Normal", 440, 1320), ("Difficult", 660, 1980)):
            policy = terms({"position": 21, "difficulty": difficulty, "base_seconds": 300}, True)
            self.assertEqual((policy.win, policy.loss, policy.seconds, policy.version), (win, loss, 150, RULE_VERSION))
        self.assertEqual([decay_intervals(days * 86400) for days in (30, 31, 60, 90)], [0, 1, 30, 60])
        self.assertEqual(standing(0)["name"], "Initiate")
        for mmr, name, subdivision in (
            (49999, "Daemon", "V"), (50000, "Warden", "I"),
            (62500, "Architect", "I"), (74999, "Architect", "V"),
            (75000, "Sovereign", "I"), (87500, "Sovereign", "V"),
            (87999, "Sovereign", "V"), (88000, "ROOT", "I"), (90000, "ROOT", "II"),
            (99999, "ROOT", "IV"), (100000, "ROOT", "V"), (1000000, "ROOT", "V"),
        ):
            with self.subTest(mmr=mmr):
                self.assertEqual((standing(mmr)["name"], standing(mmr)["subdivision"]), (name, subdivision))

    def test_progressive_shield_reference_rewards(self):
        for streak, used, reduction, normal, difficult in (
            (10, 30, 25, 440, 660), (15, 30, 25, 605, 907), (20, 30, 25, 770, 1155),
            (30, 5, 0, 1320, 1980), (30, 6, 1, 1311, 1966), (30, 7, 2, 1302, 1953),
            (30, 15, 10, 1232, 1848), (30, 30, 25, 1100, 1650), (50, 30, 25, 1760, 2640),
            (100, 5, 0, 4400, 6600), (100, 20, 15, 3806, 5709), (100, 30, 25, 3410, 5115),
            (100, 55, 50, 2420, 3630), (100, 60, 50, 2420, 3630), (200, 30, 25, 6710, 10065),
        ):
            with self.subTest(streak=streak, used=used):
                self.assertEqual(shield_reduction(used), reduction)
                self.assertEqual(reward(440, streak, shields_used=used), normal)
                self.assertEqual(reward(660, streak, shields_used=used), difficult)
                self.assertEqual(reward(440, streak, version=3, shields_used=used), 440 * streak // 10)
                self.assertEqual(reward(660, streak, version=3, shields_used=used), 660 * streak // 10)
        for base in (440, 660):
            for streak in range(1, 11):
                self.assertEqual(reward(base, streak, shields_used=60), base)
            for used in range(6):
                self.assertEqual(reward(base, 200, shields_used=used), 20 * base)

    def test_initialize_adds_counter_without_rewriting_prior_results(self):
        with closing(sqlite3.connect(":memory:")) as db:
            initialize(db)
            ranked = RankedState(db)
            ranked.create_profile(0)
            exercise = {"id": "fixture", "content_revision": "test",
                        "evaluation": {"position": 21, "difficulty": "Normal", "base_seconds": 60}}
            ranked.start(exercise, 10, hardcore=True)
            with db:
                db.execute("UPDATE ranked_attempt SET version = 3")
            self.assertTrue(ranked.settle("fixture", 11, "verified", captured_at=11))
            with db:
                db.execute("ALTER TABLE ranked_account DROP COLUMN streak_shields_used")
                db.execute("ALTER TABLE ranked_result DROP COLUMN streak_shields_used")
            initialize(db)
            initialize(db)
            self.assertEqual((ranked.account()["mmr"], ranked.account()["streak"], ranked.account()["streak_shields_used"]),
                             ("440", 1, 0))
            self.assertEqual((ranked.history()[0]["nominal"], ranked.history()[0]["streak_shields_used"]), ("440", None))
            self.assertEqual(ranked.audit(), [])

    def test_all_twelve_outcomes_for_new_attempts(self):
        for difficulty, hardcore, win, timeout, abandon in (
            ("Normal", False, 200, -170, -270),
            ("Difficult", False, 300, -120, -220),
            ("Normal", True, 440, -1320, -1420),
            ("Difficult", True, 660, -1980, -2080),
        ):
            for reason, delta in (("verified", win), ("expired", timeout), ("abandoned", abandon)):
                with self.subTest(difficulty=difficulty, hardcore=hardcore, reason=reason), \
                     closing(sqlite3.connect(":memory:")) as db:
                    initialize(db)
                    ranked = RankedState(db)
                    ranked.create_profile(1)
                    # Match the normal ledger shape for a balance high enough to observe the full loss.
                    with db:
                        db.execute("UPDATE ranked_account SET mmr = '5000', peak = '5000'")
                        db.execute("""INSERT INTO ranked_result (at, result, reason, before, nominal, effective, after, streak)
                                      VALUES (1, 'Adjustment', 'Fixture', '0', '5000', '5000', '5000', 0)""")
                    key = "exercise"
                    exercise = {"id": key, "content_revision": "test", "evaluation": {
                        "position": 21, "difficulty": difficulty, "base_seconds": 60,
                    }}
                    ranked.start(exercise, 10, hardcore=hardcore)
                    self.assertEqual(ranked.abandonment(key, 11)["penalty"], -abandon)
                    if reason == "expired":
                        attempt = ranked.attempt(key)
                        settled = ranked.expire(attempt["deadline"])
                        if hardcore:
                            self.assertFalse(settled)
                            ranked.choose_shield(attempt["attempt_id"], "defeat", "5000", attempt["deadline"])
                        else:
                            self.assertTrue(settled)
                    else:
                        self.assertTrue(ranked.settle(key, 11, reason, captured_at=11))
                    entry = ranked.history()[0]
                    self.assertEqual((entry["version"], entry["nominal"], entry["effective"], entry["after"]),
                                     (RULE_VERSION, str(delta), str(delta), str(5000 + delta)))
                    self.assertEqual(ranked.audit(), [])

    def test_decay_and_expiry_are_idempotent(self):
        with closing(sqlite3.connect(":memory:")) as db:
            initialize(db)
            ranked = RankedState(db)
            ranked.create_profile(0)
            exercise = {"id": "fixture", "content_revision": "test",
                        "evaluation": {"position": 21, "difficulty": "Difficult", "base_seconds": 60}}
            ranked.start(exercise, 10, hardcore=True)
            ranked.settle("fixture", 12, "verified", captured_at=11)
            ranked.apply_decay(31 * 86400)
            ranked.apply_decay(31 * 86400)
            self.assertEqual(ranked.account()["mmr"], "160")
            self.assertEqual(ranked.account()["streak"], 1)
            self.assertEqual(len(ranked.history()), 2)
            ranked.apply_decay(32 * 86400, authenticated_activity=True)
            ranked.start(exercise | {"id": "expired"}, 32 * 86400, hardcore=True)
            self.assertFalse(ranked.expire(32 * 86400 + 30))
            quote = ranked.shield_choice()
            self.assertFalse(quote["can_protect"])
            ranked.choose_shield(quote["attempt_id"], "defeat", quote["mmr"], 32 * 86400 + 30)
            self.assertFalse(ranked.expire(32 * 86400 + 30))
            self.assertEqual(ranked.account()["losses"], 1)

    def test_versioned_settlement_and_effective_floor(self):
        with closing(sqlite3.connect(":memory:")) as db:
            initialize(db)
            ranked = RankedState(db)
            ranked.create_profile(1)
            exercise = {"id": "legacy", "content_revision": "test",
                        "evaluation": {"position": 21, "difficulty": "Normal", "base_seconds": 60}}
            ranked.start(exercise, 10, hardcore=True)
            with db:
                db.execute("UPDATE ranked_attempt SET version = 1, win = 600 WHERE exercise = 'legacy'")
            self.assertTrue(ranked.settle("legacy", 15, "verified", captured_at=14))
            ranked.start(exercise | {"id": "new"}, 20, hardcore=True)
            self.assertTrue(ranked.settle("new", 25, "verified", captured_at=24))
            ranked.start(exercise | {"id": "abandoned"}, 30, hardcore=True)
            # An attempt started before the rollout retains its pinned version 2 terms.
            with db:
                db.execute("UPDATE ranked_attempt SET version = 2, loss = 1800 WHERE exercise = 'abandoned'")
            self.assertEqual(ranked.abandonment("abandoned", 31)["penalty"], 1900)
            self.assertTrue(ranked.settle("abandoned", 31, "abandoned"))
            self.assertFalse(ranked.settle("abandoned", 32, "abandoned"))
            history = list(reversed(ranked.history()))
            self.assertEqual([(row["version"], row["nominal"], row["effective"], row["after"])
                              for row in history], [(1, "600", "600", "600"), (RULE_VERSION, "440", "440", "1040"),
                                                   (2, "-1900", "-1040", "0")])
            self.assertEqual((ranked.account()["mmr"], ranked.account()["longest"], ranked.account()["streak"]),
                             ("0", 2, 0))
            self.assertEqual(ranked.audit(), [])

    def test_validator_uses_captured_bytes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "answer"
            artifact.write_text("original\n")
            result = check(root, "answer", "original\n",
                           captured=lambda: artifact.write_text("changed\n"))
            self.assertTrue(result["success"])
            self.assertFalse(check(root, "answer", "original\n")["success"])

    def test_received_capture_survives_a_restart_and_deadline(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "academy.sqlite"
            with closing(sqlite3.connect(path)) as db:
                initialize(db)
                ranked = RankedState(db)
                ranked.create_profile(0)
                ranked.start({"id": "fixture", "content_revision": "known",
                              "evaluation": {"position": 21, "difficulty": "Normal", "base_seconds": 60}}, 10)
                self.assertFalse(ranked.save_receipt("fixture", "other", 69))
                self.assertFalse(ranked.save_receipt("fixture", "known", 70))
                self.assertTrue(ranked.save_receipt("fixture", "known", 69))
            with closing(sqlite3.connect(path)) as db:
                ranked = RankedState(db)
                self.assertFalse(ranked.expire(90))
                self.assertFalse(ranked.settle("fixture", 90, "abandoned"))
                completed = []
                self.assertTrue(ranked.recover_receipt(90, completed.append))
                self.assertFalse(ranked.recover_receipt(91, completed.append))
                self.assertEqual(completed, ["fixture"])
                self.assertEqual(ranked.account()["mmr"], "200")

    def test_private_validator_snapshot_survives_loss_of_response(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            storage = root / "snapshots"
            storage.mkdir()
            work = root / "work"
            work.mkdir()
            artifact = work / "answer"
            artifact.write_text("original\n")
            exercise = {"id": "fixture", "artifact": "answer", "expected": "original\n",
                        "native_work": work, "evaluation": {}, "content_revision": "known"}
            manifest = {"units": [{"exercises": [exercise]}]}
            token = "ab" * 16
            execute(root, manifest, "ranked-validate", "fixture",
                    {"revision": "known", "submission": token, "deadline": int(time()) + 30}, storage=storage)
            artifact.write_text("changed after capture\n")
            recovered = execute(root, manifest, "recover-ranked", token, storage=storage)
            self.assertTrue(recovered["success"])
            self.assertEqual(recovered["revision"], "known")
            self.assertEqual((storage / token).stat().st_mode & 0o777, 0o600)
            execute(root, manifest, "forget-ranked", token, storage=storage)
            self.assertEqual(execute(root, manifest, "recover-ranked", token, storage=storage), {"found": False})
