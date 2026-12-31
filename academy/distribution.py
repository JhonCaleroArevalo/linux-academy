"""Resolve and validate the complete Academy catalog."""

from dataclasses import dataclass
from graphlib import TopologicalSorter
import json
from pathlib import Path

from .catalog import register_catalog, validate_assessment_metadata
from .career import validate_career
from .native_course import AREAS, WORK_PATH
from .pedagogy import activity_order
from .pipelines import read_scenarios

BASE = "linux-academy"
CATALOG = "linux-academy-catalog"
CORE_VERSION = 2
COMPATIBLE_CORE_VERSIONS = (1, CORE_VERSION)
CURRICULUM_SCHEMA = 1
CONTENT = Path("/usr/share/linux-academy/content")
READY = Path("/var/lib/linux-academy-content")
def read_package(root, name):
    return read_manifest(root / name / "curriculum.json", name)


def read_manifest(path, name, *, payload=None):
    record = json.loads(path.read_bytes() if payload is None else payload)
    if (record["package"] != name or record["schema"] != CURRICULUM_SCHEMA
            or record["core_version"] not in COMPATIBLE_CORE_VERSIONS
            or record["core_version"] == 1 and "career" in record):
        raise ValueError("Incompatible curriculum manifest")
    if name == BASE:
        return record
    if record["core_version"] == CORE_VERSION and "career" not in record:
        raise ValueError("The complete curriculum requires career metadata")
    ids = [item["id"] for unit in record["units"] for item in unit["exercises"]]
    ids.extend(item["id"] for item in record["reviews"])
    if not ids or ids != record["exercises"] or len(set(ids)) != len(ids):
        raise ValueError("Invalid activity inventory")
    if (set(record["pipelines"]) - set(ids) or set(record["instructions"]) != set(ids)):
        raise ValueError("Invalid exercise references")
    return record


def join_packages(packages, prefix=Path("/"), *, arrange=None):
    """Combine unit fragments in dependency order and check their references."""
    units = {}
    ids = set()
    rank_sets = {}
    course = {"release": "foundation-v7", "sequential": True, "reviews": [],
              "instructions": {}, "commands": {}, "topics": {}, "rank_sets": rank_sets,
              "competencies": {}, "teaching": {},
              "pipelines": {}, "distribution": True, "units": []}
    expanded = []
    for record in packages:
        if "career" in record:
            if "career" in course or len(packages) != 1 or arrange is not None:
                raise ValueError("Career metadata belongs to the complete catalog")
            course["career"] = record["career"]
    if arrange is not None and "career" in course:
        raise ValueError("Only the publisher arranges curriculum fragments")
    for record in packages:
        declared = [item["id"] for unit in record["units"] for item in unit["exercises"]]
        declared.extend(item["id"] for item in record["reviews"])
        if declared != record["exercises"] or len(declared) != len(set(declared)):
            raise ValueError("Invalid activity fragment inventory")
        if ids.intersection(record["exercises"]):
            raise ValueError("An exercise already belongs to another package")
        for unit in record["units"]:
            key = unit["unit"]
            exercises = unit["exercises"]
            if key in units:
                if arrange is None and course["units"][-1]["unit"] != key:
                    raise ValueError("A unit fragment must continue the last published unit")
                units[key]["exercises"].extend(exercises)
            else:
                units[key] = unit | {"exercises": list(exercises)}
                course["units"].append(units[key])
            expanded.extend(exercises)
        expanded.extend(record["reviews"])
        course["reviews"].extend(record["reviews"])
        ids.update(record["exercises"])
        for field in ("instructions", "commands", "topics", "rank_sets", "competencies", "teaching"):
            if any(key in course[field] and course[field][key] != value
                   for key, value in record[field].items()):
                raise ValueError(f"Conflicting curriculum {field}")
            course[field].update(record[field])
        course["pipelines"].update(read_scenarios(record["pipelines"]))

    if arrange is not None:
        arrange(course)
    if "career" in course:
        validate_career(course["career"], course["units"], course["reviews"])

    required = {item["id"] for unit in course["units"] for item in unit["exercises"]}
    if any(item["parent"] not in required for item in course["reviews"]):
        raise ValueError("Review parent is unavailable")

    order = activity_order(course)
    skills = course["teaching"]
    if set(course["competencies"]) != ids or any(skill["introduced"] not in order for skill in skills.values()):
        raise ValueError("Invalid competency inventory")

    def taught(skill, key):
        before = skills[skill]["introduced"]
        return order[before][1] <= order[key][1] and ("parent" not in order[before][2] or before == key)

    tuple(TopologicalSorter({key: skill["prerequisites"] for key, skill in skills.items()}).static_order())
    for skill in skills.values():
        if any(key not in skills or not taught(key, skill["introduced"]) for key in skill["prerequisites"]):
            raise ValueError("Competency instruction is unavailable")
    for key, requirements in course["competencies"].items():
        if (any(skill not in skills or not taught(skill, key) for skill in requirements["required"])
                or any(item not in required or order[item][1] >= order[key][1]
                       for item in requirements.get("practice_requires", ()))):
            raise ValueError("Exercise requires instruction or practice that has not been taught")

    def native_path(value, roots):
        path = Path(value)
        if ".." in path.parts or not any(root in path.parents for root in roots):
            raise ValueError(f"Invalid native resource path: {path}")
        return prefix / path.relative_to("/")

    def native_exercise(item):
        if (set(item["native_dependencies"]) - ids
                or course["instructions"][item["id"]]["command"] not in course["commands"]):
            raise ValueError("Exercise dependency is unavailable")
        return item | {
            "native_work": native_path(item["native_work"], (WORK_PATH,)),
            "native_input": native_path(item["native_input"], tuple(AREAS.values())),
            "native_inputs": [bundle | {"path": native_path(bundle["path"], tuple(AREAS.values()))}
                              for bundle in item["native_inputs"]],
        }

    for unit in course["units"]:
        unit["exercises"] = [native_exercise(item) for item in unit["exercises"]]
    course["reviews"] = [native_exercise(item) for item in course["reviews"]]
    paths = [bundle["path"] for item in expanded for bundle in item["native_inputs"]]
    if len(set(paths)) != len(paths):
        raise ValueError("Duplicate native resource bundle")
    course["native"] = {"roots": tuple(prefix / path.relative_to("/") for path in AREAS.values()),
                        "work": prefix / WORK_PATH.relative_to("/"), "version": 1}
    validate_assessment_metadata(course)
    return course


@dataclass(frozen=True)
class PublishedCatalog:
    course: dict
    info: dict


class InstalledCatalog:
    def __init__(self, content=CONTENT, ready=READY, prefix=Path("/")):
        self.content = content
        self.ready = ready
        self.prefix = prefix
        self.cached = None
        self.signature = None

    def current(self):
        def stamp(path):
            info = path.stat()
            return info.st_ino, info.st_mtime_ns, info.st_size

        marker = self.ready / (CATALOG + ".ready")
        root = self.content / CATALOG
        signature = (stamp(root / "curriculum.json"), stamp(root / "validation/index.json"), stamp(marker))
        if self.cached is not None and signature == self.signature:
            return self.cached
        record = read_package(self.content, CATALOG)
        version = record["version"]
        index = json.loads((root / "validation/index.json").read_text())
        if marker.read_text().strip() != version or index["version"] != version:
            raise ValueError("The catalog and validator are not ready for the same version")
        for value in record["resources"]:
            path = self.prefix / Path(value).relative_to("/")
            if not path.is_dir() or path.is_symlink():
                raise ValueError(f"Missing laboratory resource: {value}")
        self.cached = PublishedCatalog(join_packages([record], self.prefix) | {"shared_catalog": True},
                                       {"version": version, "exercise_count": len(record["exercises"])})
        self.signature = signature
        return self.cached


def portable_course(path):
    catalog = path.parent.parent / "catalog.json"
    if catalog.is_file():
        return join_packages([read_manifest(catalog, CATALOG)]) | {"shared_catalog": True}
    from .native_course import read_course

    return read_course(path)


def packaged_installation():
    return Path(__file__).resolve().parent.parent == Path("/usr/lib/linux-academy")


class CourseRuntime:
    """Refresh a complete catalog while retaining the current database."""

    def __init__(self, db, catalog):
        self.db = db
        self.catalog = catalog
        self.published = None
        self.progress = None
        self.refresh()

    def refresh(self):
        from .course import Progress

        try:
            published = self.catalog.current()
        except (OSError, ValueError, KeyError, TypeError):
            if self.progress is None:
                raise
            return self.progress
        if published is not self.published:
            if self.progress and not self.progress.can_refresh():
                return self.progress
            try:
                if "career" not in published.course:
                    register_catalog(self.db, published.course)
                progress = Progress(self.db, published.course)
            except ValueError:
                if self.progress is None:
                    raise
                return self.progress
            self.progress = progress
            self.published = published
        return self.progress

    def info(self):
        return self.published.info
