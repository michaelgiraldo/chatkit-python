"""Exercise SDK cursor pagination with synthetic catalog responses."""

import httpx2
import pytest
from openai import BadRequestError

from docs.examples.check_models import check_models
from tests.helpers.provider import mock_client


def _page(name, *, more, shutdown=None):
    return httpx2.Response(
        200,
        json={
            "object": "list",
            "has_more": more,
            "last_id": name,
            "data": [
                {
                    "object": "model",
                    "id": name,
                    "created": 1,
                    "owned_by": "example",
                    "shutdown_date": shutdown,
                }
            ],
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
        assert await check_models(client, ids) is (not missing)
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
            await check_models(client, ["new", "old"])
    assert capsys.readouterr().out == ""
