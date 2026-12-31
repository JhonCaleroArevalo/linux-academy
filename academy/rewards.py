"""Transactional shield inventory, rewards and achievement projections."""

from datetime import date
import json

from .reward_catalog import ACHIEVEMENTS, DAILY, HARDCORE_MILESTONES, ICONS, SOURCES, STATIC_COUNTS
from .ranked_rules import THRESHOLDS, standing

ROOT_THRESHOLD = THRESHOLDS[-5]
AWARD_TABLE = """CREATE TABLE IF NOT EXISTS reward_award (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL CHECK (source IN ('daily', 'static', 'hardcore', 'achievement', 'rapid_fire')),
    identity TEXT NOT NULL, label TEXT NOT NULL, earned_at INTEGER NOT NULL,
    units INTEGER NOT NULL CHECK (units > 0),
    pending INTEGER NOT NULL CHECK (pending BETWEEN 0 AND units),
    score INTEGER CHECK ((source = 'rapid_fire' AND score IS NOT NULL AND score BETWEEN 2 AND 5)
        OR (source <> 'rapid_fire' AND score IS NULL)),
    UNIQUE(source, identity)
) STRICT"""

DEFEATS = ("Loss", "Protected Defeat")
WIN_SERIES = ("perfect", "perfect_hardcore", "independent", "speed30", "speed40", "speed50", "difficult30")


def initialize(db):
    statements = (
        """CREATE TABLE IF NOT EXISTS reward_profile (
            slot INTEGER PRIMARY KEY CHECK (slot = 1), inventory INTEGER NOT NULL CHECK (inventory >= 0),
            cycle INTEGER NOT NULL CHECK (cycle > 0), earned_mmr TEXT NOT NULL, earned_peak TEXT NOT NULL
        ) STRICT""",
        """INSERT OR IGNORE INTO reward_profile VALUES (1, 0, 1, '0', '0')""",
        AWARD_TABLE,
        """CREATE INDEX IF NOT EXISTS reward_pending ON reward_award(earned_at, id) WHERE pending > 0""",
        """CREATE INDEX IF NOT EXISTS reward_pending_source
            ON reward_award(source, earned_at, id) WHERE pending > 0""",
        """CREATE INDEX IF NOT EXISTS reward_claimed_source
            ON reward_award(source, earned_at, id) WHERE pending = 0""",
        """CREATE TABLE IF NOT EXISTS reward_claim (
            token TEXT PRIMARY KEY, target INTEGER, at INTEGER NOT NULL,
            before INTEGER NOT NULL CHECK (before >= 0),
            after INTEGER NOT NULL CHECK (after >= before)
        ) STRICT""",
        """CREATE TABLE IF NOT EXISTS reward_allocation (
            token TEXT NOT NULL REFERENCES reward_claim(token), award INTEGER NOT NULL REFERENCES reward_award(id),
            units INTEGER NOT NULL CHECK (units > 0), PRIMARY KEY (token, award)
        ) STRICT""",
        """CREATE TABLE IF NOT EXISTS shield_use (
            attempt TEXT PRIMARY KEY REFERENCES ranked_attempt(attempt_id), at INTEGER NOT NULL,
            before INTEGER NOT NULL CHECK (before > 0),
            after INTEGER NOT NULL CHECK (after >= 0 AND before - after IN (1, 2, 3, 4, 8, 16, 32))
        ) STRICT""",
        """CREATE TABLE IF NOT EXISTS reward_metric (
            name TEXT PRIMARY KEY, value INTEGER NOT NULL CHECK (value >= 0)
        ) STRICT""",
        """CREATE TABLE IF NOT EXISTS reward_distinct (
            metric TEXT NOT NULL, identity TEXT NOT NULL, PRIMARY KEY (metric, identity)
        ) STRICT""",
        """CREATE TABLE IF NOT EXISTS reward_login (day INTEGER PRIMARY KEY, at INTEGER NOT NULL) STRICT""",
        """CREATE TABLE IF NOT EXISTS reward_daily (
            day INTEGER PRIMARY KEY, completed INTEGER NOT NULL, fast INTEGER NOT NULL, independent INTEGER NOT NULL
        ) STRICT""",
        """CREATE TABLE IF NOT EXISTS reward_completion (
            activity TEXT PRIMARY KEY, revision TEXT NOT NULL, at INTEGER NOT NULL,
            chapter TEXT, required INTEGER NOT NULL CHECK (required IN (0, 1)),
            assisted INTEGER NOT NULL CHECK (assisted IN (0, 1))
        ) STRICT""",
        """CREATE TABLE IF NOT EXISTS reward_assistance (activity TEXT PRIMARY KEY, at INTEGER NOT NULL) STRICT""",
        """CREATE TABLE IF NOT EXISTS achievement_unlock (
            id TEXT PRIMARY KEY, achieved_at INTEGER NOT NULL,
            award INTEGER NOT NULL UNIQUE REFERENCES reward_award(id)
        ) STRICT""",
    )
    for statement in statements:
        db.execute(statement)


class Rewards:
    def __init__(self, db):
        self.db = db

    def inventory(self):
        return self.db.execute("SELECT inventory FROM reward_profile WHERE slot = 1").fetchone()[0]

    def issue(self, source, identity, label, units, now, *, score=None):
        row = self.db.execute("""
            INSERT INTO reward_award (source, identity, label, earned_at, units, pending, score) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, identity) DO NOTHING RETURNING id
        """, (source, identity, label, now, units, units, score)).fetchone()
        return row[0] if row else None

    def count(self, name):
        row = self.db.execute("SELECT value FROM reward_metric WHERE name = ?", (name,)).fetchone()
        return row[0] if row else 0

    def update_metric(self, name, value, *, increase=False):
        sql = "value + excluded.value" if increase else "excluded.value"
        self.db.execute(f"""
            INSERT INTO reward_metric VALUES (?, ?)
            ON CONFLICT (name) DO UPDATE SET value = {sql}
        """, (name, value))

    def distinct(self, metric, identity):
        if identity is not None and self.db.execute("""
            INSERT OR IGNORE INTO reward_distinct VALUES (?, ?)
        """, (metric, str(identity))).rowcount:
            self.update_metric(metric, 1, increase=True)

    def evaluate(self, now, catalog_size=None, *, prefix=""):
        metrics = dict(self.db.execute("SELECT name, value FROM reward_metric"))
        earned = {key for key, in self.db.execute("SELECT id FROM achievement_unlock")}
        for item in ACHIEVEMENTS:
            if not item.id.startswith(prefix) or item.id in earned or (catalog_size is not None and item.minimum_catalog > catalog_size):
                continue
            if all(metrics.get(key, 0) >= threshold for key, threshold in item.thresholds):
                award = self.issue("achievement", item.id, item.name, item.shields, now)
                self.db.execute("INSERT INTO achievement_unlock VALUES (?, ?, ?)", (item.id, now, award))

    def rating(self, delta, now):
        balance, peak = map(int, self.db.execute(
            "SELECT earned_mmr, earned_peak FROM reward_profile WHERE slot = 1",
        ).fetchone())
        after = max(0, balance + delta)
        if after == balance:
            return
        self.db.execute("UPDATE reward_profile SET earned_mmr = ?, earned_peak = ? WHERE slot = 1",
                        (str(after), str(max(peak, after))))
        for threshold in THRESHOLDS[1:]:
            if balance < threshold <= after:
                rank = standing(threshold)
                name = rank["name"]
                subdivision = rank["subdivision"]
                units = 3 if subdivision == "I" else 1
                identity = f"rank.{name.lower()}.{subdivision.lower()}"
                label = f"{name} promotion" if units == 3 else f"{name} {subdivision}"
                self.issue("static", identity, label, units, now)
        if after >= ROOT_THRESHOLD:
            self.update_metric("root", 1)

    def outcome(self, result, hardcore, streak, delta, now):
        self.rating(delta, now)
        if result == "Win":
            self.update_metric("perfect", 1, increase=True)
            self.update_metric("hardcore_wins" if hardcore else "standard_wins", 1, increase=True)
            self.update_metric("perfect_hardcore", int(hardcore), increase=hardcore)
            self.update_metric("hardcore", streak)
            if hardcore and streak in HARDCORE_MILESTONES:
                cycle, = self.db.execute("SELECT cycle FROM reward_profile WHERE slot = 1").fetchone()
                self.issue("hardcore", f"{cycle}.{streak}", f"Hardcore streak ×{streak}", HARDCORE_MILESTONES[streak], now)
        elif result in DEFEATS:
            for metric in WIN_SERIES:
                self.update_metric(metric, 0)
            self.update_metric("hardcore", streak)
            if hardcore and result == "Loss":
                self.db.execute("UPDATE reward_profile SET cycle = cycle + 1 WHERE slot = 1")

    def consume(self, attempt, now, cost):
        before = self.inventory()
        if before < cost:
            raise ValueError("You do not have enough Streak Shields for this protection.")
        after = before - cost
        self.db.execute("UPDATE reward_profile SET inventory = ? WHERE slot = 1", (after,))
        self.db.execute("INSERT INTO shield_use VALUES (?, ?, ?, ?)", (attempt, now, before, after))

    def claim(self, token, target, now):
        # The caller owns the immediate transaction.
        previous = self.db.execute("SELECT target, before, after FROM reward_claim WHERE token = ?", (token,)).fetchone()
        if previous:
            if previous[0] != target:
                raise ValueError("This claim request was already used for a different reward.")
            return {"moved": previous[2] - previous[1]}
        if self.db.execute("""
            SELECT 1 FROM ranked_attempt WHERE result IS NULL
            UNION ALL SELECT 1 FROM ranked_submission LIMIT 1
        """).fetchone():
            raise ValueError("Finish the competitive attempt before claiming rewards.")
        if target is not None and not self.db.execute("SELECT 1 FROM reward_award WHERE id = ?", (target,)).fetchone():
            raise ValueError("Reward unavailable.")
        before = self.inventory()
        args = () if target is None else (target,)
        clause = "" if target is None else " AND id = ?"
        moved = self.db.execute(f"""
            SELECT COALESCE(SUM(pending), 0) FROM reward_award WHERE pending > 0{clause}
        """, args).fetchone()[0]
        after = before + moved
        self.db.execute("INSERT INTO reward_claim VALUES (?, ?, ?, ?, ?)", (token, target, now, before, after))
        self.db.execute(f"""
            INSERT INTO reward_allocation (token, award, units)
            SELECT ?, id, pending FROM reward_award WHERE pending > 0{clause}
        """, (token, *args))
        self.db.execute(f"UPDATE reward_award SET pending = 0 WHERE pending > 0{clause}", args)
        self.db.execute("UPDATE reward_profile SET inventory = ? WHERE slot = 1", (after,))
        return {"moved": after - before}

    def assistance(self, activity, now):
        self.db.execute("INSERT OR IGNORE INTO reward_assistance VALUES (?, ?)", (activity, now))

    def login(self, now):
        day = now // 86400
        if not self.db.execute("INSERT OR IGNORE INTO reward_login VALUES (?, ?)", (day, now)).rowcount:
            return
        dates = self.db.execute("SELECT day FROM reward_login WHERE day <= ? ORDER BY day DESC LIMIT 365", (day,))
        run = 0
        for (seen,) in dates:
            if day - seen != run:
                break
            run += 1
        self.update_metric("sign_in_streak", run)
        self.issue("daily", f"{day}.sign_in", DAILY[0][1], 1, now)
        self.evaluate(now, prefix="dedication.")

    def daily_counts(self, day):
        logged_in = self.db.execute("SELECT 1 FROM reward_login WHERE day = ?", (day,)).fetchone()
        completed, fast, independent = self.db.execute("""
            SELECT completed, fast, independent FROM reward_daily WHERE day = ?
        """, (day,)).fetchone() or (0, 0, 0)
        return dict(zip(("sign_in", "complete", "fast", "independent", "duty"),
                        (int(logged_in is not None), completed, fast, independent, completed)))

    def daily_completion(self, at, fast, independent, now):
        day = at // 86400
        self.db.execute("""
            INSERT INTO reward_daily VALUES (?, 1, ?, ?) ON CONFLICT (day) DO UPDATE
            SET completed = completed + 1, fast = fast + excluded.fast, independent = independent + excluded.independent
        """, (day, fast, independent))
        counts = self.daily_counts(day)
        for key, label, _, goal in DAILY[1:]:
            if counts[key] >= goal:
                self.issue("daily", f"{day}.{key}", label, 1, now)

    def timed_completion(self, rank, independent, first_check, chapter):
        started, deadline, difficulty, hardcore, captured = rank
        elapsed, limit = captured - started, deadline - started
        difficult = difficulty == "Difficult"
        for percent in (30, 40, 50):
            quick = elapsed * 100 < limit * percent
            self.update_metric(f"speed{percent}", int(quick), increase=quick)
        difficult30 = difficult and elapsed * 100 < limit * 30
        self.update_metric("difficult30", int(difficult30), increase=difficult30)
        if difficult and elapsed * 100 < limit * 20:
            self.update_metric("difficult20", 1)
        self.update_metric("independent", int(independent), increase=independent)
        if difficult and independent:
            self.update_metric("independent_difficult", 1, increase=True)
        if first_check:
            self.update_metric("clean", 1, increase=True)
            self.distinct("clean_chapters", chapter)
            if difficult:
                self.update_metric("clean_difficult", 1, increase=True)
        if hardcore:
            self.distinct("hardcore_chapters", chapter)
        if elapsed * 100 < limit * 50:
            self.distinct("speed_chapters", chapter)
        if difficult:
            self.distinct("difficult_days", captured // 86400)
            if chapter:
                self.update_metric(f"difficult.{chapter}", 1, increase=True)
        return elapsed * 100 < limit * 75

    def complete(self, progress, key, now):
        exercise = progress.activities[key]
        required = key in progress.exercises
        unit = progress.unit_by_exercise.get(key)
        chapter = progress.chapter_by_unit.get(unit["unit"]) if unit else None
        chapter_id = chapter["id"] if chapter else None
        assisted = self.db.execute("""
            SELECT 1 FROM reward_assistance WHERE activity = ?
            UNION ALL SELECT 1 FROM course_events WHERE release = ? AND exercise = ? AND event = 'hint'
            LIMIT 1
        """, (key, progress.release, key)).fetchone() is not None
        rank = self.db.execute("""
            SELECT a.started, a.deadline, a.difficulty, a.hardcore, r.captured_at,
                o.checks_complete AND o.failed = 0
            FROM ranked_attempt a JOIN ranked_result r USING (exercise)
            LEFT JOIN progress_attempt_observation o USING (exercise)
            WHERE a.exercise = ? AND r.result = 'Win'
        """, (key,)).fetchone()
        at = rank[4] if rank else now
        if not self.db.execute("""
            INSERT OR IGNORE INTO reward_completion VALUES (?, ?, ?, ?, ?, ?)
        """, (key, exercise.get("content_revision", ""), at, chapter_id, required, assisted)).rowcount:
            return
        if required:
            self.update_metric("required", 1, increase=True)
            count = self.count("required")
            if count in STATIC_COUNTS:
                self.issue("static", f"required.{count}", f"{count:,} required activities", STATIC_COUNTS[count], now)
            fast = bool(rank and self.timed_completion(rank[:5], not assisted, rank[5], chapter_id))
            self.daily_completion(at, fast, not assisted, now)
        if required and chapter and not self.count(f"chapter.{chapter_id}"):
            chapter_activities = [item["id"] for unit_key in chapter["units"]
                                  for item in progress.unit_by_id[unit_key]["exercises"]]
            if self.completed_scope(chapter_activities):
                self.issue("static", f"chapter.{chapter_id}", chapter["title"], 3, now)
                self.update_metric(f"chapter.{chapter_id}", 1)
        catalog_size = len(progress.exercises)
        complete = self.count("required") >= catalog_size and self.completed_scope(progress.activities)
        self.update_metric("catalog_complete", int(complete))
        self.evaluate(now, catalog_size)

    def completed_scope(self, activities):
        return self.db.execute("""
            SELECT 1 FROM json_each(?) AS required WHERE NOT EXISTS (
                SELECT 1 FROM reward_completion AS c WHERE c.activity = required.value
            ) LIMIT 1
        """, (json.dumps(list(activities)),)).fetchone() is None

    def status(self):
        inventory, pending, blocked = self.db.execute("""
            SELECT inventory,
                (SELECT COALESCE(SUM(pending), 0) FROM reward_award WHERE pending > 0),
                EXISTS (SELECT 1 FROM ranked_attempt WHERE result IS NULL UNION ALL SELECT 1 FROM ranked_submission)
            FROM reward_profile WHERE slot = 1
        """).fetchone()
        blocked = bool(blocked)
        return {"inventory": inventory, "pending": pending,
                "claimable": 0 if blocked else pending, "blocked": blocked}

    def overview(self, now, catalog_size, *, required_remaining=None):
        earned = {key for key, in self.db.execute("SELECT id FROM achievement_unlock")}
        achievements = [
            {"id": item.id, "name": item.name, "category": item.category, "icon": ICONS[item.category],
             "requirement": item.requirement, "shields": item.shields, "unlocked": item.id in earned}
            for item in ACHIEVEMENTS if item.minimum_catalog <= catalog_size or item.id in earned
        ]
        day = now // 86400
        counts = self.daily_counts(day)
        daily_awards = {
            identity: (award, pending) for award, identity, pending in self.db.execute("""
                SELECT id, identity, pending FROM reward_award
                WHERE source = 'daily' AND identity GLOB ?
            """, (f"{day}.*",))
        }
        return self.status() | {
            "achievements": achievements,
            "unlocked": sum(item["unlocked"] for item in achievements),
            "day": date.fromordinal(date(1970, 1, 1).toordinal() + day).isoformat(),
            "day_seconds_remaining": (day + 1) * 86400 - now,
            "daily": [{"name": name, "requirement": requirement, "goal": goal,
                       "progress": min(goal, counts[key]), "shields": 1,
                       "award": daily_awards.get(f"{day}.{key}", (None, 0))[0],
                       "pending": daily_awards.get(f"{day}.{key}", (None, 0))[1]}
                      for key, name, requirement, goal in DAILY
                      if required_remaining != 0 or key == "sign_in" or counts[key] >= goal],
            "sources": SOURCES,
        }

    def awards(self, source, after=None, *, claimed=False):
        clause = "" if after is None else " AND (earned_at, id) > (SELECT earned_at, id FROM reward_award WHERE id = ?)"
        args = (source,) if after is None else (source, after)
        condition = "pending = 0" if claimed else "pending > 0"
        rows = self.db.execute(f"""
            SELECT id, label, earned_at, units, pending, identity, score FROM reward_award
            WHERE source = ? AND {condition}{clause}
            ORDER BY earned_at, id LIMIT 21
        """, args).fetchall()
        fields = ("id", "label", "earned_at", "units", "pending", "identity", "score")
        awards = [dict(zip(fields, row)) for row in rows[:20]]
        for item in awards:
            item["reason"] = self.reason(source, item["identity"], item["label"], item["score"])
        return {"awards": awards,
                "next": rows[19][0] if len(rows) > 20 else None}

    @staticmethod
    def reason(source, identity, label, score):
        if source == "rapid_fire":
            return f"Completed a Rapid Fire round with {score}/5 correct answers."
        if source == "daily":
            key = identity.partition(".")[2]
            return next((requirement for identifier, _, requirement, _ in DAILY if identifier == key), label)
        if source == "achievement":
            return next((item.requirement for item in ACHIEVEMENTS if item.id == identity), label)
        if source == "hardcore":
            return f"Reached a Hardcore win streak of {identity.partition('.')[2]}."
        if identity.startswith("rank."):
            return f"Reached {label} through earned MMR."
        if identity.startswith("chapter."):
            return f"Completed the required activities in {label}."
        return f"Completed {label.lower()}."

    def audit(self):
        awarded, pending = self.db.execute(
            "SELECT COALESCE(SUM(units), 0), COALESCE(SUM(pending), 0) FROM reward_award",
        ).fetchone()
        claimed = self.db.execute("SELECT COALESCE(SUM(units), 0) FROM reward_allocation").fetchone()[0]
        used = self.db.execute("SELECT COALESCE(SUM(before - after), 0) FROM shield_use").fetchone()[0]
        issues = []
        if awarded != pending + claimed or self.inventory() != claimed - used:
            issues.append("Shield awards, claims and consumption do not reconcile.")
        if self.db.execute("""
            SELECT 1 FROM reward_award a LEFT JOIN reward_allocation c ON c.award = a.id
            GROUP BY a.id HAVING a.units - a.pending <> COALESCE(SUM(c.units), 0)
        """).fetchone():
            issues.append("An award differs from its claim allocations.")
        if self.db.execute("""
            SELECT 1 FROM reward_claim q LEFT JOIN reward_allocation c ON c.token = q.token
            GROUP BY q.token HAVING q.after - q.before <> COALESCE(SUM(c.units), 0)
        """).fetchone():
            issues.append("A claim differs from its inventory movement.")
        if self.db.execute("""
            SELECT 1 FROM reward_award a LEFT JOIN achievement_unlock u ON u.award = a.id
            WHERE a.source = 'achievement' AND (u.id IS NULL OR u.id <> a.identity OR u.achieved_at <> a.earned_at)
            UNION ALL
            SELECT 1 FROM achievement_unlock u LEFT JOIN reward_award a ON a.id = u.award
            WHERE a.id IS NULL OR a.source <> 'achievement' LIMIT 1
        """).fetchone():
            issues.append("Achievement unlocks and their originating awards do not reconcile.")
        return issues
