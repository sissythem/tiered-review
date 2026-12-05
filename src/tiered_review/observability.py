"""Logging for CI: readable lines by default, one JSON object per line for log collectors.

Logs carry identifiers, tiers and reasons only. Secrets, pull request bodies and diffs stay out.
"""

import sys
from collections.abc import Generator
from contextlib import contextmanager
from enum import StrEnum
from typing import TextIO, assert_never

from loguru import logger

from tiered_review.core.triage import TriageRecord

_TEXT_FORMAT = "{time:HH:mm:ss} {level: <7} {message}"


class LogFormat(StrEnum):
    TEXT = "text"
    JSON = "json"


def configure_logging(log_format: LogFormat, sink: TextIO | None = None) -> None:
    """Send INFO and above to `sink`, stderr by default, replacing any earlier set-up."""
    # Resolved per call, so a caller that swaps sys.stderr (a test runner) is honoured.
    target = sys.stderr if sink is None else sink
    logger.remove()
    match log_format:
        case LogFormat.TEXT:
            logger.add(target, level="INFO", format=_TEXT_FORMAT)
        case LogFormat.JSON:
            logger.add(target, level="INFO", serialize=True)
        case _:
            assert_never(log_format)


@contextmanager
def run_context(repository: str, number: int) -> Generator[None]:
    """Tag every log line inside the block with the pull request it is about."""
    with logger.contextualize(repository=repository, number=number):
        logger.info("triage of {}#{} started", repository, number)
        yield


def log_outcome(record: TriageRecord) -> None:
    if record.classifier_error is not None:
        logger.warning(
            "classifier unavailable, taking the careful path: {}", record.classifier_error
        )
    if record.skipped is not None:
        logger.bind(skipped=record.skipped).info("skipped: {}", record.skipped)
    if record.triage is not None:
        reasons = record.triage.reasons
        logger.bind(tier=record.triage.tier, reasons=reasons).info(
            "tier {}: {}", record.triage.tier, "; ".join(reasons) or "every check passed"
        )
