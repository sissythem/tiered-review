"""The domain vocabulary: what a pull request, a triage verdict and a finding are."""

import math
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

Probability = Annotated[float, Field(ge=0.0, le=1.0)]
LineNumber = Annotated[int, Field(ge=1)]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Tier(StrEnum):
    SIMPLE = "simple"
    COMPLEX = "complex"


class FileStatus(StrEnum):
    ADDED = "added"
    MODIFIED = "modified"
    REMOVED = "removed"
    RENAMED = "renamed"


class CheckConclusion(StrEnum):
    PENDING = "pending"
    SUCCESS = "success"
    FAILURE = "failure"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    ACTION_REQUIRED = "action_required"
    NEUTRAL = "neutral"
    SKIPPED = "skipped"


class ChangedFile(Schema):
    path: Annotated[str, Field(min_length=1)]
    status: FileStatus
    additions: Annotated[int, Field(ge=0)]
    deletions: Annotated[int, Field(ge=0)]
    patch: Annotated[
        str | None, Field(description="Unified diff; None when GitHub omits it (binary, too big)")
    ] = None
    previous_path: str | None = None


class ReviewThread(Schema):
    author: str
    author_is_bot: bool
    resolved: bool


class CheckRun(Schema):
    name: str
    conclusion: CheckConclusion


class PullRequestSnapshot(Schema):
    """Everything triage and review need, read once and pinned to one head commit."""

    repository: Annotated[str, Field(pattern=r"^[\w.-]+/[\w.-]+$")]
    number: Annotated[int, Field(ge=1)]
    title: str
    body: str = ""
    author: str
    author_is_bot: bool
    draft: bool
    labels: frozenset[str] = frozenset()
    base_ref: str
    base_sha: str
    head_sha: str
    files: tuple[ChangedFile, ...]
    threads: tuple[ReviewThread, ...] = ()
    checks: tuple[CheckRun, ...] = ()


class ReviewEffort(StrEnum):
    LIGHT = "light"
    NORMAL = "normal"
    DEEP = "deep"


class RiskTier(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ReviewStatus(StrEnum):
    CLEAN = "clean"
    CHALLENGED = "challenged"


_SUM_TOLERANCE = 1e-3


def _require_distribution[E: StrEnum](name: str, probabilities: Mapping[E, float]) -> None:
    if not probabilities:
        raise ValueError(f"{name} has no options")
    options = type(next(iter(probabilities)))
    missing = set(options) - probabilities.keys()
    if missing:
        raise ValueError(f"{name} is missing options: {sorted(missing)}")
    total = math.fsum(probabilities.values())
    if not math.isclose(total, 1.0, abs_tol=_SUM_TOLERANCE):
        raise ValueError(f"{name} probabilities sum to {total:.4f}, not 1")


class ClassifierVerdict(Schema):
    """Calibrated answers to the triage questions. Every option has a probability."""

    review_effort: Mapping[ReviewEffort, Probability]
    risk_tier: Mapping[RiskTier, Probability]
    review_status: Mapping[ReviewStatus, Probability]
    safe_lane: Annotated[Probability, Field(description="P(no human needs to look)")]
    reviewer_injection: Annotated[Probability, Field(description="P(text aimed at the reviewer)")]

    @model_validator(mode="after")
    def _distributions_are_complete(self) -> Self:
        _require_distribution("review_effort", self.review_effort)
        _require_distribution("risk_tier", self.risk_tier)
        _require_distribution("review_status", self.review_status)
        return self


class Dimension(StrEnum):
    INTENT = "intent"
    CORRECTNESS = "correctness"
    TESTS = "tests"
    STANDARDS = "standards"
    DESIGN = "design"
    RETRIES = "retries"
    ARCHITECTURE = "architecture"
    COHERENCE = "coherence"


class Severity(StrEnum):
    BLOCKING = "blocking"
    SUGGESTION = "suggestion"
    NIT = "nit"


class Finding(Schema):
    dimension: Dimension
    severity: Severity
    path: Annotated[str, Field(min_length=1)]
    start_line: LineNumber
    end_line: LineNumber
    title: Annotated[str, Field(min_length=1, max_length=120)]
    body: Annotated[str, Field(min_length=1)]
    suggestion: Annotated[
        str | None, Field(description="Replacement for the lines, posted as a suggestion")
    ] = None

    @model_validator(mode="after")
    def _range_is_ordered(self) -> Self:
        if self.end_line < self.start_line:
            raise ValueError(f"end_line {self.end_line} is before start_line {self.start_line}")
        return self


class ReviewRequest(Schema):
    snapshot: PullRequestSnapshot
    tier: Tier
    review_base: Annotated[
        str | None, Field(description="Commit to diff from; None means the pull request's base")
    ] = None


class ReviewReport(Schema):
    findings: tuple[Finding, ...]
    model: str
    cost_usd: Annotated[float, Field(ge=0.0)]


class SecretLeak(Schema):
    # Where the secret is and which rule caught it, never the secret itself: this model may be
    # logged or posted, and the value must not travel any further than it already has.
    path: Annotated[str, Field(min_length=1)]
    line: LineNumber
    rule: Annotated[str, Field(min_length=1)]


class SecretScanResult(Schema):
    leaks: tuple[SecretLeak, ...]


_CHECK_REPORT_CONCLUSIONS = frozenset(
    {CheckConclusion.SUCCESS, CheckConclusion.FAILURE, CheckConclusion.NEUTRAL}
)


class CheckReport(Schema):
    """A completed check run to publish. The summary's length limit belongs to the adapter."""

    name: Annotated[str, Field(min_length=1)]
    conclusion: CheckConclusion
    title: Annotated[str, Field(min_length=1, max_length=255)]
    summary: str

    @model_validator(mode="after")
    def _conclusion_is_final(self) -> Self:
        if self.conclusion not in _CHECK_REPORT_CONCLUSIONS:
            raise ValueError(f"a published check cannot conclude {self.conclusion.value!r}")
        return self


class MarkedComment(Schema):
    """A pull request comment carrying a marker. Anyone can write one, so check the author."""

    body: str
    author: Annotated[str | None, Field(description="The login; None for a deleted account")]
