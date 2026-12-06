"""The outcome of a review: the gate check's conclusion, approval and auto-merge.

GitHub treats a `neutral` check as passing, which gives the three conclusions their meaning:
- `failure`: the review found blocking problems, so the pull request must not merge yet;
- `neutral`: the review cannot vouch for the change, so nothing is blocked but a human must review;
- `success`: the review found nothing blocking and nothing else stops approval.

Only the unresolved-thread gate matters here, re-evaluated at post time because threads change
after triage. Drafts are skipped before any review runs, and GitHub's auto-merge already waits
for the other checks, so the draft and failed-check gates are not this module's concern.
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from tiered_review.core.gates import GateBlocker, GateKind
from tiered_review.core.models import (
    CheckConclusion,
    Finding,
    Probability,
    Schema,
    Severity,
    Tier,
)
from tiered_review.core.repo_config import Mode


class ReviewRun(StrEnum):
    COMPLETED = "completed"
    # The diff is unchanged since an approved review, so the model was not called again.
    CARRIED_OVER = "carried_over"
    FAILED = "failed"
    SKIPPED_SECRETS = "skipped_secrets"
    NOT_RUN = "not_run"


class DecisionInput(Schema):
    mode: Mode
    tier: Tier
    review_run: ReviewRun
    findings: Annotated[tuple[Finding, ...], Field(description="Already validated")]
    gate_blockers: Annotated[
        tuple[GateBlocker, ...], Field(description="Re-evaluated at post time")
    ]
    injection_probability: Annotated[
        Probability | None, Field(description="None when the classifier was unavailable")
    ]
    injection_threshold: Probability = 0.5
    review_rate_limited: Annotated[
        bool, Field(description="The failed review was refused by the API's rate limit")
    ] = False


_GATE_CONCLUSIONS = frozenset(
    {CheckConclusion.SUCCESS, CheckConclusion.FAILURE, CheckConclusion.NEUTRAL}
)


class Outcome(Schema):
    conclusion: CheckConclusion
    approve: bool
    enable_automerge: bool
    publish: Annotated[bool, Field(description="False in shadow mode: nothing is written")]
    reasons: Annotated[tuple[str, ...], Field(description="Shown in the check and walkthrough")]

    @model_validator(mode="after")
    def _is_consistent(self) -> Self:
        if self.conclusion not in _GATE_CONCLUSIONS:
            raise ValueError(f"the gate cannot conclude {self.conclusion}")
        if self.approve and self.conclusion is not CheckConclusion.SUCCESS:
            raise ValueError(f"cannot approve with conclusion {self.conclusion}")
        if self.enable_automerge and not self.approve:
            raise ValueError("cannot enable auto-merge without approving")
        return self


# The CLI retries the API itself, so a run that still hit the limit is left to a human to rerun.
REVIEW_RATE_LIMITED = "Anthropic API rate-limited; comment `@tiered-review review` to retry"

# A lookup rather than a branch, so a new ReviewRun fails loudly until it has a reason.
_RUN_REASONS: dict[ReviewRun, str | None] = {
    ReviewRun.COMPLETED: None,
    ReviewRun.CARRIED_OVER: None,
    ReviewRun.FAILED: "review failed",
    ReviewRun.SKIPPED_SECRETS: "review skipped: possible secrets in the diff",
    ReviewRun.NOT_RUN: "review did not run",
}


def decide(facts: DecisionInput) -> Outcome:
    """Blocking findings fail; anything the review cannot vouch for is neutral; else success."""
    # Shadow measures what the tool would do, so it decides as automerge and publishes nothing.
    mode = Mode.AUTOMERGE if facts.mode is Mode.SHADOW else facts.mode
    blocking = _blocking_reasons(facts.findings)
    unvouched = (
        *_run_reasons(facts.review_run, rate_limited=facts.review_rate_limited),
        *_injection_reasons(facts.injection_probability, facts.injection_threshold),
        *_thread_reasons(facts.gate_blockers),
        *_mode_reasons(mode),
    )
    approve = not blocking and not unvouched
    automerge = approve and facts.tier is Tier.SIMPLE and mode.allows(Mode.AUTOMERGE)
    return Outcome(
        conclusion=_conclusion(blocking=blocking, unvouched=unvouched),
        approve=approve,
        enable_automerge=automerge,
        publish=facts.mode is not Mode.SHADOW,
        reasons=(*blocking, *unvouched, *_complex_reasons(facts.tier, mode)),
    )


def _conclusion(*, blocking: tuple[str, ...], unvouched: tuple[str, ...]) -> CheckConclusion:
    if blocking:
        return CheckConclusion.FAILURE
    if unvouched:
        return CheckConclusion.NEUTRAL
    return CheckConclusion.SUCCESS


def _blocking_reasons(findings: tuple[Finding, ...]) -> tuple[str, ...]:
    count = sum(1 for finding in findings if finding.severity is Severity.BLOCKING)
    if count == 0:
        return ()
    noun = "finding" if count == 1 else "findings"
    return (f"{count} blocking {noun}",)


def _run_reasons(review_run: ReviewRun, *, rate_limited: bool) -> tuple[str, ...]:
    if review_run is ReviewRun.FAILED and rate_limited:
        return (REVIEW_RATE_LIMITED,)
    reason = _RUN_REASONS[review_run]
    return () if reason is None else (reason,)


def _injection_reasons(probability: float | None, threshold: float) -> tuple[str, ...]:
    # An unknown probability cannot vouch for the change, so it takes the careful path.
    if probability is None:
        return ("prompt-injection check unavailable",)
    if probability < threshold:
        return ()
    return (f"possible prompt injection ({probability:.2f}, threshold {threshold:.2f})",)


def _thread_reasons(gate_blockers: tuple[GateBlocker, ...]) -> tuple[str, ...]:
    # A human raised a concern; the review must not approve over it.
    return tuple(
        blocker.detail for blocker in gate_blockers if blocker.kind is GateKind.UNRESOLVED_THREADS
    )


def _mode_reasons(mode: Mode) -> tuple[str, ...]:
    if mode.allows(Mode.APPROVE):
        return ()
    return (f"mode {mode} does not approve",)


def _complex_reasons(tier: Tier, mode: Mode) -> tuple[str, ...]:
    if tier is Tier.SIMPLE or not mode.allows(Mode.AUTOMERGE):
        return ()
    return ("complex pull requests are never auto-merged",)
