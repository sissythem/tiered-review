"""The tier decision: simple only when the classifier is confident and nothing in code objects."""

import math
from enum import StrEnum
from typing import Annotated

from pydantic import Field

from tiered_review.core.gates import GateBlocker
from tiered_review.core.lockfiles import is_lockfile
from tiered_review.core.models import (
    ClassifierVerdict,
    Probability,
    PullRequestSnapshot,
    ReviewEffort,
    RiskTier,
    Schema,
    Tier,
)
from tiered_review.core.policy import Disqualifier

# There is deliberately no label that forces simple: that would let anyone skip the review.
FORCE_COMPLEX_LABEL = "tiered-review:complex"


class ClassifierOutage(StrEnum):
    """Why there is no verdict, worded as the tier reason humans read."""

    UNAVAILABLE = "classifier unavailable"
    RATE_LIMITED = "classifier rate-limited (OpenRouter)"


class TierSettings(Schema):
    threshold: Probability = 0.8
    max_changed_lines: Annotated[
        int, Field(ge=1, description="Additions plus deletions, not counting lockfiles")
    ] = 200


class TriageResult(Schema):
    tier: Tier
    reasons: Annotated[tuple[str, ...], Field(description="Why it is complex; empty when simple")]
    verdict: Annotated[ClassifierVerdict | None, Field(description="None when degraded")]
    disqualifiers: tuple[Disqualifier, ...]
    gate_blockers: tuple[GateBlocker, ...]
    changed_lines: int


def decide_tier(
    snapshot: PullRequestSnapshot,
    *,
    verdict: ClassifierVerdict | None,
    disqualifiers: tuple[Disqualifier, ...],
    gate_blockers: tuple[GateBlocker, ...],
    settings: TierSettings,
    outage: ClassifierOutage = ClassifierOutage.UNAVAILABLE,
) -> TriageResult:
    """Simple only when every check passes; otherwise complex, listing every reason.

    `outage` names why `verdict` is missing; it is ignored when there is a verdict.
    """
    lines = changed_lines(snapshot)
    reasons = (
        *_verdict_reasons(verdict, settings.threshold, outage),
        *_disqualifier_reasons(disqualifiers),
        *_gate_reasons(gate_blockers),
        *_size_reasons(lines, settings.max_changed_lines),
        *_label_reasons(snapshot.labels),
    )
    return TriageResult(
        tier=Tier.COMPLEX if reasons else Tier.SIMPLE,
        reasons=reasons,
        verdict=verdict,
        disqualifiers=disqualifiers,
        gate_blockers=gate_blockers,
        changed_lines=lines,
    )


def changed_lines(snapshot: PullRequestSnapshot) -> int:
    """Additions plus deletions, leaving out lockfiles, whose size says nothing about risk."""
    return sum(
        file.additions + file.deletions for file in snapshot.files if not is_lockfile(file.path)
    )


def _verdict_reasons(
    verdict: ClassifierVerdict | None, threshold: float, outage: ClassifierOutage
) -> tuple[str, ...]:
    if verdict is None:
        return (outage.value,)
    confidences = (
        ("review effort light", verdict.review_effort[ReviewEffort.LIGHT]),
        ("risk low", verdict.risk_tier[RiskTier.LOW]),
        ("safe lane", verdict.safe_lane),
    )
    return tuple(
        f"{name} only {_floor_to_hundredths(probability):.2f} (needs {threshold:.2f})"
        for name, probability in confidences
        if probability < threshold
    )


def _floor_to_hundredths(probability: float) -> float:
    """Round down, so a shortfall never displays as reaching the threshold."""
    return math.floor(probability * 100) / 100


def _disqualifier_reasons(disqualifiers: tuple[Disqualifier, ...]) -> tuple[str, ...]:
    return tuple(f"{d.path} touches {d.reason}" for d in disqualifiers)


def _gate_reasons(gate_blockers: tuple[GateBlocker, ...]) -> tuple[str, ...]:
    return tuple(blocker.detail for blocker in gate_blockers)


def _size_reasons(lines: int, limit: int) -> tuple[str, ...]:
    if lines <= limit:
        return ()
    return (f"{lines} changed lines (limit {limit})",)


def _label_reasons(labels: frozenset[str]) -> tuple[str, ...]:
    if FORCE_COMPLEX_LABEL not in labels:
        return ()
    return (f"labelled {FORCE_COMPLEX_LABEL}",)
