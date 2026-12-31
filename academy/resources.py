"""Provision, inventory and verify the files managed by a native curriculum."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MARKER = b"Linux Academy native evidence v1\n"
OPEN_EVIDENCE = 0o555
CLOSED_EVIDENCE = 0o500
# Normalize traversal-only directories left by earlier installations.
LEGACY_EVIDENCE_MODE = 0o551


@contextmanager
def directory(path):
    """Open each component without traversing symlinks."""
    fd = os.open("/", DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def activities(manifest):
    initial = manifest.get("initial_unit", manifest["units"][0]["unit"] if manifest["units"] else None)
    for unit in manifest["units"]:
        for exercise in unit["exercises"]:
            yield exercise, unit["unit"] == initial
    for exercise in manifest["reviews"]:
        yield exercise, False


def original_files(bundle):
    for name, text in bundle["files"].items():
        yield bundle["path"] / name, text.encode("utf-8"), None
    for name, target in bundle["links"].items():
        path = bundle["path"] / name
        yield path, None, os.path.relpath(bundle["path"] / target, path.parent)


def inventory(manifest):
    """Build the private inventory from the same data used for installation."""
    use = {}
    directories = {}
    for exercise, _ in activities(manifest):
        for owner in exercise["native_dependencies"]:
            use.setdefault(owner, set()).add(exercise["id"])
    for root in (*manifest["native"]["roots"], manifest["native"]["work"]):
        yield {"id": f"root:{root.name}:{root.parent.name}", "path": str(root),
               "type": "directory", "owner": "root", "group": "root", "mode": "0755",
               "version": manifest["native"]["version"], "uninstall": "remove only when empty",
               "update": "reuse a marked Academy root"}
        yield {"id": f"marker:{root.name}:{root.parent.name}", "path": str(root / ".academy-managed"),
               "type": "file", "owner": "root", "group": "root", "mode": "0400",
               "size": len(MARKER), "sha256": hashlib.sha256(MARKER).hexdigest(),
               "version": manifest["native"]["version"], "uninstall": "remove with empty managed root"}
    yield {"id": "restore-directory", "path": str(manifest["native"]["work"] / ".restore"),
           "type": "directory", "owner": "academy-validator", "group": "academy-evidence",
           "mode": "0700", "version": manifest["native"]["version"],
           "update": "retain private staging", "uninstall": "retain with learner storage"}
    for exercise, initial in activities(manifest):
        key = exercise["id"]
        for bundle in exercise["native_inputs"]:
            common = {"version": manifest["native"]["version"], "mutable": False,
                      "exercises": sorted({key} | use.get(key, set())), "dependencies": [],
                      "update": "verify existing content", "restore": "restore from the private catalog",
                      "uninstall": "remove only with verified metadata and contents"}
            yield common | {"id": bundle["id"], "path": str(bundle["path"]), "type": "directory",
                            "owner": "academy-validator", "group": "academy-evidence",
                            "mode": "0555" if initial else "0500, then 0555 on unlock"}
            parents = {bundle["path"].parent}
            for path, data, target in original_files(bundle):
                parents.update(parent for parent in path.parents if bundle["path"] in parent.parents)
                record = common | {
                    "id": f"{bundle['id']}/{path.relative_to(bundle['path'])}", "path": str(path),
                    "type": "symlink" if target is not None else "file", "owner": "root", "group": "root",
                }
                if target is not None:
                    record.update(target=target, mode="0777",
                                  dependencies=[str(Path(os.path.normpath(path.parent / target)))])
                else:
                    record.update(mode="0444", size=len(data), sha256=hashlib.sha256(data).hexdigest())
                yield record
            for parent in sorted(parents):
                record = directories.setdefault(parent, common | {
                    "id": f"directory:{parent}", "path": str(parent), "type": "directory",
                    "owner": "root", "group": "root", "mode": "0755",
                })
                record["exercises"] = sorted(set(record["exercises"]) | set(common["exercises"]))
        work = exercise["native_work"]
        yield {"id": f"work-directory:{key}", "path": str(work), "type": "directory",
               "owner": "root", "group": "academy-evidence", "mode": "2770", "exercises": [key],
               "version": manifest["native"]["version"], "mutable": True,
               "update": "preserve work", "uninstall": "retain"}
        output = {"id": f"output:{key}", "path": str(work / exercise["artifact"]), "type": "file",
                  "version": manifest["native"]["version"], "exercises": [key], "mutable": True,
                  "dependencies": exercise["native_dependencies"], "update": "preserve",
                  "restore": "remove directory entry if present", "uninstall": "retain"}
        if "native_seed" in exercise:
            seed = exercise["native_seed"].encode("utf-8")
            output.update(restore="restore working copy from the private catalog", size=len(seed),
                          sha256=hashlib.sha256(seed).hexdigest(), owner="academy-validator",
                          group="academy-evidence", mode="0660")
        yield output
    yield from directories.values()


def ensure_directory(path, mode, uid=0, gid=0, *, verify=False, modes=()):
    with directory(path.parent) as parent:
        created = False
        if not verify:
            try:
                os.mkdir(path.name, 0o700, dir_fd=parent)
                created = True
            except FileExistsError:
                pass
        fd = os.open(path.name, DIRECTORY, dir_fd=parent)
        try:
            if created:
                os.fchown(fd, uid, gid)
                os.fchmod(fd, mode)
            info = os.fstat(fd)
            if (info.st_uid, info.st_gid) != (uid, gid) or stat.S_IMODE(info.st_mode) not in (mode, *modes):
                raise ValueError(f"Unexpected ownership or mode: {path}")
        finally:
            os.close(fd)
    return created


def ensure_file(path, data, mode=0o444, *, uid=0, gid=0, verify=False):
    with directory(path.parent) as parent:
        if not verify:
            try:
                fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=parent)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fchown(stream.fileno(), uid, gid)
                    os.fchmod(stream.fileno(), mode)
                return
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            actual = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode), info.st_nlink, info.st_size)
            if (not stat.S_ISREG(info.st_mode) or actual != (uid, gid, mode, 1, len(data))
                    or stream.read(len(data) + 1) != data):
                raise ValueError(f"Unrecognized or modified Academy file: {path}")


def ensure_link(path, target, *, verify=False):
    with directory(path.parent) as parent:
        if not verify:
            try:
                os.symlink(target, path.name, dir_fd=parent)
                os.chown(path.name, 0, 0, dir_fd=parent, follow_symlinks=False)
            except FileExistsError:
                pass
        info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if (not stat.S_ISLNK(info.st_mode) or (info.st_uid, info.st_gid) != (0, 0)
                or os.readlink(path.name, dir_fd=parent) != target):
            raise ValueError(f"Unrecognized or modified Academy link: {path}")


def manage(manifest, gid, validator_uid, *, verify=False, opened=(), seed=True, only=None, reset_access=False,
           verify_grants=True):
    roots = (*manifest["native"]["roots"], manifest["native"]["work"])
    # Check every existing root before doing work in any namespace.
    for path in roots:
        with directory(path.parent) as parent:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False) if os.path.lexists(path) else None
            inherited_group = os.fstat(parent).st_mode & stat.S_ISGID
        if info is not None or verify:
            ensure_directory(path, 0o755, verify=True)
            ensure_file(path / ".academy-managed", MARKER, 0o400, verify=True)
        elif inherited_group:
            raise ValueError(f"Unexpected setgid parent: {path.parent}")
    for path in roots:
        if ensure_directory(path, 0o755, verify=verify or only is not None):
            ensure_file(path / ".academy-managed", MARKER, 0o400)
    ensure_directory(manifest["native"]["work"] / ".restore", 0o700, validator_uid, gid,
                     verify=verify or only is not None)
    selected = None
    if only is not None:
        item = next((exercise for exercise, _ in activities(manifest) if exercise["id"] == only), None)
        if item is None:
            raise ValueError("Unknown exercise")
        selected = {only, *item["native_dependencies"]}
    for exercise, initial in activities(manifest):
        if selected is not None and exercise["id"] not in selected:
            continue
        work = exercise["native_work"]
        created = ensure_directory(work, 0o2770, gid=gid, verify=verify or only is not None)
        if created and seed and "native_seed" in exercise:
            ensure_file(work / exercise["artifact"], exercise["native_seed"].encode(), 0o660,
                        uid=validator_uid, gid=gid)
        grant = initial or exercise["id"] in opened
        for bundle in exercise["native_inputs"]:
            path = bundle["path"]
            ensure_directory(path.parent, 0o755, verify=verify)
            ensure_directory(path, OPEN_EVIDENCE if grant else CLOSED_EVIDENCE, validator_uid, gid,
                             verify=verify, modes=(OPEN_EVIDENCE, CLOSED_EVIDENCE, LEGACY_EVIDENCE_MODE))
            for item, data, target in original_files(bundle):
                for parent in reversed(item.parents):
                    if path in parent.parents:
                        ensure_directory(parent, 0o755, verify=verify)
                if data is None:
                    ensure_link(item, target, verify=verify)
                else:
                    ensure_file(item, data, verify=verify)
            with directory(path) as fd:
                mode = stat.S_IMODE(os.fstat(fd).st_mode)
                if not verify and (grant or reset_access or mode == LEGACY_EVIDENCE_MODE):
                    os.fchmod(fd, OPEN_EVIDENCE if grant else CLOSED_EVIDENCE)
                elif verify and verify_grants and grant and mode != OPEN_EVIDENCE:
                    raise ValueError(f"Available case is closed: {path}")


def remove_originals(manifest, gid, validator_uid, *, keep_roots=False):
    # Validate managed originals without assuming a particular learner's grants.
    manage(manifest, gid, validator_uid, verify=True, verify_grants=False)
    directories = set()
    for exercise, _ in activities(manifest):
        for entry in exercise["native_inputs"]:
            path = entry["path"]
            directories.update((path, path.parent))
            for item, _, _ in original_files(entry):
                item.unlink()
                directories.update(parent for parent in item.parents if path in parent.parents)
    for path in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        if not any(path.iterdir()):
            path.rmdir()
    for path in () if keep_roots else manifest["native"]["roots"]:
        if set(path.iterdir()) == {path / ".academy-managed"}:
            (path / ".academy-managed").unlink()
            path.rmdir()


def main():
    import grp
    import pwd
    import subprocess
    import sys

    from .course import COURSE_PATH
    from .native_course import AREAS

    from .distribution import InstalledCatalog, packaged_installation, portable_course

    manifest = InstalledCatalog().current().course if packaged_installation() else portable_course(COURSE_PATH)
    command, *args = sys.argv[1:]
    if command == "inventory":
        print(json.dumps(list(inventory(manifest)), indent=2))
        return
    gid = grp.getgrnam("academy-evidence").gr_gid
    validator = pwd.getpwnam("academy-validator").pw_uid
    if command == "remove":
        remove_originals(manifest, gid, validator)
    elif command == "verify":
        manage(manifest, gid, validator, verify=True)
    elif command == "restore" and len(args) == 1:
        manage(manifest, gid, validator, only=args[0])
    elif command == "install":
        packages = subprocess.run(
            ["dpkg-query", "-S", *(str(root) + "*" for root in AREAS.values())],
            capture_output=True, text=True, check=False,
        )
        if packages.stdout or packages.returncode not in (0, 1):
            raise ValueError("Debian package ownership conflicts with an evidence root")
        manage(manifest, gid, validator, seed="--migration" not in args)
    else:
        raise SystemExit("Use inventory, install, verify, restore EXERCISE_ID or remove.")


if __name__ == "__main__":
    main()
