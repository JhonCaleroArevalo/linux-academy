"""Run the real learner references in a transient service on the designated guest."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROPERTIES = (
    "NoNewPrivileges=yes",
    "ProtectSystem=strict",
    "ProtectHome=yes",
    "InaccessiblePaths=/etc/linux-academy /var/lib/linux-academy -/run/linux-academy-pty.sock -/run/linux-academy-validator.sock",
    "PrivateNetwork=yes",
    "PrivateDevices=yes",
    "PrivateIPC=yes",
    "ProtectProc=invisible",
    "ProtectKernelTunables=yes",
    "ProtectKernelModules=yes",
    "ProtectKernelLogs=yes",
    "ProtectControlGroups=yes",
    "RestrictNamespaces=yes",
    "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
    "TemporaryFileSystem=/tmp:size=64M,nosuid,nodev,mode=1777",
    "TemporaryFileSystem=/var/tmp:size=32M,nosuid,nodev,mode=1777",
    "TemporaryFileSystem=/dev/shm:size=32M,nosuid,nodev,mode=1777",
    "CPUQuota=75%",
    "MemoryMax=384M",
    "MemorySwapMax=128M",
    "TasksMax=64",
    "UMask=0027",
)


def run(evidence, *, timed=False, activities=(), catalog=None):
    with tempfile.TemporaryDirectory(prefix="academy-audit-check-", dir="/var/lib") as staging:
        target = Path(staging)
        for name in ("academy", "course", "deploy", "tests"):
            shutil.copytree(ROOT / name, target / name, ignore=shutil.ignore_patterns("__pycache__"))
        preview = target / "pedagogy.json"
        shutil.copyfile(ROOT / "course/v7/pedagogy.json", preview)
        execution = target / "execution.json"
        command = [
            "systemd-run", "--wait", "--pipe", "--collect", f"--working-directory={target}",
            "--setenv=ACADEMY_NATIVE_ROOT_TEST=1", "--setenv=ACADEMY_NATIVE_PRIVATE_NETWORK=1",
            "--setenv=ACADEMY_NATIVE_LOOPBACK_TEST=1", f"--setenv=ACADEMY_NATIVE_EVIDENCE={execution}",
            "--setenv=ACADEMY_NATIVE_TIMED_TEST=1" if timed else f"--setenv=ACADEMY_PEDAGOGY_PREVIEW={preview}",
            *(f"--property={value}" for value in PROPERTIES),
            f"--property=ReadWritePaths={target}", sys.executable, "-B", "-m", "unittest",
            "discover", "-s", "tests", "-p", "test_native.py", "-v",
        ]
        if activities:
            command[1:1] = ["--setenv=ACADEMY_NATIVE_ACTIVITY_IDS=" + " ".join(activities)]
        if catalog:
            catalog_path = target / "candidate.json"
            shutil.copyfile(catalog, catalog_path)
            command[1:1] = [f"--setenv=ACADEMY_NATIVE_CATALOG={catalog_path}",
                            "--property=TemporaryFileSystem=/run:ro,size=1M,mode=0755"]
        result = subprocess.run(command, check=False)
        if execution.is_file():
            with execution.open("rb") as source, evidence.open("xb") as destination:
                shutil.copyfileobj(source, destination)
        return result.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--timed", action="store_true", help="test the published catalog with pinned Ranked evidence")
    parser.add_argument("--activity", action="append", default=[], help="limit reference execution to this activity ID")
    parser.add_argument("--catalog", type=Path, help="verify a combined candidate manifest with --timed")
    options = parser.parse_args()
    if options.catalog and not options.timed:
        parser.error("--catalog requires --timed")
    raise SystemExit(run(options.evidence, timed=options.timed, activities=options.activity, catalog=options.catalog))
