import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import uuid4
import sqlite3
import unittest

from academy.migrations import migrate
from academy.ranked_state import RankedState, initialize, transaction
from academy.reward_catalog import ACHIEVEMENTS, HARDCORE_MILESTONES
from reward_scenarios import Campaign, EPOCH, ROOT, published, witness


class RewardsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite"
        migrate(self.path)
        self.db = self.connect()
        self.addCleanup(self.db.close)
        self.ranked = RankedState(self.db)
        self.bank = self.ranked.rewards
        self.now = 200 * 86400 + 60
        self.ranked.create_profile(self.now)

    def connect(self):
        db = sqlite3.connect(self.path)
        initialize(db)
        return db

    def start(self, key, hardcore=True):
        self.now += 300
        self.ranked.start({"id": key, "content_revision": "test",
                           "evaluation": {"position": 21, "difficulty": "Normal", "base_seconds": 60}},
                          self.now, hardcore)
        return self.ranked.attempt(key)

    def win(self, key, hardcore=True):
        state = self.start(key, hardcore)
        self.assertTrue(self.ranked.settle(key, self.now + 1, "verified", captured_at=state["started"] + 1))

    def timeout(self, key):
        attempt = self.start(key)
        self.ranked.expire(attempt["deadline"])
        return attempt

    def claim(self, token=None, target=None):
        with transaction(self.db):
            return self.bank.claim(token or str(uuid4()), target, self.now)["moved"]

    def test_uncapped_individual_and_bulk_claim_persistence(self):
        self.assertEqual(self.bank.status(), {"inventory": 0, "pending": 0, "claimable": 0, "blocked": False})
        with transaction(self.db):
            first = self.bank.issue("static", "one", "Oldest", 3, self.now)
            self.bank.update_metric("perfect", 20)
            self.bank.evaluate(self.now, 435)
            target = self.db.execute("SELECT award FROM achievement_unlock WHERE id = 'legacy.perfect-20'").fetchone()[0]
            self.bank.issue("static", "three", "Newest", 4, self.now)
        self.assertEqual(self.claim(target=first), 3)
        request = str(uuid4())
        self.assertEqual(self.claim(request, target), 5)
        self.assertEqual(self.bank.status()["pending"], 4)
        self.assertEqual(self.claim(), 4)
        self.assertEqual(self.claim(request, target), 5)
        self.assertEqual(self.claim(), 0)
        self.assertEqual(self.bank.inventory(), 12)
        self.assertEqual(self.bank.status()["pending"], 0)
        with closing(self.connect()) as resumed:
            persistent = RankedState(resumed)
            self.assertEqual(persistent.rewards.status(), self.bank.status())
            self.assertEqual(persistent.audit(), [])
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("UPDATE reward_profile SET inventory = -1")

    def test_five_consecutive_protections_and_one_unprotected_timeout(self):
        for index in range(30):
            self.win(f"win-{index}")
        before = self.ranked.account()
        self.assertEqual(before["streak"], 30)
        self.assertEqual(before["multiplier_tenths"], 30)
        self.assertEqual(sum(a["units"] for a in self.bank.awards("hardcore")["awards"]), 7)
        self.assertEqual(self.claim(), 17)
        for index in range(5):
            attempt = self.timeout(f"protected-{index}")
            quote = self.ranked.shield_choice()
            self.assertEqual(quote["inventory"], 17 - index)
            self.assertEqual((quote["mmr"], quote["streak"]), (before["mmr"], 30))
            with self.assertRaisesRegex(ValueError, "Finish the competitive attempt"):
                self.claim()
            with closing(self.connect()) as reopened:
                resumed = RankedState(reopened)
                self.assertEqual(resumed.shield_choice(), quote)
                self.assertFalse(resumed.settle(quote["exercise"], self.now + 31, "abandoned"))
                decision = resumed.choose_shield(attempt["attempt_id"], "protect", quote["mmr"], self.now + 31)
                self.assertEqual(decision["result"], "Protected Defeat")
                self.assertEqual(resumed.choose_shield(attempt["attempt_id"], "defeat", quote["mmr"], self.now + 32), decision)
        after = self.ranked.account()
        for field in ("mmr", "peak", "streak", "longest", "multiplier_tenths", "wins"):
            self.assertEqual(before[field], after[field])
        self.assertEqual(after["losses"], 5)
        self.assertEqual(after["streak_shields_used"], 5)
        self.assertEqual(self.bank.count("perfect_hardcore"), 0)
        self.assertEqual(self.bank.count("perfect"), 0)
        self.assertEqual(self.bank.inventory(), 12)
        self.assertEqual(self.bank.status()["pending"], 0)
        attempt = self.timeout("ordinary-timeout")
        quote = self.ranked.shield_choice()
        self.assertEqual((quote["cost"], quote["remaining"]), (2, 10))
        self.ranked.choose_shield(attempt["attempt_id"], "defeat", quote["mmr"], self.now + 31)
        self.assertEqual(self.ranked.account()["streak"], 0)
        self.assertEqual(self.ranked.account()["streak_shields_used"], 0)
        self.assertEqual(self.ranked.account()["mmr"], str(int(before["mmr"]) - 1320))
        self.assertEqual(self.claim(), 0)
        self.assertEqual(self.ranked.audit(), [])

    def test_capture_takes_priority_and_abandonment_precedes_deadline(self):
        with transaction(self.db):
            self.bank.issue("static", "one", "Test", 2, self.now)
        self.claim()
        attempt = self.start("win")
        self.ranked.begin_submission(attempt, self.now)
        self.assertFalse(self.ranked.expire(attempt["deadline"]))
        self.assertIsNone(self.ranked.shield_choice())
        self.assertTrue(self.ranked.save_receipt("win", "test", attempt["deadline"] - 1))
        self.assertTrue(self.ranked.recover_receipt(attempt["deadline"] + 1, lambda key: None))
        self.ranked.finish_submission(self.ranked.pending_submission()[0])
        attempt = self.start("abandon")
        self.assertTrue(self.ranked.settle("abandon", attempt["deadline"] - 1, "abandoned"))
        self.assertIsNone(self.ranked.shield_choice())
        self.assertEqual(self.bank.inventory(), 2)
        attempt = self.start("boundary")
        self.assertFalse(self.ranked.settle("boundary", attempt["deadline"], "abandoned"))
        self.assertEqual(self.ranked.shield_choice()["exercise"], "boundary")
        self.assertFalse(self.ranked.save_receipt("boundary", "test", attempt["deadline"] - 1))
        self.assertEqual(self.ranked.choose_shield(attempt["attempt_id"], "defeat", "0", self.now + 30)["result"], "Loss")
        self.assertEqual(self.bank.inventory(), 2)
        self.assertEqual(self.ranked.audit(), [])

    def test_progressive_streak_counter_persists_caps_and_resets_at_settlement(self):
        with transaction(self.db):
            self.bank.issue("static", "run", "Test", 1005, self.now)
        for index in range(29):
            self.win(f"win-{index}")
        before = self.ranked.account()
        balance = self.claim()
        self.assertEqual(balance, 1017)
        accumulated = {5: 5, 10: 15, 20: 45, 25: 65, 30: 105, 35: 185, 50: 665, 60: 985}
        costs = [1] * 5 + [2] * 5 + [3] * 10 + [4] * 5 + [8] * 5 + [16] * 5 + [32] * 25
        for used, cost in enumerate(costs, start=1):
            attempt = self.timeout(f"protect-{used}")
            quote = self.ranked.shield_choice()
            balance -= cost
            self.assertEqual((quote["cost"], quote["remaining"], quote["protected_defeats"]), (cost, balance, used - 1))
            self.assertEqual(quote["streak_bonus_reduction_after"], min(50, max(0, used - 5)))
            if used in (5, 6, 7, 30, 55, 60):
                with closing(self.connect()) as restarted:
                    state = RankedState(restarted)
                    self.assertEqual(state.shield_choice(), quote)
                    choice = state.choose_shield(attempt["attempt_id"], "protect", quote["mmr"], self.now + 31)
                    self.assertEqual(state.choose_shield(attempt["attempt_id"], "protect", quote["mmr"], self.now + 32), choice)
            else:
                self.ranked.choose_shield(attempt["attempt_id"], "protect", quote["mmr"], self.now + 31)
            self.assertEqual(self.ranked.account()["streak_shields_used"], used)
            for field in ("mmr", "peak", "streak", "longest", "multiplier_tenths", "wins"):
                self.assertEqual(self.ranked.account()[field], before[field])
            self.assertEqual(self.bank.inventory(), balance)
            if used in accumulated:
                spent = self.db.execute("SELECT SUM(before - after) FROM shield_use").fetchone()[0]
                self.assertEqual(spent, accumulated[used])
        self.ranked.apply_decay(self.now + 32 * 86400, authenticated_activity=True)
        self.now += 32 * 86400
        self.assertEqual(self.ranked.account()["streak_shields_used"], 60)
        self.start("void-standard", hardcore=False)
        self.assertTrue(self.ranked.settle("void-standard", self.now + 1, "server fault", incident="test fault"))
        self.assertEqual(self.ranked.account()["streak"], 29)
        self.assertEqual(self.ranked.account()["streak_shields_used"], 60)
        self.win("discounted")
        self.assertEqual(self.ranked.history()[0]["nominal"], "880")
        after_win = self.ranked.account()
        self.assertEqual((after_win["streak_shields_used"], after_win["next_protection_cost"],
                          after_win["streak_bonus_reduction"]), (60, 32, 50))
        self.win("standard", hardcore=False)
        self.assertEqual(self.ranked.account()["streak_shields_used"], 0)
        self.assertEqual(self.ranked.account()["streak_bonus_reduction"], 0)
        self.win("new-streak")
        attempt = self.timeout("used")
        self.ranked.choose_shield(attempt["attempt_id"], "protect", self.ranked.shield_choice()["mmr"], self.now + 31)
        attempt = self.timeout("lost")
        self.ranked.choose_shield(attempt["attempt_id"], "defeat", self.ranked.shield_choice()["mmr"], self.now + 31)
        self.assertEqual((self.ranked.account()["streak"], self.ranked.account()["streak_shields_used"]), (0, 0))
        attempt = self.timeout("used-again")
        self.ranked.choose_shield(attempt["attempt_id"], "protect", self.ranked.shield_choice()["mmr"], self.now + 31)
        attempt = self.start("abandon")
        self.assertTrue(self.ranked.settle("abandon", attempt["deadline"] - 1, "abandoned"))
        self.assertEqual(self.ranked.account()["streak_shields_used"], 0)
        self.assertEqual(self.ranked.audit(), [])
        with self.db:
            self.db.execute("UPDATE ranked_result SET streak_shields_used = 59 WHERE exercise = 'discounted'")
        self.assertTrue(self.ranked.audit())

    def test_insufficient_balance_keeps_pending_timeout_and_ledger_intact(self):
        self.win("keep-streak")
        initial = self.timeout("empty")
        quote = self.ranked.shield_choice()
        self.assertEqual((quote["inventory"], quote["cost"], quote["can_protect"]), (0, 1, False))
        self.ranked.choose_shield(initial["attempt_id"], "defeat", quote["mmr"], self.now + 31)
        with transaction(self.db):
            self.bank.issue("static", "limited", "Limited balance", 6, self.now)
        self.claim()
        for index in range(5):
            attempt = self.timeout(f"protected-{index}")
            self.ranked.choose_shield(attempt["attempt_id"], "protect", self.ranked.shield_choice()["mmr"], self.now + 31)
        attempt = self.timeout("insufficient")
        quote = self.ranked.shield_choice()
        self.assertEqual((quote["inventory"], quote["cost"], quote["remaining"], quote["can_protect"]), (1, 2, None, False))
        with closing(self.connect()) as db:
            resumed = RankedState(db)
            with self.assertRaisesRegex(ValueError, "Streak Shields"):
                resumed.choose_shield(attempt["attempt_id"], "protect", quote["mmr"], self.now + 31)
            self.assertEqual(resumed.shield_choice(), quote)
            self.assertEqual(resumed.rewards.inventory(), 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM shield_use").fetchone(), (5,))
            resumed.choose_shield(attempt["attempt_id"], "defeat", quote["mmr"], self.now + 31)
        self.assertEqual(self.ranked.account()["next_protection_cost"], 1)
        self.assertEqual(self.ranked.account()["streak_bonus_reduction"], 0)
        self.assertEqual(self.bank.inventory(), 1)
        self.assertEqual(self.ranked.audit(), [])

    def test_claim_and_choice_concurrency(self):
        with transaction(self.db):
            self.bank.issue("static", "one", "Test", 9, self.now)
        claim_key = str(uuid4())

        def race(do_first, do_second):
            barrier = Barrier(2)

            def run(action):
                with closing(self.connect()) as db:
                    barrier.wait(timeout=5)
                    return action(RankedState(db))

            with ThreadPoolExecutor(2) as workers:
                futures = [workers.submit(run, action) for action in (do_first, do_second)]
                return [task.result(timeout=10) for task in futures]

        def claim(rank):
            with transaction(rank.db):
                return rank.rewards.claim(claim_key, None, self.now)["moved"]

        self.assertEqual(race(claim, claim), [9, 9])
        self.assertEqual(self.bank.status()["pending"], 0)
        attempt = self.timeout("timeout")

        def choose(decision):
            def settle(state):
                return state.choose_shield(attempt["attempt_id"], decision, "0", self.now + 31)["result"]
            return settle

        a, b = race(choose("protect"), choose("defeat"))
        self.assertEqual(a, b)
        self.assertEqual(self.bank.inventory(), 8 if a == "Protected Defeat" else 9)
        self.assertEqual(self.ranked.account()["streak_shields_used"], int(a == "Protected Defeat"))
        self.assertEqual(self.ranked.audit(), [])

    def test_daily_and_permanent_awards_at_high_inventory(self):
        self.assertEqual(len(ACHIEVEMENTS), 50)
        data = self.bank.overview(self.now, 435)
        self.assertEqual(len(data["achievements"]), 48)
        self.assertEqual(sum(item["shields"] for item in data["achievements"]), 432)
        self.assertEqual(len(self.bank.overview(self.now, 1600)["achievements"]), 50)
        day = self.now // 86400
        with transaction(self.db):
            for step in range(3):
                now = (day + step) * 86400 + 60
                self.bank.login(now)
                self.bank.login(now + 1)
            for _ in range(5):
                self.bank.daily_completion(self.now, True, True, self.now + 3 * 86400)
        self.assertEqual(self.bank.status()["pending"], 8)
        self.assertEqual(self.bank.daily_counts(day)["complete"], 5)
        self.assertEqual(self.bank.daily_counts(day + 3)["complete"], 0)
        self.assertEqual(self.claim(), 8)
        with transaction(self.db):
            self.bank.update_metric("required", 400)
            self.bank.evaluate(self.now, 435)
            self.bank.evaluate(self.now + 1, 435)
        pending = self.bank.awards("achievement")["awards"]
        self.assertEqual(sorted(award["pending"] for award in pending), [1, 2, 3, 4, 7, 14])
        target = next(award["id"] for award in pending if award["pending"] == 14)
        attempt = self.timeout("new-timeout")
        with self.assertRaisesRegex(ValueError, "Finish the competitive attempt"):
            self.claim(target=target)
        self.ranked.choose_shield(attempt["attempt_id"], "protect", "0", self.now + 31)
        self.assertEqual(self.claim(target=target), 14)
        self.assertEqual(self.db.execute("SELECT pending FROM reward_award WHERE id = ?", (target,)).fetchone(), (0,))
        self.assertEqual(self.ranked.audit(), [])

    def test_decision_quote_rejects_stale_balance_after_independent_decay(self):
        for index in range(10):
            self.win(f"before-decay-{index}")
        self.claim()
        attempt = self.timeout("pending")
        current = self.ranked.shield_choice()
        later = self.now + 32 * 86_400
        self.ranked.apply_decay(later)
        with self.assertRaisesRegex(ValueError, "rating changed"):
            self.ranked.choose_shield(attempt["attempt_id"], "protect", current["mmr"], later)
        updated = self.ranked.shield_choice()
        self.assertNotEqual(updated["mmr"], current["mmr"])
        self.assertEqual(updated["inventory"], current["inventory"])
        self.ranked.choose_shield(attempt["attempt_id"], "protect", updated["mmr"], later)
        outcome = self.ranked.history()[0]
        self.assertEqual((outcome["before"], outcome["after"], outcome["previous_streak"], outcome["streak"]),
                         (updated["mmr"], updated["mmr"], 10, 10))
        self.assertEqual(self.ranked.audit(), [])

    def test_large_backlog_pages_and_1600_activity_scope(self):
        size = 100_000
        activities = [f"scale-{index}" for index in range(1600)]
        with transaction(self.db):
            self.db.executemany("""
                INSERT INTO reward_award(source, identity, label, earned_at, units, pending)
                VALUES ('daily', ?, 'Test award', ?, 1, 1)
            """, ((str(i), i) for i in range(size)))
            self.db.executemany("""
                INSERT INTO reward_completion VALUES (?, 'test', 1, NULL, 1, 0)
            """, ((name,) for name in activities))
        self.assertEqual(self.bank.status()["pending"], size)
        self.assertTrue(self.bank.completed_scope(activities))
        self.assertFalse(self.bank.completed_scope([*activities, "missing"]))
        first = self.bank.awards("daily")
        second = self.bank.awards("daily", first["next"])
        self.assertEqual([row["id"] for row in first["awards"]], list(range(1, 21)))
        self.assertEqual([row["id"] for row in second["awards"]], list(range(21, 41)))
        self.assertEqual(self.claim(), size)
        self.assertEqual(self.bank.inventory(), size)
        self.assertEqual(self.bank.status()["pending"], 0)
        self.assertEqual(self.ranked.audit(), [])

    def test_reward_cycles_and_earned_rank_separation(self):
        with self.db:
            self.db.execute("UPDATE ranked_account SET mmr = '100000', peak = '100000' WHERE slot = 1")
            self.db.execute("""
                INSERT INTO ranked_result (at, result, reason, before, nominal, effective, after, streak)
                VALUES (?, 'Adjustment', 'Fixture', '0', '100000', '100000', '100000', 0)
            """, (self.now,))
        for index in range(5):
            self.win(f"first-{index}")
        self.assertEqual(self.bank.count("root"), 0)
        self.assertEqual(self.bank.awards("static")["awards"], [])
        self.win("standard", hardcore=False)
        for index in range(5):
            self.win(f"second-{index}")
        self.assertEqual([(a["label"], a["units"]) for a in self.bank.awards("hardcore")["awards"]],
                         [("Hardcore streak ×5", HARDCORE_MILESTONES[5])])
        attempt = self.timeout("lost")
        self.ranked.choose_shield(attempt["attempt_id"], "defeat", self.ranked.shield_choice()["mmr"], self.now + 31)
        for index in range(5):
            self.win(f"third-{index}")
        self.assertEqual(len(self.bank.awards("hardcore")["awards"]), 2)
        with transaction(self.db):
            self.bank.rating(100000, self.now)
            self.bank.rating(-100000, self.now)
            self.bank.rating(100000, self.now)
        total = self.db.execute("SELECT SUM(units) FROM reward_award WHERE source = 'static'").fetchone()[0]
        self.assertEqual(total, 53)
        self.assertEqual(self.bank.count("root"), 1)



class PublishedAchievementTest(unittest.TestCase):
    def test_each_active_achievement_unlocks_and_issues_approved_award_once(self):
        approved = json.loads((ROOT / "tests/reward-approval.json").read_text())
        self.assertEqual(len(approved), 50)
        with closing(sqlite3.connect(":memory:")) as db:
            campaign = witness(db)
            earned = dict(db.execute("""
                SELECT u.id, a.units FROM achievement_unlock u JOIN reward_award a ON a.id = u.award
                WHERE a.source = 'achievement' AND a.identity = u.id AND a.pending = a.units
            """))
            self.assertEqual(earned, {key: units for key, (units, status) in approved.items() if status == "Available"})
            self.assertEqual(len(campaign.first_unlocked), 48)
            self.assertEqual(sum(earned.values()), 432)
            clock = EPOCH + 400 * 86400
            with transaction(db):
                campaign.academic("site-record", clock)
                campaign.academic("review-cat-squeeze", clock)
                campaign.rewards.evaluate(clock, 435)
            self.assertEqual(db.execute("SELECT count(*) FROM reward_award WHERE source = 'achievement'").fetchone(), (48,))
            data = campaign.rewards.overview(clock, 435, required_remaining=0)
            self.assertEqual([row["name"] for row in data["daily"]], ["Daily Login"])
            self.assertEqual([item.id for item in ACHIEVEMENTS if item.minimum_catalog > 435],
                             ["mastery.800", "mastery.1600"])
            self.assertEqual(campaign.ranked.audit(), [])

    def test_recovered_win_uses_its_capture_day_across_midnight(self):
        with closing(sqlite3.connect(":memory:")) as db:
            campaign = Campaign(db, published())
            key = "site-record"
            midnight = EPOCH + 86_400
            campaign.login(1)
            def observe():
                db.execute("INSERT INTO progress_attempt_observation (exercise, initial_hints) VALUES (?, 0)", (key,))
            campaign.ranked.start(campaign.progress.exercises[key], midnight - 90, on_start=observe)
            attempt = campaign.ranked.attempt(key)
            token = campaign.ranked.begin_submission(attempt, midnight - 2)
            self.assertTrue(campaign.ranked.save_receipt(key, attempt["revision"], midnight - 1))
            campaign.login(2)
            self.assertTrue(campaign.ranked.recover_receipt(midnight + 5, lambda key: campaign.academic(key, midnight + 5)))
            campaign.ranked.finish_submission(token)
            self.assertEqual(campaign.rewards.daily_counts(EPOCH // 86_400)["fast"], 1)
            self.assertEqual(campaign.rewards.daily_counts(midnight // 86_400)["complete"], 0)
            self.assertEqual(campaign.ranked.audit(), [])

    def test_speed_boundary_aid_and_first_check_are_independent(self):
        with closing(sqlite3.connect(":memory:")) as db:
            campaign = Campaign(db, published())
            campaign.login(1)
            campaign.assessment("site-record", EPOCH + 60, False, 225, helped=True, first_check=False)
            counts = campaign.rewards.daily_counts(EPOCH // 86400)
            self.assertEqual((counts["complete"], counts["fast"], counts["independent"]), (1, 0, 0))
            self.assertEqual(campaign.rewards.count("clean"), 0)
            campaign.assessment("quoted-path", EPOCH + 300, False, 224)
            counts = campaign.rewards.daily_counts(EPOCH // 86400)
            self.assertEqual((counts["complete"], counts["fast"], counts["independent"]), (2, 1, 1))
            self.assertEqual(campaign.rewards.count("clean"), 1)
            with transaction(db):
                campaign.academic("quoted-path", EPOCH + 650)
            self.assertEqual(campaign.rewards.daily_counts(EPOCH // 86400), counts)
