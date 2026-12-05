"""Benchmark rows for the report tests; override only what a test is about."""

from tests.builders import changed_file, snapshot, verdict
from tiered_review.benchmark.dataset import BenchmarkEntry
from tiered_review.benchmark.runner import BenchmarkRow
from tiered_review.core.gates import GateBlocker, GateKind
from tiered_review.core.models import ChangedFile, ClassifierVerdict, Tier
from tiered_review.core.policy import Disqualifier
from tiered_review.core.repo_config import RepoConfig
from tiered_review.core.tier import TierSettings, decide_tier
from tiered_review.core.triage import SkipReason, TriageRecord

UNSURE = verdict(safe_lane=0.5)
CI_FILE = Disqualifier(path=".github/workflows/ci.yml", reason="CI and automation config")
FAILED_CHECK = GateBlocker(kind=GateKind.FAILED_CHECKS, detail="check tests failed")


def entry(label: Tier, number: int = 1, note: str = "") -> BenchmarkEntry:
    return BenchmarkEntry(repository="octo/widgets", number=number, label=label, note=note)


def triaged(
    label: Tier,
    *,
    number: int = 1,
    note: str = "",
    answer: ClassifierVerdict | None = verdict(),  # noqa: B008
    files: tuple[ChangedFile, ...] = (),
    disqualifiers: tuple[Disqualifier, ...] = (),
    gate_blockers: tuple[GateBlocker, ...] = (),
    labels: frozenset[str] = frozenset(),
) -> BenchmarkRow:
    """A row whose tier comes from the real decide_tier, so every factor is consistent."""
    pull = snapshot(*files, labels=labels)
    result = decide_tier(
        pull,
        verdict=answer,
        disqualifiers=disqualifiers,
        gate_blockers=gate_blockers,
        settings=TierSettings(),
    )
    record = TriageRecord(
        snapshot=pull,
        config=RepoConfig(),
        triage=result,
        classifier_error=None if answer is not None else "classifier: timed out",
    )
    return BenchmarkRow(entry=entry(label, number, note), record=record)


def skipped(label: Tier) -> BenchmarkRow:
    record = TriageRecord(snapshot=snapshot(), config=RepoConfig(), skipped=SkipReason.BOT_AUTHOR)
    return BenchmarkRow(entry=entry(label), record=record)


def failed(label: Tier) -> BenchmarkRow:
    return BenchmarkRow(entry=entry(label), error="github: not found")


def big_file() -> ChangedFile:
    return changed_file(additions=500)
