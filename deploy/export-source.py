"""Create the buildable public source tree from explicit inputs."""

import argparse
from pathlib import Path
import shutil

from release_check import release_inputs, verify_files

ROOT = Path(__file__).resolve().parents[1]
SOURCE_EXTRAS = (
    ".gitignore", "README.md", "CHANGELOG.md", "CONTRIBUTING.md",
    "docs/architecture.md", "docs/screenshots/learning-path.png", "docs/screenshots/workspace.png",
    "academy/distribution_admin.py", "academy/resource_updates.py",
    "course/career.json", "course/career-contexts.json",
    "course/additions/system-administration/author.py",
    "course/additions/system-administration/curriculum.json",
    "course/additions/system-administration/execution.json",
    "curriculum-audit/report.py", "curriculum-audit/execution.json",
    "curriculum-audit/findings.json", "curriculum-audit/reference-features.json",
    "curriculum-audit/rapid-fire-sample.json", "curriculum-audit/run_native_profile.py",
    "deploy/export-source.py",
    "deploy/build-deb.py", "deploy/catalog-build.py", "deploy/package.sh",
    "deploy/release_check.py", "deploy/debian-lifecycle.sh", "deploy/debian-maintainer.sh",
    "deploy/debian-setup.sh",
    "tests/career_fixture.py", "tests/reward-approval.json", "tests/reward_scenarios.py",
    "tests/rank-medal-gallery.html", "tests/rank-medal-gallery.js",
    "tests/test_catalog.py", "tests/test_curriculum.py", "tests/test_distribution.py",
    "tests/test_migrations.py", "tests/test_native.py", "tests/test_pedagogy.py",
    "tests/test_pipelines.py", "tests/test_progress_report.py", "tests/test_rank_medals.py",
    "tests/test_ranked_analytics.py", "tests/test_ranked_state.py", "tests/test_rapid_fire.py",
    "tests/test_rewards.py", "tests/test_terminal.py",
)


def export(destination):
    source = set(release_inputs(ROOT)) | {ROOT / name for name in SOURCE_EXTRAS}
    verify_files(ROOT, source)
    destination.mkdir(parents=True, exist_ok=False)
    for path in sorted(source):
        target = destination / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        target.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    export(parser.parse_args().destination)
