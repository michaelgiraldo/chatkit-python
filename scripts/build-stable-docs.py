"""Build the public manual from the source matching the verified release wheel."""

import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/michaelgiraldo/chatkit-python"


def prepare_pages(source: Path, version: str) -> None:
    docs = source / "docs"
    (api_index,) = docs.glob("api/*/index.md")
    number = int(version.rsplit(".", 1)[1])
    migration = f"migrations/{number - 1}-to-{number}.md"
    if not (docs / migration).is_file():
        migration = "release.md"
        heading = f"Upgrading from Turnspan {number - 1}"
        if f"### {heading}\n" in (docs / migration).read_text(encoding="utf-8"):
            migration += f"#upgrading-from-turnspan-{number - 1}"

    # Share the repo introduction with the released API docs.
    shutil.copyfile(ROOT / "README.md", source / "published-readme.md")
    (docs / "index.md").write_text(
        f"""# Turnspan {number} for ChatKit

--8<-- "published-readme.md:intro"

This manual describes the published `openai-chatkit {version}` wheel.

- [Run the quickstart](quickstart.md) to send a message and try a widget.
- [Read the Python API reference]({api_index.relative_to(docs).as_posix()}).
- [Upgrade an existing app]({migration}).

## Install Turnspan in an app

--8<-- "stable-install.md"
""",
        encoding="utf-8",
    )

    quickstart = docs / "quickstart.md"
    title, body = quickstart.read_text(encoding="utf-8").split("\n", 1)
    quickstart.write_text(
        f"""{title}

The demo runs from the source checkout. Get the version used in this manual.

```sh
git clone --branch v{version} --depth 1 {REPOSITORY}.git turnspan-demo
cd turnspan-demo
```
{body}""",
        encoding="utf-8",
    )

    config = source / "zensical.toml"
    settings, matches = re.subn(
        r"^site_name\s*=.*$",
        f'site_name = "Turnspan {number} for ChatKit"',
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
    record = tomllib.loads((ROOT / "stable-release.toml").read_text(encoding="utf-8"))
    version = record["version"]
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
                "--branch",
                f"v{version}",
                REPOSITORY,
                str(source),
            ],
            check=True,
        )
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=source, text=True
        ).strip()
        project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))
        if commit != record["commit"] or project["project"]["version"] != version:
            raise ValueError("The release source does not match stable-release.toml.")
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
        prepare_pages(source, version)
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
