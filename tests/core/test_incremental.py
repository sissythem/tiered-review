from typing import NamedTuple

import pytest

from tests.builders import HEAD_SHA, review_state
from tiered_review.core.incremental import PlanKind, ReviewPlan, plan_review
from tiered_review.core.models import Tier
from tiered_review.render.marker import ReviewState

NEW_HEAD = "c" * 40
PATCH = "p-same"
OTHER_PATCH = "p-other"


class Push(NamedTuple):
    """What the new run knows about the head it is asked to review."""

    tier: Tier = Tier.SIMPLE
    head_sha: str = NEW_HEAD
    patch_id: str = OTHER_PATCH
    previous_head_is_ancestor: bool = True


def full(reason: str) -> ReviewPlan:
    return ReviewPlan(kind=PlanKind.FULL, reason=reason)


def incremental(reason: str) -> ReviewPlan:
    return ReviewPlan(kind=PlanKind.INCREMENTAL, review_base=HEAD_SHA, reason=reason)


@pytest.mark.parametrize(
    ("previous", "push", "expected"),
    [
        pytest.param(None, Push(), full("first review"), id="no-previous-state"),
        pytest.param(
            review_state(reviewed=False, patch_id=PATCH, approved=True),
            Push(patch_id=PATCH),
            full("first review"),
            id="previous-run-was-triage-only",
        ),
        pytest.param(
            review_state(tier=Tier.SIMPLE, patch_id=PATCH, approved=True),
            Push(tier=Tier.COMPLEX, patch_id=PATCH),
            full("tier changed"),
            id="tier-change-beats-unchanged-diff",
        ),
        pytest.param(
            review_state(patch_id=PATCH, approved=True),
            Push(patch_id=PATCH, previous_head_is_ancestor=False),
            ReviewPlan(kind=PlanKind.CARRY_OVER, reason="diff unchanged since the last approval"),
            id="rebase-after-approval-carries-over",
        ),
        pytest.param(
            review_state(patch_id=PATCH, approved=False),
            Push(patch_id=PATCH, previous_head_is_ancestor=False),
            full("diff unchanged but not previously approved"),
            id="rebase-after-rejection-is-re-reviewed",
        ),
        pytest.param(
            review_state(patch_id=PATCH, approved=True),
            Push(head_sha=HEAD_SHA),
            full("same head reviewed again"),
            id="same-head-is-not-an-empty-range",
        ),
        pytest.param(
            review_state(patch_id=PATCH),
            Push(),
            incremental(f"new commits since {HEAD_SHA[:7]}"),
            id="new-commits-on-top",
        ),
        pytest.param(
            review_state(tier=Tier.COMPLEX, patch_id=PATCH),
            Push(tier=Tier.COMPLEX),
            incremental(
                f"new commits since {HEAD_SHA[:7]}; "
                "cross-cutting effects on earlier commits may be missed"
            ),
            id="new-commits-on-a-complex-pull-request-warn",
        ),
        pytest.param(
            review_state(patch_id=None, approved=True),
            Push(patch_id=PATCH, previous_head_is_ancestor=False),
            full("history rewritten"),
            id="force-push-rewrote-history",
        ),
    ],
)
def test_plans_the_cheapest_sufficient_review(
    previous: ReviewState | None, push: Push, expected: ReviewPlan
):
    plan = plan_review(
        previous,
        tier=push.tier,
        head_sha=push.head_sha,
        patch_id=push.patch_id,
        previous_head_is_ancestor=push.previous_head_is_ancestor,
    )

    assert plan == expected


@pytest.mark.parametrize(
    ("kind", "review_base"),
    [(PlanKind.INCREMENTAL, None), (PlanKind.FULL, HEAD_SHA), (PlanKind.CARRY_OVER, HEAD_SHA)],
)
def test_a_plan_has_a_base_exactly_when_it_is_incremental(kind: PlanKind, review_base: str | None):
    with pytest.raises(ValueError, match="review_base"):
        ReviewPlan(kind=kind, review_base=review_base, reason="r")
