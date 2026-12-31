"""Apply and validate explicit teaching and assessment contracts."""

import hashlib
import json
import re
import shlex
from pathlib import Path

from .course import RESULT_COMPARISONS, valid_fixture_path

SKILL_ID = re.compile(r"[a-z][a-z0-9]*(?:[.-][a-z0-9]+)+")
BRIEF_FIELDS = ("context", "objective", "known", "requirements")
SYSTEM_OBSERVATIONS = (
    "learner-account", "learner-group", "learner-login-shell", "kernel-release", "kernel-platform",
    "online-cpu-count", "udev-version",
)


def activity_order(manifest):
    """Use real sequential slots. A review is available immediately after its parent."""
    ordered = {}
    for unit_number, unit in enumerate(manifest["units"], 1):
        for activity_number, activity in enumerate(unit["exercises"], 1):
            ordered[activity["id"]] = (unit["unit"], (unit_number, activity_number, 0), activity)
    for review in manifest["reviews"]:
        unit, parent_position, _ = ordered[review["parent"]]
        ordered[review["id"]] = (unit, (*parent_position[:2], 1), review)
    return ordered


def required_text(value):
    return isinstance(value, str) and bool(value.strip()) and value.count("`") % 2 == 0


def duplicate_checked(records, label):
    indexed = {record["id"]: record for record in records}
    if len(indexed) != len(records):
        raise ValueError(f"Duplicate {label} identifier")
    return indexed


def check_catalog(manifest, catalog, *, complete=False):
    if catalog["version"] != 1:
        raise ValueError("Unknown pedagogy catalog version")
    order = activity_order(manifest)
    skills = duplicate_checked(catalog["skills"], "competency")
    activities = duplicate_checked(catalog["activities"], "activity")
    if complete and activities.keys() != order.keys():
        raise ValueError(f"Incomplete pedagogy release: {len(activities)} of {len(order)} activities")
    for identifier, spec in activities.items():
        practice = spec.get("practice_requires", [])
        if practice and (not isinstance(practice, list) or identifier not in order
                         or any(key not in order or "parent" in order[key][2]
                                or order[key][1] >= order[identifier][1] for key in practice)):
            raise ValueError(f"Required practice does not precede {identifier}")
    for identifier, skill in skills.items():
        if not SKILL_ID.fullmatch(identifier) or skill["introduced"] not in order:
            raise ValueError(f"Invalid competency introduction: {identifier}")
        if not all(required_text(skill[field]) for field in ("title", "lesson")):
            raise ValueError(f"Missing instruction: {identifier}")
        example = skill["example"]
        if not all(required_text(example[field]) for field in ("command", "explanation")):
            raise ValueError(f"Missing guided demonstration: {identifier}")
        if any(key not in skills for key in skill["prerequisites"]):
            raise ValueError(f"Unknown prerequisite: {identifier}")

    visited = set()
    visiting = set()

    def visit(identifier):
        if identifier in visiting:
            raise ValueError(f"Circular competency dependency: {identifier}")
        if identifier not in visited:
            visiting.add(identifier)
            for prerequisite in skills[identifier]["prerequisites"]:
                visit(prerequisite)
            visiting.remove(identifier)
            visited.add(identifier)

    for identifier in skills:
        visit(identifier)

    def taught_by(prerequisite, activity):
        _, first, source = order[skills[prerequisite]["introduced"]]
        _, target, destination = order[activity]
        return first <= target and (
            "parent" not in source or source["id"] == destination["id"]
        )

    for identifier, skill in skills.items():
        if any(not taught_by(key, skill["introduced"]) for key in skill["prerequisites"]):
            raise ValueError(f"Competency introduced before its prerequisites: {identifier}")

    for identifier, spec in activities.items():
        if identifier not in order:
            raise ValueError(f"Unknown activity: {identifier}")
        required = spec["required"]
        optional = spec.get("optional", [])
        if (not required or spec["primary"] not in required or len(set(required)) != len(required)
                or len(set(optional)) != len(optional) or set(required) & set(optional)
                or any(key not in skills for key in required + optional)):
            raise ValueError(f"Invalid activity competencies: {identifier}")
        if any(not taught_by(key, identifier) for key in required):
            raise ValueError(f"Activity requires untaught competency: {identifier}")
        brief = spec["brief"]
        if (brief.keys() != set(BRIEF_FIELDS) or not required_text(brief["context"])
                or not required_text(brief["objective"])
                or any(not isinstance(brief[key], list) or not brief[key]
                       or not all(required_text(text) for text in brief[key])
                       for key in ("known", "requirements"))):
            raise ValueError(f"Incomplete exercise brief: {identifier}")
        if (len(spec["hints"]) != 4 or not all(required_text(text) for text in spec["hints"])
                or not required_text(spec["explanation"])):
            raise ValueError(f"Incomplete guidance: {identifier}")
        scripts = [spec[field] for field in ("reference_prefix", "reference_program") if field in spec]
        if len(scripts) > 1 or any(not required_text(script) for script in scripts):
            raise ValueError(f"Invalid reference walkthrough: {identifier}")
        _, _, exercise = order[identifier]
        if "reference_command" in spec and spec["reference_command"] not in manifest["commands"]:
            raise ValueError(f"Unknown reference command: {identifier}")
        if "expected_text" in spec and (not isinstance(spec["expected_text"], str)
                or len(spec["expected_text"].encode()) > 65536 or "result" in spec
                or "system_observation" in spec or exercise.get("assessment")):
            raise ValueError(f"Invalid revised text expectation: {identifier}")
        if "system_observation" in spec and (
                spec["system_observation"] not in SYSTEM_OBSERVATIONS
                or "result" in spec or exercise.get("assessment")):
            raise ValueError(f"Invalid system observation: {identifier}")
        if "comparison" in spec and (
                spec["comparison"] not in RESULT_COMPARISONS
                or exercise.get("assessment") or "result" in spec):
            raise ValueError(f"Invalid revised result comparison: {identifier}")
        if result := spec.get("result"):
            if "members" in result:
                members = result["members"]
                if (result.keys() != {"artifact", "members"}
                        or not valid_fixture_path(result["artifact"]) or "/" in result["artifact"]
                        or not isinstance(members, dict) or not 1 <= len(members) <= 16
                        or "native_seed" in exercise or exercise.get("assessment")):
                    raise ValueError(f"Invalid archive acceptance: {identifier}")
                for name, member in members.items():
                    if (not valid_fixture_path(name) or not isinstance(member, dict)
                            or member.keys() not in ({"mode"}, {"mode", "text"}, {"symlink"}, {"hardlink"})
                            or ("mode" in member and not re.fullmatch(r"0[0-7]{3}", member["mode"]))
                            or ("text" in member and (not isinstance(member["text"], str)
                                or len(member["text"].encode()) > 65536))
                            or any(not valid_fixture_path(member[key]) for key in ("symlink", "hardlink") if key in member)
                            or ("hardlink" in member and "text" not in members.get(member["hardlink"], {}))):
                        raise ValueError(f"Invalid archive member: {identifier}/{name}")
                continue
            if (result.keys() not in ({"artifact", "mode", "copy_input"},
                                      {"artifact", "format", "copy_input"},
                                      {"artifact", "mtime", "copy_input"},
                                      {"artifact", "zero_bytes"},
                                      {"artifact", "zero_bytes", "preallocated"})
                    or not valid_fixture_path(result["artifact"]) or "/" in result["artifact"]
                    or ("mode" in result and not re.fullmatch(r"0[0-7]{3}", result["mode"]))
                    or ("format" in result and result["format"] != "gzip")
                    or ("mtime" in result and (type(result["mtime"]) is not int or result["mtime"] < 0))
                    or ("copy_input" in result and result["copy_input"] not in exercise.get("fixtures", {}))
                    or ("zero_bytes" in result and
                        (type(result["zero_bytes"]) is not int or not 1 <= result["zero_bytes"] <= 65536))
                    or ("preallocated" in result and result["preallocated"] is not True)
                    or "native_seed" in exercise):
                raise ValueError(f"Invalid working-file acceptance: {identifier}")
        if not all(required_text(exercise[field]) for field in ("artifact", "solution")):
            raise ValueError(f"Missing result contract or reference: {identifier}")
        if exercise.get("comparison", "exact") not in RESULT_COMPARISONS:
            raise ValueError(f"Invalid result comparison: {identifier}")
        if exercise.get("native_seed") is not None and not isinstance(exercise["native_seed"], str):
            raise ValueError(f"Invalid restoration recipe: {identifier}")
    return order, skills, activities


def apply_catalog(manifest, catalog, *, complete=False):
    if moves := catalog.get("unit_moves"):
        units = {unit["unit"]: unit["exercises"] for unit in manifest["units"]}
        items = {activity["id"]: (rows, activity) for rows in units.values() for activity in rows}
        for key, target in moves.items():
            if key not in items or target not in units:
                raise ValueError(f"Invalid exercise move: {key}")
        for key, target in moves.items():
            rows, activity = items[key]
            rows.remove(activity)
            units[target].append(activity)
        if any(not rows for rows in units.values()):
            raise ValueError("An exercise move left an empty unit")
    if parents := catalog.get("review_parents"):
        reviews = {item["id"]: item for item in manifest["reviews"]}
        required = {item["id"] for unit in manifest["units"] for item in unit["exercises"]}
        if parents.keys() - reviews.keys() or set(parents.values()) - required:
            raise ValueError("Invalid review placement")
        for key, parent in parents.items():
            reviews[key]["parent"] = parent
    order, skills, activities = check_catalog(manifest, catalog, complete=complete)
    for identifier, (_, position, exercise) in order.items():
        if any(order[key][1][:2] > position[:2] for key in exercise["native_dependencies"]):
            raise ValueError(f"Evidence is introduced after its consumer: {identifier}")
    lessons = {}
    for skill in skills.values():
        lessons.setdefault(skill["introduced"], []).append({
            "title": skill["title"],
            "lesson": skill["lesson"],
            "example": skill["example"],
        })
    for identifier, contract in activities.items():
        _, _, exercise = order[identifier]
        exercise["brief"].update(contract["brief"])
        exercise["explanation"] = contract["explanation"]
        manifest["instructions"][identifier]["hints"] = contract["hints"]
        if "reference_command" in contract:
            manifest["instructions"][identifier]["command"] = contract["reference_command"]
        if "comparison" in contract:
            exercise["comparison"] = contract["comparison"]
        if "expected_text" in contract:
            exercise["expected"] = contract["expected_text"]
        if "system_observation" in contract:
            exercise["system_observation"] = contract["system_observation"]
        if result := contract.get("result"):
            exercise["artifact"] = result["artifact"]
            if "members" in result:
                exercise["artifact_members"] = result["members"]
            elif "copy_input" in result:
                exercise["expected"] = exercise["fixtures"][result["copy_input"]]
            else:
                exercise["expected"] = "\0" * result["zero_bytes"]
            exercise["comparison"] = "exact"
            if "mode" in result:
                exercise["artifact_mode"] = int(result["mode"], 8)
            if "format" in result:
                exercise["artifact_format"] = result["format"]
            if "mtime" in result:
                exercise["artifact_mtime"] = result["mtime"]
            if result.get("preallocated"):
                exercise["artifact_allocation"] = result["zero_bytes"]
        walkthrough = contract.get("reference_prefix")
        if walkthrough or contract.get("reference_program"):
            sources = exercise["native_inputs"]
            paths = {"input": exercise["native_input"], "work": exercise["native_work"]}
            if sources:
                paths["collection"] = sources[0]["path"].parent
            if len(sources) > 1:
                paths["related"] = sources[1]["path"]
                paths["related_collection"] = sources[1]["path"].parent
            script = walkthrough or contract["reference_program"]
            resolved = re.sub(r"@([a-z_]+)@", lambda match: shlex.quote(str(paths[match[1]])), script)
            exercise["solution"] = resolved + "\n" + exercise["solution"] if walkthrough else resolved
    manifest["teaching"] = skills
    manifest["competencies"] = {
        identifier: {field: entry[field] for field in ("required", "practice_requires", "optional") if field in entry}
        for identifier, entry in activities.items()
    }
    for identifier, cards in lessons.items():
        order[identifier][2]["lessons"] = cards
    return manifest


def load_catalog(path):
    with Path(path).open(encoding="utf-8") as source:
        return json.load(source)


def reference_fingerprint(exercise, *, prefix=None):
    comparable = {
        "id": exercise["id"],
        "artifact": exercise["artifact"],
        "assessment": exercise.get("assessment"),
        "comparison": exercise.get("comparison", "exact"),
        "format": exercise.get("artifact_format"),
        "mode": exercise.get("artifact_mode"),
        "mtime": exercise.get("artifact_mtime"),
        "allocation": exercise.get("artifact_allocation"),
        "system_observation": exercise.get("system_observation"),
        "members": exercise.get("artifact_members"),
        "evidence": [
            (str(bundle["path"]).removeprefix(str(prefix)) if prefix else str(bundle["path"]),
             bundle["files"], bundle["links"])
            for bundle in exercise.get("native_inputs", [])
        ],
    }
    for key in ("solution", "expected"):
        comparable[key] = exercise[key].replace(str(prefix), "") if prefix else exercise[key]
    return hashlib.sha256(json.dumps(comparable, sort_keys=True).encode()).hexdigest()


if __name__ == "__main__":
    import sys
    from .native_course import read_course

    path, *preview = map(Path, sys.argv[1:])
    read_course(path, pedagogy_path=preview[0] if preview else None)
