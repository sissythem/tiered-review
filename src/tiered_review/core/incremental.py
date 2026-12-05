"""Whether a push needs a full review, a review of its new commits only, or none at all.

The walkthrough marker records what the previous run covered. From it and the new head:
- a rebase that leaves the diff unchanged has the same `git patch-id --stable` over
  base...head, so an earlier approval carries over without another review;
- commits added on top of the reviewed head are reviewed over the new range only;
- anything else (no earlier review, a tier change, rewritten history) is reviewed in full.

An incremental review sees only the new range, so on the complex tier the architecture and
coherence dimensions may miss effects that cut across the earlier commits. That trade is
accepted to keep pushes cheap, and the reason shown to humans says so.
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from tiered_review.core.models import Schema, Tier
from tiered_review.render.marker import ReviewState

_SHORT_SHA = 7


class PlanKind(StrEnum):
    FULL = "full"
    INCREMENTAL = "incremental"
    CARRY_OVER = "carry_over"


class ReviewPlan(Schema):
    kind: PlanKind
    review_base: Annotated[
        str | None, Field(description="The previous head for incremental, None otherwise")
    ] = None
    reason: Annotated[str, Field(min_length=1, description="Shown in the walkthrough")]

    @model_validator(mode="after")
    def _base_only_when_incremental(self) -> Self:
        if (self.kind is PlanKind.INCREMENTAL) != (self.review_base is not None):
            raise ValueError("review_base is set exactly when the plan is incremental")
        return self


def plan_review(
    previous: ReviewState | None,
    *,
    tier: Tier,
    head_sha: str,
    patch_id: str,
    previous_head_is_ancestor: bool,
) -> ReviewPlan:
    """The cheapest review that still covers everything the previous run did not vouch for."""
    if previous is None or not previous.reviewed:
        return ReviewPlan(kind=PlanKind.FULL, reason="first review")
    if previous.tier is not tier:
        return ReviewPlan(kind=PlanKind.FULL, reason="tier changed")
    if previous.patch_id == patch_id:
        return _unchanged_diff_plan(approved=previous.approved)
    # Git counts a commit as its own ancestor, and an empty range would vouch for nothing.
    if previous.head_sha == head_sha:
        return ReviewPlan(kind=PlanKind.FULL, reason="same head reviewed again")
    if previous_head_is_ancestor:
        return ReviewPlan(
            kind=PlanKind.INCREMENTAL,
            review_base=previous.head_sha,
            reason=_incremental_reason(previous.head_sha, tier),
        )
    return ReviewPlan(kind=PlanKind.FULL, reason="history rewritten")


def _unchanged_diff_plan(*, approved: bool) -> ReviewPlan:
    # Only an approval may carry over; a rejection must be re-evaluated by a new run.
    if approved:
        return ReviewPlan(kind=PlanKind.CARRY_OVER, reason="diff unchanged since the last approval")
    return ReviewPlan(kind=PlanKind.FULL, reason="diff unchanged but not previously approved")


def _incremental_reason(previous_head: str, tier: Tier) -> str:
    reason = f"new commits since {previous_head[:_SHORT_SHA]}"
    if tier is Tier.COMPLEX:
        return f"{reason}; cross-cutting effects on earlier commits may be missed"
    return reason
