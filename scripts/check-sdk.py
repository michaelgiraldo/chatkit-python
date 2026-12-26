"""Check candidate SDKs or the minimum runtime dependencies in isolation."""

import os
import platform
import re
import sys
import tomllib
from importlib.metadata import distribution
from pathlib import Path

SDK_TESTS = [
    "tests/test_action_handoffs.py",
    "tests/test_agent_approvals.py",
    "tests/test_agent_failure_attribution.py",
    "tests/test_agent_run_policy.py",
    "tests/test_agent_input.py",
    "tests/test_agent_output.py",
    "tests/test_agent_stream_lifecycle.py",
    "tests/test_agents.py",
    "tests/test_approval_handoffs.py",
    "tests/test_approval_recovery.py",
    "tests/test_approval_tools.py",
    "tests/test_callback_history.py",
    "tests/test_effect_recovery.py",
    "tests/test_execution.py",
    "tests/test_execution_ownership.py",
    "tests/test_operation_keys.py",
    "tests/test_failure_stages.py",
    "tests/test_guarded_approvals.py",
    "tests/test_model_handoffs.py",
    "tests/test_native_completion.py",
    "tests/test_native_history.py",
    "tests/test_openai_sdk_stream.py",
    "tests/test_packaged_approval.py",
    "tests/test_provider_replay.py",
    "tests/test_provider_streams.py",
    "tests/test_quickstart.py",
    "tests/test_replay_diagnostics.py",
    "tests/test_reviewed_delivery.py",
    "tests/test_recovery_policy.py",
    "tests/test_retry_admission.py",
    "tests/test_retry_publication.py",
]


def git_pins(packages: list[dict]) -> dict[str, str]:
    """Keep Git sources distinct from index releases with the same version."""
    pins = {}
    for package in packages:
        if url := package.get("source", {}).get("git"):
            name = package["name"]
            match = re.fullmatch(r"(https://[^?#]+)\?rev=([0-9a-f]{40})#\2", url)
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


def sdk_pins(openai: str, agents: str) -> list[str]:
    if not (openai or agents):
        sys.exit("Pass OPENAI_VERSION or AGENTS_VERSION to make sdk-check.")
    with Path("uv.lock").open("rb") as lock:
        packages = tomllib.load(lock)["package"]
    locked = {p["name"]: f"{p['name']}=={p['version']}" for p in packages}
    locked.update(git_pins(packages))
    return [
        f"openai=={openai}" if openai else locked["openai"],
        f"openai-agents=={agents}" if agents else locked["openai-agents"],
    ]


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
        case [openai, agents]:
            prepare_environment(sdk_pins(openai, agents), full=False)
        case [openai, agents, "--full"]:
            prepare_environment(sdk_pins(openai, agents), full=True)
        case _:
            sys.exit("Use make sdk-check with OPENAI_VERSION or AGENTS_VERSION.")
