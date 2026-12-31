"""Persistent settlement for Ranked assessments."""

from contextlib import contextmanager
import uuid
import json

from .ranked_analytics import report
from . import rewards

from .ranked_rules import (
    DECAY_PER_DAY, MAX_SHIELD_REDUCTION, abandonment_loss, decay_intervals, multiplier_tenths,
    protection_cost, reward, shield_reduction, standing, terms,
)


def initialize(db):
    from .rapid_fire import initialize as initialize_rapid_fire

    require_fresh_ranked_schema(db)
    db.execute("PRAGMA foreign_keys = ON")
    with (db if db.in_transaction else transaction(db)):
        db.execute("""
            CREATE TABLE IF NOT EXISTS ranked_account (
                slot INTEGER PRIMARY KEY CHECK(slot = 1), activated INTEGER NOT NULL,
                mmr TEXT NOT NULL DEFAULT '0', peak TEXT NOT NULL DEFAULT '0',
                streak INTEGER NOT NULL DEFAULT 0, longest INTEGER NOT NULL DEFAULT 0,
                last_activity INTEGER, decay_days INTEGER NOT NULL DEFAULT 0,
                wins INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0,
                streak_shields_used INTEGER NOT NULL DEFAULT 0
                    CHECK(typeof(streak_shields_used) = 'integer' AND streak_shields_used >= 0)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS ranked_attempt (
                exercise TEXT PRIMARY KEY NOT NULL, attempt_id TEXT UNIQUE NOT NULL, revision TEXT NOT NULL,
                difficulty TEXT NOT NULL, hardcore INTEGER NOT NULL CHECK(hardcore IN (0, 1)),
                started INTEGER NOT NULL, deadline INTEGER NOT NULL,
                version INTEGER NOT NULL, win INTEGER NOT NULL, loss INTEGER NOT NULL,
                previous_streak INTEGER NOT NULL, starting_shields INTEGER NOT NULL CHECK(starting_shields >= 0),
                result TEXT CHECK(result IN ('Win', 'Loss', 'Void', 'Protected Defeat')),
                title TEXT NOT NULL, unit TEXT, competencies TEXT NOT NULL, session INTEGER NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS ranked_work (
                exercise TEXT PRIMARY KEY NOT NULL, name TEXT NOT NULL, device INTEGER NOT NULL,
                inode INTEGER NOT NULL, ready INTEGER NOT NULL DEFAULT 0 CHECK (ready IN (0, 1))
            ) STRICT
        """)
        db.execute("CREATE INDEX IF NOT EXISTS ranked_attempt_session ON ranked_attempt (session, started)")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS ranked_active ON ranked_attempt ((1)) WHERE result IS NULL")
        db.execute("""
            CREATE TABLE IF NOT EXISTS ranked_receipt (
                exercise TEXT PRIMARY KEY NOT NULL, revision TEXT NOT NULL, captured_at INTEGER NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS ranked_submission (
                token TEXT PRIMARY KEY NOT NULL, exercise TEXT NOT NULL UNIQUE,
                revision TEXT NOT NULL, started INTEGER NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS ranked_result (
                sequence INTEGER PRIMARY KEY, exercise TEXT UNIQUE,
                at INTEGER NOT NULL, result TEXT NOT NULL, reason TEXT NOT NULL,
                before TEXT NOT NULL, nominal TEXT NOT NULL, effective TEXT NOT NULL,
                after TEXT NOT NULL, streak INTEGER NOT NULL, captured_at INTEGER, previous_streak INTEGER,
                streak_shields_used INTEGER CHECK(streak_shields_used IS NULL OR
                    (typeof(streak_shields_used) = 'integer' AND streak_shields_used >= 0))
            )
        """)

        for table, declaration in (
            ("ranked_account", "INTEGER NOT NULL DEFAULT 0"),
            ("ranked_result", "INTEGER"),
        ):
            if "streak_shields_used" not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"""ALTER TABLE {table} ADD COLUMN streak_shields_used
                    {declaration} CHECK(streak_shields_used IS NULL OR
                    (typeof(streak_shields_used) = 'integer' AND streak_shields_used >= 0))""")
        db.execute("CREATE INDEX IF NOT EXISTS ranked_result_time ON ranked_result (at, sequence)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS ranked_timeout_choice (
                attempt TEXT PRIMARY KEY REFERENCES ranked_attempt(attempt_id), noticed INTEGER NOT NULL
            ) STRICT
        """)
        rewards.initialize(db)
        initialize_rapid_fire(db)
    db.execute("PRAGMA foreign_keys = ON")


def require_fresh_ranked_schema(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(ranked_attempt)")}
    if columns and "attempt_id" not in columns:
        raise ValueError("Streak Shields requires a clean Academy database for this release.")


@contextmanager
def transaction(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        yield


class RankedState:
    def __init__(self, db):
        self.db = db
        self.rewards = rewards.Rewards(db)

    def create_profile(self, now, progress=None):
        with transaction(self.db):
            if self.insert_profile(now) and progress is not None:
                progress.archive_academic_standing()

    def insert_profile(self, now):
        # The caller owns the transaction. The historical column starts the decay baseline.
        return self.db.execute(
            "INSERT OR IGNORE INTO ranked_account (slot, activated) VALUES (1, ?)", (now,),
        ).rowcount

    def has_profile(self):
        return self.db.execute("SELECT 1 FROM ranked_account WHERE slot = 1").fetchone() is not None

    def attempt(self, exercise=None):
        fields = "exercise, attempt_id, revision, difficulty, hardcore, started, deadline, result, win, version"
        if exercise is None:
            row = self.db.execute(f"SELECT {fields} FROM ranked_attempt WHERE result IS NULL").fetchone()
        else:
            row = self.db.execute(f"SELECT {fields} FROM ranked_attempt WHERE exercise = ?", (exercise,)).fetchone()
        return dict(zip(fields.split(", "), row)) if row else None

    def work(self, key):
        row = self.db.execute("SELECT name, device, inode, ready FROM ranked_work WHERE exercise = ?", (key,)).fetchone()
        return dict(zip(("name", "device", "inode", "ready"), row)) if row else None

    def work_ready(self, key, work):
        with self.db:
            self.db.execute("UPDATE ranked_work SET device = ?, inode = ?, ready = 1 WHERE exercise = ? AND name = ?",
                            (work["device"], work["inode"], key, work["name"]))

    def outcome(self, key):
        row = self.db.execute("SELECT result, reason FROM ranked_result WHERE exercise = ?", (key,)).fetchone()
        return {"result": row[0], "reason": row[1]} if row else None

    def abandonment(self, key, now):
        row = self.db.execute("""
            SELECT a.loss, a.version, a.hardcore, p.mmr, p.streak
            FROM ranked_attempt a CROSS JOIN ranked_account p
            WHERE a.exercise = ? AND a.result IS NULL AND a.deadline > ?
            AND NOT EXISTS (SELECT 1 FROM ranked_timeout_choice WHERE attempt = a.attempt_id)
        """, (key, now)).fetchone()
        if not row:
            return None
        loss, version, hardcore, balance, streak = row
        nominal = abandonment_loss(loss, version)
        before = int(balance)
        after = max(0, before - nominal)
        return {"penalty": nominal, "effective_loss": str(before - after), "remaining_mmr": str(after),
                "hardcore": bool(hardcore), "streak": streak}

    def account(self):
        row = self.db.execute("""
            SELECT mmr, peak, streak, longest, wins, losses, streak_shields_used FROM ranked_account WHERE slot = 1
        """).fetchone()
        if row is None:
            return None
        mmr, peak, streak, longest, wins, losses, used = row
        return {"mmr": mmr, "peak": peak, "rank": standing(int(mmr)), "streak": streak,
                "longest": longest, "wins": wins, "losses": losses,
                "multiplier_tenths": multiplier_tenths(streak),
                "streak_shields_used": used, "next_protection_cost": protection_cost(used),
                "streak_bonus_reduction": shield_reduction(used),
                "win_rate": wins / (wins + losses) if wins + losses else None}

    def history(self, before=None):
        query = """
            SELECT ledger.sequence, ledger.exercise, ledger.at, ledger.result, ledger.reason, ledger.before, ledger.nominal, ledger.effective, ledger.after,
                   ledger.streak, attempt.title, attempt.difficulty, attempt.hardcore, attempt.version,
                   attempt.attempt_id, attempt.deadline, ledger.previous_streak,
                   shield.before, shield.after, COALESCE(shield.before - shield.after, 0),
                   ledger.streak_shields_used
            FROM ranked_result AS ledger LEFT JOIN ranked_attempt AS attempt USING (exercise)
            LEFT JOIN shield_use AS shield ON shield.attempt = attempt.attempt_id
        """
        if before is None:
            rows = self.db.execute(query + " ORDER BY sequence DESC LIMIT 50")
        else:
            rows = self.db.execute(query + " WHERE sequence < ? ORDER BY sequence DESC LIMIT 50", (before,))
        return [dict(zip(("sequence", "exercise", "at", "result", "reason", "before", "nominal", "effective", "after",
                          "streak", "title", "difficulty", "hardcore", "version", "attempt_id", "deadline", "previous_streak",
                          "shields_before", "shields_after", "shields_used", "streak_shields_used"), row))
                for row in rows]

    def analytics(self, section, now, offset, days, session, reviews):
        return report(self.db, section, now, offset, days, session, reviews)

    def audit(self):
        """Compare rating, peak and outcome totals against the immutable ledger."""
        current = self.account()
        if current is None:
            return []
        issues = []
        mmr = peak = wins = losses = 0
        earned = earned_peak = used = 0
        rows = self.db.execute("""
            SELECT r.sequence, r.result, r.before, r.nominal, r.effective, r.after, r.streak,
                   r.streak_shields_used, a.hardcore, a.win, a.version
            FROM ranked_result r LEFT JOIN ranked_attempt a USING (exercise) ORDER BY r.sequence
        """)
        for sequence, result, before, nominal, effective, after, streak, snapshot, hardcore, win, version in rows:
            try:
                before, nominal, effective, after = map(int, (before, nominal, effective, after))
            except ValueError:
                issues.append(f"Transaction {sequence} contains an invalid integer.")
                continue
            expected = max(0, mmr + nominal)
            if before != mmr or after != expected or effective != expected - mmr:
                issues.append(f"Transaction {sequence} does not reconcile with the preceding balance.")
            mmr = expected
            peak = max(peak, mmr)
            wins += result == "Win"
            losses += result in rewards.DEFEATS
            if result in ("Win", "Loss", "Protected Defeat", "Decay"):
                earned = max(0, earned + nominal)
                earned_peak = max(earned_peak, earned)
            if version is not None and version >= 4 and snapshot is None:
                issues.append(f"Transaction {sequence} is missing its streak shield count.")
            if snapshot is not None:
                if result == "Protected Defeat":
                    used += 1
                elif result == "Loss" or (result == "Win" and not hardcore):
                    used = 0
                if snapshot != used:
                    issues.append(f"Transaction {sequence} has an inconsistent streak shield count.")
                if result == "Win" and hardcore and nominal != reward(win, streak, version, shields_used=used):
                    issues.append(f"Transaction {sequence} has an inconsistent Hardcore win reward.")
        if current["streak_shields_used"] != used:
            issues.append("Account streak shield count differs from the ledger.")
        if self.db.execute("SELECT earned_mmr, earned_peak FROM reward_profile WHERE slot = 1").fetchone() != (
            str(earned), str(earned_peak),
        ):
            issues.append("Earned standings differ from genuine competitive results.")
        for key, expected in (("mmr", str(mmr)), ("peak", str(peak)), ("wins", wins), ("losses", losses)):
            if current[key] != expected:
                issues.append(f"Account {key} differs from the ledger.")
        if self.db.execute("""
            SELECT 1 FROM ranked_attempt LEFT JOIN ranked_result USING (exercise)
            WHERE ranked_attempt.result IS NOT ranked_result.result LIMIT 1
        """).fetchone():
            issues.append("Attempt and ledger results differ.")
        if self.db.execute("""
            SELECT 1 FROM ranked_attempt a LEFT JOIN shield_use s ON s.attempt = a.attempt_id
            WHERE (a.result IS 'Protected Defeat') <> (s.attempt IS NOT NULL) LIMIT 1
        """).fetchone():
            issues.append("A shield use differs from the competitive outcome.")
        if self.db.execute("""
            SELECT 1 FROM ranked_result WHERE result = 'Protected Defeat'
            AND (before <> after OR nominal <> '0' OR previous_streak IS NOT streak OR reason <> 'expired')
        """).fetchone():
            issues.append("A protected defeat changed its competitive state.")
        return issues + self.rewards.audit()

    def apply_decay(self, now, *, authenticated_activity=False):
        """Advance the inactivity cursor once, even when MMR is already zero."""
        with transaction(self.db):
            account = self.db.execute("""
                SELECT COALESCE(last_activity, activated), decay_days, mmr, streak FROM ranked_account WHERE slot = 1
            """).fetchone()
            if account is None:
                return
            baseline, processed, before, streak = account
            days = max(processed, decay_intervals(now - baseline))
            if days > processed:
                nominal = -(days - processed) * DECAY_PER_DAY
                after = max(0, int(before) + nominal)
                self.db.execute("""
                    INSERT INTO ranked_result (exercise, at, result, reason, before, nominal, effective, after, streak)
                    VALUES (NULL, ?, 'Decay', 'inactivity', ?, ?, ?, ?, ?)
                """, (now, before, str(nominal), str(after - int(before)), str(after), streak))
                self.db.execute("UPDATE ranked_account SET mmr = ?, decay_days = ? WHERE slot = 1",
                                (str(after), days))
                self.rewards.rating(nominal, now)
            if authenticated_activity and now >= baseline:
                self.db.execute("UPDATE ranked_account SET last_activity = ?, decay_days = 0 WHERE slot = 1",
                                (now,))

    def restore_suspended_activity(self):
        times = self.db.execute("SELECT at FROM ranked_suspended_activity ORDER BY at").fetchall()
        for (at,) in times:
            self.apply_decay(at, authenticated_activity=True)
            with self.db:
                self.db.execute("DELETE FROM ranked_suspended_activity WHERE at = ?", (at,))

    def expire(self, now):
        row = self.db.execute("""
            SELECT exercise FROM ranked_attempt WHERE result IS NULL AND deadline <= ?
            AND NOT EXISTS (SELECT 1 FROM ranked_work WHERE ranked_work.exercise = ranked_attempt.exercise AND ready = 0)
            AND NOT EXISTS (SELECT 1 FROM ranked_receipt WHERE ranked_receipt.exercise = ranked_attempt.exercise)
            AND NOT EXISTS (SELECT 1 FROM ranked_submission WHERE ranked_submission.exercise = ranked_attempt.exercise)
            AND NOT EXISTS (SELECT 1 FROM ranked_timeout_choice WHERE attempt = ranked_attempt.attempt_id)
        """, (now,)).fetchone()
        return bool(row and self.settle(row[0], now, "expired"))

    def begin_submission(self, attempt, now):
        token = uuid.uuid4().hex
        with transaction(self.db):
            inserted = self.db.execute("""
                INSERT INTO ranked_submission
                    SELECT ?, a.exercise, a.revision, ? FROM ranked_attempt AS a
                    WHERE a.attempt_id = ? AND a.result IS NULL AND a.deadline > ?
                    AND NOT EXISTS (SELECT 1 FROM ranked_timeout_choice WHERE attempt = a.attempt_id)
            """, (token, now, attempt["attempt_id"], now)).rowcount
            if not inserted:
                raise ValueError("The attempt has expired.")
        return token

    def pending_submission(self):
        return self.db.execute("SELECT token, exercise, revision, started FROM ranked_submission").fetchone()

    def finish_submission(self, token):
        with transaction(self.db):
            self.db.execute("DELETE FROM ranked_submission WHERE token = ?", (token,))

    def save_receipt(self, exercise, revision, captured_at, *, on_save=None):
        """Persist an accepted capture received over the trusted validator socket."""
        if type(captured_at) is not int:
            return False
        with transaction(self.db):
            row = self.db.execute("""
                INSERT OR IGNORE INTO ranked_receipt
                SELECT exercise, revision, ? FROM ranked_attempt
                WHERE exercise = ? AND revision = ? AND result IS NULL
                AND started <= ? AND ? < deadline
                AND NOT EXISTS (SELECT 1 FROM ranked_timeout_choice WHERE attempt = ranked_attempt.attempt_id)
            """, (captured_at, exercise, revision, captured_at, captured_at))
            if row.rowcount and on_save is not None:
                on_save()
            return bool(row.rowcount)

    def recover_receipt(self, now, complete):
        receipt = self.db.execute("""
            SELECT receipt.exercise, receipt.captured_at
            FROM ranked_receipt AS receipt JOIN ranked_attempt AS attempt
                ON receipt.exercise = attempt.exercise AND receipt.revision = attempt.revision
            WHERE attempt.result IS NULL
        """).fetchone()
        if receipt is None:
            return False
        key, captured_at = receipt
        return self.settle(key, now, "verified", captured_at=captured_at, complete=lambda: complete(key))

    def start(self, exercise, now, hardcore=False, unit=None, *, skills=(), session=1, blocked=None,
              record_session=False, work=None, on_start=None, scoring=None):
        evaluation = exercise["evaluation"]
        if scoring is None:
            scoring = terms(evaluation, hardcore)
        with transaction(self.db):
            if blocked and blocked():
                raise ValueError("The academy is being updated.")
            account = self.db.execute("SELECT streak FROM ranked_account WHERE slot = 1").fetchone()
            if account is None:
                raise ValueError("No assessment profile is available.")
            self.db.execute("""
                INSERT INTO ranked_attempt (exercise, attempt_id, revision, difficulty, hardcore, started, deadline,
                    version, win, loss, previous_streak, starting_shields, title, unit, competencies, session)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (exercise["id"], uuid.uuid4().hex, exercise["content_revision"], evaluation["difficulty"], hardcore,
                  now, now + scoring.seconds, scoring.version, scoring.win, scoring.loss, account[0], self.rewards.inventory(),
                  exercise.get("title", exercise["id"]), unit, json.dumps(skills), session))
            if record_session:
                self.db.execute("""
                    INSERT OR IGNORE INTO evaluated_session (session, started, initial_mmr)
                    SELECT ?, ?, mmr FROM ranked_account WHERE NOT EXISTS (
                        SELECT 1 FROM ranked_attempt WHERE session = ? AND exercise <> ?
                    )
                """, (session, now, session, exercise["id"]))
            if work:
                self.db.execute("INSERT INTO ranked_work (exercise, name, device, inode) VALUES (?, ?, ?, ?)",
                                (exercise["id"], work["name"], work["device"], work["inode"]))
            if on_start:
                on_start()
            if not hardcore:
                # A technical Void restores the prior streak. Clear its shield count only on a final Standard result.
                self.db.execute("UPDATE ranked_account SET streak = 0 WHERE slot = 1")

    def shield_choice(self):
        row = self.db.execute("""
            SELECT a.attempt_id, a.exercise, a.deadline, a.loss, p.mmr, p.streak, i.inventory, p.streak_shields_used
            FROM ranked_timeout_choice c JOIN ranked_attempt a ON a.attempt_id = c.attempt
            CROSS JOIN ranked_account p CROSS JOIN reward_profile i WHERE a.result IS NULL
        """).fetchone()
        if not row:
            return None
        attempt, exercise, deadline, loss, mmr, streak, inventory, used = row
        cost = protection_cost(used)
        current, after = shield_reduction(used), shield_reduction(used + 1)
        return {"attempt_id": attempt, "exercise": exercise, "deadline": deadline, "mmr": mmr, "streak": streak,
                "penalty": loss, "effective_loss": str(min(int(mmr), loss)), "inventory": inventory,
                "cost": cost, "can_protect": inventory >= cost, "protected_defeats": used,
                "remaining": inventory - cost if inventory >= cost else None, "streak_bonus_reduction": current,
                "streak_bonus_reduction_after": after, "streak_bonus_at_cap": after == MAX_SHIELD_REDUCTION}

    def choose_shield(self, attempt_id, decision, quote, now):
        if decision not in ("protect", "defeat"):
            raise ValueError("Choose how to resolve the timeout.")
        with transaction(self.db):
            row = self.db.execute("SELECT exercise, result FROM ranked_attempt WHERE attempt_id = ?", (attempt_id,)).fetchone()
            if not row:
                return None
            exercise, result = row
            if result:
                return self.outcome(exercise)
            choice = self.shield_choice()
            if not choice or choice["attempt_id"] != attempt_id:
                raise ValueError("There is no protection decision for this attempt.")
            if quote != choice["mmr"]:
                raise ValueError("The rating changed. Review the current protection quote.")
            if not self._settle(exercise, now, "expired", decision=decision):
                raise ValueError("Wait for the current evaluation to finish.")
            return self.outcome(exercise)

    def settle(self, exercise, now, reason, *, captured_at=None, incident=None, complete=None):
        """Settle using trusted validator timing or a verified server incident."""
        with transaction(self.db):
            return self._settle(exercise, now, reason, captured_at=captured_at, incident=incident, complete=complete)

    def _settle(self, exercise, now, reason, *, captured_at=None, incident=None, complete=None, decision=None):
        attempt = self.db.execute("""
            SELECT hardcore, started, deadline, win, loss, previous_streak, version, attempt_id
            FROM ranked_attempt WHERE exercise = ? AND result IS NULL
        """, (exercise,)).fetchone()
        if not attempt:
            return False
        hardcore, started, deadline, win, loss, previous_streak, version, attempt_id = attempt
        awaiting_choice = self.db.execute("SELECT 1 FROM ranked_timeout_choice WHERE attempt = ?", (attempt_id,)).fetchone()
        if awaiting_choice and decision is None:
            return False
        if reason in ("expired", "abandoned") and self.db.execute(
            "SELECT 1 FROM ranked_work WHERE exercise = ? AND ready = 0", (exercise,),
        ).fetchone():
            return False
        receipt = self.db.execute("SELECT captured_at FROM ranked_receipt WHERE exercise = ?", (exercise,)).fetchone()
        if receipt is not None:
            if complete is None:
                return False
            reason, captured_at = "verified", receipt[0]
        elif reason not in ("server fault", "checked") and self.db.execute(
            "SELECT 1 FROM ranked_submission WHERE exercise = ?", (exercise,),
        ).fetchone():
            return False
        before, peak, streak, longest, used = self.db.execute(
            "SELECT mmr, peak, streak, longest, streak_shields_used FROM ranked_account WHERE slot = 1"
        ).fetchone()
        before, peak = int(before), int(peak)
        streak_before = streak
        if reason == "verified" and captured_at is not None and started <= captured_at < deadline:
            result = "Win"
            streak += hardcore
            if hardcore:
                delta = reward(win, streak, version, shields_used=used)
            else:
                delta, used = win, 0
        elif reason == "server fault" and incident:
            result, delta, streak = "Void", 0, previous_streak
            reason = incident
        elif awaiting_choice or now >= deadline or reason == "abandoned":
            reason = "expired" if now >= deadline or awaiting_choice else "abandoned"
            if reason == "expired" and hardcore and decision is None:
                self.db.execute("INSERT INTO ranked_timeout_choice VALUES (?, ?)", (attempt_id, now))
                return False
            if decision == "protect":
                self.rewards.consume(attempt_id, now, protection_cost(used))
                result, delta = "Protected Defeat", 0
                used += 1
            else:
                result = "Loss"
                delta = -(abandonment_loss(loss, version) if reason == "abandoned" else loss)
                streak, used = 0, 0
        else:
            return False
        after = max(0, before + delta)
        self.db.execute("UPDATE ranked_attempt SET result = ? WHERE exercise = ?", (result, exercise))
        self.db.execute("""
            UPDATE ranked_account SET mmr = ?, peak = ?, streak = ?, longest = ?, streak_shields_used = ?,
                wins = wins + ?, losses = losses + ? WHERE slot = 1
        """, (str(after), str(max(peak, after)), streak, max(longest, streak), used,
              result == "Win", result in rewards.DEFEATS))
        self.db.execute("""
            INSERT INTO ranked_result (exercise, at, result, reason, before, nominal, effective, after, streak,
                captured_at, previous_streak, streak_shields_used)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (exercise, now, result, reason, str(before), str(delta), str(after - before), str(after), streak,
              captured_at if result == "Win" else None, streak_before, used))
        self.rewards.outcome(result, bool(hardcore), streak, delta, now)
        if result == "Win" and complete is not None:
            complete()
        self.db.execute("DELETE FROM ranked_receipt WHERE exercise = ?", (exercise,))
        self.db.execute("DELETE FROM ranked_timeout_choice WHERE attempt = ?", (attempt_id,))
        return True


if __name__ == "__main__":
    import argparse
    from contextlib import closing
    from pathlib import Path
    import sqlite3

    arguments = argparse.ArgumentParser(description="Check the Ranked ledger and account balances.")
    arguments.add_argument("database", type=Path)
    path = arguments.parse_args().database.resolve().as_uri()
    with closing(sqlite3.connect(path + "?mode=ro", uri=True)) as db, db:
        db.execute("BEGIN")
        issues = RankedState(db).audit()
    print("\n".join(issues) if issues else "Ranked ledger reconciles.")
    raise SystemExit(bool(issues))
