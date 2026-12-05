"""What the core needs from the outside world, one capability per protocol."""

from enum import StrEnum
from pathlib import Path
from typing import Protocol

from tiered_review.core.models import (
    CheckReport,
    ClassifierVerdict,
    Finding,
    MarkedComment,
    PullRequestSnapshot,
    ReviewReport,
    ReviewRequest,
    SecretScanResult,
)


class PullRequestReader(Protocol):
    async def snapshot(self, repository: str, number: int) -> PullRequestSnapshot:
        """Read the pull request, its files, threads and checks at its current head.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...


class RepositoryFileReader(Protocol):
    async def read_file(self, repository: str, path: str, ref: str) -> str | None:
        """Read a file's text at the given ref. None means the file does not exist there.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...


class CommentReader(Protocol):
    async def last_marked_comment(
        self, repository: str, number: int, *, marker: str
    ) -> MarkedComment | None:
        """The newest comment on the pull request containing the marker, by anyone, or None.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...


class Classifier(Protocol):
    async def classify(self, state: str) -> ClassifierVerdict:
        """Answer the triage questions about a compact description of the pull request.

        Raises UpstreamError (or a subclass) when the classifier fails or answers unexpectedly.
        """
        ...


class Reviewer(Protocol):
    async def review(self, request: ReviewRequest) -> ReviewReport:
        """Review the pull request at the request's tier and return proposed findings.

        Raises UpstreamError (or a subclass) when the review fails, times out or its output
        cannot be parsed. A failed review must never be read as "no findings".
        """
        ...


class SecretScanner(Protocol):
    async def scan(self, workdir: Path, base_sha: str, head_sha: str) -> SecretScanResult:
        """Find secrets added by the commits between base and head in the checkout at workdir.

        Raises UpstreamError (or a subclass) when the scan cannot run, times out or its output
        cannot be parsed. A failed scan must never be read as "no leaks".
        """
        ...


class CommentPublisher(Protocol):
    async def upsert_comment(self, repository: str, number: int, *, marker: str, body: str) -> str:
        """Update our own comment containing the marker, or create one. Return its URL.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...


class CheckPublisher(Protocol):
    async def publish_check(self, repository: str, head_sha: str, check: CheckReport) -> None:
        """Publish a completed check run on the commit.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...


class ReviewPublisher(Protocol):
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
        """Post one review on the head commit: an approval or a comment, with a line comment per
        finding. Nothing is posted when there are no findings and no approval.

        Raises UpstreamError (or a subclass) when GitHub fails or rejects the review, such as a
        comment on a line outside the diff.
        """
        ...


class ApprovalDismisser(Protocol):
    async def dismiss_own_approvals(self, repository: str, number: int, *, message: str) -> int:
        """Dismiss every approval this tool gave the pull request. Return how many it dismissed.

        Another reviewer's approval is never touched.
        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...


class AutoMergeResult(StrEnum):
    ENABLED = "enabled"
    DISABLED = "disabled"
    # GitHub only queues a merge that is still waiting on something; the caller decides
    # whether to merge now.
    ALREADY_MERGEABLE = "already_mergeable"
    NOT_ALLOWED = "not_allowed"


class AutoMerger(Protocol):
    async def set_automerge(
        self, repository: str, number: int, *, enabled: bool
    ) -> AutoMergeResult:
        """Enable squash auto-merge, or disable it. Never merges the pull request itself.

        Raises UpstreamError (or a subclass) when GitHub fails or refuses for any reason other
        than the pull request already being mergeable or the repository not allowing auto-merge.
        """
        ...


class Merger(Protocol):
    async def merge(self, repository: str, number: int, *, head_sha: str) -> None:
        """Squash-merge the pull request now, only if its head is still head_sha.

        Raises UpstreamError (or a subclass) when GitHub refuses, such as when a commit arrived
        after the review or the pull request is not mergeable, or when GitHub fails.
        """
        ...


class LabelEditor(Protocol):
    async def add_label(self, repository: str, number: int, *, label: str) -> None:
        """Add the label to the pull request. Adding one it already has changes nothing.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...

    async def remove_label(self, repository: str, number: int, *, label: str) -> None:
        """Remove the label from the pull request. Removing one it lacks is not an error.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...


class CommentPoster(Protocol):
    async def post_comment(self, repository: str, number: int, *, body: str) -> str:
        """Post a new comment on the pull request and return its URL.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...


class Reaction(StrEnum):
    EYES = "eyes"


class ReactionAdder(Protocol):
    async def add_reaction(self, repository: str, comment_id: int, reaction: Reaction) -> None:
        """React to an issue or pull request comment. Reacting twice changes nothing.

        Raises UpstreamError (or a subclass) when GitHub fails or answers unexpectedly.
        """
        ...
