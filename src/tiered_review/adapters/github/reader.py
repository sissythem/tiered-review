"""Reads pull requests and repository files from GitHub's REST and GraphQL APIs."""

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Self
from urllib.parse import quote

import httpx

from tiered_review.adapters.github import responses
from tiered_review.adapters.github.http import (
    API_URL,
    TIMEOUT,
    github_client,
    pages,
    upstream_errors,
)
from tiered_review.adapters.retries import with_retries
from tiered_review.core.errors import Dependency, MalformedResponseError, UpstreamError
from tiered_review.core.models import (
    ChangedFile,
    CheckRun,
    MarkedComment,
    PullRequestSnapshot,
    ReviewThread,
)

_NOT_FOUND = 404
# GitHub lists at most this many files for one pull request.
_MAX_FILES = 3000
_RAW = "application/vnd.github.raw+json"
_THREADS_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          isResolved
          comments(first: 1) { nodes { author { login __typename } } }
        }
      }
    }
  }
}
"""


class GitHubReader:
    """Implements PullRequestReader, RepositoryFileReader and CommentReader.

    Every call is a retried read.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        attempts: int = 3,
        initial_wait: float = 0.5,
        max_wait: float = 8.0,
    ) -> None:
        self._client = client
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
        api_url: str = API_URL,
        timeout: float = TIMEOUT,  # noqa: ASYNC109
    ) -> AsyncGenerator[Self]:
        """Yield a reader whose HTTP client is closed when the block exits."""
        async with github_client(token, api_url=api_url, timeout=timeout) as client:
            yield cls(client)

    async def snapshot(self, repository: str, number: int) -> PullRequestSnapshot:
        pull_path = f"/repos/{repository}/pulls/{number}"
        pull = await self._get(pull_path, responses.PullDto.model_validate_json)
        files = await self._files(f"{pull_path}/files")
        threads = await self._threads(repository, number)
        checks = await self._check_runs(f"/repos/{repository}/commits/{pull.head.sha}")
        return responses.snapshot(
            pull, repository=repository, number=number, files=files, threads=threads, checks=checks
        )

    async def read_file(self, repository: str, path: str, ref: str) -> str | None:
        request = self._client.build_request(
            "GET",
            f"/repos/{repository}/contents/{quote(path)}",
            params={"ref": ref},
            headers={"Accept": _RAW},
        )
        with upstream_errors(request.url.path):
            response = await self._send(request, absent_ok=True)
        if response.status_code == _NOT_FOUND:
            return None
        return response.text

    async def last_marked_comment(
        self, repository: str, number: int, *, marker: str
    ) -> MarkedComment | None:
        # GitHub lists issue comments oldest first, so the last match is the newest.
        path = f"/repos/{repository}/issues/{number}/comments"
        found: responses.CommentDto | None = None
        async for page in pages(self._client, path, responses.COMMENTS.validate_json, self._send):
            found = next((c for c in reversed(page) if marker in c.body), found)
        if found is None:
            return None
        author = found.user.login if found.user is not None else None
        return MarkedComment(body=found.body, author=author)

    async def _files(self, path: str) -> list[ChangedFile]:
        files: list[ChangedFile] = []
        async for page in pages(self._client, path, responses.FILES.validate_json, self._send):
            files.extend(responses.changed_file(dto) for dto in page)
            if len(files) >= _MAX_FILES:
                break
        return files

    async def _check_runs(self, commit_path: str) -> list[CheckRun]:
        checks: list[CheckRun] = []
        path = f"{commit_path}/check-runs"
        parse = responses.CheckRunsPage.model_validate_json
        async for page in pages(self._client, path, parse, self._send):
            checks.extend(responses.check_runs(page))
        return checks

    async def _threads(self, repository: str, number: int) -> list[ReviewThread]:
        owner, name = repository.split("/")
        variables: dict[str, str | int | None] = {"owner": owner, "name": name, "number": number}
        threads: list[ReviewThread] = []
        while True:
            page = await self._threads_page(variables)
            threads.extend(responses.review_thread(node) for node in page.nodes)
            if not page.page_info.has_next_page:
                return threads
            variables["after"] = page.page_info.end_cursor

    async def _threads_page(self, variables: dict[str, str | int | None]) -> responses.ThreadsPage:
        # A GraphQL query is a read, so retrying the POST is safe.
        request = self._client.build_request(
            "POST", "/graphql", json={"query": _THREADS_QUERY, "variables": variables}
        )
        with upstream_errors(request.url.path):
            response = await self._send(request)
            result = responses.ThreadsResponse.model_validate_json(response.content)
        if result.errors:
            messages = "; ".join(error.message for error in result.errors)
            raise UpstreamError(Dependency.GITHUB, f"GraphQL errors: {messages}")
        if result.data is None:
            raise MalformedResponseError(Dependency.GITHUB, "GraphQL answered without data")
        return result.data.repository.pull_request.review_threads

    async def _get[T](self, path: str, parse: Callable[[bytes], T]) -> T:
        request = self._client.build_request("GET", path)
        with upstream_errors(request.url.path):
            response = await self._send(request)
            return parse(response.content)

    async def _send(self, request: httpx.Request, *, absent_ok: bool = False) -> httpx.Response:
        async def attempt() -> httpx.Response:
            response = await self._client.send(request)
            if not (absent_ok and response.status_code == _NOT_FOUND):
                response.raise_for_status()
            return response

        return await with_retries(
            attempt,
            attempts=self._attempts,
            initial_wait=self._initial_wait,
            max_wait=self._max_wait,
        )
