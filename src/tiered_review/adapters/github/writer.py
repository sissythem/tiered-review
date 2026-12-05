"""Writes comments, labels, reactions and the gate check run to GitHub's REST API."""

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Literal, Self
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict

from tiered_review.adapters.github import responses
from tiered_review.adapters.github.http import (
    API_URL,
    TIMEOUT,
    github_client,
    pages,
    upstream_errors,
)
from tiered_review.adapters.retries import with_retries
from tiered_review.core.models import CheckConclusion, CheckReport
from tiered_review.core.protocols import Reaction

# GitHub rejects a check run whose output summary is longer than this many characters.
SUMMARY_LIMIT = 65_535
TRUNCATION_MARKER = "\n\n_Summary truncated to fit GitHub's limit._"
_NOT_FOUND = 404


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _CommentRequest(_Request):
    body: str


class _LabelsRequest(_Request):
    labels: tuple[str, ...]


class _ReactionRequest(_Request):
    content: Reaction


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
    """Implements CommentPublisher, CommentPoster, LabelEditor, ReactionAdder and CheckPublisher.

    Retry rule: only idempotent calls are retried. Listing comments (GET), updating a comment by
    its id (PATCH) and adding or removing a label are safe to repeat. Creating a comment, a
    reaction or a check run (POST) is not: a POST that timed out may still have succeeded, and a
    retry would post a duplicate.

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
        api_url: str = API_URL,
        timeout: float = TIMEOUT,  # noqa: ASYNC109
    ) -> AsyncGenerator[Self]:
        """Yield a writer whose HTTP client is closed when the block exits."""
        async with github_client(token, api_url=api_url, timeout=timeout) as client:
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

    async def post_comment(self, repository: str, number: int, *, body: str) -> str:
        path = f"/repos/{repository}/issues/{number}/comments"
        created = await self._write("POST", path, _CommentRequest(body=body), _comment, retry=False)
        return created.html_url

    async def add_label(self, repository: str, number: int, *, label: str) -> None:
        path = f"/repos/{repository}/issues/{number}/labels"
        payload = _LabelsRequest(labels=(label,))
        await self._write("POST", path, payload, responses.LABELS.validate_json, retry=True)

    async def remove_label(self, repository: str, number: int, *, label: str) -> None:
        path = f"/repos/{repository}/issues/{number}/labels/{quote(label, safe='')}"
        request = self._client.build_request("DELETE", path)
        with upstream_errors(path):
            await self._send(request, retry=True, absent_ok=True)

    async def add_reaction(self, repository: str, comment_id: int, reaction: Reaction) -> None:
        path = f"/repos/{repository}/issues/comments/{comment_id}/reactions"
        payload = _ReactionRequest(content=reaction)
        await self._write("POST", path, payload, responses.Created.model_validate_json, retry=False)

    async def publish_check(self, repository: str, head_sha: str, check: CheckReport) -> None:
        payload = _CheckRunRequest(
            name=check.name,
            head_sha=head_sha,
            conclusion=check.conclusion,
            output=_CheckOutput(title=check.title, summary=_fit_summary(check.summary)),
        )
        path = f"/repos/{repository}/check-runs"
        await self._write("POST", path, payload, responses.Created.model_validate_json, retry=False)

    async def _own_comment(
        self, repository: str, number: int, marker: str
    ) -> responses.CommentDto | None:
        path = f"/repos/{repository}/issues/{number}/comments"
        listed = pages(self._client, path, responses.COMMENTS.validate_json, self._retried)
        async for page in listed:
            for comment in page:
                if marker in comment.body and self._is_ours(comment):
                    return comment
        return None

    def _is_ours(self, comment: responses.CommentDto) -> bool:
        return comment.user is not None and comment.user.login.casefold() == self._author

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
        with upstream_errors(path):
            response = await self._send(request, retry=retry)
            return parse(response.content)

    async def _retried(self, request: httpx.Request) -> httpx.Response:
        """Send a read, which is safe to repeat."""
        return await self._send(request, retry=True)

    async def _send(
        self, request: httpx.Request, *, retry: bool, absent_ok: bool = False
    ) -> httpx.Response:
        async def attempt() -> httpx.Response:
            response = await self._client.send(request)
            # Deleting what is already gone has the outcome the caller asked for.
            if absent_ok and response.status_code == _NOT_FOUND:
                return response
            return response.raise_for_status()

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
