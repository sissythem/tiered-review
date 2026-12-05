"""Small constructors for valid domain objects; override only what a test is about."""

from tiered_review.core.decide import DecisionInput, ReviewRun
from tiered_review.core.gates import GateBlocker
from tiered_review.core.incremental import PlanKind, ReviewPlan
from tiered_review.core.models import (
    ChangedFile,
    CheckConclusion,
    CheckRun,
    ClassifierVerdict,
    Dimension,
    FileStatus,
    Finding,
    PullRequestSnapshot,
    ReviewEffort,
    ReviewReport,
    ReviewStatus,
    ReviewThread,
    RiskTier,
    Severity,
    Tier,
)
from tiered_review.core.repo_config import Mode
from tiered_review.core.reviewing import ReviewRecord
from tiered_review.render.marker import ReviewState

REPOSITORY = "octo/widgets"
HEAD_SHA = "a" * 40
BASE_SHA = "b" * 40
PATCH_ID = "f" * 40


def changed_file(
    path: str = "src/app.py",
    *,
    additions: int = 3,
    deletions: int = 1,
    previous_path: str | None = None,
) -> ChangedFile:
    return ChangedFile(
        path=path,
        status=FileStatus.MODIFIED if previous_path is None else FileStatus.RENAMED,
        previous_path=previous_path,
        additions=additions,
        deletions=deletions,
        patch="@@ -1,1 +1,3 @@\n-old\n+new\n+newer\n+newest",
    )


def snapshot(
    *files: ChangedFile, draft: bool = False, labels: frozenset[str] = frozenset()
) -> PullRequestSnapshot:
    return PullRequestSnapshot(
        repository=REPOSITORY,
        number=7,
        title="Fix the widget count",
        author="alice",
        author_is_bot=False,
        draft=draft,
        labels=labels,
        base_ref="main",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        files=files or (changed_file(),),
    )


def verdict(
    *, light: float = 0.9, low: float = 0.9, safe_lane: float = 0.9, injection: float = 0.01
) -> ClassifierVerdict:
    """A verdict whose headline probabilities are set; the rest of each distribution is split."""
    return ClassifierVerdict(
        review_effort={
            ReviewEffort.LIGHT: light,
            ReviewEffort.NORMAL: (1 - light) / 2,
            ReviewEffort.DEEP: (1 - light) / 2,
        },
        risk_tier={RiskTier.LOW: low, RiskTier.MEDIUM: (1 - low) / 2, RiskTier.HIGH: (1 - low) / 2},
        review_status={ReviewStatus.CLEAN: 0.8, ReviewStatus.CHALLENGED: 0.2},
        safe_lane=safe_lane,
        reviewer_injection=injection,
    )


def finding(
    *, severity: Severity = Severity.SUGGESTION, start_line: int = 1, end_line: int = 1
) -> Finding:
    return Finding(
        dimension=Dimension.CORRECTNESS,
        severity=severity,
        path="src/app.py",
        start_line=start_line,
        end_line=end_line,
        title="Off-by-one in the count",
        body="The loop stops one widget early.",
    )


def report(*findings: Finding) -> ReviewReport:
    return ReviewReport(findings=findings, model="claude-sonnet-5-5", cost_usd=0.02)


def thread(*, resolved: bool = False, bot: bool = False) -> ReviewThread:
    return ReviewThread(
        author="ci-helper[bot]" if bot else "bob", author_is_bot=bot, resolved=resolved
    )


def check(name: str = "tests", conclusion: CheckConclusion = CheckConclusion.SUCCESS) -> CheckRun:
    return CheckRun(name=name, conclusion=conclusion)


def snapshot_with(
    *,
    threads: tuple[ReviewThread, ...] = (),
    checks: tuple[CheckRun, ...] = (),
    draft: bool = False,
) -> PullRequestSnapshot:
    """The default snapshot, carrying review threads and check runs."""
    return snapshot(draft=draft).model_copy(update={"threads": threads, "checks": checks})


def patched_file(
    path: str,
    patch: str | None,
    *,
    status: FileStatus = FileStatus.MODIFIED,
    previous_path: str | None = None,
) -> ChangedFile:
    return ChangedFile(
        path=path,
        status=status,
        previous_path=previous_path,
        additions=1,
        deletions=1,
        patch=patch,
    )


def review_state(
    *,
    tier: Tier = Tier.SIMPLE,
    reviewed: bool = True,
    patch_id: str | None = None,
    approved: bool = False,
) -> ReviewState:
    return ReviewState(
        head_sha=HEAD_SHA,
        base_sha=BASE_SHA,
        tier=tier,
        reviewed=reviewed,
        patch_id=patch_id,
        approved=approved,
    )


def finding_at(path: str, title: str, *, severity: Severity = Severity.BLOCKING) -> Finding:
    return finding(severity=severity, start_line=12, end_line=14).model_copy(
        update={"path": path, "title": title}
    )


def decision_input(
    *,
    mode: Mode = Mode.AUTOMERGE,
    tier: Tier = Tier.SIMPLE,
    review_run: ReviewRun = ReviewRun.COMPLETED,
    findings: tuple[Finding, ...] = (),
    gate_blockers: tuple[GateBlocker, ...] = (),
    injection_probability: float | None = 0.01,
) -> DecisionInput:
    """Everything fine: a completed, clean review of a simple pull request in automerge mode."""
    return DecisionInput(
        mode=mode,
        tier=tier,
        review_run=review_run,
        findings=findings,
        gate_blockers=gate_blockers,
        injection_probability=injection_probability,
    )


def finding_on(
    path: str,
    start_line: int,
    end_line: int | None = None,
    *,
    severity: Severity = Severity.SUGGESTION,
    title: str = "Off-by-one in the count",
) -> Finding:
    end = start_line if end_line is None else end_line
    return finding(severity=severity, start_line=start_line, end_line=end).model_copy(
        update={"path": path, "title": title}
    )


def completed_review(*findings: Finding, head_sha: str = HEAD_SHA) -> ReviewRecord:
    """A full review of the head that completed with these findings."""
    return ReviewRecord(
        head_sha=head_sha,
        run=ReviewRun.COMPLETED,
        report=report(*findings),
        plan=ReviewPlan(kind=PlanKind.FULL, reason="first review"),
        patch_id=PATCH_ID,
    )
