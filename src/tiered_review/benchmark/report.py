"""Score the rows against the human labels. Pure: rows in, report out."""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from enum import StrEnum
from typing import Annotated

from pydantic import Field

from tiered_review.benchmark.dataset import BenchmarkEntry
from tiered_review.benchmark.runner import BenchmarkRow
from tiered_review.core.models import Schema, Tier
from tiered_review.core.tier import FORCE_COMPLEX_LABEL
from tiered_review.core.triage import TriageRecord


class DecidingFactor(StrEnum):
    POLICY = "policy"
    GATES = "gates"
    SIZE = "size"
    LABEL = "label"
    CLASSIFIER_UNAVAILABLE = "classifier_unavailable"
    CLASSIFIER = "classifier"


class PullRef(Schema):
    repository: str
    number: int
    note: str


class ConfusionMatrix(Schema):
    """Predicted tier against the human label, for the pull requests triage decided."""

    true_simple: int = 0
    false_simple: Annotated[int, Field(description="Called simple, labelled complex")] = 0
    false_complex: Annotated[int, Field(description="Called complex, labelled simple")] = 0
    true_complex: int = 0


class BenchmarkReport(Schema):
    entries: int
    triaged: int
    skipped: int
    errors: int
    confusion: ConfusionMatrix
    false_simple_rate: Annotated[
        float | None, Field(description="Share of simple calls labelled complex; None if none")
    ]
    false_complex_rate: Annotated[
        float | None, Field(description="Share of complex calls labelled simple; None if none")
    ]
    false_simples: tuple[PullRef, ...]
    deciding_factors: Mapping[DecidingFactor, int]
    classifier_unavailable: int
    estimated_cost_usd: Annotated[
        float | None, Field(description="Answered classifier calls times the given price")
    ]


def deciding_factor(record: TriageRecord) -> DecidingFactor:
    """What settled the tier. A deterministic rule forces complex whatever the classifier says,
    so the first rule that holds decided; only without one did the classifier decide."""
    if record.triage is None:
        raise ValueError("a skipped record has no deciding factor")
    result = record.triage
    if result.disqualifiers:
        return DecidingFactor.POLICY
    if result.gate_blockers:
        return DecidingFactor.GATES
    if result.changed_lines > record.config.tier.max_changed_lines:
        return DecidingFactor.SIZE
    if FORCE_COMPLEX_LABEL in record.snapshot.labels:
        return DecidingFactor.LABEL
    if result.verdict is None:
        return DecidingFactor.CLASSIFIER_UNAVAILABLE
    return DecidingFactor.CLASSIFIER


def build_report(
    rows: Iterable[BenchmarkRow], *, cost_per_call_usd: float | None = None
) -> BenchmarkReport:
    rows = tuple(rows)
    decided = tuple(_decided(rows))
    outcomes = Counter((tier, entry.label) for entry, _, tier in decided)
    confusion = ConfusionMatrix(
        true_simple=outcomes[Tier.SIMPLE, Tier.SIMPLE],
        false_simple=outcomes[Tier.SIMPLE, Tier.COMPLEX],
        false_complex=outcomes[Tier.COMPLEX, Tier.SIMPLE],
        true_complex=outcomes[Tier.COMPLEX, Tier.COMPLEX],
    )
    factors = Counter(deciding_factor(record) for _, record, _ in decided)
    unavailable = sum(1 for _, record, _ in decided if record.classifier_error is not None)
    return BenchmarkReport(
        entries=len(rows),
        triaged=len(decided),
        skipped=sum(1 for row in rows if row.record is not None and row.record.skipped),
        errors=sum(1 for row in rows if row.error is not None),
        confusion=confusion,
        false_simple_rate=_rate(confusion.false_simple, confusion.true_simple),
        false_complex_rate=_rate(confusion.false_complex, confusion.true_complex),
        false_simples=tuple(
            PullRef(repository=entry.repository, number=entry.number, note=entry.note)
            for entry, _, tier in decided
            if (tier, entry.label) == (Tier.SIMPLE, Tier.COMPLEX)
        ),
        deciding_factors={factor: factors[factor] for factor in DecidingFactor},
        classifier_unavailable=unavailable,
        # A call that failed after its retries is assumed unbilled.
        estimated_cost_usd=None
        if cost_per_call_usd is None
        else (len(decided) - unavailable) * cost_per_call_usd,
    )


def _decided(
    rows: Iterable[BenchmarkRow],
) -> Iterator[tuple[BenchmarkEntry, TriageRecord, Tier]]:
    """The rows triage gave a tier, leaving out errors and skips."""
    for row in rows:
        if row.record is not None and row.record.triage is not None:
            yield row.entry, row.record, row.record.triage.tier


def _rate(wrong: int, right: int) -> float | None:
    total = wrong + right
    return wrong / total if total else None


def exceeds_false_simple(report: BenchmarkReport, limit: float) -> bool:
    """True when the false-simple rate is above `limit`. No simple calls means no excess."""
    return report.false_simple_rate is not None and report.false_simple_rate > limit
