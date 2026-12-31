"""Bounded content checks and resets under the validator service identity."""

import errno
import base64
import grp
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import shlex
import socket
import stat
import subprocess
import tarfile
import tempfile
import time
import uuid
import zlib

from .broker import peer_uid
from .course import COURSE_PATH, LAB_PATH, PIPELINE_TOOLS
from .resources import CLOSED_EVIDENCE, DIRECTORY, OPEN_EVIDENCE, activities, directory, ensure_file, ensure_link

from .pipelines import SCENARIOS, read_scenarios, run_scenario

MAX_ARTIFACT = 65536
SNAPSHOT_ID = re.compile(r"[a-f0-9]{32}")


def archive_matches(data, members):
    """Inspect a small uncompressed archive in memory without extracting paths."""
    if len(data) % 512 or not data.endswith(bytes(1024)):
        return False
    seen = set()
    records = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for entry in archive:
                name = entry.name.removeprefix("./").rstrip("/")
                if name == "." and entry.isdir() and "." not in seen:
                    seen.add(name)
                    continue
                if name not in members or name in seen:
                    return False
                seen.add(name)
                records[name] = entry
            if records.keys() != members.keys():
                return False
            files = {}
            for name, entry in records.items():
                rule = members[name]
                if "symlink" in rule:
                    if not entry.issym() or entry.linkname != rule["symlink"]:
                        return False
                elif "text" not in rule and "hardlink" not in rule:
                    if not entry.isdir() or entry.mode & 0o7777 != int(rule["mode"], 8):
                        return False
                else:
                    source = entry
                    links = {name}
                    while source.islnk():
                        target = source.linkname.removeprefix("./")
                        if target in links or target not in records:
                            return False
                        links.add(target)
                        source = records[target]
                    if not source.isreg():
                        return False
                    files[name] = source
            for name, source in files.items():
                rule = members[name]
                if link := rule.get("hardlink"):
                    if source is not files.get(link):
                        return False
                else:
                    expected = rule["text"].encode()
                    if (source.mode & 0o7777 != int(rule["mode"], 8)
                            or source.size != len(expected) or archive.extractfile(source).read() != expected):
                        return False
            if len({id(source) for source in files.values()}) != sum("text" in rule for rule in members.values()):
                return False
    except (tarfile.TarError, OSError, ValueError):
        return False
    return True


def artifact_identity(parent_info, file_info):
    return [parent_info.st_dev, parent_info.st_ino, file_info.st_dev, file_info.st_ino,
            file_info.st_mode, file_info.st_uid, file_info.st_gid, file_info.st_nlink,
            file_info.st_size, file_info.st_mtime_ns, file_info.st_ctime_ns]


def is_submitted_output(parent, parent_info, name, receipt):
    try:
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return receipt["stat"][:2] == [parent_info.st_dev, parent_info.st_ino]
    if not stat.S_ISREG(current.st_mode) or artifact_identity(parent_info, current) != receipt["stat"]:
        return False
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            if artifact_identity(parent_info, os.fstat(fd)) != receipt["stat"]:
                return False
            digest = hashlib.sha256(stream.read(MAX_ARTIFACT + 1)).hexdigest()
        return digest == receipt["digest"] and artifact_identity(
            parent_info, os.stat(name, dir_fd=parent, follow_symlinks=False)) == receipt["stat"]
    except (FileNotFoundError, PermissionError):
        return False
    except OSError as error:
        if error.errno == errno.ELOOP:
            return False
        raise


def check(work, name, expected, comparison="exact", *, mode=None, artifact_format=None,
          mtime=None, allocation=None, members=None, captured=None, snapshot=None, generation=None,
          track_output=False):
    try:
        with directory(work) as parent:
            parent_info = verify_generation(parent, generation)
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except FileNotFoundError:
        return {"success": False, "message": "The expected output file is missing."}
    except OSError as error:
        if error.errno == errno.ELOOP:
            return {"success": False, "message": "The output is a symbolic link. Save a regular file at the output path."}
        return {"success": False, "message": "Submit a readable regular file in the work directory."}
    with os.fdopen(fd, "rb") as artifact:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            return {"success": False, "message": "Submit a regular file with its own directory entry. Links are not accepted."}
        if before.st_size > MAX_ARTIFACT:
            return {"success": False, "message": "The output file exceeds 64 KiB."}
        if mode is not None and stat.S_IMODE(before.st_mode) != mode:
            return {"success": False, "message": "The output file's access mode differs from the handover policy."}
        if mode is not None and before.st_gid != parent_info.st_gid:
            return {"success": False, "message": "The output file must belong to the work directory's group."}
        if mtime is not None and before.st_mtime_ns != mtime * 1_000_000_000:
            return {"success": False, "message": "The output file has the wrong modification time."}
        if allocation is not None and before.st_blocks * 512 < allocation:
            return {"success": False, "message": "The output file has too little allocated storage."}
        data = artifact.read(MAX_ARTIFACT + 1)
        after = os.fstat(fd)
        if before.st_ctime_ns != after.st_ctime_ns:
            return {"success": False, "message": "The file changed during validation. Try again."}
        if captured is not None:
            captured()
        identity = {"stat": artifact_identity(parent_info, after),
                    "digest": hashlib.sha256(data).hexdigest()} if track_output else None
        if snapshot is not None:
            snapshot(data, expected, comparison, artifact_format, members, identity)
    result = compare_captured(data, expected, comparison, artifact_format, members)
    if result["success"] and identity is not None:
        result["artifact_identity"] = identity
    return result


def numbered_line_matches(actual, expected):
    if not expected:
        return not actual
    number, _, text = expected.partition(b" ")
    suffix = rb"[ \t]+" + re.escape(text) if text else rb"[ \t]*"
    return re.fullmatch(rb"[ \t]*" + re.escape(number) + suffix, actual) is not None


def compare_captured(data, expected, comparison, artifact_format, members):
    if members is not None:
        success = archive_matches(data, members)
        return {"success": success, "message": "Archive verified." if success else
                "Submit an uncompressed tar archive with the required paths, types, content and permissions."}
    reference = expected.encode()
    if artifact_format == "gzip":
        try:
            if not data.startswith(b"\x1f\x8b"):
                raise gzip.BadGzipFile("Missing gzip header")
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as archive:
                data = archive.read(MAX_ARTIFACT + 1)
        except (OSError, EOFError, zlib.error):
            return {"success": False, "message": "Submit a complete gzip archive with a valid checksum."}
        if len(data) > MAX_ARTIFACT:
            return {"success": False, "message": "The decoded output exceeds 64 KiB."}
    exact = data == reference
    if comparison == "fields":
        exact = [line.split() for line in data.splitlines()] == [
            line.split() for line in reference.splitlines()
        ]
    elif comparison == "spaces":
        exact = re.sub(rb" +", b" ", data) == reference
    elif comparison == "numbered-lines":
        actual_rows, expected_rows = data.split(b"\n"), reference.split(b"\n")
        exact = len(actual_rows) == len(expected_rows) and all(
            numbered_line_matches(actual, wanted) for actual, wanted in zip(actual_rows, expected_rows)
        )
    message = "Output verified."
    if not exact:
        if data.count(b"\n") != reference.count(b"\n"):
            message = "The output has the wrong number of newline characters. Check the records and final newline."
        else:
            message = "The output differs from the required content or line order."
    return {"success": exact, "message": message}


def reset(root, work, name):
    removed = root / ".quarantine" / uuid.uuid4().hex
    try:
        (work / name).rename(removed)
    except FileNotFoundError:
        pass
    else:
        if removed.is_symlink() or not removed.is_dir():
            removed.unlink()
        else:
            # The original output name is already restored. A malformed directory
            # that cannot be removed stays in the validator's private quarantine.
            shutil.rmtree(removed, ignore_errors=True)
    return {"success": True, "message": "The expected output path is empty. Saved progress is unchanged."}


def reset_native(work, name, seed, *, generation=None, identity=None):
    with directory(work) as parent:
        parent_info = verify_generation(parent, generation)
        try:
            if seed is None:
                if identity is not None and not is_submitted_output(parent, parent_info, name, identity):
                    return {"success": True, "preserved": True}
                os.unlink(name, dir_fd=parent)
            else:
                # The temporary file is outside the learner-writable work directory.
                restore = (work.parent.parent if generation else work.parent) / ".restore"
                with tempfile.NamedTemporaryFile(dir=restore, delete=False) as temporary:
                    path = temporary.name
                    try:
                        temporary.write(seed.encode("utf-8"))
                        temporary.flush()
                        os.fchown(temporary.fileno(), -1, parent_info.st_gid)
                        os.fchmod(temporary.fileno(), 0o660)
                        if identity is not None:
                            os.fsync(temporary.fileno())
                            if not is_submitted_output(parent, parent_info, name, identity):
                                return {"success": True, "preserved": True}
                        os.replace(path, name, dst_dir_fd=parent)
                    finally:
                        if os.path.exists(path):
                            os.unlink(path)
        except FileNotFoundError:
            if seed is not None:
                raise
        except IsADirectoryError:
            return {"success": False, "message": "The output path contains a directory. Move it before restoring the exercise."}
        if identity is not None:
            os.fsync(parent)
            return {"success": True}
    feedback = "The working copy was restored." if seed is not None else "The expected output path is empty."
    return {"success": True, "message": f"{feedback} Saved progress is unchanged."}


def input_path(root, exercise):
    return exercise.get("native_input", root / exercise["id"] / "input")


def open_evidence(root, exercise):
    if "native_inputs" in exercise:
        for bundle in exercise["native_inputs"]:
            with directory(bundle["path"]) as fd:
                os.fchmod(fd, OPEN_EVIDENCE)
    else:
        input_path(root, exercise).chmod(0o755)


def prepare(root, unit):
    for exercise in unit["exercises"]:
        open_evidence(root, exercise)
    return {"success": True}


def preview(data):
    return data[:180].decode("utf-8", errors="replace")


def visualize(root, unit):
    config = unit["visualization"]
    exercise = next(item for item in unit["exercises"] if item["id"] == config["exercise"])
    with (input_path(root, exercise) / config["fixture"]).open("rb") as source:
        current = source.read(4097)
    if len(current) > 4096:
        raise ValueError("Guided pipeline input exceeds its limit")
    initial = preview(current)
    stages = []
    for name in config["stages"]:
        command, *args = PIPELINE_TOOLS[name]
        result = subprocess.run(
            [f"/usr/bin/{command}", *args], input=current, capture_output=True,
            timeout=1, check=False, env={"LC_ALL": "C"},
        )
        before, after = current.count(b"\n"), result.stdout.count(b"\n")
        stages.append({
            "command": " ".join((command, *args)), "before": before, "after": after,
            "removed": before - after if name == "warnings" and result.returncode in (0, 1) else None,
            "stdout": preview(result.stdout), "stderr": preview(result.stderr),
            "exit_code": result.returncode,
        })
        current = result.stdout
    return {"fixture": config["fixture"], "input": initial, "stages": stages}


GREP_FLAGS = {
    "--extended-regexp", "--fixed-strings", "--basic-regexp", "--ignore-case",
    "--invert-match", "--word-regexp", "--line-regexp", "--count",
    "--only-matching", "--line-number", "--byte-offset", "--no-group-separator",
}


def text_grep_arguments(tokens):
    """Normalize a grep invocation with inline patterns and no input operands."""
    flags = []
    patterns = []
    operands = []
    tokens = iter(tokens)
    for token in tokens:
        if token == "--":
            operands.extend(tokens)
            break
        if token in GREP_FLAGS or re.fullmatch(r"-[EFGivwxconb]+", token):
            flags.append(token)
        elif match := re.fullmatch(r"(-[EFGivwxconb]*)e(.*)", token, re.DOTALL):
            options, pattern = match.groups()
            if options != "-":
                flags.append(options)
            patterns.append(pattern or next(tokens, None))
        elif token == "--regexp":
            patterns.append(next(tokens, None))
        elif token.startswith("--regexp="):
            patterns.append(token.partition("=")[2])
        elif match := re.fullmatch(
                r"(-[ABmC]|--(?:after-context|before-context|context|max-count))(.*)", token):
            flag, value = match.groups()
            if value and flag.startswith("--") != value.startswith("="):
                return None
            count = value.removeprefix("=") if value else next(tokens, "")
            if not re.fullmatch(r"[0-9]{1,2}", count):
                return None
            flags.extend((flag, count))
        elif token.startswith("-"):
            return None
        else:
            operands.append(token)
    if not patterns and len(operands) == 1:
        patterns = operands
    elif operands or not patterns or None in patterns:
        return None
    return [*flags, *(part for pattern in patterns for part in ("-e", pattern))]


def assess(root, exercise, arguments, *, captured=None, snapshot=None, generation=None):
    assessment = exercise["assessment"]
    if not isinstance(arguments, str) or len(arguments) > 160:
        return {"success": False, "message": "Enter valid grep options and patterns."}
    try:
        args = text_grep_arguments(shlex.split(arguments))
    except ValueError:
        args = None
    if args is None:
        return {"success": False, "message":
                "Enter grep options and inline patterns, without a filename or redirection."}
    fixture = input_path(root, exercise) / assessment["fixture"]
    with fixture.open("rb") as stream:
        try:
            result = subprocess.run(["/usr/bin/grep", *args], stdin=stream,
                                    capture_output=True, timeout=2, check=False, env={"LC_ALL": "C"})
        except subprocess.TimeoutExpired:
            return {"success": False, "message": "The assessed grep run timed out. Try a simpler pattern."}
    if result.returncode != 0 or result.stdout != exercise["expected"].encode():
        return {"success": False, "message": "The assessed grep run did not produce the expected result."}
    return process(root, exercise, "validate", captured=captured, snapshot=snapshot, generation=generation)


def system_observation(kind):
    """Read trusted native facts without running anything from the learner's workspace."""
    if kind == "kernel-release":
        return f"{os.uname().release}\n"
    if kind == "kernel-platform":
        host = os.uname()
        return f"{host.sysname}\n{host.machine}\n"
    if kind == "online-cpu-count":
        return f"{os.sysconf('SC_NPROCESSORS_ONLN')}\n"
    if kind == "udev-version":
        version = subprocess.run(
            ["/usr/bin/udevadm", "--version"], capture_output=True, text=True,
            check=True, timeout=2, env={"LC_ALL": "C"},
        ).stdout
        if re.fullmatch(r"[0-9]+\n", version):
            return version
        raise OSError("Unexpected udevadm version format")
    learner = pwd.getpwnam("academy-learner")
    if kind == "learner-account":
        return f"{learner.pw_uid} {learner.pw_name}\n"
    if kind == "learner-group":
        group = grp.getgrgid(learner.pw_gid)
        return f"{group.gr_gid} {group.gr_name}\n"
    if kind == "learner-login-shell":
        return f"{learner.pw_shell}\n"
    raise ValueError("Unsupported system observation")


def select_evidence(cases, arguments):
    cases = list(cases)
    if (not isinstance(arguments, str) or len(arguments) > (len(cases) + 3) // 4
            or not re.fullmatch(r"[0-9a-f]+", arguments)):
        raise ValueError("Invalid evidence selection")
    mask = int(arguments, 16)
    for index, exercise in enumerate(cases):
        mode = OPEN_EVIDENCE if mask & (1 << index) else CLOSED_EVIDENCE
        for bundle in exercise["native_inputs"]:
            with directory(bundle["path"]) as fd:
                os.fchmod(fd, mode)
    return {"success": True}


def verify_generation(fd, generation):
    info = os.fstat(fd)
    if generation and (info.st_dev, info.st_ino, info.st_uid) != (
        generation["device"], generation["inode"], os.geteuid(),
    ):
        raise OSError("The timed work directory no longer matches the attempt.")
    return info


def generation_path(exercise, generation):
    name = generation.get("name") if isinstance(generation, dict) else None
    if not isinstance(name, str) or not re.fullmatch(r"attempt-[a-f0-9]{32}", name):
        raise ValueError("Invalid timed work directory.")
    return exercise["native_work"] / name


def prepare_generation(exercise, generation, cases):
    work = generation_path(exercise, generation)
    for item in cases:
        for bundle in item["native_inputs"]:
            with directory(bundle["path"]):
                pass
    with directory(work.parent):
        pass
    return {"success": True, "work": {"name": work.name, "device": 0, "inode": 0}}


def release_generation(exercise, generation, cases, storage):
    work = generation_path(exercise, generation)
    pin = storage / (work.name + ".work")
    try:
        pinned = json.loads(pin.read_text(encoding="utf-8"))
    except FileNotFoundError:
        with directory(work.parent) as parent:
            os.mkdir(work.name, 0o2700, dir_fd=parent)
            os.fsync(parent)
        with directory(work) as fd:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise OSError("The timed work directory could not be created safely.")
            if "native_seed" in exercise:
                seed = os.open(exercise["artifact"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o660, dir_fd=fd)
                with os.fdopen(seed, "wb") as stream:
                    stream.write(exercise["native_seed"].encode())
                    stream.flush()
                    os.fchmod(stream.fileno(), 0o660)
                    os.fsync(stream.fileno())
                os.fsync(fd)
            pinned = {"name": work.name, "device": info.st_dev, "inode": info.st_ino}
            with pin.open("x", encoding="utf-8") as stream:
                json.dump(pinned, stream)
                stream.flush()
                os.fsync(stream.fileno())
            with directory(storage) as private:
                os.fsync(private)
    with directory(work) as fd:
        verify_generation(fd, pinned)
        os.fchmod(fd, 0o2770)
        for item in cases:
            open_evidence(None, item)
    return {"success": True, "work": pinned}


def snapshot_operation(storage, action, key):
    if storage is None or not SNAPSHOT_ID.fullmatch(key):
        raise ValueError("Invalid evaluation snapshot request")
    path = storage / key
    if action == "forget-ranked":
        path.unlink(missing_ok=True)
        return {"success": True}
    try:
        with path.open("rb") as stream:
            encoded = stream.read(512 * 1024 + 1)
    except FileNotFoundError:
        return {"found": False}
    try:
        if len(encoded) > 512 * 1024:
            raise ValueError("Snapshot too large")
        record = json.loads(encoded)
        result = compare_captured(base64.b64decode(record["data"], validate=True), record["expected"],
                                  record["comparison"], record["format"], record["members"])
        return result | {"found": True, "captured_at": record["at"], "revision": record["revision"],
                         "artifact_identity": record.get("identity") if result["success"] else None}
    except (KeyError, TypeError, ValueError):
        return {"found": True, "success": False, "incident": "Stored validator evidence could not be decoded."}


def execute(root, manifest, action, key, arguments="", *, storage=None):
    if action in ("recover-ranked", "forget-ranked"):
        return snapshot_operation(storage, action, key)
    if action == "select-evidence" and key == "catalog":
        return select_evidence((item for item, _ in activities(manifest)), arguments)
    if action == "guided-pipeline" and any(
        exercise["id"] == key for unit in manifest["units"] for exercise in unit["exercises"]
    ):
        return run_scenario(key, arguments, manifest.get("pipelines", SCENARIOS))
    if action in ("prepare", "visualize"):
        unit = next(item for item in manifest["units"] if item["unit"] == key)
        if action == "visualize":
            return visualize(root, unit)
        return prepare(root, unit)
    reviews = manifest.get("reviews", [])
    batches = [*manifest["units"], {"exercises": reviews}]
    exercise = next(exercise for unit in batches
                    for exercise in unit["exercises"] if exercise["id"] == key)
    if action == "prepare-practice":
        try:
            return release_generation(exercise, arguments, [exercise], storage)
        except (KeyError, OSError, ValueError):
            return {"success": False, "message": "The practice workspace could not be prepared."}
    if action == "finish-output":
        identity = arguments["identity"]
        metadata = identity["stat"]
        if (len(metadata) != 11 or any(type(value) is not int for value in metadata)
                or not re.fullmatch(r"[a-f0-9]{64}", identity["digest"])):
            raise ValueError("Invalid completed artifact receipt.")
        generation = arguments.get("work")
        work = generation_path(exercise, generation) if generation else exercise["native_work"]
        try:
            return reset_native(work, exercise["artifact"], exercise.get("native_seed"),
                                generation=generation, identity=identity)
        except OSError:
            return {"success": False, "message": "The work directory is unavailable."}
    if action in ("prepare-ranked", "release-ranked"):
        if ("evaluation" not in exercise or not isinstance(arguments, dict)
                or arguments.get("revision") != exercise["content_revision"]):
            return {"success": False, "message": "The pinned assessment is unavailable."}
        dependencies = set(exercise["native_dependencies"]) | {key}
        cases = [item for unit in manifest["units"] for item in unit["exercises"] if item["id"] in dependencies]
        try:
            if action == "prepare-ranked":
                return prepare_generation(exercise, arguments["work"], cases)
            return release_generation(exercise, arguments["work"], cases, storage)
        except (KeyError, OSError, ValueError):
            return {"success": False, "message": "The timed work directory could not be prepared."}
    if action in ("work-validate", "work-assess", "work-reset"):
        if not isinstance(arguments, dict):
            raise ValueError("Invalid exercise work request")
        generation = arguments["work"]
        if action == "work-assess":
            return assess(root, exercise, arguments.get("options"), generation=generation)
        return process(root, exercise, action.removeprefix("work-"), generation=generation)
    if action in ("ranked-validate", "ranked-assess"):
        if ("evaluation" not in exercise or not isinstance(arguments, dict)
                or arguments.get("revision") != exercise["content_revision"]
                or (action == "ranked-assess") != bool(exercise.get("assessment"))):
            return {"success": False, "message": "The pinned assessment is unavailable.",
                    "incident": "The validator could not load the pinned evaluation contract."}
        evidence = {}
        token = arguments.get("submission")
        deadline = arguments.get("deadline")
        if token is not None and (storage is None or not isinstance(token, str)
                                  or not SNAPSHOT_ID.fullmatch(token) or type(deadline) is not int):
            raise ValueError("Invalid evaluation snapshot destination")

        def captured():
            evidence["captured_at"] = int(time.time())

        def snapshot(data, expected, comparison, artifact_format, members, identity):
            at = evidence["captured_at"]
            if at >= deadline:
                return
            payload = {"at": at, "revision": exercise["content_revision"], "expected": expected,
                       "comparison": comparison, "format": artifact_format, "members": members,
                       "data": base64.b64encode(data).decode("ascii"), "identity": identity}
            with tempfile.NamedTemporaryFile(dir=storage, mode="w", encoding="utf-8", delete=False) as temporary:
                staged = Path(temporary.name)
                try:
                    json.dump(payload, temporary)
                    temporary.flush()
                    os.fsync(temporary.fileno())
                    os.replace(staged, storage / token)
                    with directory(storage) as fd:
                        os.fsync(fd)
                finally:
                    staged.unlink(missing_ok=True)

        save = snapshot if token else None
        try:
            if action == "ranked-assess":
                options = arguments.get("options")
                if not isinstance(options, str) or not options.isascii() or len(options) > 160:
                    return {"success": False, "message": "Enter valid grep options and pattern."}
                result = assess(root, exercise, options, captured=captured, snapshot=save, generation=arguments.get("work"))
            else:
                result = process(root, exercise, "validate", captured=captured, snapshot=save, generation=arguments.get("work"))
        except OSError:
            return {"success": False, "message": "The validator encountered a system error.",
                    "incident": "The validator could not process the current assessment evidence."}
        return result | evidence
    if action == "prepare-review" and exercise in reviews:
        open_evidence(root, exercise)
        return {"success": True}
    if action == "assess":
        return assess(root, exercise, arguments)
    if action == "validate" and exercise.get("assessment"):
        raise ValueError("This exercise requires assessed tool use")
    return process(root, exercise, action)


def process(root, exercise, action, *, captured=None, snapshot=None, generation=None):
    name = exercise["artifact"]
    work = generation_path(exercise, generation) if generation else exercise.get("native_work", root / exercise["id"] / "work")
    if action == "validate":
        if source := exercise.get("native_copy"):
            bundle = exercise["native_inputs"][0]
            link = bundle["path"] / source
            target = bundle["links"][source]
            try:
                ensure_link(link, target, verify=True)
                ensure_file(bundle["path"] / target, bundle["files"][target].encode(), verify=True)
            except (OSError, ValueError):
                result = {"success": False, "message": "The original configuration or link has changed. Ask the administrator to verify the evidence."}
                if captured:
                    result["incident"] = "The installed original did not match the pinned exercise."
                return result
        expected = exercise["expected"]
        if kind := exercise.get("system_observation"):
            try:
                expected = system_observation(kind)
            except (KeyError, OSError, subprocess.SubprocessError):
                result = {"success": False, "message": "The native system fact could not be read. Ask the administrator to verify the environment."}
                if captured:
                    result["incident"] = "The validator could not read the required system fact."
                return result
        return check(work, name, expected, exercise.get("comparison", "exact"),
                     mode=exercise.get("artifact_mode"), artifact_format=exercise.get("artifact_format"),
                     mtime=exercise.get("artifact_mtime"), allocation=exercise.get("artifact_allocation"),
                     members=exercise.get("artifact_members"), captured=captured, snapshot=snapshot,
                     generation=generation, track_output="native_work" in exercise)
    if action == "reset":
        if "native_work" in exercise:
            try:
                return reset_native(work, name, exercise.get("native_seed"), generation=generation)
            except OSError:
                return {"success": False, "message": "The work directory is unavailable."}
        return reset(root, work, name)
    raise ValueError("Unknown validator action")


def installed_validation(action, key, arguments, storage):
    from .distribution import CATALOG, CONTENT, READY

    validation = CONTENT / CATALOG / "validation"
    index_path = validation / "index.json"
    index = json.loads(index_path.read_text())
    if index["version"] != (READY / (CATALOG + ".ready")).read_text().strip():
        raise ValueError("Validator index and installed catalog readiness differ")
    owners = index["owners"]

    def read_case(name):
        if name not in owners or not re.fullmatch(r"[a-z0-9-]+", name):
            raise ValueError("Unknown validator exercise")
        item = json.loads((validation / "activities" / (name + ".json")).read_text())
        for field in ("native_work", "native_input"):
            item[field] = Path(item[field])
        for bundle in item["native_inputs"]:
            bundle["path"] = Path(bundle["path"])
        return item

    if action == "select-evidence" and key == "catalog":
        return select_evidence((read_case(name) for name in owners), arguments)
    if action in ("prepare", "visualize"):
        unit = index["units"][key]
        selected = unit | {"exercises": [read_case(name) for name in unit["exercises"]]}
        return execute(LAB_PATH, {"units": [selected]}, action, key, arguments, storage=storage)
    exercise = read_case(key)
    dependencies = []
    if action in ("release-ranked", "prepare-ranked"):
        dependencies = [read_case(name) for name in exercise["native_dependencies"] if name != key]
    manifest = {"units": [{"exercises": dependencies}], "reviews": []}
    if owners[key] is None:
        manifest["reviews"].append(exercise)
    else:
        dependencies.append(exercise)
    if key in index["pipelines"]:
        manifest["pipelines"] = read_scenarios({key: index["pipelines"][key]})
    return execute(LAB_PATH, manifest, action, key, arguments, storage=storage)


def main(validate=None, *, request_limit=8192):
    with socket.socket(fileno=os.dup(0)) as sock:
        if peer_uid(sock) != pwd.getpwnam("academy-web").pw_uid:
            raise PermissionError("Unexpected validator peer")
        sock.settimeout(3)
        with sock.makefile("rb") as stream:
            line = stream.readline(request_limit + 1)
            if len(line) > request_limit or not line.endswith(b"\n"):
                return
            fields = line.decode("ascii").strip().split(maxsplit=2)
            action, key = fields[:2]
            arguments = json.loads(fields[2]) if len(fields) == 3 else ""
        from .distribution import packaged_installation, portable_course

        storage = Path(os.environ["STATE_DIRECTORY"]) if "STATE_DIRECTORY" in os.environ else None
        if action in ("recover-ranked", "forget-ranked"):
            result = snapshot_operation(storage, action, key)
        elif validate is not None:
            result = validate(action, key, arguments, storage)
        elif packaged_installation():
            result = installed_validation(action, key, arguments, storage)
        else:
            result = execute(LAB_PATH, portable_course(COURSE_PATH), action, key, arguments, storage=storage)
        sock.sendall(json.dumps(result, ensure_ascii=False).encode() + b"\n")


if __name__ == "__main__":
    main()
