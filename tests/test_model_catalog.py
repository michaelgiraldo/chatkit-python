"""Exercise SDK cursor pagination with synthetic catalog responses."""

import sys

import httpx2
import pytest
from openai import BadRequestError

from docs.examples import check_models as catalog
from tests.helpers.provider import mock_client


def _model(name, **fields):
    return {
        "object": "model",
        "id": name,
        "created": 1,
        "owned_by": "example",
        **fields,
    }


def _page(name, *, more, shutdown=None):
    return httpx2.Response(
        200,
        json={
            "object": "list",
            "has_more": more,
            "last_id": name,
            "data": [_model(name, shutdown_date=shutdown)],
        },
    )


@pytest.mark.parametrize("missing", [False, True])
async def test_check_only_requested_models_across_pages(missing, capsys):
    cursors = []

    def respond(request: httpx2.Request):
        assert request.url.path == "/v1/models"
        assert request.url.params["order"] == "desc"
        assert request.url.params["limit"] == "100"
        cursors.append(request.url.params.get("after"))
        match cursors[-1]:
            case None:
                return _page("other", more=True)
            case "other":
                return _page("old", more=True, shutdown="2030-01-01")
            case "old":
                return _page("new", more=not missing)
            case _:
                pytest.fail("Fetched another page after finding every requested model")

    async with mock_client(respond) as client:
        ids = ["new", "old", "new"] + (["absent"] if missing else [])
        assert await catalog.check_models(client, ids) is (not missing)
    assert cursors == [None, "other", "old"]
    assert capsys.readouterr().out.splitlines() == [
        "new  listed",
        "old  listed, scheduled shutdown 2030-01-01",
    ] + (["absent  not listed"] if missing else [])


async def test_interrupted_listing_does_not_report_models_as_missing(capsys):
    def respond(request: httpx2.Request):
        if "after" in request.url.params:
            return httpx2.Response(400, json={"error": {"message": "cursor expired"}})
        return _page("old", more=True)

    async with mock_client(respond) as client:
        with pytest.raises(BadRequestError):
            await catalog.check_models(client, ["new", "old"])
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "pages",
    [
        [{"data": [_model("a")]}],
        [{"last_id": 7, "data": [_model("a")]}],
        [{"has_more": None, "last_id": "a", "data": [_model("a")]}],
        [{}],
        [{"data": [{}]}],
        [{"last_id": None, "data": [_model("a")]}],
        [{"last_id": " ", "data": [_model("a")]}],
        [{"last_id": "a", "data": []}],
        [{"last_id": key, "data": [_model(key)]} for key in "aa"],
        [{"last_id": key, "data": [_model(key)]} for key in "aba"],
    ],
    ids=[
        "missing-cursor",
        "numeric-cursor",
        "null-flag",
        "missing-page",
        "missing-id",
        "null-cursor",
        "blank-cursor",
        "empty",
        "repeat",
        "cycle",
    ],
)
async def test_incomplete_catalog_never_reports_missing_ids(pages, capsys):
    remaining = iter(pages)

    def respond(request):
        page = next(remaining, None)
        if page is None:
            pytest.fail("Requested another page after a broken cursor")
        return httpx2.Response(200, json={"object": "list", "has_more": True, **page})

    async with mock_client(respond) as client:
        with pytest.raises(catalog.CatalogError):
            await catalog.check_models(client, ["a", "missing"])
    assert capsys.readouterr().out == ""


async def test_lost_pagination_on_continuation_is_inconclusive(capsys):
    def respond(request):
        if "after" not in request.url.params:
            return _page("old", more=True)
        return httpx2.Response(200, json={"object": "list", "data": [_model("new")]})

    async with mock_client(respond) as client:
        with pytest.raises(RuntimeError):
            await catalog.check_models(client, ["old", "missing"])
    assert capsys.readouterr().out == ""


async def test_listing_without_pagination_or_dates_is_still_usable(capsys):
    def respond(request):
        return httpx2.Response(200, json={"object": "list", "data": [_model("a")]})

    async with mock_client(respond) as client:
        assert await catalog.check_models(client, ["a"])
    assert capsys.readouterr().out.splitlines() == ["a  listed"]


@pytest.mark.parametrize(
    ("shutdown", "expected"),
    [(None, 0), ("2028-02-28", 1), ("2028-02-29", 1), ("2028-03-01", 0)],
)
async def test_active_through_is_inclusive_across_pages(
    shutdown, expected, monkeypatch, capsys
):
    def respond(request):
        if "after" not in request.url.params:
            return _page("base", more=True)
        assert request.url.params["after"] == "base"
        return _page("next", more=False, shutdown=shutdown)

    monkeypatch.setattr(catalog, "AsyncOpenAI", lambda: mock_client(respond))
    monkeypatch.setattr(
        sys,
        "argv",
        ["check_models", "--require-active-through", "2028-02-29", "next", "base"],
    )
    assert await catalog.main() == expected
    next_model, base = capsys.readouterr().out.splitlines()
    assert ("fails active-through check" in next_model) is bool(expected)
    assert base == "base  listed"


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"shutdown_date": ""},
        {"shutdown_date": "2027-02-29"},
        {"shutdown_date": "20280229"},
        {"shutdown_date": 42},
    ],
)
async def test_unknown_or_invalid_shutdown_is_inconclusive(fields, monkeypatch, capsys):
    def respond(request):
        data = [_model("listed", shutdown_date=None), _model("unknown", **fields)]
        return httpx2.Response(
            200, json={"object": "list", "data": data, "has_more": False}
        )

    monkeypatch.setattr(catalog, "AsyncOpenAI", lambda: mock_client(respond))
    monkeypatch.setattr(
        sys,
        "argv",
        ["check_models", "--require-active-through", "2028-02-29", "listed", "unknown"],
    )
    with pytest.raises(SystemExit) as error:
        await catalog.main()
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "unknown" in captured.err and "shutdown" in captured.err


@pytest.mark.parametrize("value", ["2027-02-29", "20280229", "2028-W03-1", "today"])
async def test_invalid_rollout_date_fails_before_listing(value, monkeypatch, capsys):
    monkeypatch.setattr(
        catalog, "AsyncOpenAI", lambda: pytest.fail("Attempted API call")
    )
    monkeypatch.setattr(
        sys, "argv", ["check_models", "--require-active-through", value, "model"]
    )
    with pytest.raises(SystemExit) as error:
        await catalog.main()
    assert error.value.code == 2
    assert "YYYY-MM-DD" in capsys.readouterr().err
