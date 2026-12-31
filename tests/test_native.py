"""Exercise the native layout with the installed Debian service identities."""

from contextlib import closing
import grp
from html import unescape
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import sqlite3
import subprocess
import tempfile
from time import monotonic_ns, time
import unittest
import uuid

from academy.course import LAB_PATH, Progress, read_manifest
from academy.course_web import transferable_example
from academy.distribution import join_packages
from academy.native_course import AREAS, read_course
from academy.pedagogy import activity_order, load_catalog, reference_fingerprint
from academy.resources import activities, inventory, manage, remove_originals
from academy.validator import execute, text_grep_arguments
from deploy.update import migrate_work

MANIFEST = Path("course/v7/manifest.json")


class NativeModelTest(unittest.TestCase):
    def test_inventory_and_progress_compatibility(self):
        old, new = read_manifest(MANIFEST), read_course(MANIFEST)
        with closing(sqlite3.connect(":memory:")) as db:
            previous = Progress(db, old)
            previous.record("site-record", "hint", 1)
            previous.validate("site-record", True)
            current = Progress(db, new)
            self.assertEqual(previous.activities.keys(), current.activities.keys())
            self.assertEqual(previous.overview()["rank"], current.overview()["rank"])
            self.assertEqual(current.completed(), {"site-record"})
            count = db.execute("SELECT COUNT(*) FROM course_events").fetchone()[0]
            self.assertEqual(count, 2)
            for exercise in current.activities.values():
                self.assertNotIn(str(LAB_PATH), exercise["solution"])
                self.assertNotIn("../input", exercise["solution"])
                public = current.public_activity(exercise, set(), False)
                self.assertIn("brief", public)
                for key in ("solution", "expected", "native_inputs", "native_seed", "native_dependencies"):
                    self.assertNotIn(key, public)
                self.assertEqual(len(new["instructions"][exercise["id"]]["hints"]), 4)
                self.assertFalse(current.public_activity(exercise, set(), True).keys() & {"brief", "path"})

        entries = {row["path"]: row for row in inventory(new)}
        self.assertGreater(len(entries), 2000)
        self.assertEqual(len(AREAS), 6)
        for exercise, _ in activities(new):
            for bundle in exercise["native_inputs"]:
                for name in bundle["files"] | bundle["links"]:
                    self.assertIn(str(bundle["path"] / name), entries)


@unittest.skipUnless(os.geteuid() == 0 and os.environ.get("ACADEMY_NATIVE_ROOT_TEST"),
                     "set ACADEMY_NATIVE_ROOT_TEST=1 as root on the Academy Debian guest")
class NativeDebianTest(unittest.TestCase):
    def setUp(self):
        self.gid = grp.getgrnam("academy-evidence").gr_gid
        self.validator_uid = pwd.getpwnam("academy-validator").pw_uid
        temp = tempfile.TemporaryDirectory(prefix="academy-native-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.root.chmod(0o755)
        for path in (*AREAS.values(), Path("/srv/academy/work")):
            parent = (self.root / path.relative_to("/")).parent
            parent.mkdir(parents=True, exist_ok=True)
            while parent != self.root:
                parent.chmod(0o755)
                parent = parent.parent
        preview = os.environ.get("ACADEMY_PEDAGOGY_PREVIEW")
        self.manifest = read_course(MANIFEST, prefix=self.root, pedagogy_path=Path(preview) if preview else None)
        self.items = {exercise["id"]: exercise for exercise, _ in activities(self.manifest)}

    def learner(self, *command, network=False, **options):
        account = pwd.getpwnam("academy-learner")
        launcher = ["setpriv", "--reuid", str(account.pw_uid), "--regid", str(account.pw_gid),
                    "--groups", str(self.gid), "--no-new-privs"]
        if network and not os.environ.get("ACADEMY_NATIVE_PRIVATE_NETWORK"):
            launcher = ["unshare", "--net", "bash", "-c", 'ip link set lo up && exec "$@"', "bash", *launcher]
        return subprocess.run([*launcher, *command], cwd=self.root, capture_output=True,
                              timeout=14, **options)

    def test_foreign_root_and_repeatable_install(self):
        root = self.manifest["native"]["roots"][-1]
        root.mkdir()
        root.chmod(0o755)
        sentinel = root / "foreign"
        sentinel.write_text("keep")
        with self.assertRaises(FileNotFoundError):
            manage(self.manifest, self.gid, self.validator_uid)
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertFalse(self.manifest["native"]["roots"][0].exists())
        sentinel.unlink()
        root.rmdir()
        manage(self.manifest, self.gid, self.validator_uid)
        manage(self.manifest, self.gid, self.validator_uid)
        manage(self.manifest, self.gid, self.validator_uid, verify=True)
        exercise = self.items["site-record"]
        target = exercise["native_input"] / ".site-record"
        self.assertEqual(self.learner("test", "-r", str(target)).returncode, 0)
        self.assertEqual(self.learner("test", "-w", str(target)).returncode, 1)
        locked = self.items["network-http-body"]["native_input"] / "http_fixture.py"
        self.assertEqual(self.learner("test", "-r", str(locked)).returncode, 1)
        target.unlink()
        manage(self.manifest, self.gid, self.validator_uid, only="site-record")
        self.assertEqual(target.read_text(), exercise["fixtures"][".site-record"])
        unrelated = root / "operator-file"
        unrelated.write_text("keep")
        self.assertTrue(execute(self.root, self.manifest, "select-evidence", "catalog", "0")["success"])
        with self.assertRaisesRegex(ValueError, "Available case is closed"):
            manage(self.manifest, self.gid, self.validator_uid, verify=True)
        remove_originals(self.manifest, self.gid, self.validator_uid)
        self.assertTrue(exercise["native_work"].is_dir())
        self.assertFalse(target.exists())
        self.assertEqual(unrelated.read_text(), "keep")

    def test_timed_work_moves_from_protected_study_to_pinned_evidence(self):
        manage(self.manifest, self.gid, self.validator_uid)
        key = "site-record"
        exercise = self.items[key]
        if "content_revision" not in exercise:
            self.skipTest("Timed work requires published assessment metadata")
        fixture = exercise["native_input"] / ".site-record"
        ordinary = exercise["native_work"] / exercise["artifact"]
        ordinary.write_text(exercise["expected"])
        storage = self.root / "validator-private"
        storage.mkdir(mode=0o700)
        execute(self.root, self.manifest, "select-evidence", "catalog", "0")
        self.assertEqual(self.learner("test", "-r", str(fixture)).returncode, 1)
        revision = exercise["content_revision"]
        prepared = execute(self.root, self.manifest, "prepare-ranked", key,
                           {"revision": revision, "work": {"name": "attempt-" + "a" * 32}})
        self.assertTrue(prepared["success"])
        directory = exercise["native_work"] / prepared["work"]["name"]
        self.assertFalse(directory.exists())
        self.assertEqual(self.learner("test", "-r", str(fixture)).returncode, 1)
        args = {"revision": revision, "work": prepared["work"]}
        released = execute(self.root, self.manifest, "release-ranked", key, args, storage=storage)
        self.assertTrue(released["success"])
        self.assertEqual(execute(self.root, self.manifest, "release-ranked", key, args, storage=storage), released)
        args.update(work=released["work"], deadline=int(time()) + 10, submission="b" * 32)
        target = directory / exercise["artifact"]
        self.assertFalse(execute(self.root, self.manifest, "ranked-validate", key, args, storage=storage)["success"])
        self.assertEqual(self.learner("cp", "--", str(fixture), str(target)).returncode, 0)
        self.assertTrue(execute(self.root, self.manifest, "ranked-validate", key, args, storage=storage)["success"])
        self.assertEqual(ordinary.read_text(), exercise["expected"])
        directory.rename(directory.with_name("original-attempt"))
        directory.mkdir(mode=0o2770)
        (directory / exercise["artifact"]).write_text(exercise["expected"])
        self.assertFalse(execute(self.root, self.manifest, "ranked-validate", key, args, storage=storage)["success"])
        recovered = execute(self.root, self.manifest, "recover-ranked", args["submission"], storage=storage)
        self.assertTrue(recovered["success"])

    def test_loopback_study_examples_work_with_assessment_evidence_closed(self):
        manage(self.manifest, self.gid, self.validator_uid)
        execute(self.root, self.manifest, "select-evidence", "catalog", "0")
        fixtures = {"network-observation-listen": "LISTEN", "network-http-body": "302",
                    "dns-private-address": "198.51.100.23"}
        env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(self.root), TERM="xterm-256color")
        for key, expected in fixtures.items():
            with self.subTest(exercise=key):
                exercise = self.items[key]
                self.assertEqual(self.learner("test", "-r", str(exercise["native_input"])).returncode, 1)
                example = transferable_example(exercise, exercise["lessons"][0]["example"])
                self.assertIsNotNone(example)
                self.assertFalse(any(str(area) in example["command"] for area in AREAS.values()))
                result = self.learner("/bin/bash", "--noprofile", "--norc", "-c", example["command"],
                                      env=env, network=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected.encode(), result.stdout)

    def test_migration_preserves_work_and_original_open_state(self):
        previous = self.root / "legacy"
        key = "site-record"
        old = previous / key / "work"
        old.mkdir(parents=True)
        previous.chmod(0o755)
        old.parent.chmod(0o755)
        os.chown(old, 0, self.gid)
        old.chmod(0o2770)
        inputs = old.parent / "input"
        inputs.mkdir()
        os.chown(inputs, self.validator_uid, self.gid)
        inputs.chmod(0o755)
        artifact = old / "personal.txt"
        artifact.write_text("saved draft")
        inode = artifact.stat().st_ino
        manage(self.manifest, self.gid, self.validator_uid, seed=False)
        moved, seeded = [], []
        migrate_work(self.manifest, moved, seeded, legacy=previous)
        new = self.items[key]["native_work"] / artifact.name
        self.assertEqual(new.read_text(), "saved draft")
        self.assertEqual(new.stat().st_ino, inode)
        self.assertFalse(old.exists())
        self.assertEqual(previous.stat().st_mode & 0o777, 0o700)
        self.assertEqual(len(moved), 1)
        self.assertEqual(len(seeded), 1)
        for seed in seeded:
            seed.unlink()
        for original, relocated in reversed(moved):
            os.rename(relocated, original)
        self.assertEqual(artifact.stat().st_ino, inode)

    def test_all_native_reference_solutions_and_restores(self):
        if source := os.environ.get("ACADEMY_NATIVE_CATALOG"):
            catalog = json.loads(Path(source).read_text())
            self.manifest = join_packages([catalog], self.root)
            for exercise, _ in activities(self.manifest):
                for path in (*AREAS.values(), Path("/srv/academy/work")):
                    exercise["solution"] = exercise["solution"].replace(str(path), str(self.root) + str(path))
                    if exercise["id"] in {"directory-stack-order", "review-ls-dir-operand"}:
                        exercise["expected"] = exercise["expected"].replace(str(path), str(self.root) + str(path))
            self.items = {exercise["id"]: exercise for exercise, _ in activities(self.manifest)}
        manage(self.manifest, self.gid, self.validator_uid)
        units = {e["id"]: u["unit"] for u in self.manifest["units"] for e in u["exercises"]}
        prepared = set()
        user_tmp = self.root / "scratch"
        user_tmp.mkdir()
        user_tmp.chmod(0o1777)
        env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(self.root), TERM="xterm-256color",
                   TMPDIR=str(user_tmp))
        network = os.environ.get("ACADEMY_NATIVE_LOOPBACK_TEST") == "1"
        timed_work = os.environ.get("ACADEMY_NATIVE_TIMED_TEST") == "1"
        captures = self.root / "assessment-private"
        captures.mkdir(mode=0o700)
        if timed_work:
            execute(self.root, self.manifest, "select-evidence", "catalog", "0")
        evidence = {}
        order = activity_order(self.manifest)
        timings = json.loads(MANIFEST.with_name("assessment.json").read_text())["required"]
        if destination := os.environ.get("ACADEMY_NATIVE_EVIDENCE"):
            self.addCleanup(lambda: Path(destination).write_text(json.dumps(evidence, indent=2) + "\n"))
        selected = os.environ.get("ACADEMY_NATIVE_ACTIVITY_IDS", "").split()
        self.assertFalse(set(selected) - self.items.keys(), "Unknown native activity ID")
        for key in selected or self.items:
            exercise = self.items[key]
            observed = evidence[key] = {"reference_fingerprint": reference_fingerprint(exercise, prefix=self.root)}
            with self.subTest(exercise=key):
                unit = units.get(key)
                reference = exercise["solution"]
                if source and (selected or exercise.get("evaluation", {}).get("position", 0) >= 386):
                    for lesson in exercise["lessons"]:
                        example = transferable_example(exercise, lesson["example"])
                        self.assertIsNotNone(example)
                        result = self.learner("/bin/bash", "--noprofile", "--norc", "-eo", "pipefail",
                                              "-c", example["command"], env=env)
                        self.assertEqual(result.returncode, 0, result.stderr.decode())
                    observed["guided_examples_verified"] = True
                work = None
                scored = timed_work and "evaluation" in exercise
                if scored:
                    revision = exercise["content_revision"]
                    options = {"revision": revision, "work": {"name": "attempt-" + uuid.uuid4().hex}}
                    prepared_work = execute(self.root, self.manifest, "prepare-ranked", key, options)
                    self.assertTrue(prepared_work["success"])
                    options["work"] = prepared_work["work"]
                    released = execute(self.root, self.manifest, "release-ranked", key, options, storage=captures)
                    self.assertTrue(released["success"])
                    work = released["work"]
                elif unit and unit not in prepared:
                    execute(self.root, self.manifest, "prepare", unit)
                    prepared.add(unit)
                elif not unit:
                    execute(self.root, self.manifest, "prepare-review", key)
                    if timed_work:
                        released = execute(self.root, self.manifest, "prepare-practice", key,
                                           {"name": "attempt-" + uuid.uuid4().hex}, storage=captures)
                        self.assertTrue(released["success"])
                        work = released["work"]

                action, arguments = "validate", ""
                if assessment := exercise.get("assessment"):
                    action = "assess"
                    source = str(exercise["native_input"] / assessment["fixture"])
                    grep = shlex.split(reference.split("grep ", 1)[1].split("\n", 1)[0])
                    arguments = shlex.join(grep[:grep.index(source)])
                directory = exercise["native_work"]
                if work:
                    directory = directory / work["name"]
                    reference = reference.replace(str(exercise["native_work"]), str(directory))
                target = directory / exercise["artifact"]

                def evaluate(options=arguments):
                    if work is None:
                        return execute(self.root, self.manifest, action, key, options)
                    if not scored:
                        return execute(self.root, self.manifest, f"work-{action}", key,
                                       {"work": work, "options": options})
                    token = uuid.uuid4().hex
                    result = execute(self.root, self.manifest, "ranked-" + action, key, {
                        "revision": revision, "work": work, "options": options,
                        "submission": token, "deadline": int(time()) + 10,
                    }, storage=captures)
                    if result["success"]:
                        self.assertTrue(execute(self.root, self.manifest, "recover-ranked", token,
                                                storage=captures)["success"])
                    execute(self.root, self.manifest, "forget-ranked", token, storage=captures)
                    return result

                def reset_output():
                    if work:
                        return execute(self.root, self.manifest, "work-reset", key, {"work": work})
                    return execute(self.root, self.manifest, "reset", key)

                position = order[key][1]
                observed.update(position=position, artifact=exercise["artifact"],
                                cleanup="restore_seed" if "native_seed" in exercise else "remove_verified_output",
                                validator=action, pinned_work=bool(work))
                unrelated = directory / "unrelated-draft"
                unrelated.write_text("preserve")
                self.assertFalse(evaluate()["success"])
                observed["initial_state_rejected"] = True
                observed["reference_elapsed_ms"] = []
                need_network = any(word in unit for word in ("network", "dns", "inventory-kernel", "udp-tcp")) if unit else False
                for attempt in range(2):
                    started = monotonic_ns()
                    result = self.learner("/bin/bash", "--noprofile", "--norc", "-c", reference,
                                          network=network and need_network, env=env)
                    self.assertEqual(result.returncode, 0, result.stderr.decode())
                    outcome = evaluate()
                    self.assertTrue(outcome["success"], (outcome, exercise["expected"]))
                    if attempt == 0 and assessment:
                        *flags, _, pattern = text_grep_arguments(shlex.split(arguments))
                        alternate = shlex.join([*flags, "--regexp=" + pattern])
                        self.assertTrue(evaluate(alternate)["success"], alternate)
                    if attempt == 0 and key in ("literal-path-review", "grep-union-patterns"):
                        alternatives = {
                            "literal-path-review": (r"'/srv/app[.]v2/config[.]ini'", "-Fe /srv/app.v2/config.ini"),
                            "grep-union-patterns": ("-Fwe DRAIN -e RESTART", "-w --regexp=DRAIN --regexp RESTART"),
                        }
                        for options in alternatives[key]:
                            self.assertTrue(evaluate(options)["success"], options)
                        for options in ("-f fixture", "-e DRAIN fixture", "-e DRAIN -- fixture", "-e"):
                            self.assertFalse(evaluate(options)["success"], options)
                    elapsed_ms = (monotonic_ns() - started + 999_999) // 1_000_000
                    observed["reference_elapsed_ms"].append(elapsed_ms)
                    if key in timings:
                        timing = timings[key]
                        seconds = timing["base_seconds"]
                        shortest = seconds if timing["position"] <= 20 else seconds // 2
                        self.assertLess(elapsed_ms, shortest * 1000, key)
                    elif scored:
                        self.assertLess(elapsed_ms, exercise["evaluation"]["base_seconds"] * 500, key)
                    observed["reference_runs"] = attempt + 1
                    # Finish through the production protocol. Repeated delivery of the
                    # same cleanup request must leave the initial state intact.
                    for _ in range(2):
                        self.assertTrue(execute(self.root, self.manifest, "finish-output", key, {
                            "work": work, "identity": outcome["artifact_identity"],
                        })["success"])
                    self.assertFalse(evaluate()["success"])
                    self.assertEqual(unrelated.read_text(), "preserve")
                self.assertFalse(evaluate()["success"])
                if "native_seed" in exercise:
                    self.assertEqual(target.read_text(), exercise["native_seed"])
                    self.assertEqual(target.stat().st_uid, os.geteuid())  # Test worker runs in this process.
                else:
                    self.assertFalse(target.exists())
                observed["restoration_repeated"] = True
                observed["automatic_finish"] = True
                observed["unrelated_entry_preserved"] = True
                result = self.learner(
                    "/bin/bash", "-c", 'printf "%s\\n" academy-test-invalid > "$1"', "bash", str(target),
                    env=env,
                )
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertFalse(evaluate()["success"])
                observed["incorrect_result_rejected"] = True
                self.assertTrue(reset_output()["success"])
        manage(self.manifest, self.gid, self.validator_uid, verify=True, verify_grants=not selected)
        for observed in evidence.values():
            observed["originals_verified_after_suite"] = True

    def test_essential_skills_examples_run_offline(self):
        source = Path("academy/static/terminal.html").read_text()
        panel = source.split('id="skills-panel"', 1)[1].split("</section>", 1)[0]
        examples = [unescape(script) for script in re.findall(r"<pre><code>(.*?)</code></pre>", panel, re.S)]
        self.assertEqual(len(examples), 7)
        # The missing file intentionally emits a diagnostic with status 2.
        examples[5] = examples[5].replace('2> "$scratch/errors.log"',
                                          '2> "$scratch/errors.log" || test "$?" -eq 2')
        scratch_root = self.root / "essential-skills"
        scratch_root.mkdir(mode=0o777)
        scratch_root.chmod(0o777)
        env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(self.root),
                   TMPDIR=str(scratch_root), TERM="xterm-256color")
        result = self.learner("/bin/bash", "--noprofile", "--norc", "-ec", "\n".join(examples), env=env)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"sample.txt: OK", result.stdout)
        self.assertIn(b"alpha\nbeta\ngamma\n", result.stdout)
        directory, = scratch_root.iterdir()
        sample = b"alpha\nbeta\ngamma\n"
        self.assertEqual((directory / "selection.txt").read_bytes(), sample)
        self.assertEqual((directory / "sample.txt").read_bytes(), sample)
        self.assertEqual((directory / "snapshot.txt").read_bytes(), sample * 2)
        # Re-running the reference truncates the existing snapshot before appending.
        replay = self.learner("/bin/bash", "--noprofile", "--norc", "-ec", examples[5],
                              env=env | {"scratch": str(directory)})
        self.assertEqual(replay.returncode, 0, replay.stderr.decode())
        self.assertEqual((directory / "snapshot.txt").read_bytes(), sample * 2)
        self.assertIn(b"No such file or directory", (directory / "errors.log").read_bytes())

    def test_guided_examples_run_as_learner_at_introduction(self):
        manage(self.manifest, self.gid, self.validator_uid)
        path = Path(os.environ.get("ACADEMY_PEDAGOGY_PREVIEW", MANIFEST.with_name("pedagogy.json")))
        order = activity_order(self.manifest)
        lessons = load_catalog(path)["skills"]
        env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(self.root), TERM="xterm-256color")
        separate_loopback = os.environ.get("ACADEMY_NATIVE_LOOPBACK_TEST") == "1"
        prepared = set()
        for skill in sorted(lessons, key=lambda row: order[row["introduced"]][1]):
            key = skill["introduced"]
            unit, _, exercise = order[key]
            with self.subTest(skill=skill["id"], exercise=key):
                action, target = ("prepare-review", key) if "parent" in exercise else ("prepare", unit)
                if target not in prepared:
                    self.assertTrue(execute(self.root, self.manifest, action, target)["success"])
                    prepared.add(target)
                command = skill["example"]["command"]
                for area in AREAS.values():
                    command = command.replace(f"{area}/", f"{self.root}{area}/")
                network = separate_loopback and unit in {"network-observation", "network-http", "dns-private"}
                result = self.learner("/bin/bash", "--noprofile", "--norc", "-c", command,
                                      env=env, network=network)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                if skill["id"] != "checksum.fixture-manifests":
                    self.assertEqual(result.stderr, b"")

    def test_reset_preserves_unrelated_entries(self):
        manage(self.manifest, self.gid, self.validator_uid)
        key = "site-record"
        exercise = self.items[key]
        target = exercise["native_work"] / exercise["artifact"]
        outside = self.root / "unrelated"
        outside.write_text("keep")
        target.symlink_to(outside)
        self.assertFalse(execute(self.root, self.manifest, "validate", key)["success"])
        self.assertTrue(execute(self.root, self.manifest, "reset", key)["success"])
        self.assertEqual(outside.read_text(), "keep")
        target.mkdir()
        (target / "personal").write_text("keep")
        self.assertFalse(execute(self.root, self.manifest, "reset", key)["success"])
        self.assertEqual((target / "personal").read_text(), "keep")

    def test_finish_preserves_output_replaced_after_validation(self):
        manage(self.manifest, self.gid, self.validator_uid)
        key = "site-record"
        exercise = self.items[key]
        target = exercise["native_work"] / exercise["artifact"]
        target.write_text(exercise["expected"])
        receipt = execute(self.root, self.manifest, "validate", key)
        changed = "x" * len(exercise["expected"])
        target.write_text(changed)
        args = {"identity": receipt["artifact_identity"]}
        outcome = execute(self.root, self.manifest, "finish-output", key, args)
        self.assertEqual(outcome, {"success": True, "preserved": True})
        self.assertEqual(target.read_text(), changed)
        target.unlink()
        target.mkdir()
        (target / "personal").write_text("keep")
        self.assertEqual(execute(self.root, self.manifest, "finish-output", key, args), outcome)
        self.assertEqual((target / "personal").read_text(), "keep")

    def test_recovery_rejects_configuration_from_previous_rotation(self):
        key = "archive-restore-recover"
        exercise = self.items[key]
        if len(exercise["native_inputs"]) == 1:
            self.skipTest("The transported backup is part of the pedagogical preview")
        manage(self.manifest, self.gid, self.validator_uid)
        execute(self.root, self.manifest, "prepare", "archive-restore")
        old_record = exercise["native_input"] / "backup/current.ini"
        output = exercise["native_work"] / exercise["artifact"]
        attempt = self.learner("/bin/bash", "-c", 'cat "$1" > "$2"', "bash",
                               str(old_record), str(output))
        self.assertEqual(attempt.returncode, 0, attempt.stderr.decode())
        self.assertFalse(execute(self.root, self.manifest, "validate", key)["success"])
        self.assertTrue(execute(self.root, self.manifest, "reset", key)["success"])

    def test_active_configuration_accepts_a_copy_and_rejects_the_retired_link(self):
        manage(self.manifest, self.gid, self.validator_uid)
        key = "current-config"
        exercise = self.items[key]
        unit = next(unit["unit"] for unit in self.manifest["units"] if exercise in unit["exercises"])
        execute(self.root, self.manifest, "prepare", unit)
        active, retired = exercise["native_inputs"]
        output = exercise["native_work"] / exercise["artifact"]
        for bundle, expected in ((retired, False), (active, True)):
            cmd = self.learner("cp", "-L", "--", str(bundle["path"] / "current"), str(output))
            self.assertEqual(cmd.returncode, 0, cmd.stderr.decode())
            self.assertEqual(execute(self.root, self.manifest, "validate", key)["success"], expected)
            self.assertTrue(execute(self.root, self.manifest, "reset", key)["success"])
        self.assertTrue((active["path"] / "current").is_symlink())

    @unittest.skipUnless(os.environ.get("ACADEMY_PEDAGOGY_PREVIEW"), "requires the pedagogical preview")
    def test_role_policy_requires_mode_and_preserves_prior_report(self):
        manage(self.manifest, self.gid, self.validator_uid)
        key = "operations-capstones-role-policy"
        execute(self.root, self.manifest, "prepare", "operations-capstones")
        exercise = self.items[key]
        output = exercise["native_work"] / exercise["artifact"]
        previous_report = exercise["native_work"] / "report.txt"
        previous_report.write_text("legacy report\n")
        source = exercise["native_input"] / "app.env"
        copied = self.learner("cp", "--", str(source), str(output))
        self.assertEqual(copied.returncode, 0, copied.stderr)
        wrong_mode = self.learner("chmod", "644", str(output))
        self.assertEqual(wrong_mode.returncode, 0, wrong_mode.stderr)
        self.assertIn("access mode", execute(self.root, self.manifest, "validate", key)["message"])
        correct_mode = self.learner("chmod", "640", str(output))
        self.assertEqual(correct_mode.returncode, 0, correct_mode.stderr)
        self.assertTrue(execute(self.root, self.manifest, "validate", key)["success"])
        self.assertTrue(execute(self.root, self.manifest, "reset", key)["success"])
        self.assertEqual(previous_report.read_text(), "legacy report\n")
        self.assertTrue(source.is_file())
