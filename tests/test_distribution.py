import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

from academy.course import Progress
from academy.distribution import BASE, CATALOG, CourseRuntime, InstalledCatalog, portable_course
from academy.migrations import migrate
from academy.native_course import read_course
from academy.ranked_rules import terms
from career_fixture import BACKFILL, with_protected_backfill

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "deploy"))
spec = importlib.util.spec_from_file_location("academy_build_deb", ROOT / "deploy/build-deb.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


class DistributionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base, cls.catalog = builder.release_packages()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ready = self.root / "ready"
        self.ready.mkdir()
        self.content = self.root / "curriculum"
        self.detector = InstalledCatalog(self.content, self.ready, self.root)
        database = self.root / "academy.sqlite"
        migrate(database)
        self.db = sqlite3.connect(database)
        self.addCleanup(self.db.close)

    def install(self, record):
        package = self.content / CATALOG
        builder.write(package / "curriculum.json", json.dumps(record, default=builder.encode_path))
        builder.validation_files(package / "validation", record)
        for bundle in record["resources"]:
            (self.root / Path(bundle).relative_to("/")).mkdir(parents=True, exist_ok=True)
        (self.ready / (CATALOG + ".ready")).write_text(record["version"])

    def test_all_formats_use_the_complete_catalog(self):
        self.install(self.catalog)
        source_path = self.content / CATALOG / "curriculum.json"
        payload = source_path.read_bytes()
        native = read_course(ROOT / "course/v7/manifest.json")
        portable_path = self.root / "course/v7/manifest.json"
        builder.write(portable_path.parent.parent / "catalog.json", payload.decode())
        debian = self.detector.current().course
        portable = portable_course(portable_path)
        self.assertEqual(debian["catalog_revision"], portable["catalog_revision"])
        self.assertEqual(len(self.catalog["exercises"]), 450)
        def normalized(items):
            return {item["id"]: {**item, "brief": {field: text for field, text in item["brief"].items()
                                                    if field != "context"}}
                    for item in items}

        published = {key: item for key, item in normalized(
            item for unit in portable["units"] for item in unit["exercises"]
        ).items()}
        original = normalized(item for unit in native["units"] for item in unit["exercises"])
        def json_record(value):
            return json.dumps(value, sort_keys=True, default=str)

        self.assertEqual(json_record({key: published[key] for key in original}), json_record(original))
        self.assertEqual(json_record(normalized(portable["reviews"])), json_record(normalized(native["reviews"])))
        self.assertEqual({a["evaluation"]["position"] for a in published.values()}, set(range(1, 436)))
        self.assertEqual(portable["career"], debian["career"])
        self.assertEqual(len(portable["career"]["chapters"]), 8)
        self.assertEqual([len(chapter["units"]) for chapter in portable["career"]["chapters"]],
                         [7, 6, 11, 15, 17, 9, 8, 4])

    def test_catalog_refresh_keeps_full_content_until_ready(self):
        self.install(self.catalog)
        runtime = CourseRuntime(self.db, self.detector)
        progress = runtime.refresh()
        progress.validate("site-record", True)
        newer = self.catalog | {"version": "1:9.9-1"}
        self.install(newer)
        marker = self.ready / (CATALOG + ".ready")
        marker.write_text(self.catalog["version"])
        self.assertIs(runtime.refresh(), progress)
        self.assertEqual(runtime.info()["exercise_count"], 450)
        marker.write_text(newer["version"])
        self.assertIsNot(runtime.refresh(), progress)
        self.assertEqual(runtime.info()["version"], newer["version"])
        self.assertIn("site-record", runtime.progress.completed())

    def test_expansion_keeps_promotions_access_and_rebinds_advance(self):
        self.install(self.catalog)
        runtime = CourseRuntime(self.db, self.detector)
        progress = runtime.refresh()
        for chapter in progress.chapters[:2]:
            for unit in chapter["units"]:
                for item in progress.unit_by_id[unit]["exercises"]:
                    progress.validate(item["id"], True)
        old_ready = progress.next_required()
        old_earned = progress.grants("chapter")
        self.assertEqual(len(old_earned), 3)
        self.db.execute("""UPDATE workspace_session SET advance = 'old-token',
            advance_to = ?, advance_revision = ?""", (old_ready, progress.manifest["catalog_revision"]))
        self.db.commit()
        candidate = with_protected_backfill(self.catalog)
        self.install(candidate)
        new = runtime.refresh()
        self.assertEqual(new.grants("chapter"), old_earned)
        self.assertEqual(new.completed(), progress.completed())
        self.assertFalse(new.locked(new.exercises[old_ready]))
        self.assertEqual(new.next_required(), BACKFILL)
        token, target, revision = self.db.execute(
            "SELECT advance, advance_to, advance_revision FROM workspace_session"
        ).fetchone()
        self.assertNotEqual(token, "old-token")
        self.assertEqual((target, revision), (BACKFILL, new.manifest["catalog_revision"]))
        self.assertEqual(new.assessment(new.exercises[BACKFILL])["position"], 436)
        with self.assertRaises(ValueError):
            terms(new.assessment(new.exercises[BACKFILL]), True)
        self.assertEqual(terms(new.assessment(new.exercises[BACKFILL]), False).seconds, 300)

        new.validate(BACKFILL, True)
        self.assertEqual(new.next_required(), old_ready)
        self.assertEqual(new.grants("chapter"), old_earned)

        candidate["career"]["protected_intro"].remove(BACKFILL)
        self.install(candidate)
        self.assertIs(runtime.refresh(), new)

    def test_compatible_catalog_retains_academic_standing(self):
        legacy = Progress(self.db, read_course(ROOT / "course/v7/manifest.json"))
        legacy.validate("site-record", True)
        self.db.execute("UPDATE course_enrollment SET release = 'foundation-v4'")
        expected = legacy.overview()["rank"]
        self.install(self.catalog)
        runtime = CourseRuntime(self.db, self.detector)
        self.assertEqual(runtime.refresh().overview()["rank"], expected)

    def test_release_inputs_and_staging_exclude_development(self):
        self.assertEqual({record["package"] for record in builder.release_packages()}, {BASE, CATALOG})
        inputs = builder.release_inputs(ROOT)
        filenames = {path.name for path in inputs}
        self.assertTrue({"ranked_state.py", "ranked.js", "rank-vfx-canvas.js", "medal-effects-root-v.webp", "hardcore-skull.webp"} <= filenames)
        stage = self.root / BASE
        builder.prepare_package(stage, self.base, 0)
        control = (stage / "DEBIAN/control").read_text()
        self.assertIn("linux-academy-catalog (>= ", control)
        self.assertIn("Architecture: amd64", control)
        self.assertIn("python3-venv", control)
        self.assertNotIn("linux-academy-pro", control)
        self.assertTrue((stage / "usr/share/doc" / BASE / "LICENSE").is_file())
        runtime = stage / builder.INSTALL / "academy"
        self.assertTrue((runtime / "ranked_state.py").is_file())
        self.assertTrue((runtime / "static/assets/ranked.js").is_file())
        from academy.rapid_fire import load_bank

        bank = runtime / "rapid_fire_bank"
        self.assertEqual(len(load_bank(bank)), 1000)
        self.assertFalse((runtime / "static/assets/rapid_fire_bank").exists())
        self.assertTrue(all(path.stat().st_mode & 0o007 == 0 for path in bank.iterdir()))
        builder.verify_files(stage, (path for path in stage.rglob("*") if path.is_file()))
        from release_check import DEVELOPMENT_MARKERS

        evidence = runtime / "static/assets" / "copied.js"
        evidence.write_bytes(DEVELOPMENT_MARKERS[0])
        with self.assertRaisesRegex(ValueError, "Development mechanism"):
            builder.verify_files(stage, [evidence])
        dev_module = stage / "development" / "web.py"
        builder.write(dev_module, "pass")
        with self.assertRaisesRegex(ValueError, "Ineligible release file"):
            builder.verify_files(stage, [dev_module])
