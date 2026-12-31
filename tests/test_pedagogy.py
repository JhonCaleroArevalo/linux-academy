from contextlib import closing
from copy import deepcopy
import gzip
import io
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest

from academy.course import Progress
from academy.native_course import read_course
from academy.pedagogy import activity_order, check_catalog, load_catalog
from academy.validator import check

MANIFEST = Path("course/v7/manifest.json")
PREVIEW = Path("course/v7/pedagogy.json")


class PedagogyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.course = read_course(MANIFEST, pedagogy_path=PREVIEW)
        cls.catalog = load_catalog(PREVIEW)

    def test_sequential_visibility_and_reference_separation(self):
        with closing(sqlite3.connect(":memory:")) as db:
            progress = Progress(db, self.course)
            site, quoted = progress.overview()["units"][0]["exercises"]
            self.assertTrue(site["lessons"])
            self.assertNotIn("solution", site)
            self.assertNotIn(".site-record", str(site))
            self.assertTrue(quoted["locked"])
            self.assertNotIn("lessons", quoted)
            progress.validate(site["id"], True)
            progress.validate(quoted["id"], True)
            warehouse = progress.activities["current-config"]
            self.assertTrue(progress.locked(warehouse))
            slots = list(progress.exercises)
            self.assertEqual(slots[:3], ["site-record", "quoted-path", "log-sample"])
            self.assertGreater(slots.index("current-config"), 49)
            for key in slots[:slots.index("metadata-resolve-current")]:
                progress.validate(key, True)
            self.assertTrue(progress.locked(warehouse))
            progress.validate("metadata-resolve-current", True)
            self.assertFalse(progress.locked(warehouse))
            link = next(row for unit in progress.overview()["units"] for row in unit["exercises"]
                        if row["id"] == "current-config")
            self.assertIn("service-v2.conf", str(link["brief"]["known"]))
            self.assertNotIn("/warehouse/production", str(link))
            self.assertNotIn("native_inputs", link)
            self.assertEqual(len(activity_order(self.course)), 400)

    def test_unknown_competency_fails(self):
        bad = deepcopy(self.catalog)
        bad["activities"][0]["required"].append("future.unregistered")
        with self.assertRaisesRegex(ValueError, "Invalid activity competencies"):
            check_catalog(self.course, bad)

    def test_duplicates_fail(self):
        bad = deepcopy(self.catalog)
        bad["activities"].append(bad["activities"][0])
        with self.assertRaisesRegex(ValueError, "Duplicate activity"):
            check_catalog(self.course, bad)

    def test_late_and_optional_instruction_cannot_be_required_early(self):
        for introduction in ("current-config", "review-list-hidden"):
            with self.subTest(introduction=introduction):
                bad = deepcopy(self.catalog)
                next(skill for skill in bad["skills"] if skill["id"] == "cp.bytes")["introduced"] = introduction
                with self.assertRaisesRegex(ValueError, "untaught competency|introduced before its prerequisites"):
                    check_catalog(self.course, bad)

    def test_required_practice_must_be_earlier_and_mandatory(self):
        for prerequisite in ("deployment-handover", "find-link-review"):
            with self.subTest(prerequisite=prerequisite):
                catalog = deepcopy(self.catalog)
                warehouse = next(item for item in catalog["activities"] if item["id"] == "current-config")
                warehouse["practice_requires"] = [prerequisite]
                with self.assertRaisesRegex(ValueError, "Required practice does not precede"):
                    check_catalog(self.course, catalog)

    def test_reviews_unlock_after_the_matching_mandatory_practice(self):
        with closing(sqlite3.connect(":memory:")) as db:
            progress = Progress(db, self.course)
            for key, parent in {
                "review-ls-size": "metadata-config-size",
                "review-cat-number": "file-inspection-number",
                "review-cat-squeeze": "field-line-endings",
            }.items():
                with self.subTest(review=key):
                    review = progress.reviews[key]
                    self.assertEqual(review["parent"], parent)
                    self.assertTrue(progress.locked(review, {"site-record", "quoted-path"}))
                    self.assertFalse(progress.locked(review, {parent}))

    def test_incomplete_catalog_fails_the_publication_check(self):
        draft = deepcopy(self.catalog)
        draft["activities"].pop()
        with self.assertRaisesRegex(ValueError, "Incomplete pedagogy release"):
            check_catalog(self.course, draft, complete=True)

    def test_cycle_fails(self):
        bad = deepcopy(self.catalog)
        next(skill for skill in bad["skills"] if skill["id"] == "fs.path")["prerequisites"] = ["ls.hidden"]
        with self.assertRaisesRegex(ValueError, "Circular competency dependency"):
            check_catalog(self.course, bad)

    def test_text_comparisons_preserve_required_delimiters_and_record_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            artifact = work / "report"
            cases = {
                "spaces": ("api west owner\n", b"api  west   owner\n",
                           (b"api\twest owner\n", b" api west owner\n", b"api west owner\r\n")),
                "numbered-lines": ("1 boot started\n2\n3 cache ready\n",
                                   b"     1\tboot started\n     2\t\n     3\tcache ready\n",
                                   (b"1 boot  started\n2\n3 cache ready\n",
                                    b"1 boot started\n2 unexpected\n3 cache ready\n",
                                    b"1 boot started\n2\n4 cache ready\n")),
            }
            for comparison, (expected, alternate, invalid) in cases.items():
                with self.subTest(comparison=comparison):
                    artifact.write_bytes(alternate)
                    self.assertTrue(check(work, artifact.name, expected, comparison)["success"])
                    for record in invalid:
                        artifact.write_bytes(record)
                        self.assertFalse(check(work, artifact.name, expected, comparison)["success"])

    def test_archive_accepts_alternate_headers_and_rejects_invalid_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            artifact = work / "daily.log.gz"
            expected = "opened\nclosed\n"
            payload = expected.encode()
            for instant in (0, 123):
                compressed = gzip.compress(payload, mtime=instant)
                artifact.write_bytes(compressed)
                self.assertTrue(check(work, artifact.name, expected, artifact_format="gzip")["success"])
            for invalid in (payload, compressed[:-2], gzip.compress(b"other"),
                            gzip.compress(b"x" * 65537)):
                with self.subTest(size=len(invalid)):
                    artifact.write_bytes(invalid)
                    self.assertFalse(check(work, artifact.name, expected, artifact_format="gzip")["success"])

    def test_tar_contract_checks_modes_contents_and_link_relationships(self):
        members = {
            "source": {"mode": "0640", "text": "hello\n"},
            "mirror": {"hardlink": "source"},
            "latest": {"symlink": "source"},
        }

        def build(first="source", mode=0o640, link=None, extra=None):
            with io.BytesIO() as data:
                with tarfile.open(fileobj=data, mode="w") as archive:
                    record = tarfile.TarInfo(first)
                    record.mode, record.size = mode, 6
                    archive.addfile(record, io.BytesIO(b"hello\n"))
                    other = tarfile.TarInfo("mirror" if first == "source" else "source")
                    other.type, other.linkname = tarfile.LNKTYPE, link or first
                    archive.addfile(other)
                    latest = tarfile.TarInfo("latest")
                    latest.type, latest.linkname = tarfile.SYMTYPE, "source"
                    archive.addfile(latest)
                    if extra:
                        archive.addfile(tarfile.TarInfo(extra))
                return data.getvalue()

        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            artifact = work / "handover.tar"
            for data, accepted in (
                (build(), True), (build("mirror"), True), (build(mode=0o644), False),
                (build(link="../../private"), False), (build(extra="../extra"), False),
                (build()[:1536], False), (gzip.compress(build()), False),
            ):
                artifact.write_bytes(data)
                self.assertEqual(check(work, artifact.name, "", members=members)["success"], accepted)
