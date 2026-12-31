"""Enforce the release boundary for Debian and portable builds."""

from pathlib import Path
import sys


DEVELOPMENT_PATHS = {
    "development", "source-setup.sh", "source-catalog.py", "source-provision.py", "SOURCE_PROFILE.md",
}
DEVELOPMENT_MARKERS = (
    b"/development/", b"development.web", b"development.validator", b"ACADEMY_SOURCE_DIGEST",
    b"admin-verifier", b"/prepare-preview", b"/reset-preview", b"/medal-preview", b"Manual MMR",
    b"root_assessment_terms", b"Manual Hardcore streak", b"hardcoreStreakPreview", b"academy-hardcore-artwork",
)


def verify_files(root, paths):
    for path in paths:
        relative = path.relative_to(root)
        if (set(relative.parts) & DEVELOPMENT_PATHS or path.is_symlink()
                or path.resolve() != path or not path.is_file()):
            raise ValueError(f"Ineligible release file: {relative}")
        if relative == Path("deploy/release_check.py"):
            continue
        if path.suffix in {".py", ".js", ".html", ".css", ".sh", ".service"} or "DEBIAN" in relative.parts:
            payload = path.read_bytes()
            if any(marker in payload for marker in DEVELOPMENT_MARKERS):
                raise ValueError(f"Development mechanism found in release file: {relative}")


def release_inputs(root):
    manifest = (root / "deploy/package-files.txt").read_text().splitlines()
    if len(manifest) != len(set(manifest)):
        raise ValueError("Duplicate release paths")
    paths = []
    for line in manifest:
        relative = Path(line)
        if not line or relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"Invalid release path: {line}")
        paths.append(root / relative)
    verify_files(root, paths)
    return paths


if __name__ == "__main__":
    release_inputs(Path(sys.argv[1]).resolve())
