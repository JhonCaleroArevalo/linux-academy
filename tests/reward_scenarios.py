"""Reproduce award witnesses and paired economic scenarios on the published catalog."""

from contextlib import closing
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
import argparse
import json
import random
import sqlite3
import statistics
import subprocess
import sys
from uuid import uuid4

from academy.course import Progress
from academy.distribution import join_packages
from academy.migrations import MIGRATIONS
from academy.ranked_rules import reward, shield_reduction, terms
from academy.ranked_state import RankedState, initialize, transaction
from academy.reward_catalog import SOURCES

ROOT = Path(__file__).resolve().parents[1]
DAY = 86_400
EPOCH = 20_820 * DAY


@cache
def published():
    raw = subprocess.check_output([sys.executable, "-B", "deploy/catalog-build.py"], cwd=ROOT)
    return join_packages([json.loads(raw)])


class Campaign:
    """Supply trusted validation outcomes to the real scoring and reward transactions."""

    def __init__(self, db, course):
        with db:
            for migration in MIGRATIONS:
                migration(db)
        initialize(db)
        self.db = db
        self.progress = Progress(db, course)
        self.ranked = RankedState(db)
        self.rewards = self.ranked.rewards
        self.ranked.create_profile(EPOCH)
        self.first_unlocked = {}
        self.max_pending = 0

    def track(self, event):
        status = self.rewards.status()
        self.max_pending = max(status["pending"], self.max_pending)
        for key, in self.db.execute("SELECT id FROM achievement_unlock"):
            self.first_unlocked.setdefault(key, event)

    def login(self, day):
        at = EPOCH + (day - 1) * DAY
        self.ranked.apply_decay(at, authenticated_activity=True)
        with transaction(self.db):
            self.rewards.login(at)
        self.track(f"UTC day {day}")

    def academic(self, key, now):
        # When called by settlement, Rated and academic effects share its transaction.
        self.progress.record_validation(key, True)
        self.rewards.complete(self.progress, key, now)

    def assistance(self, key):
        self.progress.event(key, "hint", 1)
        self.db.execute("UPDATE progress_attempt_observation SET hints = hints + 1 WHERE exercise = ?", (key,))

    def assessment(self, key, at, hardcore, elapsed, *, helped=False, first_check=True, protect=False,
                   progressive=True):
        if self.progress.locked(self.progress.exercises[key]):
            raise ValueError(f"Unreachable scenario activity {key}")
        evaluation = self.progress.assessment(self.progress.exercises[key])
        attempt = self.progress.exercises[key] | {"evaluation": evaluation}
        scoring = terms(evaluation, hardcore)
        if not progressive:
            scoring = replace(scoring, version=3)
        self.ranked.apply_decay(at, authenticated_activity=True)
        def observation():
            self.db.execute("INSERT INTO progress_attempt_observation (exercise, initial_hints, failed) VALUES (?, 0, ?)",
                            (key, int(not first_check)))
            if helped and not hardcore:
                self.assistance(key)
        self.ranked.start(attempt, at, hardcore, on_start=observation, scoring=scoring)
        if elapsed < scoring.seconds:
            captured = at + elapsed
            attempt_id = self.ranked.attempt(key)
            token = self.ranked.begin_submission(attempt_id, captured)
            if not self.ranked.save_receipt(key, attempt["content_revision"], captured):
                raise AssertionError(f"In-time evidence was refused for {key}")
            if not self.ranked.recover_receipt(captured, lambda item: self.academic(item, captured)):
                raise AssertionError(f"Win was not settled for {key}")
            self.ranked.finish_submission(token)
        else:
            deadline = at + scoring.seconds
            self.ranked.expire(deadline)
            if choice := self.ranked.shield_choice():
                self.ranked.choose_shield(choice["attempt_id"], "protect" if protect else "defeat", choice["mmr"], deadline + 1)
            with transaction(self.db):
                if helped and hardcore:
                    self.assistance(key)
                self.academic(key, deadline + 60)
        self.track(key)

    def claim(self, at):
        with transaction(self.db):
            self.rewards.claim(str(uuid4()), None, at)

    def reviews(self, at):
        for key, review in self.progress.reviews.items():
            if self.progress.locked(review):
                raise ValueError(f"Unreachable review {key}")
            with transaction(self.db):
                self.academic(key, at)
            self.track(key)


def witness(db):
    course = published()
    campaign = Campaign(db, course)
    days = 365
    for day in range(1, days + 1):
        campaign.login(day)
        if day <= 87:
            slug = list(campaign.progress.exercises)[(day - 1) * 5:day * 5]
            for offset, key in enumerate(slug):
                ordinal = (day - 1) * 5 + offset + 1
                now = EPOCH + (day - 1) * DAY + 60 + offset * 900
                hardcore = 21 <= ordinal <= 245
                evaluation = campaign.progress.assessment(campaign.progress.exercises[key])
                limit = terms(evaluation, hardcore).seconds
                campaign.assessment(key, now, hardcore, max(1, limit // 10))
            if day == 87:
                campaign.reviews(EPOCH + (day - 1) * DAY + 3600 * 2)
    return campaign


@dataclass(frozen=True)
class Profile:
    label: str
    work_per_day: int
    standard_ratio: float
    difficult_ratio: float
    spread: float
    help_rate: float
    first_check: float
    modes: str
    protect_from: int


PROFILES = (
    Profile("Beginner", 3, .87, .98, .34, .62, .50, "standard", 0),
    Profile("Regular", 4, .59, .66, .30, .35, .70, "occasional", 3),
    Profile("Experienced", 5, .36, .42, .25, .12, .85, "blocks", 6),
    Profile("Hardcore specialist", 6, .27, .31, .28, .06, .93, "hardcore", 15),
    Profile("Perfect performance", 5, .15, .15, 0, 0, 1, "hardcore", 0),
    Profile("Intensive shield use", 5, .33, .40, .31, .18, .80, "hardcore", 0),
)


def simulate(profile, seed, use_shields, *, progressive=False, reserve=0):
    with closing(sqlite3.connect(":memory:")) as db:
        course = published()
        campaign = Campaign(db, course)
        if reserve:
            with transaction(db):
                campaign.rewards.issue("static", "model.opening-reserve", "Simulated opening reserve", reserve, EPOCH - 1)
        rng = random.Random(seed)
        first_root = None
        required = list(campaign.progress.exercises)
        for index, key in enumerate(required, 1):
            day, offset = divmod(index - 1, profile.work_per_day)
            at = EPOCH + day * DAY + 60 + offset * 900
            if offset == 0:
                campaign.login(day + 1)
            item = campaign.progress.exercises[key]
            evaluation = campaign.progress.assessment(item)
            eligible = not evaluation.get("protected_intro") and evaluation["position"] > 20
            want_hardcore = (profile.modes == "hardcore"
                             or profile.modes == "occasional" and index % 10 in (0, 1)
                             or profile.modes == "blocks" and index % 20 < 12)
            hardcore = eligible and want_hardcore
            ratio = profile.difficult_ratio if evaluation["difficulty"] == "Difficult" else profile.standard_ratio
            elapsed = max(1, int(evaluation["base_seconds"] * ratio * rng.lognormvariate(0, profile.spread)))
            helped = rng.random() < profile.help_rate
            first = rng.random() < profile.first_check
            if use_shields:
                campaign.claim(at)
            before = campaign.ranked.account()
            campaign.assessment(key, at, hardcore, elapsed, helped=helped, first_check=first,
                                protect=use_shields and before["streak"] >= profile.protect_from,
                                progressive=progressive)
            if first_root is None and campaign.rewards.count("root"):
                first_root = index
        campaign.reviews(at + 500)
        account = campaign.ranked.account()
        status = campaign.rewards.status()
        awards = dict(db.execute("""
            SELECT source, sum(units) FROM reward_award WHERE identity <> 'model.opening-reserve' GROUP BY source
        """))
        rank_awards, = db.execute("SELECT coalesce(sum(units), 0) FROM reward_award WHERE identity LIKE 'rank.%'").fetchone()
        daily_sources = dict(db.execute("""
            SELECT substr(identity, instr(identity, '.') + 1), sum(units) FROM reward_award
            WHERE source = 'daily' GROUP BY 1
        """))
        largest_use, = db.execute("SELECT coalesce(max(streak_shields_used), 0) FROM ranked_result").fetchone()
        forgone = sum(reward(win, streak, version) - int(paid) for win, streak, version, paid in db.execute("""
            SELECT a.win, r.streak, a.version, r.nominal FROM ranked_attempt a JOIN ranked_result r USING (exercise)
            WHERE a.hardcore AND r.result = 'Win'
        """))
        spent, = db.execute("SELECT count(*) FROM shield_use").fetchone()
        claimed, = db.execute("SELECT coalesce(sum(units), 0) FROM reward_allocation").fetchone()
        assert sum(awards.values()) + reserve == status["pending"] + spent + status["inventory"]
        assert not campaign.ranked.audit()
        return {"mmr": int(account["mmr"]), "peak": int(account["peak"]), "longest": account["longest"],
                "wins": account["wins"],
                "losses": account["losses"], "root": first_root, "awards": sum(awards.values()),
                "award_sources": {source: awards.get(source, 0) for source in SOURCES},
                "pending": status["pending"], "max_pending": campaign.max_pending, "used": spent,
                "claimed": claimed, "inventory": status["inventory"], "achievements": len(campaign.first_unlocked),
                "reduction": account["streak_bonus_reduction"] if progressive else 0,
                "max_reduction": shield_reduction(largest_use) if progressive else 0, "forgone": forgone,
                "rank_awards": rank_awards, "academic_awards": awards.get("static", 0) - rank_awards,
                "daily_challenges": daily_sources}


def audit_results(samples):
    output = {}
    for profile in PROFILES:
        pairs = [(simulate(profile, seed, False), simulate(profile, seed, True)) for seed in range(3301, 3301 + samples)]
        enabled = [pair[1] for pair in pairs]
        rows = {}
        delta = [yes["mmr"] - no["mmr"] for no, yes in pairs]
        for key in ("mmr", "longest", "wins", "losses", "awards", "pending", "max_pending", "used", "claimed",
                    "inventory", "achievements"):
            rows[key] = statistics.median(result[key] for result in enabled)
        rows["mmr_without"] = statistics.median(no["mmr"] for no, yes in pairs)
        rows["median_paired_mmr_delta"] = statistics.median(delta)
        rows["paired_mmr_delta_range"] = [min(delta), max(delta)]
        rows["root_count"] = [sum(pair[variant]["root"] is not None for pair in pairs) for variant in (0, 1)]
        rows["root_position_median"] = [statistics.median(positions) if (positions := [
            pair[variant]["root"] for pair in pairs if pair[variant]["root"] is not None]) else None for variant in (0, 1)]
        rows["median_sources"] = {source: statistics.median(result["award_sources"][source] for result in enabled)
                                  for source in SOURCES}
        output[profile.label] = rows
    return output


def summarize(rows):
    metrics = ("mmr", "peak", "longest", "wins", "losses", "awards", "pending", "used",
               "reduction", "max_reduction", "forgone", "rank_awards", "academic_awards")
    result = {key: statistics.median(row[key] for row in rows) for key in metrics}
    root_positions = [row["root"] for row in rows if row["root"] is not None]
    result["root_count"] = len(root_positions)
    result["root_position"] = statistics.median(root_positions) if root_positions else None
    result["sources"] = {source: statistics.median(row["award_sources"][source] for row in rows) for source in SOURCES}
    keys = sorted({key for row in rows for key in row["daily_challenges"]})
    result["daily_challenges"] = {key: statistics.median(row["daily_challenges"].get(key, 0) for row in rows)
                                  for key in keys}
    return result


def progressive_economy(samples):
    output = {}
    for profile in PROFILES:
        without, original, progressive = zip(*(
            (simulate(profile, seed, False),
             simulate(profile, seed, True),
             simulate(profile, seed, True, progressive=True))
            for seed in range(3301, 3301 + samples)
        ))
        output[profile.label] = {
            "without": summarize(without), "original": summarize(original), "progressive": summarize(progressive),
            "paired_final_mmr_reduction": statistics.median(old["mmr"] - new["mmr"]
                                                            for old, new in zip(original, progressive)),
        }
    return output


STRESS_PROFILES = (
    replace(PROFILES[-1], label="Hardcore with frequent timeouts", standard_ratio=.48, difficult_ratio=.52),
    replace(PROFILES[-1], label="Compressed Hardcore marathon", work_per_day=96, standard_ratio=.48, difficult_ratio=.52),
    PROFILES[-1],
    replace(PROFILES[-1], label="Exceptional Hardcore", standard_ratio=.20, difficult_ratio=.24),
    PROFILES[-2],
)


def abundance_stress(samples):
    output = {}
    for profile in STRESS_PROFILES:
        by_reserve = {}
        for reserve in (0, 30, 100, 300, 700, 10_000):
            pairs = [(simulate(profile, seed, True, reserve=reserve),
                      simulate(profile, seed, True, progressive=True, reserve=reserve))
                     for seed in range(3301, 3301 + samples)]
            old, new = zip(*pairs)
            by_reserve[reserve] = {"original": summarize(old), "progressive": summarize(new),
                                   "paired_final_mmr_reduction": statistics.median(a["mmr"] - b["mmr"] for a, b in pairs)}
        output[profile.label] = by_reserve
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--economy", action="store_true")
    mode.add_argument("--shield-economy", action="store_true")
    mode.add_argument("--abundance", action="store_true")
    parser.add_argument("--samples", type=int)
    options = parser.parse_args()
    if options.samples is not None and options.samples < 1:
        parser.error("--samples must be positive")
    if options.economy:
        print(json.dumps(audit_results(options.samples or 12), indent=2))
    elif options.shield_economy:
        print(json.dumps(progressive_economy(options.samples or 12), indent=2))
    elif options.abundance:
        print(json.dumps(abundance_stress(options.samples or 4), indent=2))
    else:
        with closing(sqlite3.connect(":memory:")) as db:
            result = witness(db)
            print(json.dumps(result.first_unlocked, indent=2))
