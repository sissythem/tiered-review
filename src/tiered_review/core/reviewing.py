"""Review: run the reviewer on exactly the commit triage read, unless secrets stop it first.

Shadow mode still reviews, because shadow exists to measure what the tool would do. Whether
anything is published is the post step's decision, not this one's.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, model_validator

from tiered_review.core.decide import ReviewRun
from tiered_review.core.errors import StaleCheckoutError, UpstreamError
from tiered_review.core.models import ReviewReport, ReviewRequest, Schema, SecretLeak
from tiered_review.core.protocols import Reviewer, SecretScanner
from tiered_review.core.triage import TriageRecord

# Files are removed after a clean scan and before the reviewer runs, so only these runs did it.
_RUNS_AFTER_REMOVAL = frozenset({ReviewRun.COMPLETED, ReviewRun.FAILED})


class ReviewRecord(Schema):
    """What the review found at one head commit. It is the job's artefact, read by the post step."""

    head_sha: str
    run: ReviewRun
    report: Annotated[ReviewReport | None, Field(description="Set only when completed")] = None
    error: Annotated[str | None, Field(min_length=1, description="Set only when failed")] = None
    leaks: Annotated[
        tuple[SecretLeak, ...], Field(description="Set only when skipped for secrets")
    ] = ()
    removed_files: Annotated[
        tuple[str, ...], Field(description="Sensitive files deleted before the reviewer ran")
    ] = ()

    @model_validator(mode="after")
    def _fields_match_the_run(self) -> Self:
        owners = (
            ("report", self.report is not None, ReviewRun.COMPLETED),
            ("error", self.error is not None, ReviewRun.FAILED),
            ("leaks", bool(self.leaks), ReviewRun.SKIPPED_SECRETS),
        )
        for name, present, run in owners:
            if present != (self.run is run):
                raise ValueError(f"{name} is set exactly when the run is {run}")
        if self.removed_files and self.run not in _RUNS_AFTER_REMOVAL:
            raise ValueError(f"no files are removed when the run is {self.run}")
        return self


class ReviewService:
    def __init__(
        self,
        reviewer: Reviewer,
        scanner: SecretScanner,
        *,
        remove_sensitive: Callable[[Path], tuple[str, ...]],
        head_of: Callable[[Path], Awaitable[str]],
    ) -> None:
        self._reviewer = reviewer
        self._scanner = scanner
        self._remove_sensitive = remove_sensitive
        self._head_of = head_of

    async def review(self, record: TriageRecord, workdir: Path) -> ReviewRecord:
        """Review the checkout at workdir at the tier triage decided.

        Raises StaleCheckoutError when workdir is not at the triaged head, and UpstreamError
        when the secret scan fails: a scan that did not run must not let a review proceed.
        """
        snapshot = record.snapshot
        head_sha = snapshot.head_sha
        # A skipped record is the only kind without a triage result.
        if record.triage is None:
            return ReviewRecord(head_sha=head_sha, run=ReviewRun.NOT_RUN)
        checked_out = await self._head_of(workdir)
        if checked_out != head_sha:
            raise StaleCheckoutError(f"{workdir} is at {checked_out}, but triage read {head_sha}")
        scan = await self._scanner.scan(workdir, snapshot.base_sha, head_sha)
        if scan.leaks:
            return ReviewRecord(head_sha=head_sha, run=ReviewRun.SKIPPED_SECRETS, leaks=scan.leaks)
        removed = self._remove_sensitive(workdir)
        request = ReviewRequest(snapshot=snapshot, tier=record.triage.tier)
        try:
            report = await self._reviewer.review(request)
        except UpstreamError as error:
            # The one deliberate catch. A failed review is an outcome, not a broken job: the
            # record carries it, and the post step routes the pull request to a human.
            return ReviewRecord(
                head_sha=head_sha, run=ReviewRun.FAILED, error=str(error), removed_files=removed
            )
        return ReviewRecord(
            head_sha=head_sha, run=ReviewRun.COMPLETED, report=report, removed_files=removed
        )
