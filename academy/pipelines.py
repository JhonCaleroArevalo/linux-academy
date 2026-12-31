"""Read-only troubleshooting demonstrations on fixed, synthetic inputs."""

from dataclasses import dataclass
import json
from pathlib import Path
import shlex
import subprocess


@dataclass(frozen=True)
class Stage:
    argv: tuple[str, ...]
    filters: bool = False


@dataclass(frozen=True)
class Scenario:
    title: str
    symptom: str
    prompt: str
    diagnosis: str
    fixture: str
    data: bytes
    observed: tuple[Stage, ...]
    corrected: tuple[Stage, ...]


def read_scenarios(records):
    return {
        key: Scenario(
            **(record | {
                "data": record["data"].encode(),
                "observed": tuple(Stage(tuple(stage["argv"]), stage["filters"]) for stage in record["observed"]),
                "corrected": tuple(Stage(tuple(stage["argv"]), stage["filters"]) for stage in record["corrected"]),
            })
        )
        for key, record in records.items()
    }


legacy_catalog = Path(__file__).resolve().parent.parent / "course/v7/pipelines.json"
SCENARIOS = read_scenarios(json.loads(legacy_catalog.read_text())) if legacy_catalog.is_file() else {}


def stream(data):
    """Count LF-delimited records, including a nonempty final fragment."""
    return {
        "lines": data.count(b"\n") + int(bool(data) and not data.endswith(b"\n")),
        "bytes": len(data),
        "sample": data[:320].decode("utf-8", errors="replace"),
        "truncated": len(data) > 320,
    }


def run_scenario(key, variant, scenarios=SCENARIOS):
    scenario = scenarios[key]
    if variant not in ("observed", "corrected"):
        raise ValueError("Unknown guided run")
    stages = []
    current = scenario.data
    for stage in getattr(scenario, variant):
        command, *arguments = stage.argv
        result = subprocess.run(
            [f"/usr/bin/{command}", *arguments], input=current, capture_output=True,
            timeout=.5, check=False, env={"LC_ALL": "C"},
        )
        if len(result.stdout) > 4096 or len(result.stderr) > 4096:
            raise ValueError("Guided pipeline output exceeds the demonstration limit")
        before, after = stream(current), stream(result.stdout)
        selected = stage.filters and (result.returncode == 0 or
                                      (command == "grep" and result.returncode == 1))
        stages.append({
            "command": shlex.join(stage.argv), "stdin": before, "stdout": after,
            "stderr": stream(result.stderr), "status": result.returncode if result.returncode >= 0 else 128 - result.returncode,
            "discarded": before["lines"] - after["lines"] if selected else None,
        })
        current = result.stdout
    statuses = [stage["status"] for stage in stages]
    return {
        "fixture": scenario.fixture, "stages": stages, "default_status": statuses[-1],
        "pipefail_status": next((status for status in reversed(statuses) if status), 0),
    }
