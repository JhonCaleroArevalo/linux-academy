import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
import unicodedata
from pathlib import Path

APPEARANCES = frozenset({"immersive", "standard", "minimal"})
PASSWORD_COST = 3
DUMMY_VERIFIER = (bytes(16), bytes(64), PASSWORD_COST)


def derive(password, salt, cost=1):
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=2**15, r=8, p=cost,
        maxmem=64 * 1024 * 1024,
    )


def password_verifier(password, cost=PASSWORD_COST):
    salt = secrets.token_bytes(16)
    return salt, derive(password, salt, cost)


def display_name(value):
    value = value.strip() if isinstance(value, str) else ""
    if not 1 <= len(value) <= 64 or any(unicodedata.category(char).startswith("C") for char in value):
        raise ValueError("Enter a display name of 1 to 64 characters.")
    return value


def account_username(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{2,31}", value)
            or value in {"admin", "root", "academy-web", "academy-learner"}):
        raise ValueError("Choose an available username with 3 to 32 lowercase letters, digits, hyphens or underscores, starting with a letter.")
    return value


def new_password(value, confirmation):
    if not isinstance(value, str) or not 15 <= len(value) <= 128:
        raise ValueError("Use a password of 15 to 128 characters.")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise ValueError("Enter a valid Unicode password.") from None
    if value != confirmation:
        raise ValueError("The passwords do not match.")
    return value


def generate(path, *, setup=False):
    secret = secrets.token_urlsafe(32 if setup else 24)
    if setup:
        record = {"setup": hashlib.sha256(secret.encode("ascii")).hexdigest()}
    else:
        salt, digest = password_verifier(secret, cost=1)
        record = {"salt": salt.hex(), "digest": digest.hex()}
    # Publish the entire credential at once, without replacing an existing seed.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8") as staged:
        json.dump(record, staged)
        staged.flush()
        os.fsync(staged.fileno())
        os.link(staged.name, path)
    return secret


class Sessions:
    lifetime = 8 * 60 * 60

    def __init__(self, db_path, verifier, *, extra_verifiers=None):
        from .migrations import web_accounts

        record = json.loads(verifier.read_text())
        self.setup_digest = bytes.fromhex(record["setup"]) if record.keys() == {"setup"} else None
        if self.setup_digest is not None and len(self.setup_digest) != 32:
            raise ValueError("Invalid setup credential")
        self.verifiers = {} if self.setup_digest is not None else {"learner": self.read_verifier(verifier)}
        for username, path in (extra_verifiers or {}).items():
            self.verifiers[username] = self.read_verifier(path)
        self.db = sqlite3.connect(db_path)
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY, expires INTEGER, username TEXT NOT NULL DEFAULT 'learner'
            )""")
            if "username" not in {row[1] for row in self.db.execute("PRAGMA table_info(sessions)")}:
                self.db.execute("ALTER TABLE sessions ADD COLUMN username TEXT NOT NULL DEFAULT 'learner'")
            # Test and standalone clients also instantiate Sessions without migrations.
            if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'web_account'").fetchone():
                web_accounts(self.db)
            for username in self.verifiers:
                self.db.execute("""INSERT OR IGNORE INTO web_account
                    (profile, username, display_name, appearance) VALUES (?, ?, ?, 'immersive')""",
                    (username, username, username))

    @staticmethod
    def read_verifier(path):
        record = json.loads(path.read_text())
        salt, digest = bytes.fromhex(record["salt"]), bytes.fromhex(record["digest"])
        if len(salt) != 16 or len(digest) != 64:
            raise ValueError("Invalid password verifier")
        return salt, digest

    def setup_pending(self):
        return self.setup_digest is not None and not self.db.execute(
            "SELECT 1 FROM web_account WHERE profile = 'learner'",
        ).fetchone()

    def setup_key_matches(self, key):
        return self.setup_pending() and isinstance(key, str) and key.isascii() and hmac.compare_digest(
            hashlib.sha256(key.encode("utf-8")).digest(), self.setup_digest,
        )

    def initialize_owner(self, username, name, verifier, now, initialize_profile):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not self.setup_pending():
                return False
            self.db.execute("""INSERT INTO web_account
                (profile, username, display_name, appearance, salt, digest)
                VALUES ('learner', ?, ?, 'standard', ?, ?)""", (username, name, *verifier))
            if initialize_profile:
                initialize_profile(now)
        return True

    def profile(self, username):
        row = self.db.execute("SELECT profile FROM web_account WHERE username = ? COLLATE BINARY",
                              (username,)).fetchone()
        return row[0] if row else None

    def account(self, username):
        row = self.db.execute("""SELECT username, display_name, appearance FROM web_account
            WHERE username = ? COLLATE BINARY""", (username,)).fetchone()
        return dict(zip(("username", "display_name", "appearance"), row)) if row else None

    def preferences(self, username, name, appearance):
        with self.db:
            self.db.execute("""UPDATE web_account SET display_name = COALESCE(?, display_name),
                appearance = COALESCE(?, appearance) WHERE username = ? COLLATE BINARY""",
                (name, appearance, username))
        return self.account(username)

    def password_record(self, username):
        row = self.db.execute("""SELECT profile, salt, digest FROM web_account
            WHERE username = ? COLLATE BINARY""", (username,)).fetchone()
        if not row:
            return None
        profile, salt, digest = row
        if salt is not None:
            return salt, digest, PASSWORD_COST
        legacy = self.verifiers.get(profile)
        return (*legacy, 1) if legacy else None

    @staticmethod
    def matches(password, verifier):
        salt, digest, cost = verifier or DUMMY_VERIFIER
        return hmac.compare_digest(derive(password, salt, cost), digest) and verifier is not None

    def change_password(self, username, verifier, *, keep=None):
        with self.db:
            self.db.execute("UPDATE web_account SET salt = ?, digest = ? WHERE username = ? COLLATE BINARY",
                            (*verifier, username))
            self.db.execute("DELETE FROM sessions WHERE username = ? AND token IS NOT ?", (username, keep))

    def token_digest(self, token):
        username, separator, _ = token.rpartition(".")
        if separator:
            verifier = self.verifiers.get(username)
            if verifier is None:
                return None
            return "account:" + hmac.digest(verifier[1], token.encode("utf-8"), "sha256").hex()
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    def clear(self):
        with self.db:
            self.db.execute("DELETE FROM sessions")

    def issue(self, username="learner"):
        if self.profile(username) is None:
            raise ValueError("Unknown account")
        token = secrets.token_urlsafe(32)
        if username != "learner" and username in self.verifiers:
            token = f"{username}.{token}"
        with self.db:
            self.db.execute("DELETE FROM sessions")
            self.db.execute(
                "INSERT INTO sessions (token, expires, username) VALUES (?, ?, ?)",
                (self.token_digest(token), int(time.time()) + self.lifetime, username),
            )
        return token

    def username(self, token):
        if token:
            row = self.db.execute(
                "SELECT username FROM sessions WHERE token = ? AND expires > ?",
                (self.token_digest(token), time.time()),
            ).fetchone()
            if row:
                username = row[0]
                if self.profile(username) is not None and (
                    username == "learner" or username not in self.verifiers or token.startswith(username + ".")
                ):
                    return username
        return None

    def valid(self, token):
        return self.username(token) is not None

    def revoke(self, token):
        if token:
            with self.db:
                self.db.execute("DELETE FROM sessions WHERE token = ?", (self.token_digest(token),))


def recover(database, username):
    from getpass import getpass

    if not database.is_file():
        raise SystemExit("Academy state was not found.")
    with sqlite3.connect(database) as db:
        if not db.execute("SELECT 1 FROM web_account WHERE username = ? COLLATE BINARY", (username,)).fetchone():
            raise SystemExit("No initialized account has that username.")
        password = new_password(getpass("New password: "), getpass("Confirm password: "))
        db.execute("UPDATE web_account SET salt = ?, digest = ? WHERE username = ? COLLATE BINARY",
                   (*password_verifier(password), username))
        db.execute("DELETE FROM sessions WHERE username = ?", (username,))


if __name__ == "__main__":
    import sys

    os.umask(0o077)
    try:
        if len(sys.argv) == 4 and sys.argv[1] == "--recover":
            if os.geteuid() != 0:
                raise SystemExit("Run account recovery as root with the Academy web service stopped.")
            recover(Path(sys.argv[2]), sys.argv[3])
        elif len(sys.argv) == 3 and sys.argv[1] == "--setup":
            print(generate(Path(sys.argv[2]), setup=True))
        elif len(sys.argv) == 2:
            print(generate(Path(sys.argv[1])))
        else:
            raise SystemExit("Usage: academy.auth [--setup] VERIFIER | --recover DATABASE USERNAME")
    except ValueError as error:
        raise SystemExit(str(error)) from None
