from contextlib import closing
from copy import deepcopy
from pathlib import Path
import sqlite3
import tempfile
import unittest

from academy.catalog import register_catalog, validate_assessment_metadata
from academy.migrations import migrate
from academy.native_course import read_course

PATH = Path("course/v7/manifest.json")


class CatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = read_course(PATH)

    def test_foundation_positions_and_content_revisions(self):
        required = [item for unit in self.catalog["units"] for item in unit["exercises"]]
        self.assertEqual(len(self.catalog["reviews"]), 15)
        self.assertEqual([item["evaluation"]["position"] for item in required], list(range(1, 386)))
        self.assertEqual((required[19]["id"], required[20]["id"]), ("field-inventory", "field-empty"))
        self.assertTrue(all(item["evaluation"]["base_seconds"] >= 300 for item in required[:20]))
        with tempfile.TemporaryDirectory() as directory:
            temporary = read_course(PATH, prefix=Path(directory))
            self.assertEqual(self.catalog["catalog_revision"], temporary["catalog_revision"])

    def test_rejects_invalid_assessment_metadata(self):
        for field, value, message in (
            ("position", 1, "campaign position"),
            ("difficulty", "Hardcore", "difficulty"),
            ("base_seconds", 299, "time"),
            ("base_seconds", True, "time"),
        ):
            with self.subTest(field=field, value=value):
                catalog = deepcopy(self.catalog)
                catalog["units"][0]["exercises"][1]["evaluation"][field] = value
                with self.assertRaisesRegex(ValueError, message):
                    validate_assessment_metadata(catalog)
        catalog = deepcopy(self.catalog)
        catalog["reviews"][0]["evaluation"] = {"position": 386, "difficulty": "Normal", "base_seconds": 120}
        with self.assertRaisesRegex(ValueError, "Optional reviews"):
            validate_assessment_metadata(catalog)
        catalog = deepcopy(self.catalog)
        catalog["units"][0]["exercises"][0]["system_observation"] = "unknown-observation"
        with self.assertRaisesRegex(ValueError, "Unknown validator"):
            validate_assessment_metadata(catalog)

    def test_position_history_across_growth_retirement_and_revision(self):
        catalog = deepcopy(self.catalog)
        required = [item for unit in catalog["units"] for item in unit["exercises"]]
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "test.sqlite"
            migrate(database)
            with closing(sqlite3.connect(database)) as db:
                register_catalog(db, catalog)
                catalog["units"][0]["exercises"].pop(0)
                catalog["units"][0]["exercises"][0]["content_revision"] = "c" * 64
                template = required[-1]
                appended = []
                catalog["units"].append({"unit": "fixture-unit", "exercises": appended})
                for count in (800, 1200, 1600, 2000):
                    for position in range(386 + len(appended), count - 15 + 1):
                        appended.append(template | {"id": f"fixture-{position}",
                                                    "evaluation": template["evaluation"] | {"position": position}})
                    old_revision = catalog["catalog_revision"]
                    validate_assessment_metadata(catalog)
                    self.assertNotEqual(catalog["catalog_revision"], old_revision)
                    register_catalog(db, catalog)
                    register_catalog(db, catalog)
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM campaign_identities").fetchone(), (count,))
                    self.assertEqual(db.execute("SELECT position FROM campaign_identities WHERE exercise = 'site-record'")
                                     .fetchone(), (1,))
                replacement = required[0] | {"id": "replacement"}
                catalog["units"][0]["exercises"].insert(0, replacement)
                validate_assessment_metadata(catalog)
                with self.assertRaisesRegex(ValueError, "published campaign position"):
                    register_catalog(db, catalog)
                catalog["units"][0]["exercises"].pop(0)
                review = catalog["reviews"][0]
                review["parent"] = required[2]["id"]
                validate_assessment_metadata(catalog)
                with self.assertRaisesRegex(ValueError, "review parent changed"):
                    register_catalog(db, catalog)
