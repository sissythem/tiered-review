"""The tier label: the one place that decides which label marks which tier.

The label job writes it as soon as triage finishes, and post writes it again at the end. Both
call `apply_tier_label`, which is idempotent, so whichever runs last leaves the same state.
"""

from tiered_review.core.models import Tier
from tiered_review.core.protocols import LabelEditor
from tiered_review.core.repo_config import Mode
from tiered_review.core.triage import TriageRecord

# The bot's own record of the tier. These must differ from FORCE_COMPLEX_LABEL, the human
# override: were the bot to add that one, the next run would read it as a human forcing complex.
TIER_LABELS = {Tier.SIMPLE: "tier:simple", Tier.COMPLEX: "tier:complex"}


async def apply_tier_label(labels: LabelEditor, repository: str, number: int, tier: Tier) -> None:
    """Add the tier's label and remove the other.

    Raises UpstreamError when GitHub fails or refuses a write.
    """
    # Both are set on every run, so a push that changes the tier also changes the label.
    await labels.add_label(repository, number, label=TIER_LABELS[tier])
    for other, label in TIER_LABELS.items():
        if other is not tier:
            await labels.remove_label(repository, number, label=label)


async def label_triaged(labels: LabelEditor, record: TriageRecord) -> Tier | None:
    """Label the pull request with its triaged tier; return the tier, or None if nothing was
    written because the pull request was skipped or the mode is shadow.

    Raises UpstreamError when GitHub fails or refuses a write.
    """
    # Shadow writes nothing, and a skipped pull request keeps whatever labels it had.
    if record.triage is None or not record.config.mode.allows(Mode.COMMENT):
        return None
    pull = record.snapshot
    await apply_tier_label(labels, pull.repository, pull.number, record.triage.tier)
    return record.triage.tier
