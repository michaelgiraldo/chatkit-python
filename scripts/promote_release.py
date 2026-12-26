"""Promote a verified artifact through a draft and a separately approved publication."""

import argparse
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.request import urlopen

from scripts.release_bundle import asset_digests, check_bundle, public_tag_target
from scripts.release_core import FINAL, MANIFEST_NAME, NOTES_NAME, REPO, sha256
from scripts.release_gate import api, check_main


def verify_environment() -> None:
    # A misspelled or deleted environment can be recreated without protection.
    with urlopen(
        f"https://api.github.com/repos/{REPO}/environments/turnspan-publish", timeout=20
    ) as response:
        rules = json.load(response)["protection_rules"]
    if not any(
        rule["type"] == "required_reviewers"
        and {user["reviewer"].get("login") for user in rule["reviewers"]}
        == {REPO.split("/")[0]}
        for rule in rules
    ):
        raise ValueError("Missing owner approval rule on turnspan-publish.")


def find_release(tag: str) -> dict[str, Any] | None:
    # A public by-tag lookup can omit drafts. Search every authenticated page.
    matches = [
        row
        for page in api("releases?per_page=100", pages=True)
        for row in page
        if row["tag_name"] == tag
    ]
    if len(matches) > 1:
        raise ValueError("Ambiguous drafts for the same tag.")
    return matches[0] if matches else None


def change(method: str, path: str, **fields: Any) -> dict[str, Any]:
    return json.loads(
        subprocess.check_output(
            ["gh", "api", f"repos/{REPO}/{path}", "--method", method, "--input", "-"],
            input=json.dumps(fields).encode(),
        )
    )


def validate(
    release: dict[str, Any], fields: dict[str, str], files: dict[str, Path]
) -> list[Path]:
    if (
        release["prerelease"]
        or any(
            release[key] != fields[key]
            for key in ("tag_name", "name", "target_commitish")
        )
        or (release["body"] or "").replace("\r\n", "\n").rstrip()
        != fields["body"].rstrip()
    ):
        raise ValueError(
            "The existing release disagrees with the verified commit or notes."
        )
    present = asset_digests(release)
    for name, digest in present.items():
        if name not in files or digest != "sha256:" + sha256(files[name]):
            raise ValueError(f"Refusing to replace or discard {name}.")
    missing = [file for name, file in files.items() if name not in present]
    if not release["draft"] and (missing or release.get("immutable") is not True):
        raise ValueError("Expected a complete, immutable published release.")
    return missing


def promote(directory: Path, sha: str, digest: str, *, publish: bool) -> None:
    if sha256(directory / MANIFEST_NAME) != digest:
        raise ValueError("Artifact manifest differs from the verification job.")
    record = check_bundle(directory, sha, hosted=True)
    version = record["version"]
    if not re.fullmatch(FINAL, version):
        raise ValueError("Only independent, final Turnspan versions may be promoted.")
    if not (
        os.getenv("GITHUB_ACTIONS") == "true"
        and os.getenv("GITHUB_REPOSITORY") == REPO
        and os.getenv("GITHUB_REF") == "refs/heads/main"
    ):
        raise ValueError("Promotion runs only in the protected main workflow.")
    tag = f"v{version}"
    fields = {
        "tag_name": tag,
        "target_commitish": sha,
        "name": f"Turnspan {version}",
        "body": (directory / NOTES_NAME).read_text(),
    }
    files = {name: directory / name for name in (record["wheel"], MANIFEST_NAME)}
    target = public_tag_target(tag)
    release = find_release(tag)
    if target and target != sha:
        raise ValueError("Tag points to another commit.")
    if release and not release["draft"]:
        validate(release, fields, files)
        if target != sha:
            raise ValueError("Missing published tag.")
        print(f"{tag} already published and verified.")
        return
    if target:
        raise ValueError("Unexpected pre-existing tag for an unpublished version.")
    verify_environment()
    if (
        check_main(sha)
        != json.loads((directory / MANIFEST_NAME).read_bytes())["ci_url"]
    ):
        raise ValueError("Main CI changed since verification. Reverify the candidate.")
    prior = json.loads(Path("release/previous.json").read_bytes())
    latest = api("releases/latest")
    if latest["tag_name"] != prior["tag"] or asset_digests(latest).get(
        MANIFEST_NAME
    ) != "sha256:" + sha256(Path("release/previous.json")):
        raise ValueError("Latest release changed since preparation.")
    if not release:
        if publish:
            raise ValueError("Publication requires a previously reviewed draft.")
        release = change("POST", "releases", draft=True, **fields)
    missing = validate(release, fields, files)
    if publish:
        if missing:
            raise ValueError("The approved draft is incomplete.")
        # Edit the verified release ID only. Never recreate a missing release or tag.
        change("PATCH", f"releases/{release['id']}", draft=False, make_latest="true")
    else:
        if missing:
            subprocess.run(
                ["gh", "release", "upload", tag, *map(str, missing), "--repo", REPO],
                check=True,
            )
    saved = api(f"releases/{release['id']}")
    if validate(saved, fields, files) or saved["draft"] == publish:
        raise ValueError("Unexpected state after promotion.")
    if publish and public_tag_target(tag) != sha:
        raise ValueError("Published tag does not identify the verified commit.")
    print(f"Verified {'publication' if publish else 'draft'} of {tag} at {sha}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("draft", "publish"))
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--digest", required=True)
    args = parser.parse_args()
    promote(args.bundle, args.sha, args.digest, publish=args.stage == "publish")
