import asyncio
from dataclasses import dataclass

import pytest

from tests.benchmark.rows import entry
from tests.builders import snapshot, verdict
from tests.fakes import (
    FakeClassifier,
    FakeCommentReader,
    FakePullRequestReader,
    FakeRepositoryFileReader,
)
from tiered_review.benchmark.runner import BenchmarkRow, Triager, run_benchmark
from tiered_review.core.errors import Dependency, UpstreamError
from tiered_review.core.models import Tier
from tiered_review.core.triage import TriageRecord, TriageService


@dataclass
class YieldingTriager:
    """Yields to the loop mid-call, recording how many calls were in flight at once."""

    service: Triager
    failing: frozenset[int] = frozenset()
    in_flight: int = 0
    peak: int = 0

    async def triage(self, repository: str, number: int) -> TriageRecord:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        # Every admitted call starts before the first finishes, so the peak is the limit.
        await asyncio.sleep(0)
        self.in_flight -= 1
        if number in self.failing:
            raise UpstreamError(Dependency.GITHUB, f"#{number} not found")
        return await self.service.triage(repository, 7)


_yielding: type[Triager] = YieldingTriager


def yielding(*, failing: frozenset[int] = frozenset()) -> YieldingTriager:
    service = TriageService(
        FakePullRequestReader.serving(snapshot()),
        FakeRepositoryFileReader(),
        FakeClassifier(verdict()),
        FakeCommentReader(),
        own_check="tiered-review",
    )
    return YieldingTriager(service, failing=failing)


async def run(
    triager: YieldingTriager, numbers: range, concurrency: int
) -> tuple[BenchmarkRow, ...]:
    entries = [entry(Tier.SIMPLE, number) for number in numbers]
    return await run_benchmark(triager, entries, concurrency=concurrency)


@pytest.mark.parametrize(("concurrency", "peak"), [(1, 1), (4, 4), (20, 10)])
async def test_triages_no_more_than_the_limit_at_once(concurrency: int, peak: int):
    triager = yielding()

    rows = await run(triager, range(1, 11), concurrency)

    assert triager.peak == peak
    assert [row.entry.number for row in rows] == list(range(1, 11))
    assert all(row.record is not None for row in rows)


async def test_records_a_failed_pull_request_as_an_error_row_and_carries_on():
    rows = await run(yielding(failing=frozenset({2})), range(1, 4), concurrency=4)

    assert [row.error for row in rows] == [None, "github: #2 not found", None]
    assert rows[1].record is None


async def test_a_bug_still_stops_the_run():
    triager = TriageService(
        FakePullRequestReader(),  # serves nothing, so the lookup itself fails
        FakeRepositoryFileReader(),
        FakeClassifier(verdict()),
        FakeCommentReader(),
        own_check="tiered-review",
    )

    with pytest.raises(KeyError):
        await run_benchmark(triager, [entry(Tier.SIMPLE)])


def test_a_row_holds_a_record_or_an_error():
    with pytest.raises(ValueError, match="either a record or an error"):
        BenchmarkRow(entry=entry(Tier.SIMPLE))
