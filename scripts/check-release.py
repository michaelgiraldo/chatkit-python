"""Check Turnspan candidate installs, exact releases, and stable install links."""

import argparse
import hashlib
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
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import urlopen
from zipfile import ZipFile

GITHUB_REPO = "https://github.com/michaelgiraldo/chatkit-python"
CI_RUN_PATTERN = rf"{re.escape(GITHUB_REPO)}/actions/runs/[0-9]+"
ROOT = Path(__file__).resolve().parents[1]
RELEASE_PYTHONS = ("3.14", "3.15")
RELEASE_VERSION = r"[0-9]+\.[0-9]+\.[0-9]+\+turnspan\.[1-9][0-9]*"
COMMIT_PATTERN = r"[0-9a-f]{40}"
SHA256_PATTERN = r"[0-9a-f]{64}"
MANIFEST_NAME = "turnspan-release.json"
NOTES_NAME = "turnspan-release-notes.md"
INSTALLED_APP_SMOKE = Path("docs/examples/installed_app_smoke.py")
SMOKE_TESTS = (
    "tests/test_quickstart.py",
    "tests/test_fastapi.py",
    "tests/test_attachment_capabilities.py",
    "tests/test_server_media.py",
    "tests/test_openai_sdk_stream.py",
    "tests/test_agent_approvals.py",
    "tests/test_reviewed_delivery.py",
)
PACKAGED_APPROVAL_TEST = "tests/test_packaged_approval.py"


@dataclass(frozen=True)
class Migration:
    """A published writer and a test that reads its data with the candidate."""

    version: str
    digest: str
    module: str
    dependencies: tuple[str, ...] = ()


# Keep historical writers independent of the moving stable install link.
SQLITE_V2 = Migration(
    "1.6.6+turnspan.15",
    "c4741853012ba5a231b785cd84004300b5ed3eab26d0bc7354660eb6cff340e5",
    "tests.migrate_sqlite",
)
GUARDED_APPROVALS = Migration(
    "1.6.6+turnspan.16",
    "8d8771da10a319b37a0f6062e21007fcea2cf9261e9f7d2c0bc92c7df1eaeda4",
    "tests.migrate_approvals",
    # Reproduce the saved state from before the SDK's parallel input fix.
    ("openai==3.68.0", "openai-agents==0.27.0"),
)
GIT_SDK_APPROVALS = Migration(
    "1.6.6+turnspan.17",
    "1a564f17214c268867ae74ab7aa99b72088bf3b7cc0ec38d0f3785503b4cb0dc",
    "tests.migrate_approvals",
    # The verified wheel itself pins the historical Agents SDK commit.
    ("openai==3.72.0",),
)
PYPI_SDK_APPROVALS = Migration(
    "1.6.6+turnspan.18",
    "36fabbafb00d42f206de5d8173478a79b4cc652256b0e8315230b443d4ad5be8",
    "tests.migrate_approvals",
    # Both consumers in the Turnspan 18 release manifest used this pair.
    ("openai==3.74.1", "openai-agents==0.28.0"),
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
from packaging.requirements import Requirement

expected_python, expected_version, expected_url, project_file, extras, migrations, smoke_modules, *tests = sys.argv[1:]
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
requirements = list(map(Requirement, package.requires or ()))
with open(project_file, "rb") as manifest:
    declared = tomllib.load(manifest)["project"]["dependencies"]
for dependency in map(Requirement, declared):
    if dependency not in requirements:
        raise SystemExit(f"Wheel does not declare the project requirement: {dependency}")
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
if "opentelemetry" in extras.split(","):
    # Other packages can pull in the tracing API. Verify the wheel's own
    # contract instead of inferring optionality from an import succeeding.
    telemetry = [
        requirement for requirement in requirements
        if requirement.name == "opentelemetry-api"
    ]
    if (
        "opentelemetry" not in package.metadata.get_all("Provides-Extra", [])
        or len(telemetry) != 1
        or telemetry[0].marker is None
        or telemetry[0].marker.evaluate({"extra": ""})
        or not telemetry[0].marker.evaluate({"extra": "opentelemetry"})
    ):
        raise SystemExit("The wheel must expose opentelemetry-api as an optional extra.")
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


def release_section(source: Path, version: str, sha: str) -> str:
    changelog = (source / "docs/release.md").read_text(encoding="utf-8")
    number = version.rsplit(".", 1)[1]
    heading = rf"^## Turnspan {number} \(`{re.escape(version)}`\)\n"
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
    wheel: Path,
    version: str,
    locked: dict[str, str],
    *,
    python: str,
    browser: bool,
    migrations: dict[Migration, Path],
) -> dict[str, str]:
    url = wheel.as_uri()
    consumer = scratch / f"consumer-{python}"
    consumer.mkdir()
    ignore = shutil.ignore_patterns("__pycache__")
    shutil.copytree(source / "tests", consumer / "tests", ignore=ignore)
    shutil.copytree(source / "docs/examples", consumer / "docs/examples", ignore=ignore)
    smoke_modules = []
    if (consumer / INSTALLED_APP_SMOKE).is_file():
        smoke_modules.append(".".join(INSTALLED_APP_SMOKE.with_suffix("").parts))
    tests = SMOKE_TESTS
    extras = app_extras(source)
    if (source / "turnspan/sqlite.py").is_file() or (
        source / "chatkit/sqlite.py"
    ).is_file():
        if not (source / PACKAGED_APPROVAL_TEST).is_file():
            raise ValueError(
                "Packaged SQLite needs the installed restart/approval test."
            )
        tests = (*tests, PACKAGED_APPROVAL_TEST)
    if (source / "turnspan").is_dir():
        tests = (
            *tests,
            "tests/test_agent_input.py",
            "tests/test_native_history.py",
            "tests/test_callback_history.py",
            "tests/test_provider_replay.py",
            "tests/test_provider_streams.py",
            "tests/test_replay_diagnostics.py",
            "tests/test_guarded_approvals.py",
            "tests/test_approval_recovery.py",
            "tests/test_approval_tools.py",
            "tests/test_approval_handoffs.py",
            "tests/test_model_handoffs.py",
            "tests/test_agents.py",
            "tests/test_agent_stream_lifecycle.py",
            "tests/test_http_disconnect.py",
            "tests/test_turns.py",
            "tests/test_thread_status.py",
            "tests/test_native_completion.py",
            "tests/test_widget_revisions.py",
            "tests/test_server_actions.py",
        )
        if int(version.rsplit(".", 1)[1]) >= 16:
            # Exercise tracing without adding it to the public install command.
            extras += ",opentelemetry"
            tests = (
                *tests,
                "tests/test_turn_order.py",
                "tests/test_retry_admission.py",
                "tests/test_store.py",
                "tests/test_approval_store.py",
                "tests/test_error_contract.py",
                "tests/test_storage_error_boundaries.py",
                "tests/test_reporting_isolation.py",
                "tests/test_request_context.py",
                "tests/test_failure_stages.py",
                "tests/test_recovery_policy.py",
                "tests/test_admission_diagnostics.py",
                "tests/test_agent_failure_attribution.py",
                "tests/test_agent_run_policy.py",
                "tests/test_diagnostic_contract.py",
                "tests/test_observability.py",
            )
    env = {
        name: os.environ[name]
        for name in ("HOME", "PATH", "TMPDIR", "UV_CACHE_DIR", "UV_PYTHON_PREFERENCE")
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
        f"openai-chatkit[{extras}] @ {url}",
        f"uvicorn=={locked['uvicorn']}",
        f"httpx2=={locked['httpx2']}",
        f"pytest=={locked['pytest']}",
        f"pytest-asyncio=={locked['pytest-asyncio']}",
    ]
    if browser:
        smoke_modules.append("tests.browser_quickstart")
        if (source / "turnspan").is_dir():
            smoke_modules.append("tests.browser_native")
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
    for migration, writer in migrations.items():
        database = str(consumer / f"{migration.version}-{migration.module}.db")
        requirements = [
            f"openai-chatkit[sqlite] @ {writer.as_uri()}",
            *migration.dependencies,
        ]
        subprocess.run(
            [
                *run_uv,
                *[option for package in requirements for option in ("--with", package)],
                "python",
                "-m",
                migration.module,
                "write",
                database,
                migration.version,
            ],
            check=True,
            cwd=consumer,
            env=env,
            stdout=sys.stderr,
        )
        readers.append((migration.version, migration.module, database))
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
            *tests,
        ],
        check=False,
        cwd=consumer,
        env=env,
        stdout=sys.stderr,
    )
    if result.returncode:
        sys.exit(f"Consumer checks failed on Python {python}.")
    return json.loads((consumer / "consumer-versions.json").read_text(encoding="utf-8"))


def wheel_name(version: str) -> str:
    return f"openai_chatkit-{version}-py3-none-any.whl"


def app_extras(source: Path) -> str:
    if (source / "turnspan/sqlite.py").is_file() or (
        source / "chatkit/sqlite.py"
    ).is_file():
        return (
            "fastapi,sqlite"
            if (source / "turnspan").is_dir()
            else "agents,fastapi,sqlite"
        )
    return "agents,fastapi"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build_wheel(source: Path, build_dir: Path, version: str) -> Path:
    # Build from the sdist so a previous checkout’s build/lib cannot leak into the wheel.
    subprocess.run(
        [
            "uv",
            "--no-config",
            "build",
            "--default-index",
            "https://pypi.org/simple",
            "--out-dir",
            str(build_dir),
        ],
        cwd=source,
        check=True,
        stdout=sys.stderr,
    )
    wheels = list(build_dir.glob("*.whl"))
    if len(wheels) != 1 or wheels[0].name != wheel_name(version):
        raise ValueError(f"Expected one wheel named {wheel_name(version)}.")
    if (source / "turnspan").is_dir():
        with ZipFile(wheels[0]) as wheel:
            shipped = {name for name in wheel.namelist() if ".dist-info/" not in name}
        expected = {
            path.relative_to(source).as_posix()
            for path in (source / "turnspan").rglob("*")
            if path.suffix == ".py" or path.name == "py.typed"
        }
        if shipped != expected:
            raise ValueError(f"Wheel source mismatch: {sorted(shipped ^ expected)}")
    return wheels[0]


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


def release_asset(version: str, filename: str) -> str:
    tag = quote(f"v{version}", safe="")
    return f"{GITHUB_REPO}/releases/download/{tag}/{quote(filename, safe='')}"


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


def manifest_record(manifest: object) -> dict[str, str]:
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("The bundle does not contain a supported release manifest.")
    version, commit, wheel = (
        manifest.get("version"),
        manifest.get("commit"),
        manifest.get("wheel"),
    )
    if not isinstance(version, str) or not re.fullmatch(RELEASE_VERSION, version):
        raise ValueError("The manifest needs a Turnspan version.")
    if not isinstance(commit, str) or not re.fullmatch(COMMIT_PATTERN, commit):
        raise ValueError("The manifest needs a full lowercase commit SHA.")
    if manifest.get("tag") != f"v{version}" or not isinstance(wheel, dict):
        raise ValueError("The manifest needs the matching release tag and wheel.")
    filename, digest = wheel.get("filename"), wheel.get("sha256")
    if (
        not isinstance(filename, str)
        or filename != wheel_name(version)
        or not isinstance(digest, str)
        or not re.fullmatch(SHA256_PATTERN, digest)
    ):
        raise ValueError("The manifest needs the expected wheel filename and SHA-256.")
    extra_names = manifest.get("extras", "agents,fastapi,sqlite")
    if extra_names not in ("agents,fastapi", "agents,fastapi,sqlite", "fastapi,sqlite"):
        raise ValueError("Unrecognized release extras.")
    return {
        "extras": extra_names,
        "version": version,
        "commit": commit,
        "wheel": filename,
        "sha256": digest,
    }


def published_manifest(version: str) -> dict[str, str]:
    with urlopen(release_asset(version, MANIFEST_NAME), timeout=20) as response:
        manifest = json.load(response)
    record = manifest_record(manifest)
    ci_url = manifest.get("ci_url")
    if (
        record["version"] != version
        or not isinstance(ci_url, str)
        or not re.fullmatch(CI_RUN_PATTERN, ci_url)
    ):
        raise ValueError("The published manifest does not identify a verified release.")
    return record


def sync_stable_install(
    root: Path,
    expected_sha: str,
    *,
    published_version: str | None = None,
    snippet_file: Path | None = None,
) -> None:
    stable_path = root / "stable-release.toml"
    if published_version is None:
        record = tomllib.loads(stable_path.read_text(encoding="utf-8"))
    else:
        if not re.fullmatch(RELEASE_VERSION, published_version):
            raise ValueError("Pass the published Turnspan package version.")
        record = published_manifest(published_version)
    version, sha = record.get("version"), record.get("commit")
    if not isinstance(version, str) or not re.fullmatch(RELEASE_VERSION, version):
        raise ValueError("stable-release.toml needs a Turnspan package version.")
    if not isinstance(sha, str) or not re.fullmatch(COMMIT_PATTERN, sha):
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

    filename, digest = record.get("wheel"), record.get("sha256")
    if filename is None and digest is None and published_version is None:
        description = (
            "Install\nthe verified source commit in your app's Python environment."
        )
        install_url = f"{GITHUB_REPO}/archive/{sha}.tar.gz"
        extras = "agents,fastapi"
    else:
        if (
            not isinstance(filename, str)
            or filename != wheel_name(version)
            or not isinstance(digest, str)
            or not re.fullmatch(SHA256_PATTERN, digest)
        ):
            raise ValueError("The stable release needs its wheel filename and SHA-256.")
        asset_url = release_asset(version, filename)
        with urlopen(asset_url, timeout=30) as response:
            if hashlib.file_digest(response, "sha256").hexdigest() != digest:
                raise ValueError(
                    "The published wheel does not match its verified SHA-256."
                )
        description = "Install\nthe verified wheel in your app's Python environment."
        install_url = f"{asset_url}#sha256={digest}"
        extras = str(record.get("extras", "agents,fastapi,sqlite"))

    release = version.rsplit(".", 1)[-1]
    agents_note = (
        "`agents` adds the OpenAI Agents SDK for model replies and tool calls.\n"
        if "agents" in extras.split(",")
        else ""
    )
    snippet = f"""
[Turnspan {release}]({GITHUB_REPO}/releases/tag/{quote(tag, safe="")})
provides `openai-chatkit {version}`. {description}

<!-- --8<-- [start:command] -->
```sh
python -m pip install 'openai-chatkit[{extras}] @ {install_url}'
```
<!-- --8<-- [end:command] -->

The names in brackets select optional integrations.
{agents_note}`fastapi` helps your FastAPI app receive ChatKit requests and stream replies.
`sqlite` adds the option to save conversations in a local database file.
Add `templates` inside the brackets to load `.widget` designs exported from the
[ChatKit Widget Builder](https://widgets.chatkit.studio/).

"""
    if snippet_file is not None:
        snippet_file.write_text(snippet, encoding="utf-8")
    if published_version is not None:
        stable_path.write_text(
            "# Update with make stable-install-write TURNSPAN_VERSION=VERSION.\n"
            f'version = "{version}"\ncommit = "{sha}"\n'
            f'wheel = "{filename}"\nsha256 = "{digest}"\nextras = "{extras}"\n',
            encoding="utf-8",
        )
    print(f"Stable release {version} matches verified public tag {tag} at {sha}.")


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
    release = int(version.rsplit(".", 1)[1])
    migrations = {}
    if release >= 16:
        migrations[SQLITE_V2] = migration_wheel(scratch, SQLITE_V2)
    if release >= 17:
        # Each published wheel writes separate approval and callback databases.
        for writer in (GUARDED_APPROVALS, GIT_SDK_APPROVALS, PYPI_SDK_APPROVALS):
            if int(writer.version.rsplit(".", 1)[1]) > release:
                continue
            published = migration_wheel(scratch, writer)
            migrations[writer] = published
            migrations[replace(writer, module="tests.migrate_callbacks")] = published
    return [
        check_consumer(
            source,
            scratch,
            wheel,
            version,
            locked,
            python=python,
            browser=browser,
            migrations=migrations,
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
        f"Working tree wheel passed consumer checks for `openai-chatkit {version}`.\n"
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
        digest = sha256(wheel)
        check_wheel_imports(source, wheel)
        consumers = check_supported_installs(
            source, scratch, wheel, version, locked, browser=browser
        )
        if sha256(wheel) != digest:
            raise ValueError("The wheel changed while it was being verified.")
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
            extras=app_extras(source),
        )
        if output_dir is not None:
            output_dir.mkdir(parents=True)
            published_wheel = Path(shutil.copyfile(wheel, output_dir / wheel.name))
            if sha256(published_wheel) != digest:
                raise ValueError("The copied wheel does not match the verified wheel.")
            (output_dir / NOTES_NAME).write_text(notes, encoding="utf-8")
            manifest = {
                "schema_version": 1,
                "version": version,
                "commit": sha,
                "tag": tag,
                "ci_url": ci_url,
                "wheel": {"filename": wheel.name, "sha256": digest},
                "consumers": consumers,
                "extras": app_extras(source),
                "browser": browser,
            }
            (output_dir / MANIFEST_NAME).write_text(
                json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
            )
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
    wheel_url = release_asset(version, filename)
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
    return f"""Package `openai-chatkit {version}` · Tag `{tag}`

Source commit [`{sha}`]({GITHUB_REPO}/commit/{sha}).

{section}

## Install

```sh
python -m pip install 'openai-chatkit[{extras}] @ {wheel_url}#sha256={digest}'
```

[Source archive]({GITHUB_REPO}/archive/{sha}.tar.gz) · [Documentation for this commit]({docs})

## Verification

- {verification}
- Verified wheel SHA-256 `{digest}`.
- The Turnspan lockfile selects OpenAI Python `{locked["openai"]}` and Agents SDK `{locked["openai-agents"]}`.

Both Python environments installed the same wheel and tested FastAPI routes,
attachments and saved tool approvals. The tests simulated model responses.
{browser_note}
{format_consumer_versions(consumers)}
"""


def check_bundle(directory: Path, expected_sha: str) -> None:
    manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    record = manifest_record(manifest)
    version, commit = record["version"], record["commit"]
    if expected_sha and commit != expected_sha:
        raise ValueError(f"The bundle is for {commit}. Expected {expected_sha}.")
    wheel, digest = directory / record["wheel"], record["sha256"]
    if list(directory.glob("*.whl")) != [wheel]:
        raise ValueError("The bundle must contain only the advertised wheel.")
    if sha256(wheel) != digest:
        raise ValueError("The wheel does not match the manifest SHA-256.")
    notes = (directory / NOTES_NAME).read_text(encoding="utf-8")
    if any(value not in notes for value in (version, commit, digest)):
        raise ValueError("The notes and manifest describe different releases.")
    print(f"Verified bundle for Turnspan {version} at {commit}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sha", help="Verify an exact commit SHA for release")
    mode.add_argument(
        "--working-tree", action="store_true", help="Verify a fresh local wheel"
    )
    mode.add_argument("--bundle", type=Path, help="Check a downloaded release bundle")
    mode.add_argument(
        "--stable-install",
        action="store_true",
        help="Verify the stable release record, public tag, and wheel",
    )
    mode.add_argument(
        "--write-stable-install",
        action="store_true",
        help="Update the stable record from a verified published release",
    )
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
        "--install-snippet",
        type=Path,
        help="Write the verified install command to Markdown",
    )
    parser.add_argument(
        "--published-version", help="Read the new stable version from its release"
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
    if bool(args.published_version) != args.write_stable_install:
        parser.error(
            "--published-version and --write-stable-install must be used together"
        )
    if args.install_snippet and not args.stable_install:
        parser.error("--install-snippet requires --stable-install")
    if args.expected_sha and (
        not (args.bundle or args.stable_install or args.write_stable_install)
        or not re.fullmatch(COMMIT_PATTERN, args.expected_sha)
    ):
        parser.error(
            "--expected-sha requires a full lowercase commit SHA and a bundle or stable mode"
        )

    try:
        if args.stable_install or args.write_stable_install:
            sync_stable_install(
                ROOT,
                args.expected_sha,
                published_version=args.published_version,
                snippet_file=args.install_snippet,
            )
        elif args.bundle:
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
