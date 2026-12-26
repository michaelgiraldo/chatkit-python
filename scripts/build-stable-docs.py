"""Build the public manual from the verified release or preview committed HEAD."""

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/michaelgiraldo/chatkit-python"


def prepare_pages(source: Path, version: str, *, preview: bool = False) -> None:
    docs = source / "docs"
    edition = docs / "_edition.md"
    if not edition.is_file():
        raise ValueError("Missing docs/_edition.md for the manual.")
    # HEAD already carries the checkout command and next migration. Its version
    # can still match the previous release until the release commit.
    site_name = "Turnspan preview"
    if not preview:
        number = int(version.rsplit(".", 1)[1])
        site_name = f"Turnspan {number} for ChatKit"
        migration = f"migrations/{number - 1}-to-{number}.md"
        if not (docs / migration).is_file():
            raise ValueError(f"Missing release migration {migration}.")
        quickstart = docs / "quickstart.md"
        page = quickstart.read_text(encoding="utf-8")
        marker = "<!-- release-checkout -->"
        if page.count(marker) != 1:
            raise ValueError("Missing or duplicate release checkout in quickstart.md.")

        shutil.copyfile(ROOT / "README.md", source / "published-readme.md")
        edition.write_text(
            f"""<!-- --8<-- [start:cover] -->
# {site_name}

--8<-- "published-readme.md:intro"
<!-- --8<-- [end:cover] -->

<!-- --8<-- [start:upgrade] -->
- [Upgrade from Turnspan {number - 1}]({migration})
  Update an existing app to Turnspan {number}.
<!-- --8<-- [end:upgrade] -->

<!-- --8<-- [start:label] -->
### Verified wheel

`openai-chatkit {version}`
<!-- --8<-- [end:label] -->

<!-- --8<-- [start:command] -->
--8<-- "stable-install.md:command"
<!-- --8<-- [end:command] -->
""",
            encoding="utf-8",
        )
        checkout = f"""Get the matching source checkout.

<div class="ts-checkout" markdown="1">

```sh
git clone --branch v{version} --depth 1 {REPOSITORY}.git turnspan-demo
cd turnspan-demo
```

</div>"""
        quickstart.write_text(page.replace(marker, checkout), encoding="utf-8")

    config = source / "zensical.toml"
    settings, matches = re.subn(
        r"^site_name\s*=.*$",
        f'site_name = "{site_name}"',
        config.read_text(encoding="utf-8"),
        count=1,
        flags=re.MULTILINE,
    )
    if not matches:
        raise ValueError(
            "Expected a site_name in the release's Zensical configuration."
        )
    config.write_text(settings, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--preview", action="store_true", help="Render committed HEAD locally"
    )
    args = parser.parse_args()
    record = None
    if args.preview:
        clone = ["--no-local", str(ROOT)]
        output = ROOT / "build" / "preview-docs"
    else:
        record = tomllib.loads(
            (ROOT / "stable-release.toml").read_text(encoding="utf-8")
        )
        clone = ["--branch", f"v{record['version']}", REPOSITORY]
        output = ROOT / "build" / "stable-docs"
    output.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        scratch = Path(directory)
        source = scratch / "release"
        subprocess.run(
            [
                "git",
                "-c",
                "advice.detachedHead=false",
                "clone",
                "--quiet",
                "--depth",
                "1",
                *clone,
                str(source),
            ],
            check=True,
        )
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=source, text=True
        ).strip()
        project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))
        version = project["project"]["version"]
        if record is not None:
            if commit != record["commit"] or version != record["version"]:
                raise ValueError(
                    "The release source does not match stable-release.toml."
                )
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/check-release.py"),
                    "--stable-install",
                    "--expected-sha",
                    commit,
                    "--install-snippet",
                    str(source / "stable-install.md"),
                ],
                check=True,
            )
        prepare_pages(source, version, preview=args.preview)
        subprocess.run(
            [
                "uv",
                "--no-config",
                "run",
                "--locked",
                "--isolated",
                "--python",
                (source / ".python-version").read_text(encoding="utf-8").strip(),
                "--only-group",
                "docs",
                "--default-index",
                "https://pypi.org/simple",
                "zensical",
                "build",
                "--clean",
                "--strict",
            ],
            cwd=source,
            check=True,
        )
        if output.exists():
            output.rename(scratch / "previous-site")
        (source / "site").rename(output)
    print(f"Built the Turnspan {version} manual at {commit} in {output}.")


if __name__ == "__main__":
    main()
