"""Check candidate SDKs or the minimum runtime dependencies in isolation."""

import os
import platform
import re
import sys
import tomllib
from importlib.metadata import distribution
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.check_suites import SDK_TESTS
from scripts.release_core import AGENTS_GIT_URL, COMMIT_PATTERN


def git_pins(packages: list[dict]) -> dict[str, str]:
    """Keep Git sources distinct from index releases with the same version."""
    pins = {}
    for package in packages:
        if url := package.get("source", {}).get("git"):
            name = package["name"]
            match = re.fullmatch(rf"(https://[^?#]+)\?rev=({COMMIT_PATTERN})#\2", url)
            if not match or name in pins:
                sys.exit(f"Expected one immutable Git revision for {name} in uv.lock.")
            pins[name] = f"{name} @ git+{match[1]}@{match[2]}"
    return pins


def verify_pin(pin: str) -> None:
    from packaging.requirements import Requirement

    requirement = Requirement(pin)
    package = distribution(requirement.name)
    origin = package.origin
    vcs = getattr(origin, "vcs_info", None)
    url = None
    if origin is not None and vcs is not None and vcs.vcs == "git":
        url = f"git+{origin.url}@{vcs.commit_id}"
    if requirement.url != url or package.version not in requirement.specifier:
        sys.exit(f"Expected {pin}, found {package.version} from {url or 'index'}")
    print(f"{requirement.name} {package.version} {url or ''}".rstrip(), flush=True)


def run_tests(pins: list[str], *, full: bool) -> None:
    import pytest

    print(f"Python {platform.python_version()}", flush=True)
    for pin in pins:
        verify_pin(pin)
    tests = ["tests"] if full else SDK_TESTS
    sys.exit(pytest.main(["-W", "error::DeprecationWarning", *tests]))


def sdk_pins(openai: str, agents: str, revision: str = "") -> list[str]:
    if not (openai or agents or revision):
        sys.exit(
            "Pass OPENAI_VERSION, AGENTS_VERSION or AGENTS_REVISION to make sdk-check."
        )
    if agents and revision:
        sys.exit("Choose either AGENTS_VERSION or AGENTS_REVISION.")
    if revision and not re.fullmatch(COMMIT_PATTERN, revision):
        sys.exit("AGENTS_REVISION must be a full lowercase 40-character commit SHA.")
    with Path("uv.lock").open("rb") as lock:
        packages = tomllib.load(lock)["package"]
    locked = {p["name"]: f"{p['name']}=={p['version']}" for p in packages}
    locked.update(git_pins(packages))
    if openai:
        locked["openai"] = f"openai=={openai}"
    if agents:
        locked["openai-agents"] = f"openai-agents=={agents}"
    if revision:
        locked["openai-agents"] = f"openai-agents @ {AGENTS_GIT_URL}@{revision}"
    return [locked["openai"], locked["openai-agents"]]


def prepare_environment(pins: list[str], *, full: bool) -> None:
    # Resolve the pins together and verify the versions pytest actually imports.
    command = [
        "uv",
        "--no-config",
        "run",
        "--locked",
        "--isolated",
        "--default-index",
        "https://pypi.org/simple",
        "--all-extras",
        "--group",
        "dev",
    ]
    for pin in pins:
        command.extend(["--with", pin])
    command.extend(["python", __file__, "--run-full" if full else "--run-tests", *pins])
    os.environ["OPENAI_AGENTS_DISABLE_TRACING"] = "1"
    os.execvp("uv", command)


def checked_minimums() -> list[str]:
    """Check every direct declaration and return only the runtime pins for pytest."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    from packaging.version import Version

    with Path("pyproject.toml").open("rb") as manifest:
        config = tomllib.load(manifest)
    with Path("uv.lock").open("rb") as lock:
        packages = tomllib.load(lock)["package"]
    sources = git_pins(packages)
    locked: dict[str, set[Version]] = {}
    for package in packages:
        if "version" in package:
            name = canonicalize_name(package["name"])
            locked.setdefault(name, set()).add(Version(package["version"]))

    errors: list[str] = []

    def check(section: str, dependencies: list[str | dict[str, str]]) -> dict[str, str]:
        pins: dict[str, str] = {}
        for dependency in dependencies:
            # Each included group is checked under its own name.
            if isinstance(dependency, dict):
                if "include-group" not in dependency:
                    errors.append(f"{section}: unexpected entry {dependency}")
                continue
            requirement = Requirement(dependency)
            if requirement.marker is not None and not requirement.marker.evaluate():
                continue
            name = canonicalize_name(requirement.name)
            versions = locked.get(name, set())
            if len(versions) != 1:
                errors.append(
                    f"{section}: expected one locked version for {name}, found {len(versions)}"
                )
                continue
            if requirement.url or name in sources:
                pin = f"{name} @ {requirement.url}"
                if pin != sources.get(name):
                    errors.append(
                        f"{section}: Git source for {name} must match uv.lock"
                    )
                pins[name] = pin
                continue
            (version,) = versions
            if version not in requirement.specifier or not any(
                bound.operator in {">=", "==", "~="}
                and "*" not in bound.version
                and Version(bound.version) == version
                for bound in requirement.specifier
            ):
                errors.append(
                    f"{section}: {dependency} must declare {version} as its minimum"
                )
            pins[name] = f"{name}=={version}"
        return pins

    project = config["project"]
    runtime = check("project.dependencies", project["dependencies"])
    for extra, requirements in project.get("optional-dependencies", {}).items():
        runtime.update(check(f"project.optional-dependencies.{extra}", requirements))
    for group, requirements in config.get("dependency-groups", {}).items():
        check(f"dependency-groups.{group}", requirements)
    if errors:
        sys.exit("Align pyproject.toml with uv.lock:\n" + "\n".join(errors))
    return list(runtime.values())


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["--check-floors"]:
            checked_minimums()
            print("Direct dependency minimums match uv.lock.")
        case ["--minimum"]:
            prepare_environment(checked_minimums(), full=True)
        case ["--run-tests", *pins]:
            run_tests(pins, full=False)
        case ["--run-full", *pins]:
            run_tests(pins, full=True)
        case ["--candidate", openai, agents, revision]:
            prepare_environment(sdk_pins(openai, agents, revision), full=False)
        case ["--candidate", openai, agents, revision, "--full"]:
            prepare_environment(sdk_pins(openai, agents, revision), full=True)
        case _:
            sys.exit("Use make sdk-check to test candidate SDKs.")
