"""Request references outlive admission but never escape to the caller."""

import asyncio
import re
from pathlib import Path

import pytest
from agents import Agent, RunConfig
from agents.testing import ScriptedModel, assistant_message

from tests._types import RequestContext
from tests.helpers.server import DEFAULT_CONTEXT, make_server
from tests.helpers.turn_server import create_thread
from tests.test_fastapi import make_client
from turnspan import fastapi
from turnspan._request import current_request, request_scope
from turnspan.diagnostics import current_request_id
from turnspan.errors import InvalidRequestError
from turnspan.events import ProgressUpdateEvent
from turnspan.fastapi import invalid_request_response, process_operation
from turnspan.protocol import encode_sse, parse_request
from turnspan.server import Server, StreamingResult
from turnspan.sqlite import SQLiteThreadStore


def test_http_references_are_server_generated_even_before_admission(monkeypatch):
    parsed = []

    def observe_parse(body):
        scope = current_request()
        assert scope is not None
        parsed.append(scope.request_id)
        return parse_request(body)

    monkeypatch.setattr(fastapi, "parse_request", observe_parse)
    with make_server() as server, make_client(server) as client:
        ids = set()
        for body, status in [
            ("{", 400),
            ("{}", 422),
            ('{"type":"threads.get_by_id","params":{"thread_id":"missing"}}', 404),
            ('{"type":"threads.list","params":{}}', 200),
            (create_thread().model_dump_json(), 200),
        ]:
            response = client.post(
                "/chatkit", content=body, headers={"X-Request-ID": "a" * 32}
            )
            assert response.status_code == status
            reference = response.headers["x-request-id"]
            assert re.fullmatch("[0-9a-f]{32}", reference)
            assert reference == parsed[-1]
            assert reference != "a" * 32
            ids.add(reference)
        assert len(ids) == 5


async def test_app_parsed_requests_are_also_correlated():
    with pytest.raises(InvalidRequestError) as error:
        parse_request(b"{")
    bad = invalid_request_response(error.value)
    with make_server() as server:
        good = await process_operation(
            server,
            parse_request(b'{"type":"threads.list","params":{}}'),
            DEFAULT_CONTEXT,
        )
    assert good.headers["x-request-id"] != bad.headers["x-request-id"]
    assert current_request() is None


async def test_server_stream_restores_scope_across_tasks(tmp_path: Path):
    seen = []

    def observer(event):
        pass

    async def prepare(thread, message, context):
        seen.append(current_request())
        return message

    async def finished(turn, outcome):
        seen.append(current_request())

    server = Server(
        Agent(name="A", model=ScriptedModel([[assistant_message("Hi")]])),
        store=SQLiteThreadStore[RequestContext](tmp_path / "test.db"),
        run_config=RunConfig(tracing_disabled=True),
        prepare_user_message=prepare,
        on_turn_finished=finished,
        on_diagnostic=observer,
    )
    stream = await server.process(create_thread(), DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)
    assert current_request() is None

    async def drain():
        async for _ in stream:
            assert current_request() is caller
        assert current_request() is caller

    with request_scope() as caller:
        await asyncio.create_task(drain())
        assert current_request() is caller
    admission, finish = seen
    assert admission is finish and admission is not None
    assert stream.request_id == admission.request_id != caller.request_id
    assert admission.observer is observer
    assert current_request() is None


async def test_streams_interleave_and_close_under_their_original_scopes():
    seen = []

    async def events():
        try:
            seen.append(current_request())
            yield ProgressUpdateEvent(text="Hello")
        finally:
            seen.append(current_request())

    with request_scope() as one:
        first = StreamingResult(events())
    with request_scope() as two:
        second = StreamingResult(events())

    await anext(first)
    await anext(second)
    await first.aclose()
    await second.aclose()
    assert seen == [one, two, one, two]
    assert current_request() is None


async def test_unstarted_stream_cleanup_restores_caller_even_on_error():
    async def cleanup():
        assert current_request() is admission
        raise TimeoutError

    async def events():
        yield ProgressUpdateEvent(text="unused")

    with request_scope() as admission:
        stream = StreamingResult(events(), on_close_before_start=cleanup)
    with request_scope() as caller:
        with pytest.raises(TimeoutError):
            await stream.aclose()
        assert current_request() is caller
    assert current_request() is None


def test_stream_encoding_uses_request_header_scope(monkeypatch):
    frames = []

    def encode(event):
        scope = current_request()
        assert scope is not None
        frames.append(scope.request_id)
        return encode_sse(event)

    monkeypatch.setattr(fastapi, "encode_sse", encode)
    with make_server() as server, make_client(server) as client:
        response = client.post("/chatkit", content=create_thread().model_dump_json())
    assert set(frames) == {response.headers["x-request-id"]}


async def test_pre_admission_failure_restores_request_context(tmp_path: Path, caplog):
    seen = []

    async def fail(*_args):
        seen.append(current_request_id())
        raise TimeoutError

    server = Server(
        Agent(name="A"),
        store=SQLiteThreadStore[RequestContext](tmp_path / "test.db"),
        prepare_user_message=fail,
    )
    for _ in range(2):
        with pytest.raises(TimeoutError):
            await server.process(create_thread(), DEFAULT_CONTEXT)
        assert current_request() is None
    first, second = seen
    assert first and second and first != second
    assert [
        vars(r)["turnspan_request_id"] for r in caplog.records if r.name == "turnspan"
    ] == seen
    assert current_request_id() is None


async def test_nested_server_cannot_report_to_the_other_apps_observer(tmp_path):
    outer_reports, inner_reports = [], []
    seen = []

    async def reject(*args):
        raise TimeoutError("synthetic inner service timeout")

    inner = Server(
        Agent(name="inner"),
        store=SQLiteThreadStore(tmp_path / "inner.db"),
        prepare_user_message=reject,
        on_diagnostic=inner_reports.append,
    )

    async def prepare(thread, item, context):
        seen.append(current_request_id())
        with pytest.raises(TimeoutError):
            await inner.process(create_thread(), context)
        assert current_request_id() == seen[0]
        return item

    outer = Server(
        Agent(name="outer", model=ScriptedModel([[assistant_message("Hi")]])),
        store=SQLiteThreadStore(tmp_path / "outer.db"),
        run_config=RunConfig(tracing_disabled=True),
        prepare_user_message=prepare,
        on_diagnostic=outer_reports.append,
    )
    stream = await outer.process(create_thread(), DEFAULT_CONTEXT)
    assert isinstance(stream, StreamingResult)
    assert [e async for e in stream]
    assert outer_reports == []
    (report,) = inner_reports
    assert report.request_id != stream.request_id
    assert current_request_id() is None
