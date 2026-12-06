from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.builders import BASE_SHA, HEAD_SHA, finding, report, review_state, snapshot
from tests.fakes import FakeReviewer, FakeSecretScanner
from tiered_review.core.decide import ReviewRun
from tiered_review.core.errors import (
    Dependency,
    RateLimitedError,
    StaleCheckoutError,
    UpstreamError,
    UpstreamTimeoutError,
)
from tiered_review.core.incremental import PlanKind, ReviewPlan
from tiered_review.core.models import ReviewRequest, SecretLeak, SecretScanResult, Tier
from tiered_review.core.repo_config import RepoConfig
from tiered_review.core.reviewing import FULL_REVIEW_REQUESTED, ReviewRecord, ReviewService
from tiered_review.core.tier import TriageResult
from tiered_review.core.triage import SkipReason, TriageRecord
from tiered_review.render.marker import ReviewState

WORKDIR = Path("/checkout")
LEAK = SecretLeak(path="settings.py", line=3, rule="aws-access-token")
CLEAN = SecretScanResult(leaks=())
PATCH_ID = "f" * 40
PREVIOUS_HEAD = "c" * 40
FIRST_REVIEW = ReviewPlan(kind=PlanKind.FULL, reason="first review")


def triaged(tier: Tier = Tier.COMPLEX, previous: ReviewState | None = None) -> TriageRecord:
    result = TriageResult(
        tier=tier, reasons=(), verdict=None, disqualifiers=(), gate_blockers=(), changed_lines=4
    )
    return TriageRecord(
        snapshot=snapshot(),
        config=RepoConfig(),
        triage=result,
        previous_state=previous,
        previous_state_author="app[bot]" if previous else None,
    )


def approved_at(patch_id: str, tier: Tier = Tier.COMPLEX) -> ReviewState:
    return review_state(tier=tier, patch_id=patch_id, approved=True).model_copy(
        update={"head_sha": PREVIOUS_HEAD}
    )


def skipped() -> TriageRecord:
    return TriageRecord(snapshot=snapshot(), config=RepoConfig(), skipped=SkipReason.DRAFT)


@dataclass
class Checkout:
    """Records each step's view of the others, so the order of the calls is visible."""

    scanner: FakeSecretScanner
    reviewer: FakeReviewer
    head: str = HEAD_SHA
    removed: tuple[str, ...] = (".env",)
    removals: list[tuple[int, int]] = field(default_factory=list[tuple[int, int]])
    patch: str = PATCH_ID
    ancestor: bool = True
    ancestry_calls: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def remove_sensitive(self, workdir: Path) -> tuple[str, ...]:
        assert workdir == WORKDIR
        self.removals.append((len(self.scanner.scans), len(self.reviewer.requests)))
        return self.removed

    async def head_of(self, workdir: Path) -> str:
        assert workdir == WORKDIR
        return self.head

    async def patch_id(self, workdir: Path, base: str, head: str) -> str:
        assert (workdir, base, head) == (WORKDIR, BASE_SHA, HEAD_SHA)
        return self.patch

    async def is_ancestor(self, workdir: Path, ancestor: str, descendant: str) -> bool:
        assert workdir == WORKDIR
        self.ancestry_calls.append((ancestor, descendant))
        return self.ancestor

    def service(self) -> ReviewService:
        return ReviewService(
            self.reviewer,
            self.scanner,
            remove_sensitive=self.remove_sensitive,
            head_of=self.head_of,
            patch_id=self.patch_id,
            is_ancestor=self.is_ancestor,
        )


def checkout(*, scan: SecretScanResult = CLEAN, review_error: Exception | None = None) -> Checkout:
    return Checkout(FakeSecretScanner(scan), FakeReviewer(report(finding()), error=review_error))


REVIEW_FAILED = UpstreamTimeoutError(Dependency.REVIEWER, "claude ran longer than 1800s")
RATE_LIMITED = RateLimitedError(Dependency.REVIEWER, "Anthropic API rate-limited or overloaded")


@pytest.mark.parametrize(
    ("record", "fakes", "expected"),
    [
        (skipped(), checkout(), ReviewRecord(head_sha=HEAD_SHA, run=ReviewRun.NOT_RUN)),
        (
            triaged(),
            checkout(scan=SecretScanResult(leaks=(LEAK,))),
            ReviewRecord(head_sha=HEAD_SHA, run=ReviewRun.SKIPPED_SECRETS, leaks=(LEAK,)),
        ),
        (
            triaged(),
            checkout(review_error=REVIEW_FAILED),
            ReviewRecord(
                head_sha=HEAD_SHA,
                run=ReviewRun.FAILED,
                error="reviewer: claude ran longer than 1800s",
                removed_files=(".env",),
                plan=FIRST_REVIEW,
                patch_id=PATCH_ID,
            ),
        ),
        (
            triaged(),
            checkout(review_error=RATE_LIMITED),
            ReviewRecord(
                head_sha=HEAD_SHA,
                run=ReviewRun.FAILED,
                error="reviewer: Anthropic API rate-limited or overloaded",
                rate_limited=True,
                removed_files=(".env",),
                plan=FIRST_REVIEW,
                patch_id=PATCH_ID,
            ),
        ),
        (
            triaged(),
            checkout(),
            ReviewRecord(
                head_sha=HEAD_SHA,
                run=ReviewRun.COMPLETED,
                report=report(finding()),
                removed_files=(".env",),
                plan=FIRST_REVIEW,
                patch_id=PATCH_ID,
            ),
        ),
        (
            triaged(previous=approved_at(PATCH_ID)),
            checkout(),
            ReviewRecord(
                head_sha=HEAD_SHA,
                run=ReviewRun.CARRIED_OVER,
                plan=ReviewPlan(
                    kind=PlanKind.CARRY_OVER, reason="diff unchanged since the last approval"
                ),
                patch_id=PATCH_ID,
            ),
        ),
    ],
    ids=["skipped", "leaks", "reviewer-failed", "rate-limited", "completed", "carried-over"],
)
async def test_records_the_outcome_of_the_run(
    record: TriageRecord, fakes: Checkout, expected: ReviewRecord
):
    assert await fakes.service().review(record, WORKDIR) == expected


async def test_a_skipped_record_touches_nothing():
    fakes = checkout()

    await fakes.service().review(skipped(), WORKDIR)

    assert (fakes.scanner.scans, fakes.removals, fakes.reviewer.requests) == ([], [], [])


async def test_a_leak_stops_the_review_before_any_file_is_removed():
    fakes = checkout(scan=SecretScanResult(leaks=(LEAK,)))

    await fakes.service().review(triaged(), WORKDIR)

    assert fakes.scanner.scans == [(WORKDIR, BASE_SHA, HEAD_SHA)]
    assert (fakes.removals, fakes.reviewer.requests) == ([], [])


async def test_removes_sensitive_files_after_the_scan_and_before_the_review():
    fakes = checkout()

    await fakes.service().review(triaged(Tier.SIMPLE), WORKDIR)

    assert fakes.removals == [(1, 0)]
    assert fakes.reviewer.requests == [ReviewRequest(snapshot=snapshot(), tier=Tier.SIMPLE)]


async def test_a_carried_over_approval_calls_no_model_but_still_scans():
    fakes = checkout()

    await fakes.service().review(triaged(previous=approved_at(PATCH_ID)), WORKDIR)

    assert fakes.scanner.scans == [(WORKDIR, BASE_SHA, HEAD_SHA)]
    assert (fakes.removals, fakes.reviewer.requests) == ([], [])


async def test_new_commits_on_the_reviewed_head_are_reviewed_from_it():
    fakes = checkout()

    record = await fakes.service().review(triaged(previous=approved_at("old")), WORKDIR)

    assert record.plan is not None
    assert record.plan.kind is PlanKind.INCREMENTAL
    assert fakes.ancestry_calls == [(PREVIOUS_HEAD, HEAD_SHA)]
    (request,) = fakes.reviewer.requests
    assert request.review_base == PREVIOUS_HEAD


async def test_a_requested_full_review_ignores_the_previous_run():
    fakes = checkout()

    record = await fakes.service().review(
        triaged(previous=approved_at(PATCH_ID)), WORKDIR, full_review=True
    )

    assert record.run is ReviewRun.COMPLETED
    assert record.plan == ReviewPlan(kind=PlanKind.FULL, reason=FULL_REVIEW_REQUESTED)
    assert fakes.ancestry_calls == []
    (request,) = fakes.reviewer.requests
    assert request.review_base is None


async def test_a_stale_checkout_fails_before_anything_runs():
    fakes = checkout()
    fakes.head = "c" * 40

    with pytest.raises(StaleCheckoutError, match=f"is at {'c' * 40}, but triage read {HEAD_SHA}"):
        await fakes.service().review(triaged(), WORKDIR)

    assert (fakes.scanner.scans, fakes.reviewer.requests) == ([], [])


async def test_a_failed_scan_fails_the_job_instead_of_letting_the_review_run():
    fakes = checkout()
    fakes.scanner.error = UpstreamError(Dependency.SECRET_SCANNER, "gitleaks failed (exit 2)")

    with pytest.raises(UpstreamError, match="gitleaks failed"):
        await fakes.service().review(triaged(), WORKDIR)

    assert (fakes.removals, fakes.reviewer.requests) == ([], [])


@pytest.mark.parametrize(
    ("run", "fields", "message"),
    [
        (ReviewRun.COMPLETED, {}, "report is set exactly when the run is completed"),
        (ReviewRun.FAILED, {"report": report()}, "report is set exactly when the run is completed"),
        (ReviewRun.FAILED, {}, "error is set exactly when the run is failed"),
        (ReviewRun.SKIPPED_SECRETS, {}, "leaks is set exactly when the run is skipped_secrets"),
        (ReviewRun.NOT_RUN, {"leaks": (LEAK,)}, "leaks is set exactly"),
        (ReviewRun.NOT_RUN, {"rate_limited": True}, "only a failed run is rate-limited"),
        (ReviewRun.NOT_RUN, {"removed_files": (".env",)}, "no files are removed when"),
        (
            ReviewRun.SKIPPED_SECRETS,
            {"leaks": (LEAK,), "removed_files": (".env",)},
            "no files are removed when",
        ),
        (ReviewRun.COMPLETED, {"report": report()}, "plan and patch_id are set exactly"),
        (
            ReviewRun.NOT_RUN,
            {"plan": FIRST_REVIEW, "patch_id": PATCH_ID},
            "plan and patch_id are set exactly",
        ),
        (
            ReviewRun.COMPLETED,
            {"report": report(), "plan": FIRST_REVIEW},
            "plan and patch_id are set exactly",
        ),
        (
            ReviewRun.CARRIED_OVER,
            {"plan": FIRST_REVIEW, "patch_id": PATCH_ID},
            "carried over exactly when the plan is a carry-over",
        ),
    ],
)
def test_a_record_holds_only_the_fields_its_run_explains(
    run: ReviewRun, fields: dict[str, object], message: str
):
    with pytest.raises(ValueError, match=message):
        ReviewRecord.model_validate({"head_sha": HEAD_SHA, "run": run, **fields})
