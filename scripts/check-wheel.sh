#!/usr/bin/env bash
# Exercise the wheel already built by the release verifier.
set -euo pipefail

if [[ $# != 1 || ! -f $1 || $1 != *.whl ]]; then
    echo "Pass the wheel produced by the release verifier." >&2
    exit 1
fi
wheel=$1

check_install() {
    local extra=$1
    shift
    uv --no-config run --no-project --isolated --default-index https://pypi.org/simple \
        --with "$wheel$extra" python -I "$@"
}

check_install '' - <<'PY'
from importlib.util import find_spec

import chatkit.server
import chatkit.widgets

for dependency in ("agents", "openai", "fastapi", "uvicorn", "jinja2", "anyio", "chatkit.types"):
    assert find_spec(dependency) is None, dependency
PY
# Keep the locked type checker separate from the installed consumer wheel.
uv --no-config run --locked --isolated --only-dev --default-index https://pypi.org/simple \
    bash -c '
        set -euo pipefail
        pyright=$(command -v pyright)
        uv --no-config run --no-project --isolated --default-index https://pypi.org/simple \
            --with "$1" python -I tests/check_wheel_types.py "$pyright"
    ' bash "$wheel"
check_install '[fastapi]' - <<'PY'
from importlib.util import find_spec

from fastapi import FastAPI

from chatkit.fastapi import (
    ChatKitStreamingResponse,
    invalid_request_response,
    process_operation,
    process_request,
)

assert callable(process_request)
assert callable(process_operation)
assert callable(invalid_request_response)
assert callable(ChatKitStreamingResponse.stream_events)
FastAPI()
for dependency in ("agents", "openai", "uvicorn"):
    assert find_spec(dependency) is None, dependency
PY
check_install '[openai]' - <<'PY'
from importlib.util import find_spec

from chatkit.agent_input import ThreadItemConverter, prepare_client_tool_run

assert callable(ThreadItemConverter().to_agent_input)
assert callable(prepare_client_tool_run)
for dependency in ("agents", "fastapi", "uvicorn"):
    assert find_spec(dependency) is None, dependency
PY
check_install '[agents]' - <<'PY'
from importlib.util import find_spec

import agents
import openai

from chatkit.agent_input import ThreadItemConverter
from chatkit.agents import stream_agent_response

assert callable(stream_agent_response)
assert callable(ThreadItemConverter().to_agent_input)
assert find_spec("fastapi") is None
PY
if [[ -f chatkit/sqlite.py ]]; then
    check_install '[sqlite]' - <<'PY'
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from chatkit.sqlite import SQLiteThreadStore

with TemporaryDirectory() as directory:
    SQLiteThreadStore(Path(directory) / "threads.sqlite3")
for dependency in ("agents", "openai", "fastapi", "uvicorn", "jinja2"):
    assert find_spec(dependency) is None, dependency
PY
fi
check_install '[templates]' - <<'PY'
from importlib.util import find_spec

from chatkit.templates import WidgetTemplate

template = WidgetTemplate({
    "version": "1.0", "name": "Example",
    "template": '{"type":"Card","children":[]}',
})
assert template.build().type == "Card"
for dependency in ("agents", "fastapi"):
    assert find_spec(dependency) is None, dependency
PY
