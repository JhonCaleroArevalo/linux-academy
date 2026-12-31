"""Published exercise metadata and persistent pilot progress."""

import json
import os
import re
from pathlib import Path
from uuid import uuid4

from .pipelines import SCENARIOS
from .ranking import rank

COURSE_PATH = Path("/opt/linux-academy/course/v7/manifest.json")
LAB_PATH = Path("/srv/academy/course")
VALIDATOR_SOCKET = "/run/linux-academy-validator.sock"
FOUNDATION_RANK_TOTAL = 385
RESULT_COMPARISONS = ("exact", "fields", "spaces", "numbered-lines")
DIFFICULTIES = ("Beginner", "Elementary", "Intermediate", "Advanced", "Expert")
PIPELINE_TOOLS = {
    "warnings": ("grep", "^WARN "),
    "line-count": ("wc", "-l"),
}


def valid_fixture_path(name):
    return all(part not in ("", ".", "..") and "\0" not in part for part in name.split("/"))


def read_manifest(path):
    manifest = json.loads(path.read_text())
    units = manifest.get("units") or [dict(manifest)]
    unit_ids = [unit["unit"] for unit in units]
    exercises = [exercise for unit in units for exercise in unit["exercises"]]
    mandatory = {exercise["id"] for exercise in exercises}
    reviews = manifest.get("reviews", [])
    if any(review["parent"] not in mandatory for review in reviews):
        raise ValueError("Review must refer to a mandatory exercise")
    exercises += reviews
    ids = [exercise["id"] for exercise in exercises]
    if any(len(set(keys)) != len(keys) or not all(re.fullmatch(r"[a-z0-9-]+", key) for key in keys)
           for keys in (unit_ids, ids)):
        raise ValueError("Invalid or duplicate course IDs")
    for unit in units:
        members = unit["exercises"]
        if [i for i, exercise in enumerate(members) if exercise.get("mastery")] != [len(members) - 1]:
            raise ValueError("Expected one final mastery challenge per unit")
        visual = unit.get("visualization")
        if visual:
            fixture = next((item for item in members if item["id"] == visual["exercise"]), None)
            stages = visual["stages"]
            if (
                fixture is None or visual["fixture"] not in fixture.get("fixtures", {})
                or not 1 <= len(stages) <= 3 or any(stage not in PIPELINE_TOOLS for stage in stages)
                or len(fixture["fixtures"][visual["fixture"]].encode()) > 4096
            ):
                raise ValueError("Invalid guided pipeline")

    if manifest.get("import_pilot"):
        old = json.loads((path.parent.parent / "v1/manifest.json").read_text())
        if manifest["import_pilot"] != old["release"] or units[0]["exercises"] != old["exercises"]:
            raise ValueError("The imported pilot exercises must match the published release")
    manifest["units"] = units
    previous = manifest.get("previous_version")
    if previous:
        if (not re.fullmatch(r"v[1-9][0-9]*", previous)
                or not re.fullmatch(r"v[1-9][0-9]*", path.parent.name)
                or int(previous[1:]) >= int(path.parent.name[1:])):
            raise ValueError("Invalid predecessor version")
        prior = read_manifest(path.parent.parent / previous / "manifest.json")
        if units[:len(prior["units"])] != prior["units"] or reviews[:len(prior.get("reviews", []))] != prior.get("reviews", []):
            raise ValueError("Inherited units and reviews must match the published release")
        manifest["_predecessor"] = prior
    fixture_paths = {}
    for exercise in exercises:
        fixtures = exercise.get("fixtures", {})
        links = exercise.get("links", {})
        artifact = exercise["artifact"]
        if "/" in artifact or not valid_fixture_path(artifact):
            raise ValueError("Invalid artifact name")
        names = (*fixtures, *links)
        if any(not valid_fixture_path(name) for name in names) or any(
            "/".join(name.split("/")[:depth]) in names
            for name in names for depth in range(1, len(name.split("/")))
        ):
            raise ValueError("Invalid fixture paths or a file used as a directory")
        if exercise.get("comparison", "exact") not in RESULT_COMPARISONS:
            raise ValueError("Unknown artifact comparison")
        assessment = exercise.get("assessment")
        if assessment and (
            assessment["fixture"] not in fixtures
            or not (assessment.get("pattern") or assessment.get("profile") == "text-grep")
        ):
            raise ValueError("Invalid tool assessment")
        if any(target not in fixtures for target in links.values()) or len(exercise["hints"]) != 4:
            raise ValueError("Invalid fixture links or hints")
        directory = Path(exercise["id"]) / "input"
        for name in (*fixtures, *links):
            path = directory / name
            for location in (path, *path.parents):
                if location == directory or directory in location.parents:
                    fixture_paths[str(location)] = exercise["id"]
    unit_index = {item["id"]: index for index, unit in enumerate(units) for item in unit["exercises"]}
    review_parents = {item["id"]: item["parent"] for item in reviews}
    instructions = manifest.get("instructions", {})
    if instructions and instructions.keys() != set(ids):
        raise ValueError("Expected instructions for each activity")
    for key, instruction in instructions.items():
        task = instruction["task"]
        sources = instruction["sources"]
        if not isinstance(task, str) or not task.strip() or task.count("`") % 2 or not sources:
            raise ValueError("Exercise instructions require an objective and input locations")
        if manifest.get("sequential"):
            reference = manifest.get("commands", {}).get(instruction.get("command"))
            if not reference or not 3 <= len(reference["examples"]) <= 5:
                raise ValueError("Each exercise needs a command reference with three to five examples")
            if "hints" in instruction and len(instruction["hints"]) != 4:
                raise ValueError("Expected four progressive hints")
        for source in sources:
            owner = fixture_paths.get(source)
            if (owner != key and
                    (owner not in unit_index or unit_index[owner] > unit_index[review_parents.get(key, key)])):
                raise ValueError("An exercise source must exist and be available when opened")
    return manifest


class Progress:
    def __init__(self, db, manifest):
        self.db = db
        self.manifest = manifest
        self.release = manifest["release"]
        self.scenarios = manifest.get("pipelines", SCENARIOS)
        self.units = manifest["units"]
        self.career = manifest.get("career")
        self.chapters = self.career["chapters"] if self.career else ()
        self.protected_intro = set(self.career["protected_intro"]) if self.career else set()
        self.chapter_by_unit = {key: chapter for chapter in self.chapters for key in chapter["units"]}
        self.release_keys = {
            self.release: {exercise["id"] for unit in self.units for exercise in unit["exercises"]}
        }
        predecessors = []
        prior = manifest.get("_predecessor")
        while prior:
            predecessors.append(prior)
            self.release_keys[prior["release"]] = {
                exercise["id"] for unit in prior["units"] for exercise in unit["exercises"]
            }
            prior = prior.get("_predecessor")
        self.exercises = {
            exercise["id"]: exercise for unit in self.units for exercise in unit["exercises"]
        }
        self.reviews = {review["id"]: review for review in manifest.get("reviews", [])}
        self.activities = self.exercises | self.reviews
        self.unit_by_id = {unit["unit"]: unit for unit in self.units}
        self.unit_by_exercise = {
            exercise["id"]: unit for unit in self.units for exercise in unit["exercises"]
        }
        with self.db:
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS course_completions (
                    release TEXT NOT NULL, exercise TEXT NOT NULL,
                    PRIMARY KEY(release, exercise)
                )
            """)
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS course_events (
                    event_id INTEGER PRIMARY KEY, release TEXT NOT NULL,
                    exercise TEXT NOT NULL, event TEXT NOT NULL,
                    value INTEGER, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)

            self.db.execute("""CREATE INDEX IF NOT EXISTS course_events_release_activity
                ON course_events (release, exercise, event, value, recorded_at)""")
            self.db.execute("CREATE TABLE IF NOT EXISTS course_imports (release TEXT PRIMARY KEY)")
            prior = next((item for item in predecessors if self.db.execute("""
                SELECT 1 FROM course_imports WHERE release = ?
                UNION ALL SELECT 1 FROM course_events WHERE release = ?
                UNION ALL SELECT 1 FROM course_completions WHERE release = ?
                LIMIT 1
            """, (item["release"],) * 3).fetchone()), None)
            pilot = next((item["import_pilot"] for item in [manifest, *predecessors]
                          if item.get("import_pilot")), None)
            source = prior["release"] if prior else pilot
            if source:
                keys = (
                    self.release_keys[source] | {review["id"] for review in prior.get("reviews", [])}
                    if prior else {exercise["id"] for exercise in self.units[0]["exercises"]}
                )
                self.import_progress(source, keys)

            self.db.execute("""
                CREATE TABLE IF NOT EXISTS course_enrollment (
                    slot INTEGER PRIMARY KEY CHECK(slot = 1), release TEXT NOT NULL
                )
            """)
            self.db.execute("""
                CREATE TABLE IF NOT EXISTS course_rank_history (
                    release TEXT PRIMARY KEY, completed INTEGER NOT NULL, total INTEGER NOT NULL,
                    archived_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            if manifest.get("distribution"):
                self.db.execute("""CREATE TABLE IF NOT EXISTS distribution_rank_sets (
                    release TEXT PRIMARY KEY, exercise_ids TEXT NOT NULL
                )""")
                for release, keys in manifest["rank_sets"].items():
                    row = self.db.execute("SELECT exercise_ids FROM distribution_rank_sets WHERE release = ?",
                                          (release,)).fetchone()
                    if row and set(json.loads(row[0])) != set(keys):
                        raise ValueError("A published ranked release cannot change")
                    self.db.execute("INSERT OR IGNORE INTO distribution_rank_sets VALUES (?, ?)",
                                    (release, json.dumps(keys)))
                for release, keys in self.db.execute("SELECT release, exercise_ids FROM distribution_rank_sets"):
                    self.release_keys[release] = set(json.loads(keys))
            self.db.execute("INSERT OR IGNORE INTO course_enrollment VALUES (1, ?)",
                            (prior["release"] if prior else self.release,))
            if pilot and self.enrollment() == pilot:
                # The pilot had no published rank to preserve.
                self.db.execute("UPDATE course_enrollment SET release = ? WHERE slot = 1", (self.release,))
            if self.enrollment() not in self.release_keys:
                raise ValueError("The enrolled release is not available")
            if self.career:
                self.register_career()


    def import_progress(self, source, keys):
        imported = self.db.execute(
            "INSERT OR IGNORE INTO course_imports VALUES (?)", (self.release,),
        )
        if not imported.rowcount:
            return
        placeholders = ",".join("?" for _ in keys)
        args = (self.release, source, *sorted(keys))
        self.db.execute(f"""
            INSERT OR IGNORE INTO course_completions
            SELECT ?, exercise FROM course_completions WHERE release = ? AND exercise IN ({placeholders})
        """, args)
        self.db.execute(f"""
            INSERT INTO course_events (release, exercise, event, value, recorded_at)
            SELECT ?, exercise, event, value, recorded_at
            FROM course_events WHERE release = ? AND exercise IN ({placeholders}) ORDER BY event_id
        """, args)

    def enrollment(self):
        return self.db.execute("SELECT release FROM course_enrollment WHERE slot = 1").fetchone()[0]

    def standing(self, release, complete):
        if self.manifest.get("distribution"):
            complete = {row[0] for row in self.db.execute(
                "SELECT exercise FROM course_completions WHERE release = ?", (self.release,))}
        keys = self.release_keys[release]
        count, total = len(keys & complete), len(keys)
        if self.manifest.get("distribution") and release == "foundation-v7":
            total = FOUNDATION_RANK_TOTAL
        return rank(count, total) | {"release": release, "completed": count, "total": total}

    def change_enrollment(self, target):
        if target != self.release:
            raise ValueError("Choose the current curriculum release")
        with self.db:
            previous = self.enrollment()
            if previous != target:
                standing = self.standing(previous, self.completed())
                self.db.execute("""
                    INSERT OR IGNORE INTO course_rank_history (release, completed, total)
                    VALUES (?, ?, ?)
                """, (previous, standing["completed"], standing["total"]))
                self.db.execute("UPDATE course_enrollment SET release = ? WHERE slot = 1", (target,))

    def archive_academic_standing(self):
        complete = self.completed()
        if complete:
            release = self.enrollment()
            standing = self.standing(release, complete)
            if standing["completed"]:
                self.db.execute("""
                    INSERT OR IGNORE INTO course_rank_history (release, completed, total)
                    VALUES (?, ?, ?)
                """, (release, standing["completed"], standing["total"]))

    def completed(self):
        return {
            row[0] for row in self.db.execute(
                "SELECT exercise FROM course_completions WHERE release = ?", (self.release,),
            ) if row[0] in self.exercises
        }

    def assessment(self, item):
        evaluation = item.get("evaluation")
        if evaluation and item["id"] in self.protected_intro:
            return evaluation | {"protected_intro": True}
        return evaluation

    def can_refresh(self):
        from .migrations import require_idle_ranked

        try:
            require_idle_ranked(self.db)
        except RuntimeError:
            return False
        return True

    def grants(self, kind):
        return {key for key, in self.db.execute(
            "SELECT identity FROM curriculum_grants WHERE kind = ?", (kind,),
        )}

    def grant(self, kind, keys):
        self.db.executemany("INSERT OR IGNORE INTO curriculum_grants VALUES (?, ?)",
                            ((kind, key) for key in keys))

    def register_career(self):
        from .catalog import register_catalog

        complete = self.completed()
        if not self.grants("chapter"):
            prior = next((key for key, in self.db.execute("""
                SELECT exercise FROM campaign_identities
                WHERE position IS NOT NULL ORDER BY position
            """) if key in self.exercises and key not in complete), None)
            # Setup/import can encounter a pre-assessment database with no registry.
            if prior is None and complete and not self.db.execute("SELECT 1 FROM campaign_identities").fetchone():
                legacy = sorted(self.exercises, key=lambda key: self.exercises[key]["evaluation"]["position"])
                prior = next((key for key in legacy if key not in complete), None)
            if prior:
                self.grant("activity", (prior,))
            selected, = self.db.execute("SELECT exercise FROM workspace_session WHERE slot = 1").fetchone()
            if selected in self.exercises:
                self.grant("activity", (selected,))
        register_catalog(self.db, self.manifest)
        self.refresh_grants(complete)
        state = self.db.execute("SELECT advance, advance_revision FROM workspace_session WHERE slot = 1").fetchone()
        revision = self.manifest["catalog_revision"]
        if state[0] and state[1] != revision:
            target = self.next_required(complete)
            self.db.execute("""UPDATE workspace_session SET advance = ?, advance_to = ?, advance_revision = ?
                WHERE slot = 1""", (uuid4().hex if target else None, target, revision if target else None))

    def ready_activities(self, complete):
        ready = self.grants("activity") | complete
        frontier = next((key for key in self.exercises if key not in complete), None)
        if frontier:
            ready.add(frontier)
        return ready & self.exercises.keys()

    def refresh_grants(self, complete):
        ready = self.ready_activities(complete)
        self.grant("activity", ready - complete)
        earned = []
        for chapter in self.chapters:
            earned.append(chapter["id"])
            if any(item["id"] not in complete for key in chapter["units"]
                   for item in self.unit_by_id[key]["exercises"]):
                break
        self.grant("chapter", earned)

    def next_required(self, complete=None):
        if complete is None:
            complete = self.completed()
        if self.career:
            ready = self.ready_activities(complete)
            return next((key for key in self.exercises if key in ready and key not in complete), None)
        return next((key for key, item in self.exercises.items()
                     if key not in complete and not self.locked(item, complete)), None)

    def unit_locked(self, unit, complete):
        if self.career:
            ready = self.ready_activities(complete)
            return not any(item["id"] in ready for item in unit["exercises"])
        for previous in self.units:
            if previous is unit:
                return False
            if any(item["id"] not in complete for item in previous["exercises"]):
                return True
        raise ValueError("Unknown unit")

    def locked(self, exercise, complete=None):
        if complete is None:
            complete = self.completed()
        if exercise["id"] in self.reviews:
            return exercise["parent"] not in complete
        if self.career:
            return exercise["id"] not in self.ready_activities(complete)
        unit = self.unit_by_exercise[exercise["id"]]
        if self.manifest.get("sequential"):
            if exercise["id"] in complete:
                return False
            for previous in unit["exercises"]:
                if previous["id"] == exercise["id"]:
                    break
                if previous["id"] not in complete:
                    return True
            return self.unit_locked(unit, complete)
        return self.unit_locked(unit, complete) or (
            exercise.get("mastery", False) and any(
                item["id"] not in complete for item in unit["exercises"] if not item.get("mastery")
            )
        )

    def event(self, exercise, event, value=None):
        self.db.execute(
            "INSERT INTO course_events (release, exercise, event, value) VALUES (?, ?, ?, ?)",
            (self.release, exercise, event, value),
        )

    def record(self, exercise, event, value=None):
        with self.db:
            self.event(exercise, event, value)

    def validate(self, exercise, success):
        with self.db:
            self.record_validation(exercise, success)

    def record_validation(self, exercise, success):
        self.event(exercise, "validation", int(success))
        if success and exercise in self.exercises:
            self.db.execute(
                "INSERT OR IGNORE INTO course_completions VALUES (?, ?)",
                (self.release, exercise),
            )
            if self.career:
                self.refresh_grants(self.completed())

    def review_completed(self, key=None):
        return {row[0] for row in self.db.execute(
            "SELECT DISTINCT exercise FROM course_events WHERE release = ? AND event = 'validation' AND value = 1"
            + (" AND exercise = ?" if key is not None else ""),
            (self.release, key) if key is not None else (self.release,),
        ) if row[0] in self.reviews}

    def objective(self, exercise):
        if "brief" in exercise:
            return exercise["brief"]["objective"]
        instructions = self.manifest.get("instructions", {}).get(exercise["id"], {})
        return instructions.get("task", exercise["task"])

    def public_activity(self, exercise, complete, locked, *, summary=False):
        key = exercise["id"]
        row = {"id": key, "title": exercise["title"], "locked": locked,
               "completed": key in complete, "mastery": exercise.get("mastery", False)}
        if locked and not self.career:
            return row
        command = self.manifest.get("instructions", {}).get(key, {}).get("command")
        row["difficulty"] = exercise["difficulty"]
        if command:
            row["command"] = command
        if locked:
            return row
        if summary:
            if key in self.scenarios:
                row["pipeline"] = True
        else:
            workspace = exercise.get("native_work", LAB_PATH / key / "work")
            row.update(task=self.objective(exercise), workspace=str(workspace), path=str(workspace / exercise["artifact"]),
                       assessment=bool(exercise.get("assessment")))
            if "brief" in exercise:
                row["brief"] = exercise["brief"]
            if "lessons" in exercise:
                row["lessons"] = exercise["lessons"]
            if "native_seed" in exercise:
                row["working_copy"] = True
            if key in self.scenarios:
                scenario = self.scenarios[key]
                row["pipeline"] = {name: getattr(scenario, name)
                                   for name in ("title", "symptom", "prompt", "diagnosis")}
            if command:
                row["reference"] = self.manifest["commands"][command]
        return row

    def lesson(self, exercise, complete):
        key = exercise["id"]
        review = key in self.reviews
        unit = self.unit_by_exercise[exercise["parent"] if review else key]
        activity = self.public_activity(exercise, self.review_completed(key) if review else complete, False)
        if review:
            activity["parent_unit"] = unit["unit"]
        teaching = {field: unit[field] for field in ("diagram", "theory", "examples", "syntax") if field in unit}
        if self.manifest.get("sequential"):
            teaching = {field: value for field, value in teaching.items() if field == "diagram"}
        return {"exercise": activity, "unit": teaching}

    def report(self):
        complete = self.completed()
        reviewed = self.review_completed()
        aggregates = {}
        independent = set()
        for key, attempts, failures, hints, first_success, first_hint in self.db.execute("""
            SELECT exercise, COUNT(*) FILTER (WHERE event = 'validation'),
                   COUNT(*) FILTER (WHERE event = 'validation' AND value = 0),
                   COALESCE(MAX(value) FILTER (WHERE event = 'hint'), 0),
                   MIN(event_id) FILTER (WHERE event = 'validation' AND value = 1),
                   MIN(event_id) FILTER (WHERE event = 'hint')
            FROM course_events WHERE release = ? GROUP BY exercise
        """, (self.release,)):
            aggregates[key] = attempts, failures, hints
            if first_success is not None and (first_hint is None or first_success < first_hint):
                independent.add(key)
        activity_rows = []
        recommendations = []
        for key, exercise in self.activities.items():
            if self.locked(exercise, complete):
                continue
            attempts, failures, hints = aggregates.get(key, (0, 0, 0))
            activity_rows.append({"title": exercise["title"], "attempts": attempts, "hints": hints, "failures": failures,
                                  "completed": key in complete or key in reviewed, "review": key in self.reviews})
            if key in self.exercises and (hints or failures >= 2):
                recommendations.append({"id": key, "title": exercise["title"],
                                        "reason": "Hints used" if hints else "Multiple unsuccessful attempts"})
        history = [
            {"title": self.activities[key]["title"], "event": event, "value": value, "at": at}
            for key, event, value, at in self.db.execute("""
                SELECT exercise, event, value, recorded_at FROM course_events
                WHERE release = ? ORDER BY event_id DESC LIMIT 20
            """, (self.release,))
            if key in self.activities and not self.locked(self.activities[key], complete)
        ]
        topics = {}
        for key, tools in self.manifest.get("topics", {}).items():
            if key not in self.exercises:
                continue
            for tool in tools:
                scores = topics.setdefault(tool, {"completed": 0, "total": 0, "mastery": 0, "hint_free": 0, "hardest": None})
                scores["total"] += 1
                scores["mastery"] += bool(self.exercises[key].get("mastery"))
                if key in complete:
                    scores["completed"] += 1
                    scores["hint_free"] += key in independent
                    difficulty = self.exercises[key]["difficulty"]
                    hardest = scores["hardest"]
                    if hardest is None or DIFFICULTIES.index(difficulty) > DIFFICULTIES.index(hardest):
                        scores["hardest"] = difficulty
        report = {"activities": activity_rows, "history": history, "topics": topics,
                  "recommendations": recommendations}
        if self.manifest.get("distribution"):
            contracts = self.manifest["competencies"]
            report["competencies_demonstrated"] = len({
                skill for key in complete | reviewed for skill in contracts[key]["required"]
            })
        return report

    def overview(self, *, summary=False, hide_next_task=False, include_academic_rank=True):
        complete = self.completed()
        path = []
        topics = self.manifest.get("topics", {})
        blocked = False
        next_key = self.next_required(complete)
        next_task = self.objective(self.exercises[next_key]) if summary and not hide_next_task and next_key else None
        ready = self.ready_activities(complete) if self.career else None
        for unit in self.units:
            unit_activities = unit["exercises"]
            locked = (not any(item["id"] in ready for item in unit_activities)) if ready is not None else blocked
            mastery = sum(bool(item.get("mastery")) for item in unit_activities)
            entry = {
                "id": unit["unit"], "title": unit["title"],
                "stage": unit.get("stage", "Shell and files" if unit["unit"] == "shell-terminal"
                                  else "Composition and text"), "locked": locked,
                "exercise_count": len(unit_activities) - mastery,
                "mastery_count": mastery,
                "completed_count": sum(item["id"] in complete for item in unit_activities),
                "unit_difficulty": DIFFICULTIES[sorted(
                    DIFFICULTIES.index(item["difficulty"]) for item in unit_activities
                )[len(unit_activities) // 2]],
                "tools": sorted({
                    topic for item in unit_activities
                    for topic in topics.get(item["id"], ())
                }),
            }
            if self.career:
                chapter = self.chapter_by_unit[unit["unit"]]
                entry.update(chapter=chapter["id"], career_role=chapter["role"],
                             chapter_number=self.chapters.index(chapter) + 1)
            elif locked:
                path.append(entry)
                continue
            sequential = self.manifest.get("sequential")
            incomplete = any(item["id"] not in complete for item in unit_activities if not item.get("mastery"))
            visible = []
            for exercise in unit_activities:
                if ready is not None:
                    exercise_locked = exercise["id"] not in ready
                else:
                    exercise_locked = ((blocked and exercise["id"] not in complete) if sequential else
                                       exercise.get("mastery", False) and incomplete)
                row = self.public_activity(exercise, complete, exercise_locked, summary=summary)
                visible.append(row)
                if sequential and not row["completed"]:
                    blocked = True
            if not summary and not sequential:
                entry.update(theory=unit["theory"], examples=unit["examples"], syntax=unit.get("syntax", []))
            if not summary:
                entry["diagram"] = unit.get("diagram")
            entry.update(visualization=bool(unit.get("visualization")), exercises=visible,
                         complete=all(item["completed"] for item in visible))
            blocked = not entry["complete"] or blocked
            path.append(entry)
        review_completions = self.review_completed()
        reviews = [self.public_activity(item, review_completions, False, summary=summary) | {
            "parent_unit": self.unit_by_exercise[item["parent"]]["unit"],
        } for item in self.reviews.values() if not self.locked(item, complete)]
        available = {exercise["id"] for unit in path for exercise in unit.get("exercises", [])
                     if not exercise["locked"]} | {review["id"] for review in reviews}
        commands = []
        for name, reference in sorted(({} if self.manifest.get("sequential") else self.manifest.get("commands", {})).items()):
            matching = [key for key in self.activities if name in topics.get(key, ())]
            ready = [key for key in matching if key in available]
            command = {"id": name,
                       "exercises": sum(key in self.exercises for key in matching),
                       "reviews": sum(key in self.reviews for key in matching),
                       "available": ready}
            if ready and not summary:
                command["reference"] = reference
            commands.append(command)
        total = len(self.exercises)
        historical_rank = {}
        if include_academic_rank:
            enrollment = self.enrollment()
            historical_rank = {"rank": self.standing(enrollment, complete),
                               "rank_preview": self.standing(self.release, complete) if enrollment != self.release else None}
        history = [self.standing_archive(row) for row in self.db.execute(
            "SELECT release, completed, total FROM course_rank_history ORDER BY archived_at DESC",
        )]
        career = {}
        if self.career:
            earned = self.grants("chapter")
            current_chapter = next((chapter["id"] for chapter in reversed(self.chapters)
                                    if chapter["id"] in earned), None)
            career = {"career_chapters": [chapter | {"earned": chapter["id"] in earned}
                                          for chapter in self.chapters], "current_chapter": current_chapter}
        return ({"next_task": next_task} if summary else {}) | {
                "next_required": next_key, "catalog_revision": self.manifest.get("catalog_revision"),
                "units": path, "completed": len(complete), "total": total,
                "release": self.release, "rank_history": history, "reviews": reviews, "commands": commands
        } | historical_rank | career

    @staticmethod
    def standing_archive(row):
        release, completed, total = row
        return rank(completed, total) | {"release": release, "completed": completed, "total": total}


def install_fixtures(inputs, exercise):
    directories = {str(Path(name).parent) for name in (
        *exercise.get("fixtures", {}), *exercise.get("links", {}),
    )}
    parents = {parent for name in directories for parent in (Path(name), *Path(name).parents)
               if parent != Path(".")}
    for parent in sorted(parents, key=lambda path: len(path.parts)):
        directory = inputs / parent
        directory.mkdir(mode=0o755, exist_ok=True)
        directory.chmod(0o755)
    for name, contents in exercise.get("fixtures", {}).items():
        path = inputs / name
        path.write_text(contents)
        path.chmod(0o444)
    for name, target in exercise.get("links", {}).items():
        link = inputs / name
        if not link.is_symlink():
            link.symlink_to(os.path.relpath(inputs / target, link.parent))


def provision(manifest, root, evidence_gid, validator_uid):
    root.mkdir(mode=0o755, exist_ok=True)
    root.chmod(0o755)
    quarantine = root / ".quarantine"
    quarantine.mkdir(mode=0o700, exist_ok=True)
    os.chown(quarantine, validator_uid, evidence_gid)
    batches = [*manifest["units"], {"exercises": manifest.get("reviews", [])}]
    for index, unit in enumerate(batches):
        for exercise in unit["exercises"]:
            base = root / exercise["id"]
            base.mkdir(mode=0o755, exist_ok=True)
            base.chmod(0o755)
            inputs = base / "input"
            inputs.mkdir(mode=0o755, exist_ok=True)
            os.chown(inputs, validator_uid, evidence_gid)
            inputs.chmod(0o755 if index == 0 else 0o700)
            install_fixtures(inputs, exercise)
            work = base / "work"
            work.mkdir(exist_ok=True)
            os.chown(work, 0, evidence_gid)
            work.chmod(0o2770)


if __name__ == "__main__":
    import grp
    import pwd

    provision(read_manifest(COURSE_PATH), LAB_PATH, grp.getgrnam("academy-evidence").gr_gid,
              pwd.getpwnam("academy-validator").pw_uid)
