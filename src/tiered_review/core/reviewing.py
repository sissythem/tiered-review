"""Review: run the reviewer on exactly the commit triage read, unless secrets stop it first.

The plan decides how much to review. An approval carried over from the previous run calls no
model; the post step checks that the previous run was really ours before honouring it.

Shadow mode still reviews, because shadow exists to measure what the tool would do. Whether
anything is published is the post step's decision, not this one's.
"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Self

from pydantic import Field, model_validator

from tiered_review.core.decide import ReviewRun
from tiered_review.core.errors import RateLimitedError, StaleCheckoutError, UpstreamError
from tiered_review.core.incremental import PlanKind, ReviewPlan, plan_review
from tiered_review.core.models import ReviewReport, ReviewRequest, Schema, SecretLeak
from tiered_review.core.protocols import Reviewer, SecretScanner
from tiered_review.core.tier import TriageResult
from tiered_review.core.triage import TriageRecord

# Files are removed after a clean scan and before the reviewer runs, so only these runs did it.
_RUNS_AFTER_REMOVAL = frozenset({ReviewRun.COMPLETED, ReviewRun.FAILED})
# A plan is made after a clean scan, so only these runs have one.
_PLANNED_RUNS = frozenset({*_RUNS_AFTER_REMOVAL, ReviewRun.CARRIED_OVER})
FULL_REVIEW_REQUESTED = "full review requested"


class ReviewRecord(Schema):
    """What the review found at one head commit. It is the job's artefact, read by the post step."""

    head_sha: str
    run: ReviewRun
    report: Annotated[ReviewReport | None, Field(description="Set only when completed")] = None
    error: Annotated[str | None, Field(min_length=1, description="Set only when failed")] = None
    rate_limited: Annotated[
        bool, Field(description="The failure was the API's rate limit or overload")
    ] = False
    leaks: Annotated[
        tuple[SecretLeak, ...], Field(description="Set only when skipped for secrets")
    ] = ()
    removed_files: Annotated[
        tuple[str, ...], Field(description="Sensitive files deleted before the reviewer ran")
    ] = ()
    plan: Annotated[ReviewPlan | None, Field(description="Set only when the scan was clean")] = None
    patch_id: Annotated[
        str | None, Field(min_length=1, description="Of base...head; set with the plan")
    ] = None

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
        if self.rate_limited and self.run is not ReviewRun.FAILED:
            raise ValueError("only a failed run is rate-limited")
        planned = self.run in _PLANNED_RUNS
        if (self.plan is not None, self.patch_id is not None) != (planned, planned):
            raise ValueError("plan and patch_id are set exactly when the run is planned")
        carry_over = self.plan is not None and self.plan.kind is PlanKind.CARRY_OVER
        if carry_over != (self.run is ReviewRun.CARRIED_OVER):
            raise ValueError("the run is carried over exactly when the plan is a carry-over")
        return self


class ReviewService:
    def __init__(
        self,
        reviewer: Reviewer,
        scanner: SecretScanner,
        *,
        remove_sensitive: Callable[[Path], tuple[str, ...]],
        head_of: Callable[[Path], Awaitable[str]],
        patch_id: Callable[[Path, str, str], Awaitable[str]],
        is_ancestor: Callable[[Path, str, str], Awaitable[bool]],
    ) -> None:
        self._reviewer = reviewer
        self._scanner = scanner
        self._remove_sensitive = remove_sensitive
        self._head_of = head_of
        self._patch_id = patch_id
        self._is_ancestor = is_ancestor

    async def review(
        self, record: TriageRecord, workdir: Path, *, full_review: bool = False
    ) -> ReviewRecord:
        """Review the checkout at workdir at the tier triage decided, as much as the plan says.

        `full_review` ignores the previous run and reviews everything.
        Raises StaleCheckoutError when workdir is not at the triaged head, and UpstreamError
        when the secret scan or git fails: a scan that did not run must not let a review proceed.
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
        patch_id = await self._patch_id(workdir, snapshot.base_sha, head_sha)
        plan = await self._plan(record, record.triage, workdir, patch_id, full_review=full_review)
        planned = _Planned(head_sha=head_sha, plan=plan, patch_id=patch_id)
        if plan.kind is PlanKind.CARRY_OVER:
            return planned.record(ReviewRun.CARRIED_OVER)
        return await self._run_reviewer(record, record.triage, workdir, planned)

    async def _plan(
        self,
        record: TriageRecord,
        result: TriageResult,
        workdir: Path,
        patch_id: str,
        *,
        full_review: bool,
    ) -> ReviewPlan:
        if full_review:
            return ReviewPlan(kind=PlanKind.FULL, reason=FULL_REVIEW_REQUESTED)
        previous = record.previous_state
        head_sha = record.snapshot.head_sha
        is_ancestor = previous is not None and await self._is_ancestor(
            workdir, previous.head_sha, head_sha
        )
        return plan_review(
            previous,
            tier=result.tier,
            head_sha=head_sha,
            patch_id=patch_id,
            previous_head_is_ancestor=is_ancestor,
        )

    async def _run_reviewer(
        self, record: TriageRecord, result: TriageResult, workdir: Path, planned: _Planned
    ) -> ReviewRecord:
        removed = self._remove_sensitive(workdir)
        request = ReviewRequest(
            snapshot=record.snapshot, tier=result.tier, review_base=planned.plan.review_base
        )
        try:
            report = await self._reviewer.review(request)
        except UpstreamError as error:
            # The one deliberate catch. A failed review is an outcome, not a broken job: the
            # record carries it, and the post step routes the pull request to a human.
            # Claude Code already retried the API, so rerunning the whole review here would
            # only spend more on the same limit.
            return planned.record(
                ReviewRun.FAILED,
                error=str(error),
                rate_limited=isinstance(error, RateLimitedError),
                removed=removed,
            )
        return planned.record(ReviewRun.COMPLETED, report=report, removed=removed)


class _Planned(Schema):
    head_sha: str
    plan: ReviewPlan
    patch_id: str

    def record(
        self,
        run: ReviewRun,
        *,
        removed: tuple[str, ...] = (),
        report: ReviewReport | None = None,
        error: str | None = None,
        rate_limited: bool = False,
    ) -> ReviewRecord:
        return ReviewRecord(
            head_sha=self.head_sha,
            run=run,
            report=report,
            error=error,
            rate_limited=rate_limited,
            removed_files=removed,
            plan=self.plan,
            patch_id=self.patch_id,
        )
