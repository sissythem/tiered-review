from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import TypeAdapter

from tiered_review.adapters.github.http import (
    API_VERSION,
    github_client,
    pages,
    upstream_errors,
)
from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    UpstreamError,
    UpstreamTimeoutError,
)

TOKEN = "ghp_secret-token-value"
API = "https://api.github.test"
PATH = "/repos/octo/widgets/issues"

_numbers = TypeAdapter(list[int]).validate_json


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with github_client(TOKEN, api_url=API, timeout=4.0) as built:
        yield built


def test_the_client_authenticates_and_pins_the_api_version(client: httpx.AsyncClient):
    assert client.base_url == httpx.URL(API)
    assert client.timeout == httpx.Timeout(4.0)
    assert client.headers["Authorization"] == f"Bearer {TOKEN}"
    assert client.headers["Accept"] == "application/vnd.github+json"
    assert client.headers["X-GitHub-Api-Version"] == API_VERSION
    assert client.headers["User-Agent"] == "tiered-review"


async def test_pages_follow_the_next_link_and_ask_for_full_pages_once(client: httpx.AsyncClient):
    next_link = {"Link": f'<{API}{PATH}?per_page=100&page=2>; rel="next"'}
    served = [httpx.Response(200, json=[1, 2], headers=next_link), httpx.Response(200, json=[3])]
    sent: list[httpx.Request] = []

    async def send(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return served.pop(0)

    collected = [page async for page in pages(client, PATH, _numbers, send)]

    assert collected == [[1, 2], [3]]
    assert [dict(request.url.params) for request in sent] == [
        {"per_page": "100"},
        {"per_page": "100", "page": "2"},
    ]


async def test_a_page_that_fails_names_its_path(client: httpx.AsyncClient):
    async def send(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json", request=request)

    with pytest.raises(MalformedResponseError, match=f"unexpected response from {PATH}"):
        [page async for page in pages(client, PATH, _numbers, send)]


def _status(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", f"{API}{PATH}")
    response = httpx.Response(code, request=request)
    return httpx.HTTPStatusError("failed", request=request, response=response)


@pytest.mark.parametrize(
    ("raised", "error", "message"),
    [
        (httpx.ReadTimeout("slow"), UpstreamTimeoutError, f"timed out on {PATH}"),
        (_status(403), UpstreamError, f"HTTP 403 on {PATH}"),
        (httpx.ConnectError("refused"), UpstreamError, f"ConnectError on {PATH}"),
    ],
)
def test_http_failures_become_github_upstream_errors_naming_only_the_path(
    raised: Exception, error: type[UpstreamError], message: str
):
    with pytest.raises(error) as caught, upstream_errors(PATH):
        raise raised

    assert caught.value.dependency is Dependency.GITHUB
    assert message in str(caught.value)
    assert caught.value.__cause__ is raised


def test_an_unparsable_body_is_a_malformed_response():
    expected = rf"unexpected response from {PATH} \(1 errors\)"
    with pytest.raises(MalformedResponseError, match=expected), upstream_errors(PATH):
        _numbers('["one"]')
