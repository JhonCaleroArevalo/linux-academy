"""Replace only known Academy originals recorded by the previous package."""

import os
from pathlib import Path
import secrets

from .native_course import AREAS
from .resources import directory, ensure_file, ensure_link, original_files


def originals(record):
    files = {}
    exercises = [*record["reviews"], *(item for unit in record["units"] for item in unit["exercises"])]
    for exercise in exercises:
        for bundle in exercise["native_inputs"]:
            root = Path(bundle["path"])
            if ".." in root.parts or not any(area in root.parents for area in AREAS.values()):
                raise ValueError(f"Invalid managed bundle: {root}")
            for path, data, target in original_files(bundle | {"path": root}):
                if ".." in path.parts or root not in path.parents or path in files:
                    raise ValueError(f"Invalid managed resource: {path}")
                files[path] = data, target
    return files


def verify(path, value):
    data, target = value
    if target is None:
        ensure_file(path, data, verify=True)
    else:
        ensure_link(path, target, verify=True)


def replace(path, value):
    with directory(path.parent) as parent:
        if value is None:
            os.unlink(path.name, dir_fd=parent)
            return
        temporary = path.parent / (".academy-" + secrets.token_hex(12))
        try:
            data, target = value
            if target is None:
                ensure_file(temporary, data)
            else:
                ensure_link(temporary, target)
            os.replace(temporary.name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        finally:
            temporary.unlink(missing_ok=True)


def update_originals(previous, current, provision):
    old, new = originals(previous), originals(current)
    changes = []
    for path, before in old.items():
        after = new.get(path)
        if before == after or not os.path.lexists(path):
            continue
        try:
            verify(path, before)
        except ValueError:
            # A previous interrupted attempt may already have committed this file.
            if after is None:
                raise
            verify(path, after)
        else:
            changes.append((path, before, after))
    applied = []
    try:
        for path, before, after in changes:
            replace(path, after)
            applied.append((path, before))
        provision()
    except BaseException:
        for path, before in reversed(applied):
            replace(path, before)
        raise
