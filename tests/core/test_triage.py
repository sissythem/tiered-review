import pytest

from tests.builders import (
    BASE_SHA,
    HEAD_SHA,
    REPOSITORY,
    changed_file,
    check,
    snapshot,
    snapshot_with,
    verdict,
)
from tests.fakes import FakeClassifier, FakePullRequestReader, FakeRepositoryFileReader
from tiered_review.core.errors import Dependency, InvalidConfigError, UpstreamError
from tiered_review.core.models import CheckConclusion, PullRequestSnapshot, Tier
from tiered_review.core.repo_config import CONFIG_PATH, Mode
from tiered_review.core.triage import SKIP_LABEL, SkipReason, TriageRecord, TriageService

OWN_CHECK = "tiered-review"


def service(
    pull: PullRequestSnapshot,
    classifier: FakeClassifier | None = None,
    files: FakeRepositoryFileReader | None = None,
) -> TriageService:
    return TriageService(
        FakePullRequestReader.serving(pull),
        files or FakeRepositoryFileReader(),
        classifier or FakeClassifier(verdict()),
        own_check=OWN_CHECK,
    )


@pytest.mark.parametrize(
    ("pull", "reason"),
    [
        (snapshot().model_copy(update={"author_is_bot": True}), SkipReason.BOT_AUTHOR),
        (snapshot(draft=True), SkipReason.DRAFT),
        (snapshot(labels=frozenset({SKIP_LABEL})), SkipReason.SKIP_LABEL),
    ],
)
async def test_skips_without_asking_the_classifier(pull: PullRequestSnapshot, reason: SkipReason):
    classifier = FakeClassifier(verdict())

    record = await service(pull, classifier).triage(REPOSITORY, 7)

    assert record.skipped is reason
    assert record.triage is None
    assert classifier.states == []


@pytest.mark.parametrize(
    ("pull", "classifier", "tier", "reasons"),
    [
        (snapshot(), FakeClassifier(verdict()), Tier.SIMPLE, ()),
        (
            snapshot_with(checks=(check(OWN_CHECK, CheckConclusion.FAILURE),)),
            FakeClassifier(verdict()),
            Tier.SIMPLE,
            (),
        ),
        (
            snapshot(changed_file("Dockerfile")),
            FakeClassifier(verdict()),
            Tier.COMPLEX,
            ("Dockerfile touches containers",),
        ),
        (
            snapshot(),
            FakeClassifier(verdict(safe_lane=0.5)),
            Tier.COMPLEX,
            ("safe lane only 0.50 (needs 0.80)",),
        ),
    ],
    ids=["simple", "own-check-ignored", "disqualified", "unsure-classifier"],
)
async def test_decides_the_tier(
    pull: PullRequestSnapshot, classifier: FakeClassifier, tier: Tier, reasons: tuple[str, ...]
):
    record = await service(pull, classifier).triage(REPOSITORY, 7)

    assert record.triage is not None
    assert (record.triage.tier, record.triage.reasons) == (tier, reasons)
    assert record.classifier_error is None
    assert record.snapshot == pull


async def test_a_classifier_outage_takes_the_careful_path_instead_of_failing():
    outage = UpstreamError(Dependency.CLASSIFIER, "HTTP 503 on /systemone")

    record = await service(snapshot(), FakeClassifier(verdict(), error=outage)).triage(
        REPOSITORY, 7
    )

    assert record.triage is not None
    assert record.triage.tier is Tier.COMPLEX
    assert record.triage.reasons == ("classifier unavailable",)
    assert record.triage.verdict is None
    assert record.classifier_error == "classifier: HTTP 503 on /systemone"


async def test_reads_the_config_from_the_base_commit_never_the_head():
    files = FakeRepositoryFileReader(
        files={
            (REPOSITORY, CONFIG_PATH, BASE_SHA): "mode: comment\n",
            (REPOSITORY, CONFIG_PATH, HEAD_SHA): "mode: automerge\n",
        }
    )

    record = await service(snapshot(), files=files).triage(REPOSITORY, 7)

    assert files.calls == [(REPOSITORY, CONFIG_PATH, BASE_SHA)]
    assert record.config.mode is Mode.COMMENT


async def test_repository_rules_from_the_config_disqualify_paths():
    config = "policy:\n  rules:\n    - reason: ledger code\n      patterns: [src/**]\n"
    files = FakeRepositoryFileReader(files={(REPOSITORY, CONFIG_PATH, BASE_SHA): config})

    record = await service(snapshot(), files=files).triage(REPOSITORY, 7)

    assert record.triage is not None
    assert record.triage.reasons == ("src/app.py touches ledger code",)


async def test_a_broken_config_fails_the_job():
    files = FakeRepositoryFileReader(files={(REPOSITORY, CONFIG_PATH, BASE_SHA): "version: 2\n"})

    with pytest.raises(InvalidConfigError, match="version"):
        await service(snapshot(), files=files).triage(REPOSITORY, 7)


def test_a_record_is_either_skipped_or_triaged():
    with pytest.raises(ValueError, match="either skipped or triaged"):
        TriageRecord.model_validate({"snapshot": snapshot().model_dump(mode="json"), "config": {}})


async def test_the_record_round_trips_through_json_with_the_pull_request_body():
    pull = snapshot().model_copy(update={"body": "Counts widgets from one, not zero."})

    record = await service(pull).triage(REPOSITORY, 7)

    assert TriageRecord.model_validate_json(record.model_dump_json()) == record
