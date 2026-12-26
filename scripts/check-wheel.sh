#!/usr/bin/env bash
# Verify public imports in clean consumers of the built wheel.
set -euo pipefail
wheel=${1:?Pass the path of the candidate wheel}
check_install() {
    local extra=$1
    shift
    uv --no-config run --no-project --isolated --default-index https://pypi.org/simple \
        --with "$wheel$extra" python -I "$@"
}
check_install '' - <<'PY'
from importlib.util import find_spec
from importlib.metadata import distribution
assert distribution("turnspan").metadata["Name"] == "turnspan"
from agents import Agent
from turnspan import Server
from turnspan.agents import AgentContext
from turnspan.observability import TurnspanJSONFormatter

assert Server and Agent and AgentContext and TurnspanJSONFormatter()
assert find_spec("chatkit") is None
PY
uv --no-config run --locked --isolated --only-dev --default-index https://pypi.org/simple \
    bash -c '
        set -euo pipefail
        pyright=$(command -v pyright)
        uv --no-config run --no-project --isolated --default-index https://pypi.org/simple \
            --with "$1" python -I tests/check_wheel_types.py "$pyright"
    ' bash "$wheel"
check_install '[fastapi,opentelemetry,sqlite,templates]' - <<'PY'
from tempfile import TemporaryDirectory
from pathlib import Path
from agents import Agent
from turnspan import Server
from turnspan.fastapi import process_request
from turnspan.observability import record_span_event
from turnspan.sqlite import SQLiteThreadStore
from turnspan.templates import WidgetTemplate

with TemporaryDirectory() as directory:
    server = Server(
        Agent(name="Example"),
        store=SQLiteThreadStore(Path(directory) / "threads.db"),
        on_diagnostic=record_span_event,
        on_request_finished=record_span_event,
    )
    assert callable(process_request) and callable(server.execute)
assert WidgetTemplate({"version":"1.0", "name":"Example", "template":'{"type":"Card","children":[]}'}).build().type == "Card"
PY
