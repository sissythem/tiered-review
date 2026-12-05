"""Writes reviews to GitHub: the inline review with its optional approval."""

from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from tiered_review.adapters.github.http import upstream_errors
from tiered_review.adapters.github.writer import GitHubWriter
from tiered_review.core.errors import Dependency, UpstreamError
from tiered_review.core.models import Finding
from tiered_review.render.inline import render_finding_comment

_UNPROCESSABLE = 422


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


class _ErrorDetail(_Response):
    message: str = ""


class _ErrorBody(_Response):
    message: str = ""
    # GitHub sends each validation error as a string or as an object with a message.
    errors: tuple[str | _ErrorDetail, ...] = ()


class GitHubReviewWriter(GitHubWriter):
    """Implements ReviewPublisher, as well as everything GitHubWriter does.

    Creating a review is a POST and is never retried: one that timed out may still have been
    posted, and a retry would post every comment twice.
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
    """GitHub's own words, which say which line or field it refused."""
    parsed = _ErrorBody.model_validate_json(response.content)
    details = [e if isinstance(e, str) else e.message for e in parsed.errors]
    reasons = "; ".join(text for text in (parsed.message, *details) if text)
    return f"HTTP {_UNPROCESSABLE} on {path}: {reasons}"
