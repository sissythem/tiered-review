import pytest
from pydantic import ValidationError

from tests.builders import finding, snapshot, verdict
from tiered_review.core.models import (
    ClassifierVerdict,
    PullRequestSnapshot,
    ReviewEffort,
    ReviewStatus,
    RiskTier,
)


def _verdict_with_effort(effort: dict[ReviewEffort, float]) -> ClassifierVerdict:
    return ClassifierVerdict(
        review_effort=effort,
        risk_tier={RiskTier.LOW: 1.0, RiskTier.MEDIUM: 0.0, RiskTier.HIGH: 0.0},
        review_status={ReviewStatus.CLEAN: 1.0, ReviewStatus.CHALLENGED: 0.0},
        safe_lane=0.5,
        reviewer_injection=0.0,
    )


class TestClassifierVerdict:
    def test_accepts_a_complete_distribution_within_rounding(self):
        effort = {
            ReviewEffort.LIGHT: 0.3333,
            ReviewEffort.NORMAL: 0.3333,
            ReviewEffort.DEEP: 0.3333,
        }

        assert _verdict_with_effort(effort).review_effort[ReviewEffort.LIGHT] == 0.3333

    def test_rejects_a_distribution_missing_an_option(self):
        with pytest.raises(ValidationError, match="missing options"):
            _verdict_with_effort({ReviewEffort.LIGHT: 0.5, ReviewEffort.NORMAL: 0.5})

    def test_rejects_a_distribution_that_does_not_sum_to_one(self):
        effort = {ReviewEffort.LIGHT: 0.5, ReviewEffort.NORMAL: 0.4, ReviewEffort.DEEP: 0.4}

        with pytest.raises(ValidationError, match=r"sum to 1\.3000"):
            _verdict_with_effort(effort)

    def test_rejects_an_empty_distribution(self):
        with pytest.raises(ValidationError, match="has no options"):
            _verdict_with_effort({})

    def test_rejects_a_probability_outside_zero_to_one(self):
        with pytest.raises(ValidationError):
            verdict(safe_lane=1.2)


class TestFinding:
    def test_accepts_a_single_line(self):
        assert finding(start_line=4, end_line=4).end_line == 4

    def test_rejects_a_range_that_ends_before_it_starts(self):
        with pytest.raises(ValidationError, match="before start_line"):
            finding(start_line=5, end_line=4)


class TestPullRequestSnapshot:
    @pytest.mark.parametrize("repository", ["octo", "octo/widgets/extra", "octo/wid gets"])
    def test_rejects_a_repository_that_is_not_owner_slash_name(self, repository: str):
        with pytest.raises(ValidationError):
            PullRequestSnapshot.model_validate(snapshot().model_dump() | {"repository": repository})
