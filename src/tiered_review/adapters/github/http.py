"""HTTP plumbing shared by the GitHub reader and writer: the client, pagination and errors."""

from collections.abc import AsyncIterator, Awaitable, Callable, Generator
from contextlib import contextmanager

import httpx
from pydantic import ValidationError

from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    UpstreamError,
    UpstreamTimeoutError,
)

API_VERSION = "2026-03-10"
API_URL = "https://api.github.com"
TIMEOUT = 15.0
PER_PAGE = 100

type Send = Callable[[httpx.Request], Awaitable[httpx.Response]]


def github_client(token: str, *, api_url: str, timeout: float) -> httpx.AsyncClient:
    """Build a client for GitHub's API. Use it as an async context manager to close it."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": API_VERSION,
        "User-Agent": "tiered-review",
    }
    return httpx.AsyncClient(base_url=api_url, headers=headers, timeout=timeout)


async def pages[T](
    client: httpx.AsyncClient, path: str, parse: Callable[[bytes], T], send: Send
) -> AsyncIterator[T]:
    """Yield each page, following the Link header's next URL, which carries the query."""
    url: str | None = path
    params: dict[str, int] | None = {"per_page": PER_PAGE}
    while url is not None:
        request = client.build_request("GET", url, params=params)
        with upstream_errors(request.url.path):
            response = await send(request)
            page = parse(response.content)
        url = response.links.get("next", {}).get("url")
        params = None
        yield page


@contextmanager
def upstream_errors(path: str) -> Generator[None]:
    """Translate HTTP and parsing failures. Messages name the path, never headers or the token."""
    try:
        yield
    except httpx.TimeoutException as error:
        raise UpstreamTimeoutError(Dependency.GITHUB, f"timed out on {path}") from error
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        raise UpstreamError(Dependency.GITHUB, f"HTTP {status} on {path}") from error
    except httpx.TransportError as error:
        name = type(error).__name__
        raise UpstreamError(Dependency.GITHUB, f"{name} on {path}") from error
    except ValidationError as error:
        count = error.error_count()
        raise MalformedResponseError(
            Dependency.GITHUB, f"unexpected response from {path} ({count} errors)"
        ) from error
