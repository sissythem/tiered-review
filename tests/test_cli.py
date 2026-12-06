import json
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

import pytest
import yaml
from loguru import logger
from typer.testing import CliRunner

from tests.builders import (
    HEAD_SHA,
    PATCH_ID,
    REPOSITORY,
    changed_file,
    finding,
    report,
    review_state,
    snapshot,
    verdict,
)
from tests.fakes import (
    FakeClassifier,
    FakeCommentReader,
    FakePullRequestReader,
    FakeRepositoryFileReader,
    FakeReviewer,
    FakeSecretScanner,
)
from tiered_review import cli
from tiered_review.cli import app
from tiered_review.core.decide import REVIEW_RATE_LIMITED, ReviewRun
from tiered_review.core.errors import Dependency, RateLimitedError, UpstreamError
from tiered_review.core.models import (
    PullRequestSnapshot,
    SecretLeak,
    SecretScanResult,
    Severity,
    Tier,
)
from tiered_review.core.protocols import Classifier, PullRequestReader
from tiered_review.core.repo_config import RepoConfig, ReviewModels
from tiered_review.core.reviewing import ReviewRecord, ReviewService
from tiered_review.core.tier import TriageResult
from tiered_review.core.triage import TriageRecord, TriageService
from tiered_review.render.marker import ReviewState
from tiered_review.settings import ClassifierSettings, GitHubSettings, ReviewerSettings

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
        yield TriageService(
            reader,
            FakeRepositoryFileReader(),
            classifier,
            FakeCommentReader(),
            own_check=own_check,
        )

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
def test_a_rate_limited_classifier_adds_a_note(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    limited = RateLimitedError(Dependency.CLASSIFIER, "HTTP 429 on /systemone")
    serve(
        monkeypatch, FakePullRequestReader.serving(snapshot()), FakeClassifier(verdict(), limited)
    )
    summary = tmp_path / "summary.md"

    result = runner.invoke(
        app, triage_args(tmp_path / "triage.json"), env={"GITHUB_STEP_SUMMARY": str(summary)}
    )

    note = "note: classifier rate-limited (OpenRouter), so the pull request takes the complex tier"
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-1] == note
    assert f"\n> {note}\n" in summary.read_text(encoding="utf-8")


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


@pytest.fixture
def review_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TIERED_REVIEW_REVIEWER_PLUGIN_DIR", "/plugin")
    monkeypatch.delenv("TIERED_REVIEW_LOG_FORMAT", raising=False)
    yield
    logger.remove()


def serve_review(
    monkeypatch: pytest.MonkeyPatch, reviewer: FakeReviewer, *, head: str = HEAD_SHA
) -> FakeSecretScanner:
    """Make the command build its service from fakes; return the scanner to inspect or break."""
    scanner = FakeSecretScanner(SecretScanResult(leaks=()))

    async def head_of(workdir: Path) -> str:
        return head

    async def patch_id(workdir: Path, base: str, head: str) -> str:
        return PATCH_ID

    async def is_ancestor(workdir: Path, ancestor: str, descendant: str) -> bool:
        return False

    def fake_factory(
        settings: ReviewerSettings, models: ReviewModels, *, workdir: Path
    ) -> ReviewService:
        assert models == ReviewModels()
        return ReviewService(
            reviewer,
            scanner,
            remove_sensitive=lambda workdir: (),
            head_of=head_of,
            patch_id=patch_id,
            is_ancestor=is_ancestor,
        )

    monkeypatch.setattr(cli, "review_service", fake_factory)
    return scanner


def write_triage(directory: Path, previous: ReviewState | None = None) -> Path:
    result = TriageResult(
        tier=Tier.SIMPLE,
        reasons=(),
        verdict=None,
        disqualifiers=(),
        gate_blockers=(),
        changed_lines=4,
    )
    record = TriageRecord(
        snapshot=snapshot(),
        config=RepoConfig(),
        triage=result,
        previous_state=previous,
        previous_state_author=None if previous is None else "my-app[bot]",
    )
    file = directory / "triage.json"
    file.write_text(record.model_dump_json(), encoding="utf-8")
    return file


def review_args(triage_file: Path, output: Path) -> list[str]:
    return ["review", "--triage", str(triage_file), "--output", str(output)]


@pytest.mark.usefixtures("review_env")
def test_review_writes_the_record_and_the_step_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    findings = (finding(severity=Severity.BLOCKING), finding(), finding())
    serve_review(monkeypatch, FakeReviewer(report(*findings)))
    output, summary = tmp_path / "review.json", tmp_path / "summary.md"

    result = runner.invoke(
        app,
        review_args(write_triage(tmp_path), output),
        env={"GITHUB_STEP_SUMMARY": str(summary)},
    )

    assert result.exit_code == 0, result.output
    outcome = "completed: 1 blocking, 2 suggestion, 0 nit, cost $0.02"
    assert result.stdout == f"octo/widgets#7 review {outcome}\n"
    written = ReviewRecord.model_validate_json(output.read_text(encoding="utf-8"))
    assert written.report == report(*findings)
    text = summary.read_text(encoding="utf-8")
    assert text == f"### tiered-review review of octo/widgets#7\n\n**{outcome}** at `aaaaaaa`\n\n"


@pytest.mark.usefixtures("review_env")
def test_a_failed_review_is_recorded_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    error = UpstreamError(Dependency.REVIEWER, "claude exited with 1: overloaded")
    serve_review(monkeypatch, FakeReviewer(report(), error=error))
    output = tmp_path / "review.json"

    result = runner.invoke(app, review_args(write_triage(tmp_path), output))

    assert result.exit_code == 0, result.output
    assert result.stdout == (
        "octo/widgets#7 review failed (reviewer: claude exited with 1: overloaded)\n"
    )
    written = ReviewRecord.model_validate_json(output.read_text(encoding="utf-8"))
    assert written.run is ReviewRun.FAILED


@pytest.mark.usefixtures("review_env")
def test_a_rate_limited_review_says_how_to_retry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    error = RateLimitedError(Dependency.REVIEWER, "Anthropic API rate-limited or overloaded")
    serve_review(monkeypatch, FakeReviewer(report(), error=error))
    summary = tmp_path / "summary.md"

    result = runner.invoke(
        app,
        review_args(write_triage(tmp_path), tmp_path / "review.json"),
        env={"GITHUB_STEP_SUMMARY": str(summary)},
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-1] == f"note: {REVIEW_RATE_LIMITED}"
    assert f"\n> {REVIEW_RATE_LIMITED}\n" in summary.read_text(encoding="utf-8")


@pytest.mark.usefixtures("review_env")
def test_review_reports_possible_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    scanner = serve_review(monkeypatch, FakeReviewer(report()))
    leak = SecretLeak(path="settings.py", line=3, rule="aws-access-token")
    scanner.result = SecretScanResult(leaks=(leak,))

    result = runner.invoke(app, review_args(write_triage(tmp_path), tmp_path / "review.json"))

    assert result.exit_code == 0, result.output
    assert result.stdout == "octo/widgets#7 review skipped_secrets: 1 possible secrets\n"


@pytest.mark.usefixtures("review_env")
@pytest.mark.parametrize(
    ("head", "scan_error", "message"),
    [
        ("c" * 40, None, "but triage read"),
        (HEAD_SHA, UpstreamError(Dependency.SECRET_SCANNER, "gitleaks failed"), "gitleaks failed"),
    ],
    ids=["stale-checkout", "scanner-failed"],
)
def test_review_fails_the_job_when_it_cannot_trust_the_checkout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    head: str,
    scan_error: Exception | None,
    message: str,
):
    scanner = serve_review(monkeypatch, FakeReviewer(report()), head=head)
    scanner.error = scan_error
    output = tmp_path / "review.json"

    result = runner.invoke(app, review_args(write_triage(tmp_path), output))

    assert result.exit_code == 1
    assert message in result.stderr
    assert not output.exists()


@pytest.mark.usefixtures("review_env")
@pytest.mark.parametrize(
    ("content", "message"),
    [(None, "cannot read"), ('{"snapshot": {}}', "is not a triage record (")],
    ids=["missing", "invalid"],
)
def test_review_rejects_bad_input(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str | None, message: str
):
    serve_review(monkeypatch, FakeReviewer(report()))
    triage_file = tmp_path / "triage.json"
    if content is not None:
        triage_file.write_text(content, encoding="utf-8")

    result = runner.invoke(app, review_args(triage_file, tmp_path / "review.json"))

    assert result.exit_code == 1
    assert message in result.stderr


@pytest.mark.usefixtures("review_env")
@pytest.mark.parametrize(
    ("flags", "run", "reviewed"),
    [
        pytest.param([], ReviewRun.CARRIED_OVER, False, id="unchanged-diff-carries-over"),
        pytest.param(["--full-review"], ReviewRun.COMPLETED, True, id="full-review-forced"),
    ],
)
def test_full_review_ignores_an_approval_that_would_carry_over(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    flags: list[str],
    run: ReviewRun,
    reviewed: bool,
):
    reviewer = FakeReviewer(report())
    serve_review(monkeypatch, reviewer)
    previous = review_state(patch_id=PATCH_ID, approved=True).model_copy(
        update={"head_sha": "c" * 40}
    )
    output = tmp_path / "review.json"

    result = runner.invoke(app, [*review_args(write_triage(tmp_path, previous), output), *flags])

    assert result.exit_code == 0, result.output
    record = ReviewRecord.model_validate_json(output.read_text(encoding="utf-8"))
    assert record.run is run
    assert bool(reviewer.requests) is reviewed
