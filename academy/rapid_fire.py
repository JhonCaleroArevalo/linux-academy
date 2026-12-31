"""Account-local Rapid Fire rounds and transactional settlement."""

from functools import cache
from hashlib import sha256
import json
from pathlib import Path
import random
import re
import time
from uuid import uuid4

from .ranked_state import transaction

BANK = Path(__file__).with_name("rapid_fire_bank")
QUOTAS = {
    "Linux Fundamentals": 50, "Filesystems": 70, "Permissions & Ownership": 70,
    "Bash & Shell": 80, "Text Processing": 60, "Process Management": 60, "Networking": 100,
    "Routing & Subnetting": 90, "Storage & LVM": 70, "Systemd & Services": 60,
    "Linux Security": 60, "Netfilter & Firewalls": 70, "SSH & Remote Access": 40,
    "Kernel & System Architecture": 40, "Troubleshooting": 80,
}
DIFFICULTIES = ("foundational", "intermediate", "advanced")
AWARDS = (0, 0, 1, 2, 2, 3)
DURATION = 40_000
RANDOM = random.SystemRandom()


def load_bank(path, *, certified=True):
    if path.is_dir():
        manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        if manifest["format"] != 1 or not manifest["revision"].strip() or set(manifest["categories"]) != set(QUOTAS):
            raise ValueError("Invalid Rapid Fire bank manifest.")
        rows = []
        revision = sha256()
        files = manifest["categories"]
        if len(set(files.values())) != len(QUOTAS):
            raise ValueError("Repeated Rapid Fire category filename.")
        for category in QUOTAS:
            name = files[category]
            if not re.fullmatch(r"[a-z][a-z0-9-]*\.json", name) or name == "manifest.json":
                raise ValueError("Invalid Rapid Fire category filename.")
            raw = (path / name).read_bytes()
            revision.update(raw)
            entries = json.loads(raw)
            if any(item["category"] != category for item in entries):
                raise ValueError(f"Rapid Fire category mismatch for {name}.")
            rows.extend(entries)
        if revision.hexdigest() != manifest["revision"]:
            raise ValueError("Rapid Fire revision does not match the question bank.")
    else:
        rows = json.loads(path.read_text(encoding="utf-8"))
    ids, prompts, counts = set(), set(), dict.fromkeys(QUOTAS, 0)
    for row in rows:
        identifier, prompt = row["id"], row["prompt"]
        normalized = " ".join(prompt.casefold().split())
        options = row["options"]
        if (not re.fullmatch(r"RF-[0-9]{4,}", identifier) or identifier in ids
                or not normalized or normalized in prompts or row["difficulty"] not in DIFFICULTIES
                or row["category"] not in QUOTAS or not row["explanation"].strip()
                or len(options) != 4 or len({" ".join(text.split()) for text in options}) != 4
                or not all(text.strip() for text in options) or type(row["answer"]) is not int
                or row["answer"] not in range(4) or not row["references"]
                or (certified and (type(row.get("revision")) is not int or row["revision"] < 1))):
            raise ValueError(f"Invalid Rapid Fire bank entry {identifier}.")
        ids.add(identifier)
        prompts.add(normalized)
        counts[row["category"]] += 1
    if len(rows) < 5 or (certified and counts != QUOTAS):
        raise ValueError("Rapid Fire bank does not meet the publication quotas.")
    return tuple(rows)


@cache
def published_bank():
    return load_bank(BANK) if BANK.is_dir() else None


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rapid_round (
        sequence INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, previous TEXT NOT NULL UNIQUE,
        started INTEGER NOT NULL, deadline INTEGER NOT NULL CHECK (deadline = started + 40000),
        finished INTEGER, score INTEGER CHECK (score BETWEEN 0 AND 5), question_data TEXT NOT NULL,
        answers TEXT NOT NULL DEFAULT '[null,null,null,null,null]',
        versions TEXT NOT NULL DEFAULT '[0,0,0,0,0]',
        CHECK ((finished IS NULL) = (score IS NULL))
    ) STRICT""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS rapid_active ON rapid_round ((1)) WHERE finished IS NULL")
    db.execute("""CREATE TABLE IF NOT EXISTS rapid_rotation (
        question TEXT PRIMARY KEY, cycle INTEGER NOT NULL, sequence INTEGER NOT NULL
    ) STRICT""")


class RapidFire:
    def __init__(self, ranked, bank, *, clock=None):
        self.db = ranked.db
        self.rewards = ranked.rewards
        self.ranked = ranked
        self.bank = bank
        self.clock = clock if clock is not None else lambda: time.time_ns() // 1_000_000

    def _round(self, identifier=None):
        fields = "id, started, deadline, finished, score, question_data, answers, versions"
        if identifier is None:
            row = self.db.execute(f"SELECT {fields} FROM rapid_round ORDER BY sequence DESC LIMIT 1").fetchone()
        else:
            row = self.db.execute(f"SELECT {fields} FROM rapid_round WHERE id = ?", (identifier,)).fetchone()
        return dict(zip(fields.split(", "), row)) if row else None

    def blocked(self):
        return bool(self.ranked.attempt() or self.ranked.pending_submission())

    def _view(self, row, now):
        if not row:
            return {"round": None, "blocked": self.blocked(), "count": len(self.bank)}
        questions = json.loads(row["question_data"])
        choices = json.loads(row["answers"])
        versions = json.loads(row["versions"])
        result = row["finished"] is not None
        public = []
        for question, choice, version in zip(questions, choices, versions, strict=True):
            item = {"prompt": question["prompt"], "options": question["options"],
                    "selected": choice, "version": version}
            if result:
                item.update(answer=question["answer"], explanation=question["explanation"])
            public.append(item)
        rewards = self.rewards.status() if result else None
        return {"round": row["id"], "questions": public, "remaining_ms": max(0, row["deadline"] - now),
                "score": row["score"], "duration_ms": row["finished"] - row["started"] if result else None,
                "shields": AWARDS[row["score"]] if result else None,
                "rewards": rewards,
                "blocked": self.blocked(), "count": len(self.bank)}

    def status(self, identifier=None):
        row = self._round(identifier)
        if identifier is not None and not row:
            raise LookupError("Round unavailable.")
        now = self.clock()
        if self._due(row, now):
            self.expire()
            row = self._round(row["id"])
        return self._view(row, now)

    @staticmethod
    def _due(row, now):
        return row and row["finished"] is None and now >= row["deadline"]

    def _settle(self, row, now):
        questions = json.loads(row["question_data"])
        score = sum(q["answer"] == choice for q, choice in zip(questions, json.loads(row["answers"]), strict=True))
        finished = min(now, row["deadline"])
        self.db.execute("UPDATE rapid_round SET finished = ?, score = ? WHERE id = ?", (finished, score, row["id"]))
        if AWARDS[score]:
            self.rewards.issue("rapid_fire", row["id"], "Rapid Fire", AWARDS[score], finished // 1000, score=score)
        return self._round(row["id"])

    def expire(self):
        row = self._round()
        if self._due(row, self.clock()):
            with transaction(self.db):
                row = self._round()
                now = self.clock()
                if self._due(row, now):
                    self._settle(row, now)

    def _select(self, sequence):
        seen = {key: (cycle, last) for key, cycle, last in self.db.execute(
            "SELECT question, cycle, sequence FROM rapid_rotation")}
        cycle = max((entry[0] for entry in seen.values()), default=1)
        chosen, categories = [], set()
        for difficulty in ("foundational", "intermediate", "advanced", "foundational", "intermediate"):
            available = [q for q in self.bank if seen.get(q["id"], (0, 0))[0] < cycle and q not in chosen]
            if not available:
                cycle += 1
                available = [q for q in self.bank if q not in chosen]
            def priority(question):
                last = seen.get(question["id"], (0, -100))[1]
                return (last >= sequence - 4, question["category"] in categories, question["difficulty"] != difficulty)
            RANDOM.shuffle(available)
            choice = min(available, key=priority)
            chosen.append(choice)
            categories.add(choice["category"])
            self.db.execute("""INSERT INTO rapid_rotation VALUES (?, ?, ?) ON CONFLICT (question)
                DO UPDATE SET cycle = excluded.cycle, sequence = excluded.sequence""", (choice["id"], cycle, sequence))
        RANDOM.shuffle(chosen)
        result = []
        for question in chosen:
            options = [{"id": uuid4().hex, "text": text} for text in question["options"]]
            answer = options[question["answer"]]["id"]
            RANDOM.shuffle(options)
            result.append({"id": question["id"], "revision": question.get("revision"), "prompt": question["prompt"],
                           "options": options, "answer": answer, "explanation": question["explanation"]})
        return result

    def start(self, previous):
        self.expire()
        with transaction(self.db):
            latest = self._round()
            now = self.clock()
            replay = self.db.execute("SELECT id FROM rapid_round WHERE previous = ?", (previous,)).fetchone()
            if replay:
                return self._view(self._round(replay[0]), now)
            if latest and latest["finished"] is None:
                return self._view(latest, now)
            if previous != (latest["id"] if latest else ""):
                raise ValueError("Rapid Fire changed. Refresh the round before starting.")
            if self.blocked():
                raise ValueError("Finish the competitive attempt before starting Rapid Fire.")
            sequence = self.db.execute("SELECT COALESCE(MAX(sequence), 0) + 1 FROM rapid_round").fetchone()[0]
            questions = self._select(sequence)
            now = self.clock()
            identifier = uuid4().hex
            self.db.execute("""INSERT INTO rapid_round (sequence, id, previous, started, deadline, question_data)
                VALUES (?, ?, ?, ?, ?, ?)""", (sequence, identifier, previous, now, now + DURATION, json.dumps(questions)))
            return self._view(self._round(identifier), now)

    def update(self, identifier, *, answer=None):
        with transaction(self.db):
            now = self.clock()
            row = self._round(identifier)
            if row is None:
                raise LookupError("Round unavailable.")
            if row["finished"] is not None:
                return self._view(row, now)
            if answer is None or self._due(row, now):
                return self._view(self._settle(row, now), now)
            index, choice, version = answer
            versions = json.loads(row["versions"])
            choices = json.loads(row["answers"])
            assigned = json.loads(row["question_data"])[index]["options"]
            if choice is not None and not any(option["id"] == choice for option in assigned):
                raise ValueError("That option is not assigned to this question.")
            if version != versions[index]:
                if choice == choices[index]:
                    return self._view(row, now)
                raise ValueError("This answer changed. Refresh the round before editing.")
            if choices[index] != choice:
                choices[index] = choice
                versions[index] += 1
                self.db.execute("UPDATE rapid_round SET answers = ?, versions = ? WHERE id = ?",
                                (json.dumps(choices), json.dumps(versions), identifier))
            return self._view(self._round(identifier), now)
