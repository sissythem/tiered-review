"""Writes reviews to GitHub: the inline review, dismissing our own approvals, and auto-merge."""

from collections.abc import Mapping
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, TypeAdapter

from tiered_review.adapters.github.http import pages, upstream_errors
from tiered_review.adapters.github.writer import GitHubWriter
from tiered_review.core.errors import Dependency, MalformedResponseError, UpstreamError
from tiered_review.core.models import Finding
from tiered_review.core.protocols import AutoMergeResult
from tiered_review.render.inline import render_finding_comment

_UNPROCESSABLE = 422
_NOT_MERGEABLE = 405
_HEAD_MOVED = 409
_MERGE_REFUSALS: Mapping[int, str] = {
    _NOT_MERGEABLE: "pull request is not mergeable",
    _HEAD_MOVED: "head moved since the review, not merged",
}
_APPROVED = "APPROVED"
_ENABLE_AUTOMERGE = """
mutation($id: ID!) {
  enablePullRequestAutoMerge(input: {pullRequestId: $id, mergeMethod: SQUASH}) { clientMutationId }
}
"""
_DISABLE_AUTOMERGE = """
mutation($id: ID!) {
  disablePullRequestAutoMerge(input: {pullRequestId: $id}) { clientMutationId }
}
"""
# GitHub states both refusals only in the error message, as "Pull request is in clean status"
# and "Auto merge is not allowed for this repository". They are matched as lower-case
# fragments with hyphens read as spaces, so small rewordings still match.
_REFUSALS = (
    ("clean status", AutoMergeResult.ALREADY_MERGEABLE),
    ("auto merge is not allowed", AutoMergeResult.NOT_ALLOWED),
)
# Disabling auto-merge on a pull request that has none is refused with "Can't disable auto-merge
# for this pull request". The wanted state already holds, so it is the outcome, not a failure.
_DISABLE_REFUSALS = (("disable auto merge for this pull request", AutoMergeResult.DISABLED),)


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _ReviewComment(_Request):
    path: str
    body: str
    line: int
    side: Literal["RIGHT"] = "RIGHT"
    start_line: int | None = None
    start_side: Literal["RIGHT"] | None = None


class _ReviewRequest(_Request):
    commit_id: str
    event: Literal["APPROVE", "COMMENT"]
    body: str
    comments: tuple[_ReviewComment, ...]


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class _Login(_Response):
    login: str


class _ReviewDto(_Response):
    id: int
    state: str
    # A deleted account's reviews have no user.
    user: _Login | None = None


_REVIEWS = TypeAdapter(tuple[_ReviewDto, ...])


class _PullNode(_Response):
    node_id: str


class _GraphQLError(_Response):
    message: str


class _MutationResponse(_Response):
    data: dict[str, object] | None = None
    errors: tuple[_GraphQLError, ...] = ()


class _DismissRequest(_Request):
    message: str
    event: Literal["DISMISS"] = "DISMISS"


class _MergeRequest(_Request):
    merge_method: Literal["squash"] = "squash"
    sha: str


class _ErrorDetail(_Response):
    message: str = ""


class _ErrorBody(_Response):
    message: str = ""
    # GitHub sends each validation error as a string or as an object with a message.
    errors: tuple[str | _ErrorDetail, ...] = ()


class GitHubReviewWriter(GitHubWriter):
    """Implements ReviewPublisher, ApprovalDismisser, AutoMerger and Merger, as well as
    GitHubWriter's protocols.

    Creating a review is a POST and is never retried: one that timed out may still have been
    posted, and a retry would post every comment twice. Listing reviews and dismissing one (a
    PUT) are safe to repeat. The auto-merge mutations and the merge change state and are sent
    once.

    On a protected branch GitHub lets only administrators, and whoever is on the branch's
    dismissal list, dismiss a review, so the token's identity must be one of them.
    """

    async def publish_review(
        self,
        repository: str,
        number: int,
        *,
        head_sha: str,
        body: str,
        findings: tuple[Finding, ...],
        approve: bool,
    ) -> None:
        # An empty comment review is noise: the walkthrough already says there is nothing.
        if not findings and not approve:
            return
        payload = _ReviewRequest(
            commit_id=head_sha,
            event="APPROVE" if approve else "COMMENT",
            body=body,
            comments=tuple(_comment(finding) for finding in findings),
        )
        path = f"/repos/{repository}/pulls/{number}/reviews"
        request = self._client.build_request(
            "POST", path, json=payload.model_dump(mode="json", exclude_none=True)
        )
        with upstream_errors(path):
            response = await self._client.send(request)
            if response.status_code == _UNPROCESSABLE:
                raise UpstreamError(Dependency.GITHUB, _rejection(path, response))
            response.raise_for_status()

    async def dismiss_own_approvals(self, repository: str, number: int, *, message: str) -> int:
        path = f"/repos/{repository}/pulls/{number}/reviews"
        ours: list[int] = []
        async for page in pages(self._client, path, _REVIEWS.validate_json, self._retried):
            ours.extend(review.id for review in page if self._is_our_approval(review))
        payload = _DismissRequest(message=message).model_dump(mode="json")
        for review_id in ours:
            dismissal = f"{path}/{review_id}/dismissals"
            request = self._client.build_request("PUT", dismissal, json=payload)
            with upstream_errors(dismissal):
                await self._send(request, retry=True)
        return len(ours)

    async def set_automerge(
        self, repository: str, number: int, *, enabled: bool
    ) -> AutoMergeResult:
        node_id = await self._pull_node_id(repository, number)
        query = _ENABLE_AUTOMERGE if enabled else _DISABLE_AUTOMERGE
        request = self._client.build_request(
            "POST", "/graphql", json={"query": query, "variables": {"id": node_id}}
        )
        with upstream_errors(request.url.path):
            response = await self._send(request, retry=False)
            result = _MutationResponse.model_validate_json(response.content)
        if result.errors:
            return _refusal(result.errors, enabled=enabled)
        if result.data is None:
            raise MalformedResponseError(Dependency.GITHUB, "GraphQL answered without data")
        return AutoMergeResult.ENABLED if enabled else AutoMergeResult.DISABLED

    async def merge(self, repository: str, number: int, *, head_sha: str) -> None:
        # The pinned sha makes GitHub refuse a head that moved since the review. Merging
        # changes state, so it is sent once.
        path = f"/repos/{repository}/pulls/{number}/merge"
        payload = _MergeRequest(sha=head_sha).model_dump(mode="json")
        request = self._client.build_request("PUT", path, json=payload)
        with upstream_errors(path):
            response = await self._client.send(request)
            if response.status_code in _MERGE_REFUSALS:
                reason = _MERGE_REFUSALS[response.status_code]
                raise UpstreamError(Dependency.GITHUB, f"{reason}: {_rejection(path, response)}")
            response.raise_for_status()

    async def _pull_node_id(self, repository: str, number: int) -> str:
        path = f"/repos/{repository}/pulls/{number}"
        with upstream_errors(path):
            response = await self._retried(self._client.build_request("GET", path))
            return _PullNode.model_validate_json(response.content).node_id

    def _is_our_approval(self, review: _ReviewDto) -> bool:
        return (
            review.state == _APPROVED
            and review.user is not None
            and review.user.login.casefold() == self._author
        )


def _refusal(errors: tuple[_GraphQLError, ...], *, enabled: bool) -> AutoMergeResult:
    """Read a refusal GitHub states as an outcome; raise anything else."""
    messages = [error.message for error in errors]
    refusals = _REFUSALS if enabled else _DISABLE_REFUSALS
    for message in messages:
        normalised = message.casefold().replace("-", " ")
        for fragment, result in refusals:
            if fragment in normalised:
                return result
    raise UpstreamError(Dependency.GITHUB, f"GraphQL errors: {'; '.join(messages)}")


def _comment(finding: Finding) -> _ReviewComment:
    # GitHub wants start_line strictly before line, so a one-line finding is sent without one.
    spans = finding.start_line != finding.end_line
    return _ReviewComment(
        path=finding.path,
        body=render_finding_comment(finding),
        line=finding.end_line,
        start_line=finding.start_line if spans else None,
        start_side="RIGHT" if spans else None,
    )


def _rejection(path: str, response: httpx.Response) -> str:
    """GitHub's own words, which say which line, field or condition it refused."""
    parsed = _ErrorBody.model_validate_json(response.content)
    details = [e if isinstance(e, str) else e.message for e in parsed.errors]
    reasons = "; ".join(text for text in (parsed.message, *details) if text)
    return f"HTTP {response.status_code} on {path}: {reasons}"
