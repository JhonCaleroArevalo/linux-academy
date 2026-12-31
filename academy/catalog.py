"""Stable campaign positions and versioned assessment metadata."""

import hashlib
import json
import re

from .course import RESULT_COMPARISONS, valid_fixture_path
from .pedagogy import SYSTEM_OBSERVATIONS, reference_fingerprint

EVALUATION_FIELDS = {"position", "difficulty", "base_seconds"}
REVISION = re.compile(r"[0-9a-f]{64}")


def digest(record):
    encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def unique_keys(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("Duplicate assessment metadata key")
    return record


def apply_assessment_metadata(course, path, prefix):
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
    if data.keys() != {"schema", "required"} or type(data["schema"]) is not int or data["schema"] != 1:
        raise ValueError("Unknown assessment metadata schema")
    required = data["required"]
    exercises = [item for unit in course["units"] for item in unit["exercises"]]
    if not isinstance(required, dict) or required.keys() != {item["id"] for item in exercises}:
        raise ValueError("Assessment metadata must cover every required activity")
    for exercise in [*exercises, *course["reviews"]]:
        key = exercise["id"]
        instruction = course["instructions"][key]
        exercise["content_revision"] = digest({
            "reference": reference_fingerprint(exercise, prefix=prefix if str(prefix) != "/" else None),
            "brief": exercise["brief"],
            "title": exercise["title"],
            "dependencies": exercise["native_dependencies"],
            "working_copy": exercise.get("native_seed"),
            "copy_source": exercise.get("native_copy"),
            "assessment": exercise.get("assessment"),
            "instruction": instruction,
            "command": course["commands"][instruction["command"]],
            "lessons": exercise.get("lessons", ()),
            "explanation": exercise["explanation"],
            "review_parent": exercise.get("parent"),
        })
        if key in required:
            exercise["evaluation"] = required[key]
    validate_assessment_metadata(course)


def validate_assessment_metadata(course):
    """Check a full effective catalog or a prefix from compatible packages."""
    units = course["units"]
    exercises = [item for unit in units for item in unit["exercises"]]
    reviews = course["reviews"]
    activities = exercises + reviews
    if not any("evaluation" in item or "content_revision" in item for item in activities):
        return
    if len({item["id"] for item in activities}) != len(activities):
        raise ValueError("Duplicate permanent activity ID")
    previous = 0
    seen_positions = set()
    career = course.get("career")
    revisions = []
    for exercise in activities:
        key = exercise["id"]
        revision = exercise.get("content_revision")
        if not isinstance(revision, str) or not REVISION.fullmatch(revision):
            raise ValueError(f"Invalid content revision for {key}")
        artifact = exercise.get("artifact")
        if (not isinstance(artifact, str) or "/" in artifact or not valid_fixture_path(artifact)
                or not isinstance(exercise.get("expected"), str)
                or not isinstance(exercise.get("solution"), str) or not exercise["solution"].strip()):
            raise ValueError(f"Missing or invalid validator contract for {key}")
        if (exercise.get("system_observation") not in (None, *SYSTEM_OBSERVATIONS)
                or exercise.get("comparison", "exact") not in RESULT_COMPARISONS
                or exercise.get("artifact_format") not in (None, "gzip")):
            raise ValueError(f"Unknown validator for {key}")
        assessment = exercise.get("assessment")
        if assessment is not None and (
            not isinstance(assessment, dict)
            or assessment.get("fixture") not in exercise.get("fixtures", {})
            or assessment.get("profile") not in (None, "text-grep")
            or (assessment.get("profile") is None and not isinstance(assessment.get("pattern"), str))
        ):
            raise ValueError(f"Unknown tool assessment for {key}")
    for unit in units:
        for exercise in unit["exercises"]:
            key = exercise["id"]
            evaluation = exercise.get("evaluation")
            if not isinstance(evaluation, dict) or evaluation.keys() != EVALUATION_FIELDS:
                raise ValueError(f"Missing or invalid assessment metadata for {key}")
            position = evaluation["position"]
            seconds = evaluation["base_seconds"]
            if (type(position) is not int or position < 1 or position in seen_positions
                    or career is None and position <= previous):
                raise ValueError(f"Invalid campaign position for {key}")
            seen_positions.add(position)
            if evaluation["difficulty"] not in ("Normal", "Difficult"):
                raise ValueError(f"Invalid assessment difficulty for {key}")
            if type(seconds) is not int or seconds < (300 if position <= 20 else 60):
                raise ValueError(f"Invalid assessment time for {key}")
            previous = position
            revisions.append((key, unit["unit"], exercise["content_revision"], evaluation))
    if any("evaluation" in review for review in reviews):
        raise ValueError("Optional reviews cannot be scored")
    revisions.extend((review["id"], review["parent"], review["content_revision"]) for review in reviews)
    if career:
        revisions.extend((career, [(item["id"], item["brief"]["context"]) for item in activities]))
    course["catalog_revision"] = digest(revisions)


def register_catalog(db, course):
    """Reserve published exercise and review identities across catalog changes."""
    if "catalog_revision" not in course:
        return
    protected = set(course.get("career", {}).get("protected_intro", ()))
    identities = [(item["id"], item["evaluation"]["position"], None,
                   int(item["evaluation"]["position"] <= 20 or item["id"] in protected))
                  for unit in course["units"] for item in unit["exercises"]]
    identities.extend((item["id"], None, item["parent"], 0) for item in course["reviews"])
    db.execute("SAVEPOINT register_catalog")
    try:
        published = {key: (position, parent, intro) for key, position, parent, intro in db.execute(
            "SELECT exercise, position, review_parent, protected_intro FROM campaign_identities",
        )}
        high_water = max((position for position, _, _ in published.values() if position is not None), default=0)
        new_identities = []
        for key, position, parent, intro in identities:
            if key in published:
                if published[key][:2] != (position, parent):
                    raise ValueError(f"Published campaign position or review parent changed for {key}")
                if published[key][2] != intro:
                    raise ValueError(f"Published introductory protection changed for {key}")
            elif position is not None and position <= high_water:
                raise ValueError(f"Cannot insert {key} before or at a published campaign position")
            else:
                new_identities.append((key, position, parent, intro))
        if "career" in course and published.keys() - {key for key, *_ in identities}:
            raise ValueError("The career catalog must retain all published activity IDs")
        db.executemany("INSERT INTO campaign_identities VALUES (?, ?, ?, ?)", new_identities)
    except BaseException:
        db.execute("ROLLBACK TO register_catalog")
        raise
    finally:
        db.execute("RELEASE register_catalog")
