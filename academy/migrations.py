"""Transactional, ordered migrations for the Academy SQLite database."""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile


def distribution_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS distribution_rank_sets (
        release TEXT PRIMARY KEY, exercise_ids TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS distribution_state_v1 (
        slot INTEGER PRIMARY KEY CHECK (slot = 1), edition TEXT NOT NULL,
        transition INTEGER NOT NULL, welcomed INTEGER NOT NULL)""")
    for table, expected in (
        ("distribution_rank_sets", ("release", "exercise_ids")),
        ("distribution_state_v1", ("slot", "edition", "transition", "welcomed")),
    ):
        columns = tuple(row[1] for row in db.execute(f"PRAGMA table_info({table})"))
        if columns != expected:
            raise ValueError(f"Unexpected layout of {table}")


def admin_evidence_table(db):
    db.execute("CREATE TABLE admin_evidence (pending INTEGER PRIMARY KEY CHECK (pending = 1))")


def campaign_identities_table(db):
    db.execute("""CREATE TABLE campaign_identities (
        exercise TEXT PRIMARY KEY NOT NULL, position INTEGER UNIQUE CHECK (position > 0),
        review_parent TEXT CHECK (review_parent <> exercise),
        CHECK ((position IS NOT NULL) <> (review_parent IS NOT NULL))
    ) STRICT""")


def workspace_table(db):
    db.execute("""CREATE TABLE workspace_session (
        slot INTEGER PRIMARY KEY CHECK (slot = 1), exercise TEXT,
        auto_next INTEGER NOT NULL DEFAULT 0 CHECK (auto_next IN (0, 1)),
        finish INTEGER NOT NULL DEFAULT 0 CHECK (finish IN (0, 1)),
        session INTEGER NOT NULL DEFAULT 1
    ) STRICT""")
    db.execute("INSERT INTO workspace_session (slot) VALUES (1)")
    db.execute("CREATE TABLE ranked_suspended_activity (at INTEGER PRIMARY KEY) STRICT")


def evaluated_sessions_table(db):
    db.execute("""CREATE TABLE evaluated_session (
        session INTEGER PRIMARY KEY, started INTEGER, ended INTEGER, initial_mmr TEXT, final_mmr TEXT
    ) STRICT""")
    db.execute("""CREATE TABLE evaluated_completion (
        exercise TEXT PRIMARY KEY NOT NULL, completed INTEGER NOT NULL
    ) STRICT""")


def retire_legacy_access(db):
    db.execute("DROP TABLE IF EXISTS distribution_state_v1")
    db.execute("DROP TABLE IF EXISTS admin_evidence")


def auto_start_preference(db):
    db.execute("""ALTER TABLE workspace_session ADD COLUMN
        auto_start INTEGER NOT NULL DEFAULT 0 CHECK (auto_start IN (0, 1))""")


def workspace_flow(db):
    for name, declaration in (
        ("hardcore", "INTEGER NOT NULL DEFAULT 0 CHECK (hardcore IN (0, 1))"),
        ("advance", "TEXT"),
        ("advance_to", "TEXT"),
        ("exited", "INTEGER NOT NULL DEFAULT 0 CHECK (exited IN (0, 1))"),
    ):
        db.execute(f"ALTER TABLE workspace_session ADD COLUMN {name} {declaration}")


def attempt_observations(db):
    db.execute("""CREATE TABLE progress_attempt_observation (
        exercise TEXT PRIMARY KEY NOT NULL,
        initial_hints INTEGER NOT NULL CHECK (initial_hints >= 0),
        hints INTEGER NOT NULL DEFAULT 0 CHECK (hints >= 0),
        failed INTEGER NOT NULL DEFAULT 0 CHECK (failed >= 0),
        checks_complete INTEGER NOT NULL DEFAULT 1 CHECK (checks_complete IN (0, 1))
    ) STRICT""")
    db.execute("""CREATE TABLE progress_verified_curriculum (
        exercise TEXT NOT NULL, revision TEXT NOT NULL, verified INTEGER NOT NULL,
        competencies TEXT NOT NULL, PRIMARY KEY (exercise, revision, verified)
    ) STRICT""")


def exercise_replay(db):
    db.execute("""CREATE TABLE course_replay (
        release TEXT NOT NULL, exercise TEXT NOT NULL,
        work TEXT, cleanup TEXT, PRIMARY KEY (release, exercise)
    ) STRICT""")


def professional_progress(db):
    db.execute("""CREATE TABLE curriculum_grants (
        kind TEXT NOT NULL CHECK (kind IN ('activity', 'chapter')),
        identity TEXT NOT NULL, PRIMARY KEY (kind, identity)
    ) STRICT""")
    db.execute("""ALTER TABLE campaign_identities ADD COLUMN protected_intro INTEGER NOT NULL DEFAULT 0
        CHECK (protected_intro IN (0, 1) AND (position IS NOT NULL OR protected_intro = 0))""")
    db.execute("UPDATE campaign_identities SET protected_intro = 1 WHERE position <= 20")
    db.execute("ALTER TABLE workspace_session ADD COLUMN advance_revision TEXT")


def web_accounts(db):
    db.execute("""CREATE TABLE web_account (
        profile TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        display_name TEXT NOT NULL, appearance TEXT NOT NULL
            CHECK (appearance IN ('immersive', 'standard', 'minimal')),
        salt BLOB, digest BLOB, CHECK ((salt IS NULL) = (digest IS NULL))
    ) STRICT""")


def streak_shields(db):
    from .ranked_state import require_fresh_ranked_schema

    require_fresh_ranked_schema(db)


def rapid_fire_awards(db):
    from .rewards import AWARD_TABLE

    columns = {row[1] for row in db.execute("PRAGMA table_info(reward_award)")}
    if not columns or "score" in columns:
        return
    require_idle_ranked(db)
    db.execute(AWARD_TABLE.replace("reward_award", "reward_award_next", 1))
    fields = "id, source, identity, label, earned_at, units, pending"
    db.execute(f"INSERT INTO reward_award_next ({fields}) SELECT {fields} FROM reward_award")
    db.execute("DROP TABLE reward_award")
    db.execute("ALTER TABLE reward_award_next RENAME TO reward_award")
    db.execute("CREATE INDEX reward_pending ON reward_award(earned_at, id) WHERE pending > 0")
    db.execute("CREATE INDEX reward_pending_source ON reward_award(source, earned_at, id) WHERE pending > 0")
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Reward allocations failed the schema update integrity check.")


def progressive_protection(db):
    require_idle_ranked(db)
    constraints = {
        "reward_profile": {"inventory BETWEEN 0 AND 5": "inventory >= 0"},
        "reward_claim": {"before BETWEEN 0 AND 5": "before >= 0", "after BETWEEN before AND 5": "after >= before"},
        "reward_allocation": {"units BETWEEN 1 AND 5": "units > 0"},
        "shield_use": {"before BETWEEN 1 AND 5": "before > 0",
                       "after = before - 1": "after >= 0 AND before - after IN (1, 2, 3, 4, 8, 16, 32)"},
        "ranked_attempt": {"starting_shields BETWEEN 0 AND 5": "starting_shields >= 0"},
    }
    for table, changes in constraints.items():
        row = db.execute("SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = ?", (table,)).fetchone()
        if not row:
            continue
        definition = row[0]
        for old, new in changes.items():
            definition = definition.replace(old, new)
        if definition == row[0]:
            continue
        indexes = db.execute("SELECT sql FROM sqlite_schema WHERE type = 'index' AND tbl_name = ? AND sql IS NOT NULL",
                             (table,)).fetchall()
        replacement = table + "_expanded"
        db.execute(definition.replace("CREATE TABLE " + table, "CREATE TABLE " + replacement, 1))
        db.execute(f"INSERT INTO {replacement} SELECT * FROM {table}")
        db.execute(f"DROP TABLE {table}")
        db.execute(f"ALTER TABLE {replacement} RENAME TO {table}")
        for index, in indexes:
            db.execute(index)
    if db.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("Shield ledger links failed the schema update integrity check.")


MIGRATIONS = (distribution_tables, admin_evidence_table, campaign_identities_table, workspace_table,
              evaluated_sessions_table, retire_legacy_access, auto_start_preference, workspace_flow,
              attempt_observations, exercise_replay, professional_progress, web_accounts, streak_shields, rapid_fire_awards,
              progressive_protection)


def require_idle_ranked(db):
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE name IN ('ranked_attempt', 'ranked_submission', 'ranked_receipt')"
    )}
    active = "ranked_attempt" in tables and db.execute("SELECT 1 FROM ranked_attempt WHERE result IS NULL").fetchone()
    pending = "ranked_submission" in tables and db.execute("SELECT 1 FROM ranked_submission").fetchone()
    receipt = "ranked_receipt" in tables and db.execute("SELECT 1 FROM ranked_receipt").fetchone()
    if active or pending or receipt:
        raise RuntimeError("Finish active timed attempts and pending captures before updating Academy.")


def migrate(path):
    path = Path(path)
    existing = path.exists() and path.stat().st_size > 0
    backup = None
    with closing(sqlite3.connect(path)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= len(MIGRATIONS):
                raise ValueError(f"Unsupported schema {version}")
            if existing and version < len(MIGRATIONS):
                backups = path.parent / "schema-backups"
                backups.mkdir(mode=0o700, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=backups, prefix=f"schema-{version}-", suffix=".sqlite",
                                                 delete=False) as snapshot:
                    backup = Path(snapshot.name)
                try:
                    with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(backup)) as target:
                        source.backup(target)
                        if target.execute("PRAGMA quick_check").fetchone() != ("ok",):
                            raise ValueError("SQLite backup failed its integrity check")
                except BaseException:
                    backup.unlink(missing_ok=True)
                    backup = None
                    raise
            for step, migration in enumerate(MIGRATIONS[version:], version + 1):
                migration(db)
                db.execute(f"PRAGMA user_version = {step}")
            db.commit()
        except (sqlite3.Error, OSError, ValueError) as exc:
            db.rollback()
            raise RuntimeError(f"SQLite migration failed for {path}. Backup: {backup or 'none'}. {exc}") from exc


if __name__ == "__main__":
    import os

    migrate(Path(os.environ["STATE_DIRECTORY"]) / "academy.sqlite")
