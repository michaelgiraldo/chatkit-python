"""Rehearse a public installation or check the deployed manual. No write API."""

import argparse
import hashlib
import json
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path
from urllib.request import urlopen

from scripts.release_bundle import check_bundle, published
from scripts.release_core import (
    MANIFEST_NAME,
    NOTES_NAME,
    major,
    package_name,
    requirement,
    sha256,
)

ROOT = Path(__file__).resolve().parents[1]


def page_digests(site: Path, version: str) -> dict[str, str]:
    number = major(version)
    pages = (
        "",
        "quickstart/",
        f"migrations/{number - 1}-to-{number}/",
        "release/",
        "api/turnspan/",
    )
    return {page: sha256(site / page / "index.html") for page in pages}


def verify_live(pages: dict[str, str], retries: int) -> None:
    site = tomllib.loads((ROOT / "zensical.toml").read_text())["project"]["site_url"]
    for attempt in range(retries + 1):
        try:
            for page, digest in pages.items():
                with urlopen(site + page, timeout=20) as response:
                    if hashlib.file_digest(response, "sha256").hexdigest() != digest:
                        raise ValueError(f"Live manual differs at {site + page}")
            print(
                f"Matched {len(pages)} live manual pages including the install and migration."
            )
            return
        except OSError, ValueError:
            if attempt == retries:
                raise
            time.sleep(10)


def rehearse(expected_sha: str, bundle: Path | None) -> None:
    with tempfile.TemporaryDirectory() as directory:
        scratch = Path(directory)
        record = published(scratch, expected_sha)
        version = record["version"]
        if bundle:
            check_bundle(bundle, record["commit"], hosted=True)
            for name in (MANIFEST_NAME, NOTES_NAME, record["wheel"]):
                if (scratch / name).read_bytes() != (bundle / name).read_bytes():
                    raise ValueError(
                        f"Published {name} differs from the verified artifact."
                    )
            print("Matched the original verification artifact byte for byte.")
        pin = requirement(version, record["sha256"])
        subprocess.run(
            [
                "uv",
                "--no-config",
                "run",
                "--no-project",
                "--isolated",
                "--python",
                "3.14",
                "--with",
                pin,
                "python",
                "-I",
                "-c",
                "from importlib.metadata import version; from turnspan import Server; "
                "import sys; assert version(sys.argv[1]) == sys.argv[2]; print(Server, *sys.argv[1:])",
                package_name(version),
                version,
            ],
            check=True,
            cwd=scratch,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--bundle", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live-only", action="store_true")
    mode.add_argument("--install-only", action="store_true")
    args = parser.parse_args()
    proof = json.loads((ROOT / "build/stable-release.json").read_text())
    if args.expected_sha and args.expected_sha != proof["commit"]:
        parser.error("Built manual does not match the expected commit.")
    if not args.live_only:
        rehearse(proof["commit"], args.bundle)
    if not args.install_only:
        verify_live(proof["pages"], 12 if args.live_only else 0)


if __name__ == "__main__":
    main()
