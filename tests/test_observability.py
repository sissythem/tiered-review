import io
import json
from collections.abc import Iterator

import pytest
from loguru import logger

from tests.builders import BASE_SHA, HEAD_SHA, REPOSITORY
from tiered_review.core.models import Tier
from tiered_review.core.repo_config import RepoConfig
from tiered_review.core.tier import TriageResult
from tiered_review.core.triage import SkipReason, TriageRecord
from tiered_review.observability import LogFormat, configure_logging, log_outcome, run_context


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    yield
    logger.remove()


def record(**update: object) -> TriageRecord:
    base = TriageRecord(
        repository=REPOSITORY,
        number=7,
        head_sha=HEAD_SHA,
        base_sha=BASE_SHA,
        title="Fix the widget count",
        config=RepoConfig(),
        skipped=SkipReason.DRAFT,
        files=(),
    )
    return base.model_copy(update=update)


def degraded() -> TriageRecord:
    result = TriageResult(
        tier=Tier.COMPLEX,
        reasons=("classifier unavailable",),
        verdict=None,
        disqualifiers=(),
        gate_blockers=(),
        changed_lines=4,
    )
    return record(skipped=None, triage=result, classifier_error="classifier: HTTP 503")


def test_json_lines_carry_the_pull_request_and_the_outcome():
    sink = io.StringIO()
    configure_logging(LogFormat.JSON, sink)

    with run_context(REPOSITORY, 7):
        log_outcome(degraded())

    lines = [json.loads(line)["record"] for line in sink.getvalue().splitlines()]
    assert [line["message"] for line in lines] == [
        "triage of octo/widgets#7 started",
        "classifier unavailable, taking the careful path: classifier: HTTP 503",
        "tier complex: classifier unavailable",
    ]
    assert all(line["extra"]["repository"] == REPOSITORY for line in lines)
    assert all(line["extra"]["number"] == 7 for line in lines)
    assert lines[-1]["extra"]["tier"] == "complex"


def test_text_lines_are_readable_and_name_the_skip_reason():
    sink = io.StringIO()
    configure_logging(LogFormat.TEXT, sink)

    log_outcome(record())

    assert sink.getvalue().rstrip().endswith("INFO    skipped: draft")
