import pytest

from tests.builders import REPOSITORY
from tests.fakes import FakeLabelEditor
from tiered_review.core.labels import apply_tier_label
from tiered_review.core.models import Tier


@pytest.mark.parametrize(
    ("tier", "before", "after"),
    [
        (Tier.SIMPLE, {"tier:complex", "bug"}, {"tier:simple", "bug"}),
        (Tier.COMPLEX, {"tier:simple"}, {"tier:complex"}),
        (Tier.COMPLEX, {"tier:complex"}, {"tier:complex"}),
    ],
    ids=["complex to simple", "simple to complex", "already labelled"],
)
async def test_adds_the_tiers_label_and_removes_the_other(
    tier: Tier, before: set[str], after: set[str]
):
    labels = FakeLabelEditor(labels={(REPOSITORY, 7): set(before)})

    await apply_tier_label(labels, REPOSITORY, 7, tier)

    assert labels.labels == {(REPOSITORY, 7): after}
