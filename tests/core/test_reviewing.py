from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.builders import BASE_SHA, HEAD_SHA, finding, report, snapshot
from tests.fakes import FakeReviewer, FakeSecretScanner
from tiered_review.core.decide import ReviewRun
from tiered_review.core.errors import (
    Dependency,
    StaleCheckoutError,
    UpstreamError,
    UpstreamTimeoutError,
)
from tiered_review.core.models import ReviewRequest, SecretLeak, SecretScanResult, Tier
from tiered_review.core.repo_config import RepoConfig
from tiered_review.core.reviewing import ReviewRecord, ReviewService
from tiered_review.core.tier import TriageResult
from tiered_review.core.triage import SkipReason, TriageRecord

WORKDIR = Path("/checkout")
LEAK = SecretLeak(path="settings.py", line=3, rule="aws-access-token")
CLEAN = SecretScanResult(leaks=())


def triaged(tier: Tier = Tier.COMPLEX) -> TriageRecord:
    result = TriageResult(
        tier=tier, reasons=(), verdict=None, disqualifiers=(), gate_blockers=(), changed_lines=4
    )
    return TriageRecord(snapshot=snapshot(), config=RepoConfig(), triage=result)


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

    def remove_sensitive(self, workdir: Path) -> tuple[str, ...]:
        assert workdir == WORKDIR
        self.removals.append((len(self.scanner.scans), len(self.reviewer.requests)))
        return self.removed

    async def head_of(self, workdir: Path) -> str:
        assert workdir == WORKDIR
        return self.head

    def service(self) -> ReviewService:
        return ReviewService(
            self.reviewer,
            self.scanner,
            remove_sensitive=self.remove_sensitive,
            head_of=self.head_of,
        )


def checkout(*, scan: SecretScanResult = CLEAN, review_error: Exception | None = None) -> Checkout:
    return Checkout(FakeSecretScanner(scan), FakeReviewer(report(finding()), error=review_error))


REVIEW_FAILED = UpstreamTimeoutError(Dependency.REVIEWER, "claude ran longer than 1800s")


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
            ),
        ),
    ],
    ids=["skipped", "leaks", "reviewer-failed", "completed"],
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
        (ReviewRun.NOT_RUN, {"removed_files": (".env",)}, "no files are removed when"),
        (
            ReviewRun.SKIPPED_SECRETS,
            {"leaks": (LEAK,), "removed_files": (".env",)},
            "no files are removed when",
        ),
    ],
)
def test_a_record_holds_only_the_fields_its_run_explains(
    run: ReviewRun, fields: dict[str, object], message: str
):
    with pytest.raises(ValueError, match=message):
        ReviewRecord.model_validate({"head_sha": HEAD_SHA, "run": run, **fields})
