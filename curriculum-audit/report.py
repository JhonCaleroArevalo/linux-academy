"""Generate the private per-activity ledger and quality report."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import subprocess

from academy.course import RESULT_COMPARISONS, read_manifest
from academy.native_course import apply_native, read_course
from academy.pedagogy import activity_order, check_catalog, load_catalog, reference_fingerprint
from academy.resources import inventory
from academy.validator import MAX_ARTIFACT

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "curriculum-audit"
MANIFEST = ROOT / "course/v7/manifest.json"
KNOWN_STATES = {
    "PENDING", "FAILED", "REQUIRES CURRICULUM CHANGE", "REQUIRES RESOURCE CHANGE",
    "REQUIRES VALIDATOR CHANGE", "VERIFIED",
}
CLUES = {
    "procedural instruction": re.compile(
        r"\b(?:use this command|run|execute|pipe|redirect|invoke|load|start|copy|source) "
        r"(?=(?:the\s+)?(?:script|supplied|input|staged|case|\x60|each|output|fixture))", re.I),
    "explicit technique": re.compile(
        r"\b(?:here-document|here-string|subshell|pipeline|redirection|descriptor|associative array|"
        r"process substitution|option terminator|switches|assessed invocation)\b", re.I),
    "possible command syntax": re.compile(r"\x60(?:[\w./+-]+\s+--?[\w-]+(?:=\S+)?|[^\x60]+\s[|>]{1,2}\s[^\x60]+)\x60"),
    "procedural sequence": re.compile(r"(?:[,;.]|\b)\s*(?:then |before |after )(?=(?:run|read|use|apply|copy|open|stop|start|append)\b)", re.I),
    "source location": re.compile(r"\x60/(?:etc|var|srv|opt|usr)/[^\x60]+\x60"),
}
TEST_FIELDS = (
    "initial_state_rejected", "restoration_repeated", "incorrect_result_rejected",
    "originals_verified_after_suite",
)


def warnings(brief):
    sections = [brief["context"], brief["objective"], *brief["known"], *brief["requirements"]]
    return [
        {"kind": kind, "match": match[0], "in": section}
        for kind, pattern in CLUES.items()
        for section in sections
        for match in pattern.finditer(section)
    ]


def result_contract(exercise):
    wanted = exercise["expected"]
    comparison = exercise.get("comparison", "exact")
    if not isinstance(wanted, str) or len(wanted.encode()) > MAX_ARTIFACT:
        raise ValueError(f"{exercise['id']}: invalid artifact expectation")
    if comparison not in RESULT_COMPARISONS or not exercise["native_work"].is_absolute():
        raise ValueError(f"{exercise['id']}: invalid output or validator")
    return {
        "destination": str(exercise["native_work"] / exercise["artifact"]),
        "comparison": comparison,
        "assessment": exercise.get("assessment"),
        "format": exercise.get("artifact_format"),
        "expected": None if exercise.get("system_observation") or exercise.get("artifact_members")
        or wanted.startswith("\0") else wanted,
        "archive_members": exercise.get("artifact_members"),
        "zero_filled_bytes": len(wanted) if wanted and not wanted.strip("\0") else None,
        "system_observation": exercise.get("system_observation"),
        "mode": f"{exercise['artifact_mode']:04o}" if "artifact_mode" in exercise else None,
        "mtime": exercise.get("artifact_mtime"),
        "minimum_allocated_bytes": exercise.get("artifact_allocation"),
        "restoration": "replace initial work file" if "native_seed" in exercise else "remove output entry",
    }


def test_passed(item, fingerprint):
    return (
        item.get("reference_fingerprint") == fingerprint
        and item.get("reference_runs", 0) >= 2
        and all(item.get(key) is True for key in TEST_FIELDS)
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--execution", type=Path, required=True)
    parser.add_argument("--require-complete", action="store_true")
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args()

    catalog = load_catalog(MANIFEST.with_name("pedagogy.json"))
    raw = apply_native(read_manifest(MANIFEST), load_catalog(MANIFEST.with_name("native.json")), Path("/"))
    preview = read_course(MANIFEST, pedagogy_path=MANIFEST.with_name("pedagogy.json"))
    order, skills, reviewed = check_catalog(preview, catalog)
    originals = activity_order(raw)
    features = load_catalog(DATA / "reference-features.json")
    findings = load_catalog(DATA / "findings.json")
    executed = load_catalog(args.execution)
    if (features.keys() != order.keys() or executed.keys() != order.keys()
            or findings.keys() - order.keys() or originals.keys() != order.keys()):
        raise SystemExit("Inventory, references, findings and execution evidence must use current stable activity IDs")
    checklist = {
        row["path"]: row for row in inventory(preview)
        if not row.get("mutable") and row["type"] in ("file", "symlink")
    }
    baseline_resources = {
        row["path"]: row for row in inventory(raw)
        if not row.get("mutable") and row["type"] in ("file", "symlink")
    }
    resources = defaultdict(list)
    for row in checklist.values():
        for identifier in row.get("exercises", ()):
            resources[identifier].append(row["path"])

    ledger = {}
    practices = defaultdict(list)
    for identifier, (unit, slot, exercise) in sorted(order.items(), key=lambda item: item[1][1]):
        original = originals[identifier][2]
        spec = reviewed.get(identifier)
        known = findings.get(identifier, {})
        before = warnings(original["brief"])
        after = warnings(exercise["brief"])
        test = executed[identifier]
        fingerprint = reference_fingerprint(exercise)
        succeeded = test_passed(test, fingerprint)
        parsed = subprocess.run(["/bin/bash", "-n"], input=exercise["solution"], text=True,
                                capture_output=True, timeout=2).returncode == 0
        if parsed and not succeeded:
            status = "FAILED"
        else:
            status = known.get("status", "PENDING") if parsed else "FAILED"
        if status not in KNOWN_STATES:
            raise ValueError(f"{identifier}: unknown audit state")
        if status == "VERIFIED" and (not spec or not succeeded or not known.get("approval")):
            raise ValueError(f"{identifier}: incomplete certification evidence")
        required = spec["required"] if spec else []
        if spec:
            practices[spec["primary"]].append(identifier)
        teaching = {key: skills[key]["introduced"] for key in required}
        learning_evidence = {
            key: {
                "activity": source,
                "position": order[source][1],
                "theory_and_example": skills[key]["title"],
                "available": "in this activity" if source == identifier else "in an earlier mandatory activity",
            }
            for key, source in teaching.items()
        }
        data_contract = result_contract(exercise)
        ledger[identifier] = {
            "exercise_id": identifier,
            "unit": unit,
            "position": slot,
            "review_of": exercise.get("parent"),
            "original_difficulty": original["difficulty"],
            "revised_difficulty": exercise["difficulty"],
            "primary_competency": spec["primary"] if spec else None,
            "primary_tool_candidate": preview["instructions"][identifier]["command"],
            "required_competencies": required,
            "secondary_competencies": required[1:],
            "optional_competencies": spec.get("optional", []) if spec else [],
            "prerequisite_verification": {"status": "registered and ordered" if spec else "pending semantic mapping",
                                          "solvable_with_current_or_prior_instruction": (
                                              "yes" if status == "VERIFIED" else "unverified"
                                          ),
                                          "introduction_by_competency": teaching,
                                          "teaching_evidence": learning_evidence,
                                          "baseline_feature_scan": features[identifier]},
            "original_information_leakage": before,
            "confirmed_finding": known.get("finding"),
            "semantic_approval": known.get("followup_approval") or known.get("approval"),
            "followup_findings": {
                "exercise": known.get("followup_finding"),
                "lessons": known.get("lesson_followups", {}),
            },
            "removed_information": known.get("removed"),
            "retained_evidence": exercise["brief"]["known"],
            "retained_information_justification": (
                "Case location or evidence attributes and artifact criteria retained in the reviewed brief."
                if spec else None
            ),
            "statement_ambiguity": {
                "editorial_check": "draft reviewed" if spec else "pending",
                "warnings_to_review": after,
            },
            "resource_verification": {"paths": resources[identifier],
                                      "verified_after_runs": test.get("originals_verified_after_suite", False)},
            "reference_solution": exercise["solution"],
            "reference_solution_verification": {"syntax_passed": parsed, "execution_passed": succeeded,
                                                "reference_fingerprint": fingerprint, **test},
            "validator_verification": {"contract": data_contract,
                                       "invalid_result_rejected": test.get("incorrect_result_rejected", False)},
            "restoration_verification": {"method": data_contract["restoration"],
                                         "repeated": test.get("restoration_repeated", False)},
            "changes_applied": known.get("change", "Draft brief, hints and explanation" if spec else None),
            "pending_issues": known.get("pending") or (
                None if status == "VERIFIED" else
                "Resolve failed or stale execution evidence." if status == "FAILED" else
                "Complete individual prerequisite, ambiguity and outcome-validation sign-off."
            ),
            "status": status,
        }

    registry = {
        key: value | {
            "unit": order[value["introduced"]][0],
            "position": order[value["introduced"]][1],
            "teaching_section": "Theory",
            "guided_examples_section": "Guided examples",
            "practiced_by": practices[key],
            "required_by": [identifier for identifier, row in ledger.items() if key in row["required_competencies"]],
        }
        for key, value in skills.items()
    }
    states = Counter(row["status"] for row in ledger.values())
    by_unit = defaultdict(Counter)
    for row in ledger.values():
        by_unit[row["unit"]][row["status"]] += 1
    for key, skill in skills.items():
        parsed = subprocess.run(["/bin/bash", "-n"], input=skill["example"]["command"], text=True,
                                capture_output=True, timeout=2).returncode == 0
        if not parsed:
            raise ValueError(f"{key}: invalid Bash example syntax")
    summary = {
        "inventoried": len(ledger),
        "required": sum(row["review_of"] is None for row in ledger.values()),
        "reviews": sum(row["review_of"] is not None for row in ledger.values()),
        "units": len({row["unit"] for row in ledger.values()}),
        "rewritten": len(reviewed),
        "baseline_procedure_warnings": sum(any(
            signal["kind"] != "source location" for signal in row["original_information_leakage"]
        ) for row in ledger.values()),
        "confirmed_editorial_findings": sum(bool(row["confirmed_finding"]) for row in ledger.values()),
        "individually_reviewed_or_rewritten": sum(
            key in reviewed or bool(row["confirmed_finding"]) for key, row in ledger.items()
        ),
        "competencies_registered": len(registry),
        "theory_and_guided_examples_added": len(skills),
        "lessons_expanded": len({skill["introduced"] for skill in skills.values()}),
        "reference_execution_passes": sum(row["reference_solution_verification"]["execution_passed"] for row in ledger.values()),
        "technical_contracts_changed": sum(
            result_contract(exercise) != result_contract(originals[key][2])
            for key, (_, _, exercise) in order.items()
        ),
        "references_changed": sum(row["reference_solution"] != originals[key][2]["solution"]
                                  for key, row in ledger.items()),
        "exercises_reordered": sum(
            original_unit != order[key][0] or exercise.get("parent") != order[key][2].get("parent")
            for key, (original_unit, _, exercise) in originals.items()
        ),
        "new_fixture_entries": len(checklist.keys() - baseline_resources.keys()),
        "original_fixture_bytes_changed": sum(
            (old.get("sha256"), old.get("target")) != (checklist[path].get("sha256"), checklist[path].get("target"))
            for path, old in baseline_resources.items() if path in checklist
        ),
        "states": dict(sorted(states.items())),
        "by_unit": by_unit,
    }
    for filename, artifact in (("audit.json", ledger), ("competencies.json", registry), ("summary.json", summary)):
        if not args.no_write:
            (DATA / filename).write_text(json.dumps(artifact, ensure_ascii=False, indent=2) + "\n")
    if not args.no_write:
        lines = [
            "# Foundation v7 activity-by-activity verdicts",
            "",
            "Can each activity be solved using instruction available up to and including that activity?",
            "Each teaching activity supplies a Theory section and a Guided Example for the listed competency.",
            "Review rows appear after the mandatory activity that unlocks them.",
            "[Full contracts, editorial findings and native execution evidence](audit.json)",
            "",
            "| Unlock position | Activity | Verdict | Primary competency | Teaching activities |",
            "| --- | --- | --- | --- | --- |",
        ]
        for key, row in ledger.items():
            unit_number, activity_number, review = row["position"]
            slot = f"{unit_number}.{activity_number}" + (" review" if review else "")
            verdict = row["prerequisite_verification"]["solvable_with_current_or_prior_instruction"]
            sources = dict.fromkeys(row["prerequisite_verification"]["introduction_by_competency"].values())
            instruction = ", ".join(f"`{source}`" for source in sources)
            primary = row["primary_competency"] or ""
            lines.append(f"| {slot} | `{key}` | {verdict.capitalize()} | `{primary}` | {instruction} |")
        (DATA / "verdicts.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    if args.require_complete and states["VERIFIED"] != len(ledger):
        raise SystemExit("Publication gate failed. The pedagogical ledger contains unresolved activities.")


if __name__ == "__main__":
    main()
