"""Triage every labelled pull request, a few at a time, keeping one row per entry."""

import asyncio
from collections.abc import Iterable
from typing import Annotated, Protocol, Self

from loguru import logger
from pydantic import Field, model_validator

from tiered_review.benchmark.dataset import BenchmarkEntry
from tiered_review.core.errors import TieredReviewError
from tiered_review.core.models import Schema
from tiered_review.core.triage import TriageRecord

DEFAULT_CONCURRENCY = 4


class Triager(Protocol):
    async def triage(self, repository: str, number: int) -> TriageRecord:
        """Raises TieredReviewError when the pull request cannot be triaged."""
        ...


class BenchmarkRow(Schema):
    entry: BenchmarkEntry
    record: Annotated[TriageRecord | None, Field(description="None when triage failed")] = None
    error: Annotated[str | None, Field(description="Why triage failed")] = None

    @model_validator(mode="after")
    def _record_or_error(self) -> Self:
        if (self.record is None) == (self.error is None):
            raise ValueError("a row has either a record or an error, never both or neither")
        return self


async def run_benchmark(
    triager: Triager,
    entries: Iterable[BenchmarkEntry],
    *,
    concurrency: int = DEFAULT_CONCURRENCY,
) -> tuple[BenchmarkRow, ...]:
    """Triage each entry, at most `concurrency` at once; rows keep the entries' order."""
    limit = asyncio.Semaphore(concurrency)

    async def row(entry: BenchmarkEntry) -> BenchmarkRow:
        async with limit:
            return await _triage_one(triager, entry)

    return tuple(await asyncio.gather(*(row(entry) for entry in entries)))


async def _triage_one(triager: Triager, entry: BenchmarkEntry) -> BenchmarkRow:
    try:
        record = await triager.triage(entry.repository, entry.number)
    except TieredReviewError as error:
        # A measurement, not a review: one deleted pull request or rate-limited call must not
        # throw away the rest. The report counts every error row, so none goes unseen, and
        # anything other than our own errors is a bug and still stops the run.
        logger.warning("{}#{} not triaged: {}", entry.repository, entry.number, error)
        return BenchmarkRow(entry=entry, error=str(error))
    return BenchmarkRow(entry=entry, record=record)
