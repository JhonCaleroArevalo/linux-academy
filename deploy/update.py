"""Back up and update an active Academy installation on this Debian VM."""

from contextlib import closing
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse

sys.path.insert(0, str(Path.cwd()))
from academy.course import COURSE_PATH, LAB_PATH, read_manifest
from academy.distribution import portable_course
from academy.migrations import require_idle_ranked
from academy.resources import activities, ensure_directory, ensure_file, manage

INSTALLATION = Path("/opt/linux-academy")
STATE = Path("/var/lib/linux-academy/academy.sqlite")
CONFIG = Path("/etc/linux-academy/web.conf")
WEB = "linux-academy-web.service"
SOCKETS = ("linux-academy-pty.socket", "linux-academy-validator.socket")
UNIT_PATH = Path("/etc/systemd/system")
FILES = (
    INSTALLATION / "academy", INSTALLATION / "course", UNIT_PATH / WEB,
    INSTALLATION / "web-runtime.sh", INSTALLATION / "web-requirements.lock",
    UNIT_PATH / "linux-academy-pty@.service", UNIT_PATH / "linux-academy-validator@.service",
    *(UNIT_PATH / unit for unit in SOCKETS),
)


def systemctl(action, *units):
    subprocess.run(["systemctl", action, *units], check=True)


def backup_db(destination):
    with closing(sqlite3.connect(f"file:{STATE}?mode=ro", uri=True)) as original:
        require_idle_ranked(original)
        with closing(sqlite3.connect(destination)) as copy:
            original.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise RuntimeError("Backup database did not pass integrity check")


def wait_for_service(current, previous):
    config = dict(line.split("=", 1) for line in CONFIG.read_text().splitlines()
                  if "=" in line and not line.lstrip().startswith("#"))
    address = config["ACADEMY_BIND"].strip('"')
    origin = urlparse(config["ACADEMY_ORIGIN"].strip('"'))
    port = (origin.port or 443) if config.get("ACADEMY_MODE") == "direct" else 8080
    for _ in range(60):
        with closing(sqlite3.connect(f"file:{STATE}?mode=ro", uri=True)) as database:
            migrated = current == previous or database.execute(
                "SELECT 1 FROM course_imports WHERE release = ?", (current,),
            ).fetchone()
        if migrated:
            try:
                with socket.create_connection((address, port), timeout=.2):
                    break
            except OSError:
                pass
        time.sleep(.15)
    else:
        raise RuntimeError("The updated backend did not start or migrate on schedule")
    systemctl("is-active", WEB, *SOCKETS)


def migrate_work(manifest, moved, seeded, legacy=LAB_PATH):
    import grp
    import pwd

    gid = grp.getgrnam("academy-evidence").gr_gid
    validator = pwd.getpwnam("academy-validator").pw_uid
    legacy_mode = stat.S_IMODE(legacy.lstat().st_mode)
    ensure_directory(legacy, legacy_mode, verify=True)
    opened = set()
    candidates = []
    for exercise, _ in activities(manifest):
        key = exercise["id"]
        base = legacy / key
        if not os.path.lexists(base):
            continue  # The exercise was introduced after the installed release.
        ensure_directory(base, 0o755, verify=True)
        source = base / "work"
        ensure_directory(source, 0o2770, gid=gid, verify=True)
        ensure_directory(base / "input", 0o755, validator, gid, verify=True, modes=(0o700,))
        if stat.S_IMODE((base / "input").stat().st_mode) == 0o755:
            opened.add(key)
            opened.update(exercise["native_dependencies"])
        destination = exercise["native_work"]
        if any(destination.iterdir()):
            raise RuntimeError(f"Work migration conflict: {destination}")
        candidates.append((source, destination))
    for source, destination in candidates:
        os.replace(source, destination)
        moved.append((source, destination))
    manage(manifest, gid, validator, opened=opened)
    for exercise, _ in activities(manifest):
        if "native_seed" in exercise:
            path = exercise["native_work"] / exercise["artifact"]
            if not os.path.lexists(path):
                ensure_file(path, exercise["native_seed"].encode(), 0o660, uid=validator, gid=gid)
                seeded.append(path)
    manage(manifest, gid, validator, verify=True, opened=opened)
    legacy.chmod(0o700)


def main():
    if not CONFIG.is_file() or not STATE.is_file() or not all(path.exists() for path in FILES):
        raise RuntimeError("Use the fresh installer for a new installation")
    working_directory = subprocess.check_output(
        ["systemctl", "show", WEB, "-p", "WorkingDirectory", "--value"], text=True,
    ).strip()
    if working_directory != str(INSTALLATION):
        raise RuntimeError("The portable runtime is not the selected Academy profile.")
    systemctl("is-active", WEB, *SOCKETS)
    with closing(sqlite3.connect(f"file:{STATE}?mode=ro", uri=True)) as database:
        require_idle_ranked(database)
    installed_path = Path(subprocess.check_output(
        [sys.executable, "-B", "-c", "from academy.course import COURSE_PATH; print(COURSE_PATH)"],
        cwd=INSTALLATION, text=True,
    ).strip())
    previous = read_manifest(installed_path)["release"]
    source = Path("course") / COURSE_PATH.parent.name / "manifest.json"
    manifest = portable_course(source)
    release = manifest["release"]
    ancestor = manifest
    while ancestor and ancestor["release"] != previous:
        ancestor = ancestor.get("_predecessor")
    if not ancestor:
        raise RuntimeError("The installed curriculum is not a predecessor of this release")

    backup = Path(tempfile.mkdtemp(prefix="linux-academy-update-", dir="/var/backups"))
    print(f"Update backup: {backup}", flush=True)
    legacy = not installed_path.with_name("native.json").exists()
    installed_pedagogy = COURSE_PATH.with_name("pedagogy.json")
    had_pedagogy = installed_pedagogy.is_file()
    installed_catalog = COURSE_PATH.parent.parent / "catalog.json"
    had_catalog = installed_catalog.is_file()
    legacy_mode = stat.S_IMODE(LAB_PATH.lstat().st_mode) if legacy else None
    moved = []
    seeded = []
    relatives = [str(path.relative_to("/")) for path in FILES]
    subprocess.run(["tar", "-C", "/", "-cpf", backup / "installation.tar", *relatives], check=True)
    systemctl("stop", WEB)
    try:
        backup_db(backup / "academy.sqlite")
    except BaseException:
        systemctl("start", WEB)
        raise
    try:
        systemctl("stop", *SOCKETS)
        systemctl("stop", "linux-academy-pty@*.service", "linux-academy-validator@*.service")
        if legacy:
            subprocess.run(["/bin/bash", "deploy/install-course.sh", "--migration"], check=True)
            migrate_work(manifest, moved, seeded)
        else:
            subprocess.run(["/bin/bash", "deploy/install-course.sh"], check=True)
        systemctl("start", WEB)
        wait_for_service(release, previous)
    except BaseException:
        systemctl("stop", WEB)
        for path in seeded:
            path.unlink(missing_ok=True)
        for old, new in reversed(moved):
            os.rename(new, old)
        if legacy:
            LAB_PATH.chmod(legacy_mode)
            installed_path.with_name("native.json").unlink(missing_ok=True)
        if not had_catalog:
            installed_catalog.unlink(missing_ok=True)
        if not had_pedagogy:
            installed_pedagogy.unlink(missing_ok=True)
        subprocess.run(["tar", "-C", "/", "-xpf", backup / "installation.tar"], check=True)
        shutil.copyfile(backup / "academy.sqlite", STATE)
        systemctl("daemon-reload")
        systemctl("reset-failed", WEB)
        systemctl("start", WEB)
        wait_for_service(previous, previous)
        raise
    print(f"Academy is running {release}. The previous installation is backed up.")


if __name__ == "__main__":
    main()
