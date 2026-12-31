"""Native placement and structured teaching content for the published curriculum."""

import json
import re
from pathlib import Path

from .catalog import apply_assessment_metadata
from .course import LAB_PATH, read_manifest, valid_fixture_path
from .pedagogy import apply_catalog, load_catalog

AREAS = {
    "config": Path("/etc/linux-academy-lab"),
    "log": Path("/var/log/linux-academy-lab"),
    "state": Path("/var/lib/linux-academy-lab"),
    "app": Path("/opt/linux-academy-lab"),
    "srv": Path("/srv/linux-academy-lab"),
    "share": Path("/usr/local/share/linux-academy-lab"),
}
WORK_PATH = Path("/srv/academy/work")
PLACE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def read_course(path, *, prefix=Path("/"), pedagogy_path=None):
    manifest = read_manifest(path)
    native = json.loads(path.with_name("native.json").read_text())
    pedagogy = pedagogy_path or path.with_name("pedagogy.json")
    catalog = load_catalog(pedagogy) if pedagogy_path is not None or pedagogy.is_file() else None
    if catalog is not None:
        extra = catalog.get("native_related", {})
        related = native.get("related", {})
        reviewed = {entry["id"] for entry in catalog["activities"]}
        if extra.keys() & related.keys() or extra.keys() - reviewed:
            raise ValueError("Supplemental evidence must belong to reviewed activities")
        native["related"] = related | extra
    course = apply_native(manifest, native, prefix)
    if catalog is not None:
        apply_catalog(course, catalog, complete=pedagogy_path is None)
    assessment = path.with_name("assessment.json")
    if pedagogy_path is None and assessment.is_file():
        apply_assessment_metadata(course, assessment, prefix)
    return course


def apply_native(manifest, native, prefix):
    areas = {key: prefix / path.relative_to("/") for key, path in AREAS.items()}
    work_root = prefix / WORK_PATH.relative_to("/")
    units = manifest["units"]
    reviews = manifest["reviews"]
    exercises = {e["id"]: e for unit in units for e in unit["exercises"]}
    owners = {e["id"]: u["unit"] for u in units for e in u["exercises"]}
    owners.update({e["id"]: owners[e["parent"]] for e in reviews})
    exercises.update({e["id"]: e for e in reviews})
    placements = native["activities"]
    related = native.get("related", {})
    shared = native.get("shared", {})
    collections = native["collections"]
    if (native["version"] != 1 or collections.keys() != set(owners.values())
            or (placements.keys() | related.keys() | shared.keys() | set(shared.values())) - exercises.keys()):
        raise ValueError("Native layout does not match the published course")

    def bundle(location, item):
        area, collection, case = location
        if not all(PLACE.fullmatch(part) for part in (collection, case)):
            raise ValueError("Invalid evidence collection or case")
        files, links = item.get("fixtures", {}), item.get("links", {})
        names = files.keys() | links.keys()
        if files.keys() & links.keys() or not all(valid_fixture_path(name) for name in names):
            raise ValueError("Invalid evidence name")
        if any(target not in files for target in links.values()):
            raise ValueError("Evidence links must reference a file in their case")
        return {"path": areas[area] / collection / case, "files": files, "links": links}

    paths = {}
    for key, exercise in exercises.items():
        data = placements.get(key, {})
        group = collections[owners[key]]
        location = data.get("location", [group["area"], group["collection"], key])
        primary = bundle(location, exercise)
        primary["files"] = primary["files"].copy()
        primary["id"] = key
        exercise["native_inputs"] = [primary] if primary["files"] or primary["links"] else []
        for number, extra in enumerate(related.get(key, []), 1):
            relocated = {name: primary["files"].pop(name) for name in extra.get("files_from_case", [])}
            if set(primary["links"].values()) & relocated.keys():
                raise ValueError("A native evidence link and its target must stay together")
            extra_bundle = bundle(extra["location"], extra | {"fixtures": extra.get("fixtures", {}) | relocated})
            extra_bundle["id"] = f"{key}:{number}"
            extra_bundle["relocated"] = tuple(relocated)
            exercise["native_inputs"].append(extra_bundle)
        exercise["native_input"] = primary["path"]
        exercise["native_work"] = work_root / key
        if "seed" in data:
            exercise["native_seed"] = primary["files"][data["seed"]]
        if canonical := shared.get(key):
            original = exercises[canonical]
            if (canonical in shared or owners[key] != owners[canonical] or key in related or key in placements
                    or original.get("fixtures") != exercise.get("fixtures")
                    or original.get("links", {}) != exercise.get("links", {})):
                raise ValueError(f"Incompatible shared evidence: {key}")
            exercise["native_inputs"] = []
        for entry in exercise["native_inputs"]:
            if entry["path"] in paths:
                raise ValueError(f"Duplicate evidence bundle: {entry['path']}")
            paths[entry["path"]] = key
    for key, canonical in shared.items():
        exercises[key]["native_input"] = exercises[canonical]["native_input"]

    legacy_path = re.compile(re.escape(str(LAB_PATH)) + r"/([a-z0-9-]+)/(input|work)")
    relative_input = re.compile(r"(?:\$PWD/)?\.\./input(?=/|[\s'\";)]|$)")

    def published_path(match):
        item = exercises[match[1]]
        return str(item["native_input" if match[2] == "input" else "native_work"])

    for key, exercise in exercises.items():
        data = placements.get(key, {})
        group = collections[owners[key]]
        instruction = manifest["instructions"][key]
        task = sentence_markup(instruction["task"])
        task = task.replace("the staged the staged file", "the case file").replace("for this exercise", "for this case")
        task = re.sub(r"the staged (file|tree|package database|report|records|Bash script|configurations|public keys)",
                      r"the case \1", task)
        root = exercise["native_input"]
        source_owners = list(dict.fromkeys(
            shared.get(owner, owner) for owner, _, _ in (source.partition("/") for source in instruction["sources"])
        ))
        scopes = []
        for owner in source_owners:
            source = exercises[owner]["native_input"]
            hierarchy = next(areas[name] for name in areas if source.is_relative_to(areas[name]))
            mount_path = "/" / hierarchy.relative_to(prefix)
            scopes.append(
                f"`{source.name}` in the `{source.parent.name}` collection under `{mount_path.parent}`."
            )
        if data.get("scope"):
            scopes = [data["scope"]]
        if key == "deployment-handover":
            scopes = ["Use the records from the three earlier handover assignments."]
        requirements = data.get("requirements", ["Save a regular file at the destination below."])
        if "requirements" not in data:
            requirements, task = split_requirements(task)
        exercise["brief"] = {
            "context": data.get("context", f"{group['team']} {group['context']}."),
            "objective": data.get("objective", task),
            "known": scopes + data.get("known", []),
            "known_label": "Known Attributes" if data.get("known") or instruction.get("search") else "Available Evidence",
            "requirements": requirements,
        }
        exercise["native_dependencies"] = source_owners
        if key == "current-config":
            exercise["native_copy"] = "current"
        exercise["solution"] = relative_input.sub(str(root), legacy_path.sub(published_path, exercise["solution"]))
        for entry in exercise["native_inputs"]:
            for name in entry.get("relocated", []):
                exercise["solution"] = exercise["solution"].replace(str(root / name), str(entry["path"] / name))
        exercise["expected"] = legacy_path.sub(published_path, exercise["expected"])
        if key == "review-ls-dir-operand":
            exercise["expected"] = f"{root}/cache\n{root}/runbook\n"
            exercise["explanation"] = "The directory operands are absolute. With -d, ls reports those directory entries themselves instead of listing their contents. Quoting an operand keeps its pathname intact."
        hints = instruction.get("hints", exercise["hints"])
        instruction["hints"] = [
            hint.replace("the exercise’s staged files", "the collection described in the case")
                .replace("the staged tree", "the case folder").replace("staged inputs", "case evidence")
                .replace("from the work directory", "with the source pathname")
            for hint in hints
        ]
        if key == "current-config":
            instruction["hints"] = [
                "Compare the targets of candidate links before reading any file.",
                "A long directory listing can show the destination of a symbolic link.",
                "Compare the active and retired Warehouse records. The target version identifies the active one.",
                "Give the selected link to a tool that reads its target, and send the bytes to the work file."
            ]
    manifest["commands"]["find"]["theory"][-1] = (
        "Start with the directory that owns the evidence. Configuration snapshots, service logs and backup "
        "data live in different parts of the filesystem. Narrow the search before checking types and names."
    )
    manifest["commands"]["ls"]["theory"].append(
        "After identifying a file, cp SOURCE DESTINATION makes a regular copy of its bytes. "
        "Use the supplied destination path and keep the original pathname intact."
    )
    manifest["commands"]["cat"]["theory"].append(
        "For a symbolic link operand, cat reads the referenced file. Use ls -l on the link to inspect its "
        "target pathname first. Quoting keeps each operand intact and redirection writes the result to a file."
    )
    manifest["native"] = {"roots": tuple(areas.values()), "work": work_root, "version": native["version"]}
    return manifest


def sentence_markup(text):
    # Preserve explicit markup and identify common technical filenames in older briefs.
    chunks = text.split("`")
    for index in range(0, len(chunks), 2):
        chunks[index] = re.sub(
            r"(?<![\w/.-])(?:[\w-]+)?\.(?:txt|tsv|psv|log|service|conf|ini|env|done|sha256|pem|sh|unit)\b",
            lambda match: f"`{match[0]}`", chunks[index],
        )
    return "`".join(chunks)


def split_requirements(task):
    sentences = re.split(r"(?<=[.?!]) (?=[A-Z])", task)
    requirements = [sentence for sentence in sentences[1:] if sentence.startswith(
        ("Preserve ", "Keep ", "Exclude ", "Include only ", "Add no ", "Leave ", "Sort ", "Use C-locale ")
    )]
    objective = " ".join(sentence for index, sentence in enumerate(sentences)
                         if index == 0 or sentence not in requirements)
    return requirements or ["Save a regular file at the destination below."], objective
