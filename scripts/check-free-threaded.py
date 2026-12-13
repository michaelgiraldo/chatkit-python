"""Run the opt-in free-threaded compatibility check with the default GIL policy."""

import importlib
import platform
import sys
import sysconfig


def require_disabled_gil(stage: str) -> None:
    if sys._is_gil_enabled():
        raise SystemExit(f"The GIL is enabled {stage}.")
    print(f"GIL disabled {stage}.", flush=True)


def pytest_sessionstart() -> None:
    # Let pytest register its assertion rewriting hooks before loading AnyIO.
    require_disabled_gil("before importing Turnspan")
    for module in (
        "turnspan.server",
        "turnspan.fastapi",
        "turnspan.agents",
        "turnspan.observability",
        "turnspan.sqlite",
        "turnspan.templates",
    ):
        importlib.import_module(module)
        require_disabled_gil(f"after importing {module}")


def main() -> None:
    if sys.version_info[:2] not in {(3, 14), (3, 15)} or not sysconfig.get_config_var(
        "Py_GIL_DISABLED"
    ):
        raise SystemExit("Run this canary on free-threaded CPython 3.14 or 3.15.")
    if sys.flags.gil is not None:
        raise SystemExit("Run this canary without setting PYTHON_GIL or -X gil.")

    print(f"Free-threaded CPython {platform.python_version()}", flush=True)
    require_disabled_gil("before importing pytest")
    import pytest

    result = pytest.main(["-W", "error", "tests"], plugins=[sys.modules[__name__]])
    require_disabled_gil("after running tests")
    raise SystemExit(result)


if __name__ == "__main__":
    main()
