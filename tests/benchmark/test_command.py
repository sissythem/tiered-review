import json
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from loguru import logger
from typer.testing import CliRunner

from tests.builders import REPOSITORY, snapshot, verdict
from tests.fakes import (
    FakeClassifier,
    FakeCommentReader,
    FakePullRequestReader,
    FakeRepositoryFileReader,
)
from tiered_review.benchmark import command
from tiered_review.cli import app
from tiered_review.core.triage import TriageService
from tiered_review.settings import ClassifierSettings, GitHubSettings

runner = CliRunner()


@pytest.fixture(autouse=True)
def benchmark_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Placeholder secrets, and a service built from fakes that calls every pull request simple."""
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_TOKEN", "ghp-placeholder")
    monkeypatch.setenv("TIERED_REVIEW_CLASSIFIER_API_KEY", "or-placeholder")
    monkeypatch.delenv("TIERED_REVIEW_LOG_FORMAT", raising=False)

    @asynccontextmanager
    async def fake_factory(
        github: GitHubSettings, settings: ClassifierSettings, *, own_check: str
    ) -> AsyncGenerator[TriageService]:
        reader = FakePullRequestReader.serving(snapshot())
        classifier = FakeClassifier(verdict())
        yield TriageService(
            reader, FakeRepositoryFileReader(), classifier, FakeCommentReader(), own_check=own_check
        )

    monkeypatch.setattr(command, "triage_service", fake_factory)
    yield
    logger.remove()


def dataset(directory: Path, *labels: str) -> Path:
    file = directory / "set.jsonl"
    lines = (
        json.dumps({"repository": REPOSITORY, "number": 7, "label": label, "note": "n"})
        for label in labels
    )
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return file


def test_prints_the_report_and_writes_it_as_json(tmp_path: Path):
    output = tmp_path / "report.json"

    result = runner.invoke(
        app, ["benchmark", str(dataset(tmp_path, "simple")), "--json", str(output)]
    )

    assert result.exit_code == 0
    assert "**False-simple rate: 0.0%**" in result.stdout
    assert json.loads(output.read_text(encoding="utf-8"))["confusion"]["true_simple"] == 1


@pytest.mark.parametrize(("limit", "exit_code"), [("0.0", 1), ("1.0", 0)])
def test_gates_on_the_false_simple_rate(tmp_path: Path, limit: str, exit_code: int):
    file = dataset(tmp_path, "complex")

    result = runner.invoke(app, ["benchmark", str(file), "--max-false-simple", limit])

    assert result.exit_code == exit_code
    assert ("false-simple rate 100.0% is above" in result.stderr) is (exit_code == 1)


def test_rejects_a_missing_dataset_on_stderr(tmp_path: Path):
    result = runner.invoke(app, ["benchmark", str(tmp_path / "absent.jsonl")])

    assert result.exit_code == 1
    assert "No such file" in result.stderr


def test_rejects_an_invalid_dataset_on_stderr(tmp_path: Path):
    result = runner.invoke(app, ["benchmark", str(dataset(tmp_path, "trivial"))])

    assert result.exit_code == 1
    assert "set.jsonl:1: invalid label" in result.stderr
