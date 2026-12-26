"""Prepare a release from authored changes or check readiness without editing files."""

import argparse
import re
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

from scripts.release_api import compare, snapshot
from scripts.release_bundle import published
from scripts.release_core import (
    FINAL,
    MANIFEST_NAME,
    major,
    package_name,
    package_versions,
    release_section,
)

ROOT = Path(__file__).resolve().parents[1]


def increment(stable: str, target: str) -> str:
    if not re.fullmatch(FINAL, target):
        raise ValueError("Use a final version such as 20.0.0.")
    if package_name(stable) == "openai-chatkit":
        old = (major(stable), 0, 0)
    else:
        old = tuple(map(int, stable.split(".")))
    new = tuple(map(int, target.split(".")))
    if new <= old:
        raise ValueError(f"Version {target} must follow {stable}.")
    if new[0] != old[0]:
        if new[1:] != (0, 0):
            raise ValueError("Start a major line at X.0.0.")
        return "major"
    if new[1] != old[1]:
        if new[2]:
            raise ValueError("Start a minor line at X.Y.0.")
        return "minor"
    return "patch"


def prepare_files(
    root: Path, scratch: Path, current: str, target: str, manifest: Path
) -> None:
    # Validate and relock in isolation. Failed checks must leave the checkout alone.
    project = (root / "pyproject.toml").read_text()
    original = f'version = "{current}"'
    if project.count(original) != 1:
        raise ValueError("Expected one project version.")
    (scratch / "pyproject.toml").write_text(
        project.replace(original, f'version = "{target}"')
    )
    shutil.copyfile(root / "uv.lock", scratch / "uv.lock")
    shutil.copyfile(root / "README.md", scratch / "README.md")
    changelog = (root / "docs/release.md").read_text()
    heading = f"## Turnspan {target}"
    if "## Unreleased" in changelog:
        if changelog.count("## Unreleased") != 1 or heading + "\n" in changelog:
            raise ValueError("Ambiguous changelog sections.")
        changelog = re.sub(r"^## Unreleased$", heading, changelog, flags=re.MULTILINE)
    (scratch / "docs").mkdir()
    (scratch / "docs/release.md").write_text(changelog)
    (scratch / "release").mkdir()
    shutil.copyfile(manifest, scratch / "release/previous.json")
    subprocess.run(
        [
            "uv",
            "--no-config",
            "lock",
            "--python",
            (root / ".python-version").read_text().strip(),
            "--default-index",
            "https://pypi.org/simple",
        ],
        cwd=scratch,
        check=True,
    )


def validate(
    root: Path, files: Path, stable: str, version: str, wheel: Path, manifest: Path
) -> None:
    bump = increment(stable, version)
    if package_versions(files)[0] != version:
        raise ValueError("Project version does not match the selected candidate.")
    if (files / "release/previous.json").read_bytes() != manifest.read_bytes():
        raise ValueError("Stale migration writer. Run make prepare-release.")
    changelog = (files / "docs/release.md").read_text()
    if re.findall(r"^## (.*)$", changelog, re.MULTILINE)[:1] != [f"Turnspan {version}"]:
        raise ValueError("Put the candidate at the top of the changelog.")
    notes = release_section(files, version, "0" * 40)
    number = major(version)
    guide = f"migrations/{number - 1}-to-{number}.md"
    migration = (root / "docs" / guide).read_text()
    if not migration.strip() or any(
        guide not in (root / name).read_text()
        for name in ("docs/_edition.md", "zensical.toml")
    ):
        raise ValueError("Include the migration in the manual and its navigation.")
    if bump == "major":
        if major(stable) != number - 1 or f"/docs/{guide}" not in notes:
            raise ValueError("Link the previous major upgrade in the release notes.")
        if package_name(stable) != package_name(version) and not all(
            f"`{name}`" in migration
            for name in (package_name(stable), package_name(version))
        ):
            raise ValueError("Explain the distribution change in the migration guide.")
    compare(snapshot(wheel), snapshot(root)).check(
        bump=bump, migration=migration if bump == "major" else "", notes=notes
    )
    print(f"Validated {bump} upgrade from {stable} to {version}.")


def prepare(
    root: Path, *, target: str = "", check: bool = False, if_ahead: bool = False
) -> None:
    current = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    version = target or current
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        download = scratch / "published"
        download.mkdir()
        record = published(download)
        stable = record["version"]
        if (
            check
            and if_ahead
            and (current == stable or re.fullmatch(FINAL + r"rc[1-9][0-9]*", current))
        ):
            print("No new final candidate.")
            return
        increment(stable, version)
        manifest = download / MANIFEST_NAME
        if not check:
            prepare_files(root, scratch, current, version, manifest)
        validate(
            root,
            root if check else scratch,
            stable,
            version,
            download / record["wheel"],
            manifest,
        )
        if not check:
            for filename in (
                "pyproject.toml",
                "uv.lock",
                "docs/release.md",
                "release/previous.json",
            ):
                data = (scratch / filename).read_bytes()
                if (root / filename).read_bytes() != data:
                    (root / filename).write_bytes(data)
                    print("Updated", filename)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--version", default="")
    mode.add_argument("--check", action="store_true")
    parser.add_argument("--if-ahead", action="store_true")
    args = parser.parse_args()
    if args.if_ahead and not args.check:
        parser.error("--if-ahead requires --check")
    try:
        prepare(ROOT, target=args.version, check=args.check, if_ahead=args.if_ahead)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
