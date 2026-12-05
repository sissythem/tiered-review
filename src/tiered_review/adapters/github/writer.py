"""Writes the walkthrough comment and the gate check run to GitHub's REST API."""

from collections.abc import AsyncGenerator, AsyncIterator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from typing import Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from tiered_review.adapters.github import responses
from tiered_review.adapters.retries import with_retries
from tiered_review.core.errors import (
    Dependency,
    MalformedResponseError,
    UpstreamError,
    UpstreamTimeoutError,
)
from tiered_review.core.models import CheckConclusion, CheckReport

_API_VERSION = "2026-03-10"
_PER_PAGE = 100
# GitHub rejects a check run whose output summary is longer than this many characters.
SUMMARY_LIMIT = 65_535
TRUNCATION_MARKER = "\n\n_Summary truncated to fit GitHub's limit._"


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _CommentRequest(_Request):
    body: str


class _CheckOutput(_Request):
    title: str
    summary: str


class _CheckRunRequest(_Request):
    name: str
    head_sha: str
    status: Literal["completed"] = "completed"
    conclusion: CheckConclusion
    output: _CheckOutput


class GitHubWriter:
    """Implements CommentPublisher and CheckPublisher.

    Retry rule: only idempotent calls are retried. Listing comments (GET) and updating a
    comment by its id (PATCH) are safe to repeat. Creating a comment or a check run (POST) is
    not: a POST that timed out may still have succeeded, and a retry would post a duplicate.

    Check runs need a GitHub App installation token. A workflow's GITHUB_TOKEN can only create
    check runs under the GitHub Actions app, not under the identity the gate check belongs to.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        author_login: str,
        attempts: int = 3,
        initial_wait: float = 0.5,
        max_wait: float = 8.0,
    ) -> None:
        """Write as `author_login`, the token's own login, such as `my-app[bot]`.

        The upsert only ever edits a comment by this author. Anyone can paste the marker into
        a comment of their own, and editing theirs would overwrite a human's words. The login
        is configured rather than read from `GET /user`, which installation tokens cannot call.
        """
        self._client = client
        self._author = author_login.casefold()
        self._attempts = attempts
        self._initial_wait = initial_wait
        self._max_wait = max_wait

    # The timeout configures the HTTP client's per-request limit, not this coroutine.
    @classmethod
    @asynccontextmanager
    async def connect(
        cls,
        token: str,
        *,
        author_login: str,
        api_url: str = "https://api.github.com",
        timeout: float = 15.0,  # noqa: ASYNC109
    ) -> AsyncGenerator[Self]:
        """Yield a writer whose HTTP client is closed when the block exits."""
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": _API_VERSION,
            "User-Agent": "tiered-review",
        }
        async with httpx.AsyncClient(base_url=api_url, headers=headers, timeout=timeout) as client:
            yield cls(client, author_login=author_login)

    async def upsert_comment(self, repository: str, number: int, *, marker: str, body: str) -> str:
        payload = _CommentRequest(body=body)
        existing = await self._own_comment(repository, number, marker)
        if existing is None:
            path = f"/repos/{repository}/issues/{number}/comments"
            created = await self._write("POST", path, payload, _comment, retry=False)
            return created.html_url
        path = f"/repos/{repository}/issues/comments/{existing.id}"
        updated = await self._write("PATCH", path, payload, _comment, retry=True)
        return updated.html_url

    async def publish_check(self, repository: str, head_sha: str, check: CheckReport) -> None:
        payload = _CheckRunRequest(
            name=check.name,
            head_sha=head_sha,
            conclusion=check.conclusion,
            output=_CheckOutput(title=check.title, summary=_fit_summary(check.summary)),
        )
        path = f"/repos/{repository}/check-runs"
        await self._write(
            "POST", path, payload, responses.CheckRunCreated.model_validate_json, retry=False
        )

    async def _own_comment(
        self, repository: str, number: int, marker: str
    ) -> responses.CommentDto | None:
        async for page in self._comment_pages(f"/repos/{repository}/issues/{number}/comments"):
            for comment in page:
                if marker in comment.body and self._is_ours(comment):
                    return comment
        return None

    def _is_ours(self, comment: responses.CommentDto) -> bool:
        return comment.user is not None and comment.user.login.casefold() == self._author

    async def _comment_pages(self, path: str) -> AsyncIterator[tuple[responses.CommentDto, ...]]:
        """Yield each page, following the Link header's next URL, which carries the query."""
        url: str | None = path
        params: dict[str, int] | None = {"per_page": _PER_PAGE}
        while url is not None:
            request = self._client.build_request("GET", url, params=params)
            with _upstream_errors(request.url.path):
                response = await self._send(request, retry=True)
                page = responses.COMMENTS.validate_json(response.content)
            url = response.links.get("next", {}).get("url")
            params = None
            yield page

    async def _write[T](
        self,
        method: str,
        path: str,
        payload: _Request,
        parse: Callable[[bytes], T],
        *,
        retry: bool,
    ) -> T:
        request = self._client.build_request(method, path, json=payload.model_dump(mode="json"))
        with _upstream_errors(path):
            response = await self._send(request, retry=retry)
            return parse(response.content)

    async def _send(self, request: httpx.Request, *, retry: bool) -> httpx.Response:
        async def attempt() -> httpx.Response:
            return (await self._client.send(request)).raise_for_status()

        # Creates are sent once: a repeated POST after a lost response would post twice.
        if not retry:
            return await attempt()
        return await with_retries(
            attempt,
            attempts=self._attempts,
            initial_wait=self._initial_wait,
            max_wait=self._max_wait,
        )


_comment = responses.CommentDto.model_validate_json


def _fit_summary(summary: str) -> str:
    if len(summary) <= SUMMARY_LIMIT:
        return summary
    return summary[: SUMMARY_LIMIT - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER


@contextmanager
def _upstream_errors(path: str) -> Generator[None]:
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
