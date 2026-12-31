"""Provision versioned, package-owned curricula without touching learner records."""

import grp
import json
import os
from pathlib import Path
import pwd
import subprocess
import socket
import tempfile
import time
from urllib.parse import urlsplit
import sys

from .distribution import BASE, CATALOG, CONTENT, READY, join_packages, read_package
from .native_course import AREAS
from .resource_updates import update_originals
from .resources import directory, ensure_directory, manage, remove_originals


def manage_catalog(action):
    marker = READY / (CATALOG + ".ready")
    gid = grp.getgrnam("academy-evidence").gr_gid
    user = pwd.getpwnam("academy-validator").pw_uid
    previous = READY / (CATALOG + ".previous.json")
    record = read_package(CONTENT, CATALOG)
    view = join_packages([record])
    if action == "remove":
        if marker.exists():
            # Recreate a missing original left by an interrupted prior removal.
            manage(view, gid, user, seed=False)
            remove_originals(view, gid, user, keep_roots=True)
            marker.unlink()
        previous.unlink(missing_ok=True)
        return
    if action != "install":
        raise ValueError("Unknown curriculum lifecycle action")
    conflicts = subprocess.run(
        ["/usr/bin/dpkg-query", "-S", *(str(root) + "*" for root in AREAS.values())],
        capture_output=True, text=True, check=False,
    )
    if conflicts.stdout or conflicts.returncode not in (0, 1):
        raise ValueError("Debian package ownership conflicts with an Academy evidence root")
    if previous.is_file():
        old = json.loads(previous.read_text())
        if old["package"] != CATALOG:
            raise ValueError("Resource migration snapshot belongs to another package")
        update_originals(old, record, lambda: manage(view, gid, user))
    else:
        manage(view, gid, user)
    ensure_directory(READY, 0o755, modes=(0o700,))
    with directory(READY) as fd:
        os.fchmod(fd, 0o755)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=READY, delete=False) as stream:
        pending = Path(stream.name)
        stream.write(record["version"] + "\n")
    try:
        pending.chmod(0o644)
        pending.replace(marker)
        previous.unlink(missing_ok=True)
    finally:
        pending.unlink(missing_ok=True)


def wait_for_web():
    config = Path("/etc/linux-academy/web.conf")
    settings = dict(line.split("=", 1) for line in config.read_text().splitlines()
                    if line and not line.lstrip().startswith("#"))
    origin = urlsplit(settings["ACADEMY_ORIGIN"].strip('"'))
    port = (origin.port or 443) if settings.get("ACADEMY_MODE") == "direct" else 8080
    address = settings["ACADEMY_BIND"].strip('"')
    for _ in range(40):
        try:
            with socket.create_connection((address, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError("Academy did not start. Inspect the linux-academy-web.service journal.")


def main():
    action, name = sys.argv[1:]
    if os.geteuid() != 0 or name not in (BASE, CATALOG):
        raise SystemExit("A package administrator and an Academy package name are required")
    if action == "wait":
        wait_for_web()
    elif action in ("install", "install-existing"):
        manage_catalog("install")
    elif action == "remove" and name == CATALOG:
        manage_catalog("remove")
    elif action != "remove":
        raise SystemExit("Unknown catalog lifecycle action")


if __name__ == "__main__":
    main()
