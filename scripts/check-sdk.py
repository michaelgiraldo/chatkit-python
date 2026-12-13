"""Check candidate SDK versions in an isolated environment."""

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
    "tests/test_openai_sdk_stream.py",
    "tests/test_quickstart.py",
    "tests/test_reviewed_delivery.py",
    "tests/test_recovery_policy.py",
    "tests/test_retry_admission.py",
]


def run_tests(openai: str, agents: str, *, full: bool) -> None:
    # These dependencies are available inside the candidate environment.
    import pytest
    from packaging.version import Version

    print(f"Python {platform.python_version()}", flush=True)
    for name, expected in (("openai", openai), ("openai-agents", agents)):
        actual = version(name)
        print(f"{name} {actual}", flush=True)
        if Version(actual) != Version(expected):
            sys.exit(f"Expected {name} {expected}, found {actual}")
    tests = ["tests"] if full else SDK_TESTS.copy()
    if not full and Path("tests/test_packaged_approval.py").is_file():
        tests.append("tests/test_packaged_approval.py")
    sys.exit(pytest.main(tests))


def prepare_environment(openai: str, agents: str, *, full: bool) -> None:
    if not (openai or agents):
        sys.exit("Pass OPENAI_VERSION or AGENTS_VERSION to make sdk-check.")
    with Path("uv.lock").open("rb") as lock:
        packages = tomllib.load(lock)["package"]
    locked = {package["name"]: package["version"] for package in packages}
    openai = openai or locked["openai"]
    agents = agents or locked["openai-agents"]

    # Request both SDKs together so uv checks their mutual version requirements.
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
        "--with",
        f"openai=={openai}",
        "--with",
        f"openai-agents=={agents}",
        "python",
        __file__,
        "--run-tests",
        openai,
        agents,
    ]
    if full:
        command.append("--full")
    os.environ["OPENAI_AGENTS_DISABLE_TRACING"] = "1"
    os.execvp("uv", command)


def declared_minimums() -> tuple[str, str]:
    from packaging.requirements import Requirement
    from packaging.version import Version

    with Path("pyproject.toml").open("rb") as manifest:
        dependencies = tomllib.load(manifest)["project"]["dependencies"]
    requirements = [Requirement(dependency) for dependency in dependencies]
    minimums: list[str] = []
    for name in ("openai", "openai-agents"):
        candidates = [
            requirement.specifier
            for requirement in requirements
            if requirement.name == name
            and (requirement.marker is None or requirement.marker.evaluate())
        ]
        if len(candidates) != 1:
            sys.exit(
                f"Expected one applicable {name} requirement in the runtime dependencies."
            )
        specifier = candidates[0]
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
        minimums.append(str(minimum))
    return minimums[0], minimums[1]


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["--minimum"]:
            prepare_environment(*declared_minimums(), full=True)
        case ["--run-tests", openai, agents]:
            run_tests(openai, agents, full=False)
        case ["--run-tests", openai, agents, "--full"]:
            run_tests(openai, agents, full=True)
        case [openai, agents]:
            prepare_environment(openai, agents, full=False)
        case [openai, agents, "--full"]:
            prepare_environment(openai, agents, full=True)
        case _:
            sys.exit("Use make sdk-check with OPENAI_VERSION or AGENTS_VERSION.")
