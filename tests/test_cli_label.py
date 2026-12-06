from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from loguru import logger
from typer.testing import CliRunner

from tests.builders import REPOSITORY, snapshot, verdict
from tests.fakes import FakeLabelEditor
from tiered_review import cli
from tiered_review.cli import app
from tiered_review.core.errors import Dependency, UpstreamError
from tiered_review.core.models import Tier
from tiered_review.core.protocols import LabelEditor
from tiered_review.core.repo_config import Mode, RepoConfig
from tiered_review.core.tier import TriageResult
from tiered_review.core.triage import SkipReason, TriageRecord
from tiered_review.settings import GitHubSettings, PublisherSettings

runner = CliRunner()


@pytest.fixture(autouse=True)
def label_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_TOKEN", "ghp-placeholder")
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_APP_LOGIN", "my-app[bot]")
    monkeypatch.delenv("TIERED_REVIEW_LOG_FORMAT", raising=False)
    yield
    logger.remove()


def serve_labels(monkeypatch: pytest.MonkeyPatch, labels: LabelEditor) -> None:
    @asynccontextmanager
    async def fake_factory(
        github: GitHubSettings, publisher: PublisherSettings
    ) -> AsyncGenerator[LabelEditor]:
        yield labels

    monkeypatch.setattr(cli, "labeller", fake_factory)


def write_triage(directory: Path, mode: Mode, *, skipped: bool = False) -> Path:
    config = RepoConfig(mode=mode)
    if skipped:
        record = TriageRecord(snapshot=snapshot(), config=config, skipped=SkipReason.DRAFT)
    else:
        result = TriageResult(
            tier=Tier.COMPLEX,
            reasons=("touches CI config",),
            verdict=verdict(),
            disqualifiers=(),
            gate_blockers=(),
            changed_lines=4,
        )
        record = TriageRecord(snapshot=snapshot(), config=config, triage=result)
    file = directory / "triage.json"
    file.write_text(record.model_dump_json(), encoding="utf-8")
    return file


def test_labels_the_tier_and_removes_the_other(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    labels = FakeLabelEditor(labels={(REPOSITORY, 7): {"tier:simple"}})
    serve_labels(monkeypatch, labels)

    result = runner.invoke(app, ["label", "--triage", str(write_triage(tmp_path, Mode.COMMENT))])

    assert result.exit_code == 0, result.output
    assert result.stdout == "octo/widgets#7 labelled tier:complex\n"
    assert labels.labels == {(REPOSITORY, 7): {"tier:complex"}}


@pytest.mark.parametrize(
    ("mode", "skipped"),
    [(Mode.SHADOW, False), (Mode.COMMENT, True)],
    ids=["shadow", "skipped"],
)
def test_writes_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: Mode, skipped: bool):
    labels = FakeLabelEditor()
    serve_labels(monkeypatch, labels)
    triage_file = write_triage(tmp_path, mode, skipped=skipped)

    result = runner.invoke(app, ["label", "--triage", str(triage_file)])

    assert result.exit_code == 0, result.output
    assert result.stdout == "octo/widgets#7 nothing labelled\n"
    assert labels.journal == []


def test_fails_naming_the_dependency(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    class BrokenLabels(FakeLabelEditor):
        async def add_label(self, repository: str, number: int, *, label: str) -> None:
            raise UpstreamError(Dependency.GITHUB, "HTTP 502")

    serve_labels(monkeypatch, BrokenLabels())

    result = runner.invoke(app, ["label", "--triage", str(write_triage(tmp_path, Mode.COMMENT))])

    assert result.exit_code == 1
    assert "github: HTTP 502" in result.stderr
