"""Check Turnspan candidate installs, exact releases, and bundles."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.check_suites import CONSUMER_TESTS
from scripts.release_api import snapshot
from scripts.release_bundle import check_bundle, public_tag_target
from scripts.release_core import (
    APP_EXTRAS,
    CI_RUN_PATTERN,
    COMMIT_PATTERN,
    GITHUB_REPO,
    MANIFEST_NAME,
    NOTES_NAME,
    RELEASE_PYTHONS,
    Migration,
    install_command,
    package_name,
    package_versions,
    previous,
    release_asset,
    release_section,
    sha256,
    wheel_name,
)

CONSUMER_CHECK = """
import json
import platform
import subprocess
import sys
import tomllib
from importlib.metadata import distribution, version
from pathlib import Path
from urllib.parse import unquote

import pytest
from packaging.markers import Marker
from packaging.requirements import Requirement

expected_python, expected_version, expected_url, project_file, extras, migrations, smoke_modules, *tests = sys.argv[1:]
python = platform.python_version()
if not python.startswith(f"{expected_python}."):
    raise SystemExit(f"Expected Python {expected_python}, found {python}")
package = distribution("turnspan")
from importlib.metadata import PackageNotFoundError
try:
    distribution("openai-chatkit")
except PackageNotFoundError:
    pass
else:
    raise SystemExit("Use a clean environment without the old Turnspan wheel.")
direct_url = json.loads(package.read_text("direct_url.json") or "{}")
installed_url = direct_url.get("url") or ""
same_source = installed_url == expected_url
if expected_url.startswith("file://") and installed_url.startswith("file://"):
    same_source = unquote(installed_url) == unquote(expected_url)
if package.version != expected_version or not same_source:
    raise SystemExit(
        f"Unexpected Turnspan install: {package.version} from {direct_url.get('url')}"
    )
requirements = list(map(Requirement, package.requires or ()))
with open(project_file, "rb") as manifest:
    project = tomllib.load(manifest)["project"]
declared = set(map(Requirement, project["dependencies"]))
groups = project["optional-dependencies"]
if set(package.metadata.get_all("Provides-Extra", [])) != set(groups) or set(groups) != set(extras.split(",")):
    raise SystemExit("Check all declared extras against the installed wheel.")
for group, group_requirements in groups.items():
    for spec in group_requirements:
        requirement = Requirement(spec)
        marker = f"({requirement.marker}) and " if requirement.marker else ""
        requirement.marker = Marker(f"{marker}extra == '{group}'")
        declared.add(requirement)
if set(requirements) != declared:
    raise SystemExit(f"Wheel requirement mismatch: {set(requirements) ^ declared}")
agents = distribution("openai-agents")
agents_version = agents.version
agents_requirement, = [req for req in requirements if req.name == "openai-agents"]
agents_url = agents_requirement.url
if agents_url:
    origin = agents.origin
    vcs = getattr(origin, "vcs_info", None)
    if not vcs or vcs.vcs != "git" or f"git+{origin.url}@{vcs.commit_id}" != agents_url:
        raise SystemExit(f"Installed Agents SDK does not match the wheel pin {agents_url}")
    agents_version += f" @ {vcs.commit_id}"
elif agents.origin is not None or agents_version not in agents_requirement.specifier:
    raise SystemExit(f"Expected an index install of {agents_requirement}, got {agents_version} from {agents.origin}")
print(f"Verified Agents SDK {agents_version}", flush=True)
for writer, module, database in json.loads(migrations):
    subprocess.run([sys.executable, "-m", module, "read", database, writer], check=True)
    print(f"{module} from {writer} passed on Python {python}", flush=True)
for module in filter(None, smoke_modules.split(",")):
    subprocess.run([sys.executable, "-m", module], check=True)
Path("consumer-versions.json").write_text(json.dumps({
    "python": python,
    "openai": version("openai"),
    "openai-agents": agents_version,
}), encoding="utf-8")
raise SystemExit(pytest.main([
    "-q", "-p", "no:cacheprovider", "--import-mode=importlib",
    "-p", "pytest_asyncio.plugin", "-o", "asyncio_mode=auto",
    "-o", "asyncio_default_fixture_loop_scope=function", *tests
]))
"""


def check_consumer(
    source: Path,
    scratch: Path,
    wheel: Path,
    version: str,
    locked: dict[str, str],
    *,
    python: str,
    browser: bool,
    writer: Path,
    migration: Migration,
) -> dict[str, str]:
    url = wheel.as_uri()
    consumer = scratch / f"consumer-{python}"
    consumer.mkdir()
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(source / "tests", consumer / "tests", ignore=ignore)
    shutil.copytree(source / "docs/examples", consumer / "docs/examples", ignore=ignore)
    smoke_modules = ["docs.examples.installed_app_smoke"]
    # Verify every optional integration without adding them all to the public install.
    extras = APP_EXTRAS + ",opentelemetry,templates"
    env = {
        name: os.environ[name]
        for name in ("HOME", "PATH", "TMPDIR", "UV_CACHE_DIR", "UV_PYTHON_PREFERENCE")
        if name in os.environ
    }
    env.update(
        OPENAI_API_KEY="turnspan-release-test-unusable",
        OPENAI_BASE_URL="http://127.0.0.1:9",
        OPENAI_AGENTS_DISABLE_TRACING="1",
        # Restart tests import the installed SDK in fresh processes. Reuse
        # bytecode only inside this interpreter's disposable consumer check.
        PYTHONPYCACHEPREFIX=str(consumer / "bytecode"),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    dependencies = [
        f"turnspan[{extras}] @ {url}",
        f"uvicorn=={locked['uvicorn']}",
        f"pytest=={locked['pytest']}",
        f"pytest-asyncio=={locked['pytest-asyncio']}",
    ]
    if browser:
        smoke_modules.extend(["tests.browser_quickstart", "tests.browser_native"])
        dependencies.append(f"playwright=={locked['playwright']}")
        if browsers_path := os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
            env["PLAYWRIGHT_BROWSERS_PATH"] = browsers_path
    print(f"Checking consumer install on Python {python}", file=sys.stderr, flush=True)
    run_uv = [
        "uv",
        "--no-config",
        "run",
        "--no-project",
        "--isolated",
        "--python",
        python,
        "--default-index",
        "https://pypi.org/simple",
    ]
    readers = []
    pins = migration.dependencies[python]
    requirements = [
        f"{package_name(migration.version)}[sqlite] @ {writer.as_uri()}",
        *pins.requirements,
    ]
    for module in (
        "tests.migrate_sqlite",
        "tests.migrate_approvals",
        "tests.migrate_callbacks",
    ):
        database = str(consumer / f"{module}.db")
        subprocess.run(
            [
                *run_uv,
                *[option for package in requirements for option in ("--with", package)],
                "python",
                "-m",
                module,
                "write",
                database,
                migration.version,
                "--distribution",
                package_name(migration.version),
                "--sdk",
                pins.openai,
                pins.agents,
                *(["--agents-url", pins.agents_url] if pins.agents_url else []),
            ],
            check=True,
            cwd=consumer,
            env=env,
            stdout=sys.stderr,
        )
        readers.append((migration.version, module, database))
    result = subprocess.run(
        [
            *run_uv,
            *[option for package in dependencies for option in ("--with", package)],
            "python",
            "-c",
            CONSUMER_CHECK,
            python,
            version,
            url,
            str(source / "pyproject.toml"),
            extras,
            json.dumps(readers),
            ",".join(smoke_modules),
            *CONSUMER_TESTS,
        ],
        check=False,
        cwd=consumer,
        env=env,
        stdout=sys.stderr,
    )
    if result.returncode:
        sys.exit(f"Consumer checks failed on Python {python}.")
    return json.loads((consumer / "consumer-versions.json").read_text(encoding="utf-8"))


REBUILD_EPOCH = 946684800  # 2000-01-01 UTC


def _build_once(
    source: Path, build_dir: Path, version: str, *, rebuild: bool = False
) -> Path:
    # The release comes from the sdist. Independently build straight from source
    # with different ZIP inputs so two builds in the same second still test drift.
    env = os.environ.copy()
    if rebuild:
        env.update(
            TZ="Pacific/Honolulu",
            PYTHONHASHSEED="1",
            SOURCE_DATE_EPOCH=str(REBUILD_EPOCH),
        )
    subprocess.run(
        [
            "uv",
            "--no-config",
            "build",
            *(["--wheel"] if rebuild else []),
            "--default-index",
            "https://pypi.org/simple",
            "--out-dir",
            str(build_dir),
        ],
        cwd=source,
        env=env,
        umask=0o077 if rebuild and os.name == "posix" else -1,
        check=True,
        stdout=sys.stderr,
    )
    wheels = list(build_dir.glob("*.whl"))
    if len(wheels) != 1 or wheels[0].name != wheel_name(version):
        raise ValueError(f"Expected one wheel named {wheel_name(version)}.")
    return wheels[0]


def _check_wheel_files(source: Path, wheel: Path, version: str) -> set[str]:
    expected = {
        path.relative_to(source).as_posix()
        for path in (source / "turnspan").rglob("*.py")
    } | {"turnspan/py.typed"}
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate file in wheel.")
        shipped = {
            entry.filename
            for entry in archive.infolist()
            if not entry.is_dir()
            and not entry.filename.startswith(f"turnspan-{version}.dist-info/")
        }
        if shipped != expected:
            raise ValueError(f"Wheel source mismatch: {sorted(shipped ^ expected)}")
        for name in expected:
            if archive.read(name) != (source / name).read_bytes():
                raise ValueError(f"Wheel contents differ from source: {name}")
        for name in ("LICENSE", "NOTICE"):
            path = f"turnspan-{version}.dist-info/licenses/{name}"
            if path not in names or archive.read(path) != (source / name).read_bytes():
                raise ValueError(f"Missing or incorrect wheel {name}.")
    return expected


def build_wheel(source: Path, build_dir: Path, version: str) -> Path:
    wheel = _build_once(source, build_dir, version)
    expected = _check_wheel_files(source, wheel, version)
    with tempfile.TemporaryDirectory(prefix="turnspan-rebuild-") as directory:
        scratch = Path(directory)
        checkout = scratch / "source"
        for name in expected | {"pyproject.toml", "README.md", "LICENSE", "NOTICE"}:
            target = checkout / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, target)
            os.utime(target, (REBUILD_EPOCH, REBUILD_EPOCH))
        rebuilt = _build_once(checkout, scratch / "dist", version, rebuild=True)
        first, second = sha256(wheel), sha256(rebuilt)
        if first != second:
            raise ValueError(
                f"Wheel is not reproducible. SHA-256 from sdist {first}, from source {second}."
            )
        print(
            f"Reproduced {wheel.name} from source and sdist (SHA-256 {first}).",
            file=sys.stderr,
        )
    return wheel


def check_wheel_imports(source: Path, wheel: Path) -> None:
    # A child uv command uses its own interpreter discovery even when the
    # verifier was launched with an explicit Python version.
    env = os.environ | {"UV_PYTHON": os.environ.get("UV_PYTHON", RELEASE_PYTHONS[0])}
    subprocess.run(
        ["bash", str(source / "scripts/check-wheel.sh"), str(wheel)],
        cwd=source,
        env=env,
        check=True,
        stdout=sys.stderr,
    )


def migration_wheel(scratch: Path, migration: Migration) -> Path:
    """Verify the published writer before installing it in either environment."""
    # Until the version bump, the candidate can have the writer's filename.
    writers = scratch / "writers"
    writers.mkdir(exist_ok=True)
    wheel = writers / wheel_name(migration.version)
    url = release_asset(migration.version, wheel.name)
    with urlopen(url, timeout=30) as response, wheel.open("xb") as output:
        shutil.copyfileobj(response, output)
    if sha256(wheel) != migration.digest:
        raise ValueError(
            f"{migration.version} migration wheel failed SHA-256 verification."
        )
    return wheel


def check_supported_installs(
    source: Path,
    scratch: Path,
    wheel: Path,
    version: str,
    locked: dict[str, str],
    *,
    browser: bool,
) -> list[dict[str, str]]:
    migration = previous(source)
    writer = migration_wheel(scratch, migration)
    return [
        check_consumer(
            source,
            scratch,
            wheel,
            version,
            locked,
            python=python,
            browser=browser,
            writer=writer,
            migration=migration,
        )
        for python in RELEASE_PYTHONS
    ]


def format_consumer_versions(resolved: list[dict[str, str]]) -> str:
    rows = ["| Python | OpenAI Python SDK | Agents SDK |", "| --- | --- | --- |"]
    rows.extend(
        f"| `{versions['python']}` | `{versions['openai']}` | `{versions['openai-agents']}` |"
        for versions in resolved
    )
    return "\n".join(rows)


def check_working_tree(*, browser: bool, imports_only: bool) -> None:
    version, locked = package_versions(ROOT)
    with tempfile.TemporaryDirectory(prefix="turnspan-candidate-") as directory:
        scratch = Path(directory)
        wheel = build_wheel(ROOT, scratch, version)
        check_wheel_imports(ROOT, wheel)
        if imports_only:
            print(f"Working tree wheel passed import checks for `{wheel.name}`.")
            return
        consumer_versions = check_supported_installs(
            ROOT, scratch, wheel, version, locked, browser=browser
        )
    print(
        f"Working tree wheel passed consumer checks for `{package_name(version)} {version}`.\n"
    )
    print(format_consumer_versions(consumer_versions))


def check_release(
    sha: str, *, ci_url: str | None, output_dir: Path | None, browser: bool
) -> None:
    if not re.fullmatch(COMMIT_PATTERN, sha):
        raise ValueError("--sha must be a full lowercase commit SHA.")
    if ci_url and not re.fullmatch(CI_RUN_PATTERN, ci_url):
        raise ValueError("--ci-url must name a Turnspan Actions run.")
    commit = subprocess.check_output(
        ["git", "rev-parse", "--verify", f"{sha}^{{commit}}"], cwd=ROOT, text=True
    ).strip()
    if commit != sha:
        raise ValueError("--sha must identify a commit.")
    if output_dir is not None and output_dir.exists():
        raise ValueError("Use a new directory for the verified release bundle.")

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
        version, locked = package_versions(source)
        section = release_section(source, version, sha)
        tag = f"v{version}"
        if (target := public_tag_target(tag)) and target != sha:
            raise ValueError(f"Release tag {tag} points to {target}. Bump the version.")

        wheel = build_wheel(source, scratch / "dist", version)
        if snapshot(wheel) != snapshot(source):
            raise ValueError(
                "Built wheel and checkout expose different public declarations."
            )
        digest = sha256(wheel)
        check_wheel_imports(source, wheel)
        consumers = check_supported_installs(
            source, scratch, wheel, version, locked, browser=browser
        )
        if sha256(wheel) != digest:
            raise ValueError("The wheel changed while it was being verified.")
        if " @ " in locked["openai-agents"] and any(
            row["openai-agents"] != locked["openai-agents"] for row in consumers
        ):
            raise ValueError("Installed Agents SDK revision differs from uv.lock.")
        notes = release_notes(
            sha,
            version,
            wheel.name,
            digest,
            section,
            locked,
            ci_url=ci_url,
            consumers=consumers,
            browser=browser,
            extras=APP_EXTRAS,
        )
        if output_dir is not None:
            output_dir.mkdir(parents=True)
            published_wheel = Path(shutil.copyfile(wheel, output_dir / wheel.name))
            if sha256(published_wheel) != digest:
                raise ValueError("The copied wheel does not match the verified wheel.")
            (output_dir / NOTES_NAME).write_text(notes, encoding="utf-8")
            manifest = {
                "schema_version": 2,
                "distribution": "turnspan",
                "notes_sha256": sha256(output_dir / NOTES_NAME),
                "version": version,
                "commit": sha,
                "tag": tag,
                "ci_url": ci_url,
                "wheel": {"filename": wheel.name, "sha256": digest},
                "consumers": consumers,
                "extras": APP_EXTRAS,
                "browser": browser,
            }
            (output_dir / MANIFEST_NAME).write_text(
                json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
            )
            check_bundle(output_dir, sha, hosted=bool(ci_url))
        print(notes)


def release_notes(
    sha: str,
    version: str,
    filename: str,
    digest: str,
    section: str,
    locked: dict[str, str],
    *,
    ci_url: str | None,
    consumers: list[dict[str, str]],
    browser: bool,
    extras: str,
) -> str:
    tag = f"v{version}"
    docs = f"{GITHUB_REPO}/tree/{sha}/docs"
    verification = (
        f"[Passing CI run]({ci_url})"
        if ci_url
        else "Local verification of the source commit."
    )
    browser_note = (
        "\nChromium exercised the ChatKit web component against the installed "
        "wheel, including widget actions, stopping a reply, reopening a thread "
        "and sending a follow-up.\n"
        if browser
        else ""
    )
    return f"""Package `{package_name(version)} {version}` · Tag `{tag}`

Source commit [`{sha}`]({GITHUB_REPO}/commit/{sha}).

{section}

## Install

```sh
{install_command(version, digest)}
```

[Source archive]({GITHUB_REPO}/archive/{sha}.tar.gz) · [Documentation for this commit]({docs})

## Verification

- {verification}
- Verified wheel SHA-256 `{digest}`. Builds from the source distribution and the checkout matched byte for byte.
- The Turnspan lockfile selects OpenAI Python `{locked["openai"]}` and Agents SDK `{locked["openai-agents"]}`.

Both Python environments installed the same wheel and tested FastAPI routes,
attachments and saved tool approvals. The tests simulated model responses.
{browser_note}
{format_consumer_versions(consumers)}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sha", help="Verify an exact commit SHA for release")
    mode.add_argument(
        "--working-tree", action="store_true", help="Verify a fresh local wheel"
    )
    mode.add_argument("--bundle", type=Path, help="Check a downloaded release bundle")
    parser.add_argument(
        "--browser", action="store_true", help="Run Chromium against the wheel"
    )
    parser.add_argument(
        "--imports-only", action="store_true", help="Verify wheel extras"
    )
    parser.add_argument("--ci-url", help="Successful CI run verified by the workflow")
    parser.add_argument(
        "--output-dir", type=Path, help="Save the wheel, notes, and manifest"
    )
    parser.add_argument(
        "--expected-sha", default="", help="Expected full lowercase commit SHA"
    )
    args = parser.parse_args()
    if not args.sha and (args.ci_url or args.output_dir):
        parser.error("--ci-url and --output-dir require --sha")
    if args.browser and not (args.sha or args.working_tree):
        parser.error("--browser requires --sha or --working-tree")
    if args.imports_only and (not args.working_tree or args.browser):
        parser.error("--imports-only requires --working-tree and excludes --browser")
    if args.expected_sha and (
        not args.bundle or not re.fullmatch(COMMIT_PATTERN, args.expected_sha)
    ):
        parser.error("--expected-sha requires a full lowercase commit SHA and --bundle")

    try:
        if args.bundle:
            check_bundle(args.bundle, args.expected_sha)
        elif args.working_tree:
            check_working_tree(browser=args.browser, imports_only=args.imports_only)
        else:
            check_release(
                args.sha,
                ci_url=args.ci_url,
                output_dir=args.output_dir,
                browser=args.browser,
            )
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
