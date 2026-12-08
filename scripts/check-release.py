"""Check Turnspan candidate installs, exact releases, and stable install links."""

import argparse
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import quote, urlsplit

GITHUB_REPO = "https://github.com/michaelgiraldo/chatkit-python"
ROOT = Path(__file__).resolve().parents[1]
RELEASE_PYTHONS = ("3.14", "3.15")
RELEASE_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+\+turnspan\.[1-9][0-9]*"
STABLE_INSTALL_START = "<!-- BEGIN GENERATED STABLE INSTALL -->\n"
STABLE_INSTALL_END = "<!-- END GENERATED STABLE INSTALL -->\n"
INSTALLED_APP_SMOKE = Path("docs/examples/installed_app_smoke.py")
SMOKE_TESTS = (
    "tests/test_quickstart.py",
    "tests/test_fastapi.py",
    "tests/test_attachment_capabilities.py",
    "tests/test_server_media.py",
    "tests/test_openai_sdk_stream.py",
    "tests/test_agent_approvals.py",
)
CONSUMER_CHECK = """
import json
import platform
import subprocess
import sys
from importlib.metadata import distribution, version
from pathlib import Path
from urllib.parse import unquote

import pytest

expected_python, expected_version, expected_url, smoke_modules, *tests = sys.argv[1:]
python = platform.python_version()
if not python.startswith(f"{expected_python}."):
    raise SystemExit(f"Expected Python {expected_python}, found {python}")
package = distribution("openai-chatkit")
direct_url = json.loads(package.read_text("direct_url.json") or "{}")
installed_url = direct_url.get("url") or ""
same_source = installed_url == expected_url
if expected_url.startswith("file://") and installed_url.startswith("file://"):
    same_source = unquote(installed_url) == unquote(expected_url)
if package.version != expected_version or not same_source:
    raise SystemExit(
        f"Unexpected Turnspan install: {package.version} from {direct_url.get('url')}"
    )
for module in filter(None, smoke_modules.split(",")):
    subprocess.run([sys.executable, "-m", module], check=True)
Path("consumer-versions.json").write_text(json.dumps({
    "python": python,
    "openai": version("openai"),
    "openai-agents": version("openai-agents"),
}), encoding="utf-8")
raise SystemExit(pytest.main([
    "-q", "-p", "no:cacheprovider", "--import-mode=importlib",
    "-p", "pytest_asyncio.plugin", "-o", "asyncio_mode=auto",
    "-o", "asyncio_default_fixture_loop_scope=function", *tests
]))
"""


def release_section(source: Path, version: str, sha: str) -> str:
    changelog = (source / "docs/release.md").read_text(encoding="utf-8")
    heading = rf"^## Turnspan \d+ \(`{re.escape(version)}`\)\n"
    matches = list(re.finditer(heading, changelog, re.MULTILINE))
    if len(matches) != 1:
        raise ValueError(f"Expected one changelog section for {version}")
    content = re.split(
        r"^## ", changelog[matches[0].end() :], maxsplit=1, flags=re.MULTILINE
    )[0].strip()
    if not content:
        raise ValueError(f"The changelog section for {version} is empty")

    def pin_link(match: re.Match[str]) -> str:
        link = urlsplit(match[1])
        path = posixpath.normpath(posixpath.join("docs", link.path))
        target = f"{GITHUB_REPO}/blob/{sha}/{quote(path, safe='/')}"
        if link.fragment:
            target += f"#{quote(link.fragment)}"
        return f"]({target})"

    return re.sub(r"\]\((?![\w+.-]+:|[/#])([^\s)]+)\)", pin_link, content)


def check_consumer(
    source: Path,
    scratch: Path,
    url: str,
    version: str,
    locked: dict[str, str],
    *,
    python: str,
    browser: bool,
) -> dict[str, str]:
    consumer = scratch / f"consumer-{python}"
    consumer.mkdir()
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(source / "tests", consumer / "tests", ignore=ignore)
    shutil.copytree(source / "docs/examples", consumer / "docs/examples", ignore=ignore)
    smoke_modules = []
    if (consumer / INSTALLED_APP_SMOKE).is_file():
        smoke_modules.append(".".join(INSTALLED_APP_SMOKE.with_suffix("").parts))
    env = {
        name: os.environ[name]
        for name in ("HOME", "PATH", "TMPDIR", "UV_CACHE_DIR")
        if name in os.environ
    }
    env.update(
        OPENAI_API_KEY="turnspan-release-test-unusable",
        OPENAI_BASE_URL="http://127.0.0.1:9",
        OPENAI_AGENTS_DISABLE_TRACING="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    dependencies = [
        f"openai-chatkit[agents,fastapi] @ {url}",
        f"uvicorn=={locked['uvicorn']}",
        f"httpx2=={locked['httpx2']}",
        f"pytest=={locked['pytest']}",
        f"pytest-asyncio=={locked['pytest-asyncio']}",
    ]
    if browser:
        smoke_modules.append("tests.browser_quickstart")
        dependencies.append(f"playwright=={locked['playwright']}")
        if browsers_path := os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
            env["PLAYWRIGHT_BROWSERS_PATH"] = browsers_path
    print(f"Checking consumer install on Python {python}", file=sys.stderr, flush=True)
    result = subprocess.run(
        [
            "uv",
            "--no-config",
            "run",
            "--no-project",
            "--isolated",
            "--python",
            python,
            "--default-index",
            "https://pypi.org/simple",
            *[option for package in dependencies for option in ("--with", package)],
            "python",
            "-c",
            CONSUMER_CHECK,
            python,
            version,
            url,
            ",".join(smoke_modules),
            *SMOKE_TESTS,
        ],
        check=False,
        cwd=consumer,
        env=env,
        stdout=sys.stderr,
    )
    if result.returncode:
        sys.exit(f"Consumer checks failed on Python {python}.")
    return json.loads((consumer / "consumer-versions.json").read_text(encoding="utf-8"))


def public_tag_target(tag: str) -> str | None:
    ref = f"refs/tags/{tag}"
    peeled_ref = f"{ref}^{{}}"
    result = subprocess.check_output(
        ["git", "ls-remote", "--tags", GITHUB_REPO, ref, peeled_ref],
        text=True,
    )
    refs = {}
    for line in result.splitlines():
        target, name = line.split("\t")
        refs[name] = target
    return refs.get(peeled_ref) or refs.get(ref)


def sync_stable_install(root: Path, expected_sha: str, *, write: bool = False) -> None:
    record = tomllib.loads((root / "stable-release.toml").read_text(encoding="utf-8"))
    version, sha = record.get("version"), record.get("commit")
    if not isinstance(version, str) or not re.fullmatch(RELEASE_VERSION, version):
        raise ValueError("stable-release.toml needs a Turnspan package version.")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("stable-release.toml needs a full lowercase commit SHA.")
    if expected_sha and sha != expected_sha:
        raise ValueError(f"The stable record pins {sha}. Expected {expected_sha}.")

    tag = f"v{version}"
    target = public_tag_target(tag)
    if target is None:
        raise ValueError(f"The stable tag {tag} is missing from the public repository.")
    if target != sha:
        raise ValueError(
            f"The public tag {tag} points to {target}. The record pins {sha}."
        )

    release = version.rsplit(".", 1)[-1]
    snippet = f"""
[Turnspan {release}]({GITHUB_REPO}/releases/tag/{quote(tag, safe="")})
is the latest stable release (`openai-chatkit {version}`). Install
the verified source commit in your app's Python environment.

```sh
python -m pip install 'openai-chatkit[agents,fastapi] @ {GITHUB_REPO}/archive/{sha}.tar.gz'
```

Omit `[agents,fastapi]` for the core server alone. Add `templates` to the
extras if your app loads `.widget` files. See the
[source docs at the release commit]({GITHUB_REPO}/tree/{sha}/docs)
for the matching Python and storage contracts.

"""
    readme_path = root / "README.md"
    readme = readme_path.read_text(encoding="utf-8")
    if readme.count(STABLE_INSTALL_START) != 1 or readme.count(STABLE_INSTALL_END) != 1:
        raise ValueError(
            "README.md needs one pair of generated stable install markers."
        )
    before, start, remaining = readme.partition(STABLE_INSTALL_START)
    current, end, after = remaining.partition(STABLE_INSTALL_END)
    if not end:
        raise ValueError("The generated stable install markers are out of order.")
    if current != snippet:
        if not write:
            raise ValueError(
                "The README stable install is stale. Run make stable-install-write."
            )
        readme_path.write_text(before + start + snippet + end + after, encoding="utf-8")
    print(f"README pins Turnspan {version} to verified public tag {tag} at {sha}.")


def package_versions(source: Path) -> tuple[str, dict[str, str]]:
    project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]
    version = project["version"]
    if project["name"] != "openai-chatkit" or not re.fullmatch(
        RELEASE_VERSION, version
    ):
        raise ValueError("The source must declare an OpenAI ChatKit Turnspan version.")
    lockfile = tomllib.loads((source / "uv.lock").read_text(encoding="utf-8"))
    locked = {package["name"]: package["version"] for package in lockfile["package"]}
    if locked.get("openai-chatkit") != version:
        raise ValueError("Update uv.lock to match the source version.")
    return version, locked


def check_supported_installs(
    source: Path,
    scratch: Path,
    url: str,
    version: str,
    locked: dict[str, str],
    *,
    browser: bool = False,
) -> str:
    resolved = [
        check_consumer(
            source, scratch, url, version, locked, python=python, browser=browser
        )
        for python in RELEASE_PYTHONS
    ]
    rows = ["| Python | OpenAI Python SDK | Agents SDK |", "| --- | --- | --- |"]
    rows.extend(
        f"| `{versions['python']}` | `{versions['openai']}` | `{versions['openai-agents']}` |"
        for versions in resolved
    )
    return "\n".join(rows)


def check_working_tree(*, browser: bool) -> None:
    if not (ROOT / INSTALLED_APP_SMOKE).is_file():
        raise ValueError(f"Working tree must include {INSTALLED_APP_SMOKE}.")
    version, locked = package_versions(ROOT)
    with tempfile.TemporaryDirectory(prefix="turnspan-candidate-") as directory:
        scratch = Path(directory)
        subprocess.run(
            [
                "uv",
                "--no-config",
                "build",
                "--default-index",
                "https://pypi.org/simple",
                "--out-dir",
                directory,
            ],
            cwd=ROOT,
            check=True,
            stdout=sys.stderr,
        )
        wheels = list(scratch.glob("*.whl"))
        if len(wheels) != 1:
            raise ValueError("Expected one wheel from the working tree build.")
        consumer_versions = check_supported_installs(
            ROOT, scratch, wheels[0].as_uri(), version, locked, browser=browser
        )
    print(
        f"Working tree wheel passed consumer checks for `openai-chatkit {version}`.\n"
    )
    print(consumer_versions)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sha", help="Verify an exact commit SHA for release")
    mode.add_argument(
        "--working-tree", action="store_true", help="Verify a fresh local wheel"
    )
    mode.add_argument(
        "--stable-install",
        action="store_true",
        help="Verify the stable release record and generated README install snippet",
    )
    mode.add_argument(
        "--write-stable-install",
        action="store_true",
        help="Generate the README install snippet from the verified stable release record",
    )
    parser.add_argument("--github-archive", action="store_true")
    parser.add_argument(
        "--browser", action="store_true", help="Run Chromium against the local wheel"
    )
    parser.add_argument("--ci-url", help="Successful CI run verified by the workflow")
    parser.add_argument(
        "--expected-sha", default="", help="Expected published SHA for the README pins"
    )
    args = parser.parse_args()
    if not args.sha and (args.ci_url or args.github_archive):
        parser.error("--ci-url and --github-archive require --sha")
    if args.browser and not args.working_tree:
        parser.error("--browser requires --working-tree")
    if args.expected_sha and (
        not (args.stable_install or args.write_stable_install)
        or not re.fullmatch(r"[0-9a-f]{40}", args.expected_sha)
    ):
        parser.error(
            "--expected-sha requires a full lowercase commit SHA and a stable install mode"
        )
    if args.stable_install or args.write_stable_install:
        try:
            sync_stable_install(
                ROOT, args.expected_sha, write=args.write_stable_install
            )
        except ValueError as error:
            parser.error(str(error))
        return
    if args.working_tree:
        try:
            check_working_tree(browser=args.browser)
        except ValueError as error:
            parser.error(str(error))
        return
    if not re.fullmatch(r"[0-9a-f]{40}", args.sha):
        parser.error("--sha must be a full lowercase commit SHA")
    if args.ci_url and not re.fullmatch(
        rf"{re.escape(GITHUB_REPO)}/actions/runs/[0-9]+", args.ci_url
    ):
        parser.error("--ci-url must name a Turnspan Actions run")
    sha = args.sha
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", f"{sha}^{{commit}}"], cwd=ROOT, text=True
    ).strip()
    if commit != sha:
        parser.error("--sha must identify a commit rather than an annotated tag")

    public_archive = f"{GITHUB_REPO}/archive/{sha}.tar.gz"
    with tempfile.TemporaryDirectory(prefix="turnspan-release-") as directory:
        scratch = Path(directory)
        archive = scratch / "turnspan.tar.gz"
        subprocess.run(
            [
                "git",
                "archive",
                "--format=tar.gz",
                "--prefix=turnspan/",
                f"--output={archive}",
                sha,
            ],
            cwd=ROOT,
            check=True,
        )
        with tarfile.open(archive) as source_files:
            source_files.extractall(scratch, filter="data")
        source = scratch / "turnspan"
        try:
            version, locked = package_versions(source)
        except ValueError as error:
            parser.error(str(error))
        section = release_section(source, version, sha)
        tag = f"v{version}"
        if args.github_archive and (target := public_tag_target(tag)) and target != sha:
            parser.error(
                f"Release tag {tag} already points to {target}. Bump the version."
            )
        source_url = public_archive if args.github_archive else archive.as_uri()
        consumer_versions = check_supported_installs(
            source, scratch, source_url, version, locked
        )

    exact_docs = f"{GITHUB_REPO}/tree/{sha}/docs"
    verification = (
        f"[Passing CI run]({args.ci_url})"
        if args.ci_url
        else "GitHub CI is checked by the release workflow."
    )
    notes = f"""Package `openai-chatkit {version}` · Tag `{tag}`

Source commit [`{sha}`]({GITHUB_REPO}/commit/{sha}).

{section}

## Install

```sh
python -m pip install 'openai-chatkit[agents,fastapi] @ {public_archive}'
```

[Documentation for this commit]({exact_docs}) · [Pin and verify the installed build]({GITHUB_REPO}/blob/{sha}/docs/guides/pin-the-fork.md)

## Verification

- {verification}
- Locked versions in the SDK repository were OpenAI Python `{locked["openai"]}` and Agents SDK `{locked["openai-agents"]}`.

Each isolated source install exercised the quickstart, FastAPI, attachment capabilities,
mocked model HTTP, and saved tool approvals.

{consumer_versions}
"""
    print(notes)


if __name__ == "__main__":
    main()
