from contextlib import closing

import grp
import os
import pwd
import shlex
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from academy.course import LAB_PATH, Progress, install_fixtures, provision, read_manifest
from academy.validator import execute

CURRENT = Path("course/v7/manifest.json")


class CurriculumTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.manifest = read_manifest(CURRENT)
        cls.exercises = [item for unit in cls.manifest["units"] for item in unit["exercises"]]
        cls.activities = cls.exercises + cls.manifest["reviews"]

    def test_course_scope_and_instruction_projection(self):
        self.assertEqual(len(self.activities), 400)
        with closing(sqlite3.connect(":memory:")) as db:
            progress = Progress(db, self.manifest)
            for exercise in self.activities:
                self.assertNotRegex(self.manifest["instructions"][exercise["id"]]["task"],
                                    r"/srv/academy/course/|\.\./input|search directory|input locations")
                public = progress.public_activity(exercise, set(), False)
                self.assertNotIn("sources", public)
                self.assertNotIn("search", public)
            for unit in progress.units:
                for exercise in unit["exercises"]:
                    key = exercise["id"]
                    self.assertFalse(progress.locked(exercise), key)
                    public = progress.public_activity(exercise, set(), False)
                    self.assertTrue(self.manifest["instructions"][key]["sources"], key)
                    self.assertEqual(public["path"], str(LAB_PATH / key / "work" / exercise["artifact"]))
                    self.assertNotIn("expected", public)
                    self.assertNotIn("solution", public)
                    progress.validate(key, True)
            site = progress.overview()["units"][0]["exercises"][0]
            self.assertNotIn("sources", site)
            self.assertIn("hidden regular file", site["task"])
            self.assertTrue(progress.overview()["units"][-1]["complete"])

    def test_exercise_gate_and_discovery_material(self):
        with closing(sqlite3.connect(":memory:")) as db:
            progress = Progress(db, self.manifest)
            site, notes, link, mastery = progress.overview()["units"][0]["exercises"]
            self.assertEqual(site["command"], "ls")
            self.assertTrue(all(activity["locked"] and "reference" not in activity
                                for activity in (notes, link, mastery)))
            progress.validate(site["id"], True)
            notes = progress.overview()["units"][0]["exercises"][1]
            self.assertEqual(notes["command"], "find")
            self.assertNotIn("sources", notes)
            self.assertIn("basename contains a space", notes["task"])
            self.assertNotIn("Duty notes.txt", str(progress.overview()))
            self.assertEqual(len(notes["reference"]["examples"]), 3)

    def test_upgrade_from_any_existing_ranked_release(self):
        for version in ("v1", "v2", "v3", "v4", "v5", "v6"):
            with self.subTest(version=version), closing(sqlite3.connect(":memory:")) as db:
                previous = Progress(db, read_manifest(Path(f"course/{version}/manifest.json")))
                previous.record("site-record", "hint", 1)
                previous.validate("site-record", True)
                previous_standing = previous.overview()["rank"]
                for _ in range(2):
                    updated = Progress(db, self.manifest)
                    self.assertEqual(updated.completed(), {"site-record"})
                    self.assertEqual(db.execute(
                        "SELECT event FROM course_events WHERE release = ? ORDER BY event_id",
                        (updated.release,),
                    ).fetchall(), [("hint",), ("validation",)])
                    if version != "v1":
                        self.assertEqual(updated.overview()["rank"], previous_standing)
                    else:
                        self.assertEqual(updated.enrollment(), updated.release)

    def test_every_reference_accepts_valid_artifacts_and_resets(self):
        # Optional launcher executes Bash as the actual learner in a disposable lab.
        launcher = shlex.split(os.environ.get("ACADEMY_EXERCISE_LAUNCHER", ""))
        with tempfile.TemporaryDirectory(prefix="academy-course-") as directory:
            root = Path(directory)
            root.chmod(0o755)
            (root / "tmp").mkdir(mode=0o777)
            (root / "tmp").chmod(0o1777)
            if launcher:
                provision(self.manifest, root, grp.getgrnam("academy-evidence").gr_gid,
                          pwd.getpwnam("academy-validator").pw_uid)
            else:
                (root / ".quarantine").mkdir()
                for exercise in self.activities:
                    base = root / exercise["id"]
                    (base / "work").mkdir(parents=True)
                    (base / "input").mkdir()
                    install_fixtures(base / "input", exercise)
            units = {exercise["id"]: unit["unit"] for unit in self.manifest["units"]
                     for exercise in unit["exercises"]}
            prepared = set()

            sentinel = root / "other-lab.txt"
            sentinel.write_text("preserve\n")
            env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(root), TERM="xterm-256color",
                       TMPDIR=str(root / "tmp"))
            if launcher:
                locked = root / "network-http-body/input/http_fixture.py"
                unreadable = subprocess.run([*launcher, "/usr/bin/test", "-r", str(locked)],
                                            cwd=root, env=env, timeout=3)
                self.assertEqual(unreadable.returncode, 1)
            for exercise in self.activities:
                with self.subTest(exercise=exercise["id"]):
                    key = exercise["id"]
                    unit = units.get(key)
                    if unit and unit not in prepared:
                        self.assertTrue(execute(root, self.manifest, "prepare", unit)["success"])
                        prepared.add(unit)
                    elif not unit:
                        self.assertTrue(execute(root, self.manifest, "prepare-review", key)["success"])
                    for source in self.manifest["instructions"][key]["sources"]:
                        self.assertTrue((root / source).exists(), source)
                    output = root / key / "work" / exercise["artifact"]
                    reference = exercise["solution"].replace(str(LAB_PATH), str(root))
                    # One reference reports literal absolute paths in its own fixture tree.
                    # Rebase that verification target to match the isolated test tree.
                    exercise = dict(exercise, expected=exercise["expected"].replace(str(LAB_PATH), str(root)))
                    validation_manifest = {"units": [{"exercises": [exercise]}]}
                    assessment = exercise.get("assessment")
                    arguments = ""
                    if assessment:
                        arguments = reference.split("grep ", 1)[1].split(" ../input/", 1)[0].split(" >", 1)[0]
                    action = "assess" if assessment else "validate"
                    self.assertFalse(execute(root, validation_manifest, action, key, arguments)["success"])
                    result = subprocess.run(
                        [*launcher, "/bin/bash", "--noprofile", "--norc", "-c", reference],
                        cwd=root, env=env, capture_output=True, text=True, timeout=12,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(execute(root, validation_manifest, action, key, arguments)["success"],
                                    f"Observed {output.read_text()!r} instead of {exercise['expected']!r}")
                    if assessment:
                        self.assertFalse(execute(root, validation_manifest, action, key, "-F no-match")["success"])
                    output.unlink()
                    output.write_text("incorrect submission\n")
                    self.assertFalse(execute(root, validation_manifest, action, key, arguments)["success"])
                    self.assertTrue(execute(root, validation_manifest, "reset", key)["success"])
                    self.assertFalse(output.exists())
                    self.assertTrue(execute(root, validation_manifest, "reset", key)["success"])
                    self.assertFalse(execute(root, validation_manifest, action, key, arguments)["success"])
                    self.assertEqual(list(output.parent.iterdir()), [])
                    self.assertEqual(list((root / "tmp").iterdir()), [])

            self.assertEqual(sentinel.read_text(), "preserve\n")
            self.assertEqual(list((root / ".quarantine").iterdir()), [])
            for exercise in self.activities:
                inputs = root / exercise["id"] / "input"
                for name, contents in exercise.get("fixtures", {}).items():
                    self.assertEqual((inputs / name).read_bytes(), contents.encode())
                for name, target in exercise.get("links", {}).items():
                    self.assertTrue((inputs / name).is_symlink())
                    self.assertEqual((inputs / name).resolve(), inputs / target)
