import json
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

import pytest
import yaml
from loguru import logger
from typer.testing import CliRunner

from tests.builders import REPOSITORY, changed_file, snapshot, verdict
from tests.fakes import FakeClassifier, FakePullRequestReader, FakeRepositoryFileReader
from tiered_review import cli
from tiered_review.cli import app
from tiered_review.core.errors import Dependency, UpstreamError
from tiered_review.core.models import PullRequestSnapshot
from tiered_review.core.protocols import Classifier, PullRequestReader
from tiered_review.core.triage import TriageService
from tiered_review.settings import ClassifierSettings, GitHubSettings

runner = CliRunner()

SCHEMA_FILE = Path(__file__).parents[1] / "schema" / "tiered-review.schema.json"


def write_config(directory: Path, text: str) -> Path:
    file = directory / "tiered-review.yml"
    file.write_text(text, encoding="utf-8")
    return file


def test_version_prints_the_installed_package_version():
    result = runner.invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == version("tiered-review")


def test_no_arguments_shows_help_instead_of_doing_anything():
    result = runner.invoke(app, [])

    assert "Usage" in result.output


def test_check_config_prints_the_effective_config_with_defaults_filled_in(tmp_path: Path):
    file = write_config(tmp_path, "mode: comment\n")

    result = runner.invoke(app, ["check-config", str(file)])

    assert result.exit_code == 0
    effective = yaml.safe_load(result.stdout)
    assert effective["mode"] == "comment"
    assert effective["tier"] == {"threshold": 0.8, "max_changed_lines": 200}


def test_check_config_rejects_an_invalid_file_on_stderr(tmp_path: Path):
    file = write_config(tmp_path, "version: 2\n")

    result = runner.invoke(app, ["check-config", str(file)])

    assert result.exit_code == 1
    assert result.stdout == ""
    assert f"{file}: version" in result.stderr


def test_check_config_reports_a_missing_file_and_uses_the_defaults(tmp_path: Path):
    result = runner.invoke(app, ["check-config", str(tmp_path / "absent.yml")])

    assert result.exit_code == 0
    assert "no config" in result.stderr
    assert yaml.safe_load(result.stdout)["mode"] == "shadow"


def test_check_config_says_which_rule_disqualifies_each_path(tmp_path: Path):
    file = write_config(
        tmp_path, "policy:\n  rules:\n    - reason: ledger code\n      patterns: [src/ledger/**]\n"
    )
    paths = ["Dockerfile", "src/ledger/balance.py", "README.md"]

    result = runner.invoke(
        app, ["check-config", str(file), *(arg for path in paths for arg in ("--path", path))]
    )

    assert result.exit_code == 0
    assert result.stdout.splitlines()[-3:] == [
        "Dockerfile: disqualified by default rule (containers)",
        "src/ledger/balance.py: disqualified by repository rule (ledger code)",
        "README.md: simple-eligible",
    ]


def test_committed_schema_matches_the_generated_one():
    result = runner.invoke(app, ["schema"])

    assert result.exit_code == 0
    assert json.loads(SCHEMA_FILE.read_text(encoding="utf-8")) == json.loads(result.stdout), (
        "schema/tiered-review.schema.json is out of date; run "
        "`uv run tiered-review schema > schema/tiered-review.schema.json`"
    )


@pytest.fixture
def triage_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The required secrets, set to placeholders; the service itself comes from fakes."""
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_TOKEN", "ghp-placeholder")
    monkeypatch.setenv("TIERED_REVIEW_CLASSIFIER_API_KEY", "or-placeholder")
    monkeypatch.delenv("TIERED_REVIEW_LOG_FORMAT", raising=False)
    yield
    logger.remove()


def serve(monkeypatch: pytest.MonkeyPatch, reader: PullRequestReader, classifier: Classifier):
    """Make the command build its service from fakes instead of real adapters."""

    @asynccontextmanager
    async def fake_factory(
        github: GitHubSettings, settings: ClassifierSettings, *, own_check: str
    ) -> AsyncGenerator[TriageService]:
        yield TriageService(reader, FakeRepositoryFileReader(), classifier, own_check=own_check)

    monkeypatch.setattr(cli, "triage_service", fake_factory)


def triage_args(output: Path) -> list[str]:
    return ["triage", "--repository", REPOSITORY, "--number", "7", "--output", str(output)]


@pytest.mark.usefixtures("triage_env")
def test_triage_writes_the_record_and_the_step_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    pull = snapshot(changed_file("Dockerfile"))
    serve(monkeypatch, FakePullRequestReader.serving(pull), FakeClassifier(verdict()))
    output, summary = tmp_path / "triage.json", tmp_path / "summary.md"
    summary.write_text("earlier step\n", encoding="utf-8")

    result = runner.invoke(app, triage_args(output), env={"GITHUB_STEP_SUMMARY": str(summary)})

    assert result.exit_code == 0, result.output
    assert result.stdout == "octo/widgets#7 complex: Dockerfile touches containers\n"
    assert json.loads(output.read_text(encoding="utf-8"))["triage"]["tier"] == "complex"
    text = summary.read_text(encoding="utf-8")
    assert text.startswith("earlier step\n### tiered-review triage of octo/widgets#7")
    assert "**complex** at `aaaaaaa`\n- Dockerfile touches containers\n" in text


@pytest.mark.usefixtures("triage_env")
def test_triage_counts_a_skip_as_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    pull = snapshot(draft=True)
    serve(monkeypatch, FakePullRequestReader.serving(pull), FakeClassifier(verdict()))

    result = runner.invoke(app, triage_args(tmp_path / "triage.json"))

    assert result.exit_code == 0, result.output
    assert result.stdout == "octo/widgets#7 skipped (draft)\n"


@pytest.mark.usefixtures("triage_env")
def test_triage_fails_naming_the_dependency(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    outage = UpstreamError(Dependency.GITHUB, "HTTP 502 on /repos/octo/widgets/pulls/7")

    class BrokenReader(FakePullRequestReader):
        async def snapshot(self, repository: str, number: int) -> PullRequestSnapshot:
            raise outage

    serve(monkeypatch, BrokenReader(), FakeClassifier(verdict()))
    output = tmp_path / "triage.json"

    result = runner.invoke(app, triage_args(output))

    assert result.exit_code == 1
    assert "github: HTTP 502" in result.stderr
    assert not output.exists()


@pytest.mark.usefixtures("triage_env")
def test_triage_names_a_missing_variable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("TIERED_REVIEW_GITHUB_TOKEN")

    result = runner.invoke(app, triage_args(tmp_path / "triage.json"))

    assert result.exit_code == 1
    assert "TIERED_REVIEW_GITHUB_TOKEN: Field required" in result.stderr
