"""Build the two current Debian packages from the verified Foundation catalog."""

import argparse
from datetime import datetime, timezone
from email.utils import format_datetime
import gzip
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from academy.distribution import BASE, CATALOG, CORE_VERSION, CURRICULUM_SCHEMA, join_packages
from academy.native_course import read_course
from academy.resources import inventory
from academy.pedagogy import reference_fingerprint
from release_check import verify_files, release_inputs

RELEASES = json.loads((ROOT / "deploy/releases.json").read_text())
INSTALL = Path("usr/lib/linux-academy")
CONTENT = Path("usr/share/linux-academy/content")
UNITS = ("linux-academy-web.service", "linux-academy-pty.socket", "linux-academy-pty@.service",
         "linux-academy-validator.socket", "linux-academy-validator@.service", "srv-academy.mount")


def write(path, value, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")
    path.chmod(mode)


def copy(path, target, mode=0o644):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, target)
    target.chmod(mode)


def encode_path(value):
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Unexpected curriculum value: {type(value).__name__}")


def activity_ids(manifest):
    return [item["id"] for unit in manifest["units"] for item in unit["exercises"]]


def arrange_career(course):
    plan = json.loads((ROOT / "course/career.json").read_text())
    contexts = json.loads((ROOT / "course/career-contexts.json").read_text())
    placements = plan.pop("placements")
    units = {unit["unit"]: unit for unit in course["units"]}
    rows = {item["id"]: (unit, item) for unit in units.values() for item in unit["exercises"]}
    if not placements.keys() <= rows.keys():
        raise ValueError("Unknown activity in career placements")
    for key in placements:
        unit, activity = rows[key]
        unit["exercises"].remove(activity)
    for key, destination in placements.items():
        old, original = rows[key]
        unit = units[destination["unit"]]
        anchor = next((index for index, item in enumerate(unit["exercises"])
                       if item["id"] == destination["after"]), None)
        if anchor is None:
            raise ValueError(f"Unresolved career insertion anchor for {key}")
        historical_unit = {field: old[field] for field in ("title", "stage") if field in old}
        unit["exercises"].insert(anchor + 1, original | {"reporting_unit": historical_unit})
    course["units"] = [units[key] for chapter in plan["chapters"] for key in chapter["units"]]
    if set(units) != {unit["unit"] for unit in course["units"]}:
        raise ValueError("Career plan omits published units")
    packaged = set((ROOT / "deploy/package-files.txt").read_text().splitlines())
    for chapter in plan["chapters"]:
        if "image" in chapter:
            asset = "academy/static/assets/" + chapter["image"]
            if asset not in packaged or not (ROOT / asset).is_file():
                raise ValueError("Missing packaged career art")
    for item in [a for unit in course["units"] for a in unit["exercises"]] + course["reviews"]:
        if item["id"] not in contexts:
            raise ValueError(f"Missing career context for {item['id']}")
        item["brief"] = item["brief"] | {"context": contexts.pop(item["id"])}
    if contexts:
        raise ValueError("Unknown activities in career contexts")
    course["career"] = plan


def published_catalog():
    path = ROOT / "course/v7/manifest.json"
    course = read_course(path)
    if "catalog_revision" not in course:
        raise ValueError("The published catalog requires assessment metadata")
    rank_sets = {}
    predecessor = course
    while predecessor:
        rank_sets[predecessor["release"]] = sorted(activity_ids(predecessor))
        predecessor = predecessor.get("_predecessor")
    record = {field: course[field] for field in ("units", "reviews", "instructions", "topics", "commands")}
    record |= {
        "schema": CURRICULUM_SCHEMA, "core_version": CORE_VERSION, "package": CATALOG,
        "version": RELEASES["catalog_version"],
        "exercises": activity_ids(course) + [item["id"] for item in course["reviews"]],
        "pipelines": json.loads(path.with_name("pipelines.json").read_text()),
        "rank_sets": rank_sets,
        "competencies": course["competencies"],
        "teaching": course["teaching"],
        "resources": [str(bundle["path"]) for unit in [*course["units"], {"exercises": course["reviews"]}]
                      for item in unit["exercises"] for bundle in item["native_inputs"]],
    }
    encoded = json.loads(json.dumps(record, default=encode_path))
    combined = join_packages([encoded])
    for field in ("units", "reviews", "instructions", "commands", "topics"):
        original = json.dumps(course[field], default=encode_path, sort_keys=True)
        rendered = json.dumps(combined[field], default=encode_path, sort_keys=True)
        if original != rendered:
            raise ValueError(f"Packaged catalog changed published {field}")
    if list(inventory(course)) != list(inventory(combined)):
        raise ValueError("Packaged catalog changed the published resource inventory")
    fragments = [encoded]
    proofs = []
    for name in RELEASES.get("catalog_additions", ()):
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
            raise ValueError(f"Invalid catalog addition name: {name}")
        directory = ROOT / "course" / "additions" / name
        addition = json.loads((directory / "curriculum.json").read_text())
        proof = json.loads((directory / "execution.json").read_text())
        fragments.append(addition)
        proofs.append((name, set(addition["exercises"]), proof))
    combined = join_packages(fragments, arrange=arrange_career)
    activities = {item["id"]: item for unit in [*combined["units"], {"exercises": combined["reviews"]}]
                  for item in unit["exercises"]}
    for name, added_ids, proof in proofs:
        if proof.keys() != added_ids or any(
            proof[key].get("reference_fingerprint") != reference_fingerprint(activities[key])
            or proof[key].get("reference_runs", 0) < 2
            or not all(proof[key].get(field) is True for field in
                       ("initial_state_rejected", "incorrect_result_rejected", "restoration_repeated",
                        "originals_verified_after_suite", "unrelated_entry_preserved", "guided_examples_verified"))
            for key in added_ids
        ):
            raise ValueError(f"Catalog reference execution evidence did not match: {name}")
    return record | {field: combined[field] for field in ("units", "reviews", "instructions", "topics",
                                                         "commands", "competencies", "teaching", "rank_sets", "career")} | {
        "exercises": activity_ids(combined) + [item["id"] for item in combined["reviews"]],
        "pipelines": {key: value for fragment in fragments for key, value in fragment["pipelines"].items()},
        "resources": [str(bundle["path"]) for unit in [*combined["units"], {"exercises": combined["reviews"]}]
                      for item in unit["exercises"] for bundle in item["native_inputs"]],
    }


def core_files(stage):
    for path in release_inputs(ROOT):
        name = path.relative_to(ROOT).as_posix()
        if name.startswith("academy/") or name == "browser-dependencies.json":
            protected = name.startswith("academy/rapid_fire_bank/") or (
                name.startswith("academy/") and name.endswith(".py")
                and name not in ("academy/__init__.py", "academy/broker.py")
            )
            copy(path, stage / INSTALL / name, 0o640 if protected else 0o644)
    for module in ("distribution_admin.py", "resource_updates.py"):
        copy(ROOT / "academy" / module, stage / INSTALL / "academy" / module, 0o640)
    for unit in UNITS:
        source = (ROOT / "deploy" / unit).read_text()
        packaged = source.replace("WorkingDirectory=/opt/linux-academy\n",
                                  "WorkingDirectory=/" + str(INSTALL) + "\n")
        if unit == "linux-academy-web.service":
            packaged = packaged.replace("ExecStart=", "ExecStartPre=/usr/bin/python3 -B -m academy.migrations\nExecStart=", 1)
        write(stage / "usr/lib/systemd/system" / unit, packaged)
    copy(ROOT / "deploy/direct-tls.conf", stage / INSTALL / "direct-tls.conf")
    copy(ROOT / "deploy/web-runtime.sh", stage / INSTALL / "web-runtime.sh", 0o755)
    copy(ROOT / "deploy/web-requirements.lock", stage / INSTALL / "web-requirements.lock")
    copy(ROOT / "deploy/debian-setup.sh", stage / "usr/sbin/linux-academy-setup", 0o755)
    copy(ROOT / "deploy/debian-lifecycle.sh", stage / INSTALL / "lifecycle", 0o755)


def artifact_stem(record):
    version = record["version"].split(":", 1)[-1]
    return f'{record["package"]}_{version}'


def architecture(record):
    return "amd64" if record["package"] == BASE else "all"


def prepare_package(stage, record, epoch):
    name, version = record["package"], record["version"]
    control = stage / "DEBIAN"
    common = "python3 (>= 3.13), python3-venv, ca-certificates, systemd, passwd, e2fsprogs, mount, udev, kmod"
    dependencies = common + ", man-db, groff-base, mawk"
    extra = ("bind9-dnsutils, binutils, bsdextrautils, bzip2, diffutils, file, "
             "iproute2, less, lsof, openssh-client, openssl, procps, vim, wget, xz-utils, zstd")
    replaces = ""
    if name == CATALOG:
        dependencies = "man-db, groff-base, mawk, " + extra
        replaces = f"Breaks: {BASE} (<< {RELEASES['career_core_minimum']})\n"
    elif name == BASE:
        core_files(stage)
        write(stage / INSTALL / "application-version", version + "\n")
        dependencies += f", {CATALOG} (>= {RELEASES['catalog_version']})"

    else:
        raise ValueError(f"Unknown release package: {name}")
    maintainer_address = os.environ.get("ACADEMY_DEB_MAINTAINER",
                                        "Jacnix <jacnixlat@outlook.com>")
    if "\n" in maintainer_address or "\r" in maintainer_address:
        raise ValueError("A Debian maintainer must occupy one control line")
    role = {BASE: "application", CATALOG: "complete curriculum"}
    write(control / "control", f"""Package: {name}
Version: {version}
Architecture: {architecture(record)}
Section: education
Priority: optional
Maintainer: {maintainer_address}
Depends: {dependencies}
{replaces}Description: Linux Academy {role[name]}
 Self-hosted Linux training using native Bash and verified exercises.
""")
    maintainer = ROOT / "deploy/debian-maintainer.sh"
    for action in ("preinst", "postinst", "prerm", "postrm"):
        write(control / action, maintainer.read_text().replace("@PACKAGE@", name).replace("@ACTION@", action), 0o755)
    write(stage / CONTENT / name / "curriculum.json",
          json.dumps(record, ensure_ascii=False, default=encode_path, sort_keys=True, separators=(",", ":")) + "\n",
          0o640)
    if name == CATALOG:
        validation_files(stage / CONTENT / name / "validation", record)
    docs = stage / "usr/share/doc" / name
    copy(ROOT / "deploy/DEBIAN_INSTALL.md", docs / "install.md")
    copy(ROOT / "INSTALL.md", docs / "installation-guide.md")
    copy(ROOT / "deploy/BUILD.md", docs / "build.md")
    if name == BASE:
        copy(ROOT / "deploy/THIRD_PARTY.md", docs / "third-party.md")
        copy(ROOT / "deploy/DEPENDENCIES.md", docs / "DEPENDENCIES.md")
    third_party = ("Third-party notices for bundled xterm.js, its Fit Addon, Inter, JetBrains Mono and "
                   "Tabler Icons are installed in /usr/lib/linux-academy/academy/static/assets.\n"
                   "The source and history of the medal artwork are recorded in third-party.md.\n"
                   if name == BASE else "")
    copy(ROOT / "LICENSE", docs / "LICENSE")
    write(docs / "copyright", "Copyright 2026 Jacnix. Academy is licensed under AGPL-3.0-only.\n" + third_party)
    write(stage / "usr/share/doc" / name / "build-source.txt",
          "This source archive contains the editable package tree.\n"
          "Extract the archive with tar --same-permissions before rebuilding.\n"
          f"Rebuild with SOURCE_DATE_EPOCH={epoch} dpkg-deb --root-owner-group -Zxz --build {name} "
          f"{artifact_stem(record)}_{architecture(record)}.deb\n")
    date = format_datetime(datetime.fromtimestamp(RELEASES["source_date_epoch"], tz=timezone.utc))
    changelog = (f"{name} ({version}) unstable; urgency=medium\n\n"
                 f"  * Academy public release.\n\n -- {maintainer_address}  {date}\n")
    (docs / "changelog.Debian.gz").write_bytes(gzip.compress(changelog.encode(), mtime=0))
    (docs / "changelog.Debian.gz").chmod(0o644)
    for path in [stage, *stage.rglob("*")]:
        if path.is_dir():
            path.chmod(0o755)
        os.utime(path, (epoch, epoch))


def validation_files(target, record):
    fields = ("id", "artifact", "expected", "assessment", "native_seed", "native_copy",
              "system_observation", "comparison", "artifact_format", "artifact_mode",
              "artifact_mtime", "artifact_allocation", "artifact_members", "native_work",
              "native_input", "native_dependencies", "evaluation", "content_revision")
    index = {"version": record["version"], "owners": {}, "units": {}, "pipelines": record["pipelines"]}

    def write_case(item, unit):
        key = item["id"]
        case = {field: item[field] for field in fields if field in item}
        case["native_inputs"] = (item["native_inputs"] if item.get("native_copy") else
                                 [{"path": bundle["path"]} for bundle in item["native_inputs"]])
        write(target / "activities" / (key + ".json"), json.dumps(case, default=encode_path), 0o640)
        index["owners"][key] = unit

    for unit in record["units"]:
        key = unit["unit"]
        index["units"][key] = {field: unit[field] for field in ("unit", "visualization") if field in unit}
        index["units"][key]["exercises"] = [item["id"] for item in unit["exercises"]]
        for item in unit["exercises"]:
            write_case(item, key)
    for review in record["reviews"]:
        write_case(review, None)
    write(target / "index.json", json.dumps(index), 0o640)


def package_tree(stage, record, output, epoch):
    stem = artifact_stem(record) + "_" + architecture(record)
    env = os.environ | {"SOURCE_DATE_EPOCH": str(epoch)}
    subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", stage, output / (stem + ".deb")],
                   check=True, env=env)
    with (output / (stem + ".source.tar.gz")).open("wb") as archive:
        with subprocess.Popen(["tar", "-C", stage.parent, "--sort=name", f"--mtime=@{epoch}", "--owner=0",
                               "--group=0", "--numeric-owner", "-cf", "-", stage.name],
                              stdout=subprocess.PIPE) as tar:
            subprocess.run(["gzip", "-n"], stdin=tar.stdout, stdout=archive, check=True)
            if tar.wait():
                raise RuntimeError("Could not create the package source archive")


def release_packages():
    runtime = {"package": BASE, "schema": CURRICULUM_SCHEMA, "core_version": CORE_VERSION,
               "version": RELEASES["debian_version"], "layout": "unified"}
    return [runtime, published_catalog()]


def inventory_tree(stage):
    inventory = {}
    for path in sorted(stage.rglob("*")):
        relative = path.relative_to(stage).as_posix()
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"Unexpected staging entry: {relative}")
        inventory[relative] = {"mode": oct(path.stat().st_mode & 0o7777),
                               "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None}
    return inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "package", "build"), nargs="?", default="build")
    parser.add_argument("--package", action="append", dest="packages")
    parser.add_argument("--staging", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    if args.action != "build" and args.staging is None:
        parser.error("--staging is required for prepare and package")
    if args.action == "prepare" and args.staging.exists():
        parser.error("prepare requires a new staging directory")
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", RELEASES["source_date_epoch"]))
    subprocess.run([sys.executable, "-B", "curriculum-audit/report.py", "--execution",
                    "curriculum-audit/execution.json", "--require-complete", "--no-write"], cwd=ROOT,
                   env=os.environ | {"PYTHONPATH": str(ROOT)}, check=True, stdout=subprocess.DEVNULL)
    records = {record["package"]: record for record in release_packages()}
    selected = sorted(set(args.packages or records))
    if set(selected) - records.keys():
        parser.error("Selected package is not registered")
    with tempfile.TemporaryDirectory(prefix="academy-deb-") as directory:
        scratch = Path(directory)
        if args.action != "prepare":
            args.output.mkdir(parents=True, exist_ok=True)
        if args.action == "prepare":
            args.staging.mkdir(parents=True)
        for name in selected:
            record = records[name]
            expected = scratch / name
            prepare_package(expected, record, epoch)
            verify_files(expected, (path for path in expected.rglob("*") if not path.is_dir()))
            files = inventory_tree(expected)
            if args.action == "prepare":
                shutil.copytree(expected, args.staging / name)
                write(args.staging / (name + ".inventory.json"), json.dumps(files, indent=2) + "\n")
                continue
            if args.action == "package":
                staged = args.staging / name
                if staged.is_symlink() or inventory_tree(staged) != files:
                    raise ValueError(f"Staged tree differs from the current verified inputs: {name}")
                snapshot = scratch / (name + "-snapshot") / name
                shutil.copytree(staged, snapshot, symlinks=True)
                if inventory_tree(snapshot) != files:
                    raise ValueError(f"Staged tree changed during verification: {name}")
                for path in [snapshot, *snapshot.rglob("*")]:
                    os.utime(path, (epoch, epoch))
                expected = snapshot
            package_tree(expected, record, args.output.resolve(), epoch)
            stem = artifact_stem(record)
            inventory = args.output / (stem + ".inventory.json")
            write(inventory, json.dumps(files, indent=2) + "\n")
            outputs = [inventory, *(args.output / (stem + "_" + architecture(record) + ext)
                                    for ext in (".deb", ".source.tar.gz"))]
            write(args.output / (stem + ".sha256"), "".join(
                f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n" for path in outputs))


if __name__ == "__main__":
    main()
