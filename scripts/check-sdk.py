"""Check candidate SDKs or the minimum runtime dependencies in isolation."""

import os
import platform
import sys
import tomllib
from importlib.metadata import version
from pathlib import Path

SDK_TESTS = [
    "tests/test_agent_approvals.py",
    "tests/test_agent_failure_attribution.py",
    "tests/test_agent_input.py",
    "tests/test_agent_output.py",
    "tests/test_agent_stream_lifecycle.py",
    "tests/test_agents.py",
    "tests/test_model_handoffs.py",
    "tests/test_native_completion.py",
    "tests/test_native_history.py",
    "tests/test_openai_sdk_stream.py",
    "tests/test_quickstart.py",
    "tests/test_reviewed_delivery.py",
    "tests/test_recovery_policy.py",
    "tests/test_retry_admission.py",
]


def run_tests(pins: list[str], *, full: bool) -> None:
    # These dependencies are available inside the candidate environment.
    import pytest
    from packaging.version import Version

    print(f"Python {platform.python_version()}", flush=True)
    for pin in pins:
        name, expected = pin.split("==")
        actual = version(name)
        print(f"{name} {actual}", flush=True)
        if Version(actual) != Version(expected):
            sys.exit(f"Expected {name} {expected}, found {actual}")
    tests = ["tests"] if full else SDK_TESTS.copy()
    if not full and Path("tests/test_packaged_approval.py").is_file():
        tests.append("tests/test_packaged_approval.py")
    sys.exit(pytest.main(["-W", "error::DeprecationWarning", *tests]))


def sdk_pins(openai: str, agents: str) -> list[str]:
    if not (openai or agents):
        sys.exit("Pass OPENAI_VERSION or AGENTS_VERSION to make sdk-check.")
    with Path("uv.lock").open("rb") as lock:
        packages = tomllib.load(lock)["package"]
    locked = {package["name"]: package["version"] for package in packages}
    return [
        f"openai=={openai or locked['openai']}",
        f"openai-agents=={agents or locked['openai-agents']}",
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


def declared_minimums() -> list[str]:
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet
    from packaging.utils import canonicalize_name
    from packaging.version import Version

    with Path("pyproject.toml").open("rb") as manifest:
        project = tomllib.load(manifest)["project"]
    # Several extras can require the same package, e.g. FastAPI and SQLite use AnyIO.
    constraints: dict[str, SpecifierSet] = {}
    for group in [project["dependencies"], *project["optional-dependencies"].values()]:
        for dependency in group:
            requirement = Requirement(dependency)
            if requirement.marker is not None and not requirement.marker.evaluate():
                continue
            name = canonicalize_name(requirement.name)
            constraints[name] = (
                constraints.get(name, SpecifierSet()) & requirement.specifier
            )

    minimums: list[str] = []
    for name, specifier in constraints.items():
        minimum = max(
            (
                Version(bound.version)
                for bound in specifier
                if bound.operator in {">=", "==", "~="} and "*" not in bound.version
            ),
            default=None,
        )
        if minimum is None or minimum not in specifier:
            sys.exit(
                f"Declare a supported inclusive minimum for {name} in the runtime dependencies."
            )
        minimums.append(f"{name}=={minimum}")
    return minimums


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["--minimum"]:
            prepare_environment(declared_minimums(), full=True)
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
