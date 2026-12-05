from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from loguru import logger
from typer.testing import CliRunner

from tests.builders import HEAD_SHA, finding, report, snapshot, verdict
from tests.fakes import (
    FakeApprovalDismisser,
    FakeAutoMerger,
    FakeCheckPublisher,
    FakeCommentPublisher,
    FakeMerger,
    FakePullRequestReader,
    FakeReviewPublisher,
)
from tiered_review import cli
from tiered_review.cli import app
from tiered_review.core.decide import ReviewRun
from tiered_review.core.errors import Dependency, UpstreamError
from tiered_review.core.models import PullRequestSnapshot, Tier
from tiered_review.core.posting import PostService
from tiered_review.core.repo_config import Mode, RepoConfig
from tiered_review.core.reviewing import ReviewRecord
from tiered_review.core.tier import TriageResult
from tiered_review.core.triage import TriageRecord
from tiered_review.settings import GitHubSettings, PublisherSettings

runner = CliRunner()


@pytest.fixture(autouse=True)
def post_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_TOKEN", "ghp-placeholder")
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_APP_LOGIN", "my-app[bot]")
    monkeypatch.delenv("TIERED_REVIEW_LOG_FORMAT", raising=False)
    yield
    logger.remove()


def serve_post(
    monkeypatch: pytest.MonkeyPatch, reader: FakePullRequestReader
) -> FakeCheckPublisher:
    """Make the command build its service from fakes; return the checks to inspect."""
    checks = FakeCheckPublisher()

    @asynccontextmanager
    async def fake_factory(
        github: GitHubSettings, publisher: PublisherSettings, *, check_name: str
    ) -> AsyncGenerator[PostService]:
        yield PostService(
            reader,
            FakeCommentPublisher(),
            checks,
            FakeReviewPublisher(),
            FakeApprovalDismisser(),
            FakeAutoMerger(),
            FakeMerger(),
            check_name=check_name,
        )

    monkeypatch.setattr(cli, "post_service", fake_factory)
    return checks


def write_records(directory: Path, mode: Mode) -> tuple[Path, Path]:
    result = TriageResult(
        tier=Tier.SIMPLE,
        reasons=(),
        verdict=verdict(),
        disqualifiers=(),
        gate_blockers=(),
        changed_lines=4,
    )
    triaged = TriageRecord(snapshot=snapshot(), config=RepoConfig(mode=mode), triage=result)
    reviewed = ReviewRecord(head_sha=HEAD_SHA, run=ReviewRun.COMPLETED, report=report(finding()))
    triage_file, review_file = directory / "triage.json", directory / "review.json"
    triage_file.write_text(triaged.model_dump_json(), encoding="utf-8")
    review_file.write_text(reviewed.model_dump_json(), encoding="utf-8")
    return triage_file, review_file


def post_args(triage_file: Path, review_file: Path | None, summary: Path) -> list[str]:
    review = [] if review_file is None else ["--review", str(review_file)]
    return ["post", "--triage", str(triage_file), *review, "--step-summary", str(summary)]


def test_post_publishes_and_links_the_walkthrough(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    checks = serve_post(monkeypatch, FakePullRequestReader.serving(snapshot()))
    triage_file, review_file = write_records(tmp_path, Mode.COMMENT)
    summary = tmp_path / "summary.md"

    result = runner.invoke(app, post_args(triage_file, review_file, summary))

    assert result.exit_code == 0, result.output
    assert result.stdout == ("octo/widgets#7 neutral, not approved, 1 findings posted, 0 dropped\n")
    assert [check.conclusion for _, _, check in checks.published] == ["neutral"]
    written = summary.read_text(encoding="utf-8")
    assert "- mode comment does not approve" in written
    assert "[Walkthrough](https://github.test/octo/widgets/pull/7#issuecomment-" in written
    assert "Would-be walkthrough" not in written


def test_shadow_mode_puts_the_would_be_walkthrough_in_the_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    checks = serve_post(monkeypatch, FakePullRequestReader.serving(snapshot()))
    triage_file, _ = write_records(tmp_path, Mode.SHADOW)
    summary = tmp_path / "summary.md"

    result = runner.invoke(app, post_args(triage_file, None, summary))

    assert result.exit_code == 0, result.output
    assert result.stdout.endswith("shadow: nothing written\n")
    assert checks.published == []
    written = summary.read_text(encoding="utf-8")
    assert "- review did not run" in written
    assert "#### Would-be walkthrough\n\n### tiered-review" in written


def test_a_stale_head_succeeds_without_writing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    moved = snapshot().model_copy(update={"head_sha": "c" * 40})
    checks = serve_post(monkeypatch, FakePullRequestReader.serving(moved))
    triage_file, review_file = write_records(tmp_path, Mode.COMMENT)

    result = runner.invoke(app, post_args(triage_file, review_file, tmp_path / "summary.md"))

    assert result.exit_code == 0, result.output
    assert "stale: a newer commit arrived" in result.stdout
    assert checks.published == []


def test_post_fails_naming_the_dependency(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    class BrokenReader(FakePullRequestReader):
        async def snapshot(self, repository: str, number: int) -> PullRequestSnapshot:
            raise UpstreamError(Dependency.GITHUB, "HTTP 502")

    serve_post(monkeypatch, BrokenReader())
    triage_file, review_file = write_records(tmp_path, Mode.COMMENT)

    result = runner.invoke(app, post_args(triage_file, review_file, tmp_path / "summary.md"))

    assert result.exit_code == 1
    assert "github: HTTP 502" in result.stderr


def test_post_names_a_missing_app_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.delenv("TIERED_REVIEW_GITHUB_APP_LOGIN")
    serve_post(monkeypatch, FakePullRequestReader.serving(snapshot()))
    triage_file, review_file = write_records(tmp_path, Mode.COMMENT)

    result = runner.invoke(app, post_args(triage_file, review_file, tmp_path / "summary.md"))

    assert result.exit_code == 1
    assert "TIERED_REVIEW_GITHUB_APP_LOGIN: Field required" in result.stderr


def test_post_rejects_an_invalid_review_record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    serve_post(monkeypatch, FakePullRequestReader.serving(snapshot()))
    triage_file, review_file = write_records(tmp_path, Mode.COMMENT)
    review_file.write_text('{"run": "completed"}', encoding="utf-8")

    result = runner.invoke(app, post_args(triage_file, review_file, tmp_path / "summary.md"))

    assert result.exit_code == 1
    assert "is not a review record (" in result.stderr
