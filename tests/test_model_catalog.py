"""Exercise SDK federation and pagination with synthetic HTTP responses."""

import json
import os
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


@pytest.fixture
def actions_catalog(monkeypatch, tmp_path):
    """Use the SDK's actual token exchange, with both HTTP transports offline."""
    for name in list(os.environ):
        if name.startswith("OPENAI_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("OPENAI_IDENTITY_PROVIDER_ID", "test-provider")
    monkeypatch.setenv("OPENAI_SERVICE_ACCOUNT_ID", "test-account")
    monkeypatch.setenv("OPENAI_OIDC_AUDIENCE", "https://example.test/a?b=1&c=2")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "synthetic-runner")
    monkeypatch.setenv(
        "ACTIONS_ID_TOKEN_REQUEST_URL",
        "https://run.actions.githubusercontent.com/token?api-version=2.0",
    )
    args = ["check_models", "--github-actions", "--require-active-through"]
    monkeypatch.setattr(sys, "argv", [*args, "2028-02-29", "target"])
    requests: list[httpx2.Request] = []
    responses = [
        httpx2.Response(200, json={"value": "synthetic-subject"}),
        httpx2.Response(
            200, json={"access_token": "synthetic-access", "expires_in": 3600}
        ),
        _page("other", more=True),
    ]

    def respond(self, request):
        requests.append(request)
        if not responses:
            pytest.fail("Unexpected extra HTTP request")
        return responses.pop(0)

    async def respond_async(self, request):
        return respond(self, request)

    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", respond)
    monkeypatch.setattr(
        httpx2.AsyncHTTPTransport, "handle_async_request", respond_async
    )
    return requests, responses


@pytest.mark.parametrize(("shutdown", "status"), [(None, 0), ("2028-02-29", 3)])
async def test_actions_exchanges_once_across_pages(
    actions_catalog, shutdown, status, capsys, tmp_path
):
    requests, responses = actions_catalog
    responses.append(_page("target", more=False, shutdown=shutdown))
    assert await catalog.main() == status
    assert json.loads((tmp_path / "output").read_text().removeprefix("catalog=")) == {
        "target": shutdown or "ok"
    }
    issuer, exchange, first, second = requests
    assert issuer.method == "GET"
    assert issuer.url.host == "run.actions.githubusercontent.com"
    assert issuer.url.params["api-version"] == "2.0"
    assert issuer.url.params["audience"] == "https://example.test/a?b=1&c=2"
    assert issuer.headers["Authorization"] == "Bearer synthetic-runner"
    assert exchange.method == "POST"
    assert str(exchange.url) == "https://auth.openai.com/oauth/token"
    assert "Authorization" not in exchange.headers
    body = json.loads(exchange.content)
    assert body["subject_token"] == "synthetic-subject"
    assert body["subject_token_type"] == "urn:ietf:params:oauth:token-type:jwt"
    assert body["identity_provider_id"] == "test-provider"
    assert body["service_account_id"] == "test-account"
    for page in (first, second):
        assert page.method == "GET" and page.url.host == "api.openai.com"
        assert page.url.path == "/v1/models"
        assert page.headers["Authorization"] == "Bearer synthetic-access"
    assert second.url.params["after"] == "other"
    output = capsys.readouterr()
    assert output.out.startswith("target  listed") and not output.err
    assert "synthetic-" not in output.out


@pytest.mark.parametrize(
    "layout", ["adjacent", "after-last-id", "across-pages", "later-page"]
)
@pytest.mark.parametrize(
    ("first", "repeat"),
    [
        ({"shutdown_date": "2028-02-29"}, {"shutdown_date": None}),
        ({"shutdown_date": None}, {"shutdown_date": "2028-02-29"}),
        ({"shutdown_date": "2028-03-01"}, {"shutdown_date": "2028-02-29"}),
        ({}, {"shutdown_date": None}),
        ({"shutdown_date": None}, {}),
        ({}, {"shutdown_date": "2028-02-29"}),
    ],
)
async def test_conflicting_shutdown_records_never_export_a_result(
    actions_catalog, monkeypatch, tmp_path, capsys, layout, first, repeat
):
    _, responses = actions_catalog
    monkeypatch.setattr(sys, "argv", [*sys.argv, "second"])
    target = _model("target", **first)
    duplicate = _model("target", **repeat)
    second = _model("second", shutdown_date=None)
    if layout in {"across-pages", "later-page"}:
        before = [target] if layout == "across-pages" else [target, second]
        responses.append(
            httpx2.Response(
                200,
                json={
                    "object": "list",
                    "data": before,
                    "has_more": True,
                    "last_id": before[-1]["id"],
                },
            )
        )
        data = [duplicate, second] if layout == "across-pages" else [duplicate]
    elif layout == "after-last-id":
        data = [target, second, duplicate]
    else:
        data = [target, duplicate, second]
    responses.append(
        httpx2.Response(200, json={"object": "list", "data": data, "has_more": False})
    )

    with pytest.raises(SystemExit) as error:
        await catalog.main()
    assert error.value.code == 2
    assert not (tmp_path / "output").exists()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Conflicting shutdown information. Retry the check.\n"


@pytest.mark.parametrize(("shutdown", "status"), [(None, 0), ("2028-02-29", 3)])
async def test_matching_shutdown_records_report_once(
    actions_catalog, tmp_path, capsys, shutdown, status
):
    _, responses = actions_catalog
    data = [_model("target", shutdown_date=shutdown, created=i) for i in (1, 2)]
    responses.append(
        httpx2.Response(200, json={"object": "list", "data": data, "has_more": False})
    )
    assert await catalog.main() == status
    assert capsys.readouterr().out.count("target  listed") == 1
    assert json.loads((tmp_path / "output").read_text().removeprefix("catalog=")) == {
        "target": shutdown or "ok"
    }


async def test_actions_incomplete_tail_cannot_close_a_picker_issue(
    actions_catalog, tmp_path, capsys
):
    _, responses = actions_catalog
    responses.extend([
        _page("target", more=True),
        httpx2.Response(200, json={"object": "list", "data": []}),
    ])
    with pytest.raises(SystemExit) as error:
        await catalog.main()
    assert error.value.code == 2
    assert not (tmp_path / "output").exists()
    assert not capsys.readouterr().out


async def test_actions_renews_identity_after_an_expired_page_token(
    actions_catalog, capsys
):
    requests, responses = actions_catalog
    responses.extend([
        httpx2.Response(401, json={"error": {"message": "synthetic-expired"}}),
        httpx2.Response(200, json={"value": "synthetic-fresh-subject"}),
        httpx2.Response(
            200, json={"access_token": "synthetic-fresh-access", "expires_in": 3600}
        ),
        _page("target", more=False),
    ])
    assert await catalog.main() == 0
    first, _, _, failed, renewed, exchange, retried = requests
    assert renewed.url == first.url
    assert json.loads(exchange.content)["subject_token"] == "synthetic-fresh-subject"
    assert failed.url == retried.url and failed.url.params["after"] == "other"
    assert retried.headers["Authorization"] == "Bearer synthetic-fresh-access"
    output = capsys.readouterr()
    assert output.out == "target  listed\n" and not output.err


@pytest.mark.parametrize(
    ("step", "status"),
    [(0, 403), (1, 401), (2, 403), (0, 302), (0, 200), (1, 200), (2, 200)],
    ids=["issuer", "exchange", "catalog", "redirect", "no-jwt", "no-token", "no-data"],
)
async def test_actions_stops_without_exposing_provider_errors(
    actions_catalog, step, status, capsys, tmp_path
):
    requests, responses = actions_catalog
    responses[step] = httpx2.Response(
        status,
        headers={"Location": "https://synthetic-redirect.example.test"},
        json={"error": {"message": "synthetic-private-detail"}},
    )
    with pytest.raises(SystemExit) as error:
        await catalog.main()
    assert error.value.code == 2 and len(requests) == step + 1
    assert not (tmp_path / "output").exists()
    output = capsys.readouterr()
    assert not output.out and output.err and "synthetic-" not in output.err


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("OPENAI_API_KEY", "synthetic-key"),
        ("OPENAI_ADMIN_KEY", "synthetic-admin"),
        ("OPENAI_BASE_URL", "https://synthetic-api.example.test"),
        ("OPENAI_CUSTOM_HEADERS", "Authorization: Bearer synthetic-token"),
        ("GITHUB_ACTIONS", "false"),
        (
            "ACTIONS_ID_TOKEN_REQUEST_URL",
            "https://run.actions.githubusercontent.com.example.test",
        ),
        ("ACTIONS_ID_TOKEN_REQUEST_URL", "http://run.actions.githubusercontent.com"),
        (
            "ACTIONS_ID_TOKEN_REQUEST_URL",
            "https://user@run.actions.githubusercontent.com/token",
        ),
        (
            "ACTIONS_ID_TOKEN_REQUEST_URL",
            "https://run.actions.githubusercontent.com:8443/token",
        ),
        ("ACTIONS_ID_TOKEN_REQUEST_TOKEN", ""),
    ],
)
async def test_actions_rejects_unsafe_settings_before_http(
    actions_catalog, monkeypatch, key, value, capsys
):
    requests, _ = actions_catalog
    monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit) as error:
        await catalog.main()
    assert error.value.code == 2 and not requests
    assert "synthetic-" not in capsys.readouterr().err


@pytest.mark.parametrize(
    ("shutdown", "result"),
    [(None, "ok"), ("2028-03-01", "ok"), ("2028-02-29", "2028-02-29")],
)
async def test_actions_only_exports_confirmed_picker_results(
    actions_catalog, shutdown, result, tmp_path, monkeypatch
):
    _, responses = actions_catalog
    monkeypatch.setattr(sys, "argv", [*sys.argv, "missing", "target"])
    responses.append(_page("target", more=False, shutdown=shutdown))
    assert await catalog.main() == 3
    output = (tmp_path / "output").read_text()
    assert output.startswith("catalog=") and len(output.splitlines()) == 1
    assert json.loads(output.removeprefix("catalog=")) == {
        "target": result,
        "missing": "missing",
    }


@pytest.mark.parametrize("size", [1, 100])
async def test_actions_requires_a_complete_listing_before_reporting_absence(
    actions_catalog, tmp_path, size, capsys
):
    _, responses = actions_catalog
    responses[-1] = httpx2.Response(
        200,
        json={
            "object": "list",
            "data": [_model(f"unrelated-{i}", shutdown_date=None) for i in range(size)],
        },
    )
    with pytest.raises(SystemExit) as error:
        await catalog.main()
    assert error.value.code == 2
    assert not (tmp_path / "output").exists()
    assert not capsys.readouterr().out


async def test_actions_never_exports_partial_findings_on_an_unknown_date(
    actions_catalog, tmp_path, monkeypatch
):
    _, responses = actions_catalog
    monkeypatch.setattr(sys, "argv", [*sys.argv, "invalid"])
    responses.append(
        httpx2.Response(
            200,
            json={
                "object": "list",
                "data": [_model("invalid")],
                "has_more": False,
            },
        )
    )
    with pytest.raises(SystemExit) as error:
        await catalog.main()
    assert error.value.code == 2
    assert not (tmp_path / "output").exists()
