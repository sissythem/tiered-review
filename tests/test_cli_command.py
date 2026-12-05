import json
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from loguru import logger
from typer.testing import CliRunner

from tests.builders import REPOSITORY
from tests.fakes import FakeCommentPoster, FakeLabelEditor, FakeReactionAdder
from tiered_review import cli
from tiered_review.cli import app
from tiered_review.core.commands import CommandService
from tiered_review.core.protocols import Reaction
from tiered_review.core.triage import SKIP_LABEL
from tiered_review.settings import GitHubSettings, PublisherSettings

runner = CliRunner()


@dataclass
class Writes:
    labels: FakeLabelEditor = field(default_factory=FakeLabelEditor)
    comments: FakeCommentPoster = field(default_factory=FakeCommentPoster)
    reactions: FakeReactionAdder = field(default_factory=FakeReactionAdder)


@pytest.fixture(autouse=True)
def command_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_TOKEN", "ghp-placeholder")
    monkeypatch.setenv("TIERED_REVIEW_GITHUB_APP_LOGIN", "my-app[bot]")
    monkeypatch.delenv("TIERED_REVIEW_LOG_FORMAT", raising=False)
    yield
    logger.remove()


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> Writes:
    """Make the command build its service from fakes; return them to inspect."""
    fakes = Writes()

    @asynccontextmanager
    async def fake_factory(
        github: GitHubSettings, publisher: PublisherSettings
    ) -> AsyncGenerator[CommandService]:
        yield CommandService(fakes.labels, fakes.comments, fakes.reactions)

    monkeypatch.setattr(cli, "command_service", fake_factory)
    return fakes


def write_event(
    directory: Path, body: str, *, association: str = "MEMBER", user_type: str = "User"
) -> Path:
    """An issue_comment event as GitHub writes it, trimmed to a few unread fields."""
    payload = {
        "action": "created",
        "repository": {"full_name": REPOSITORY, "private": True},
        "issue": {"number": 7, "pull_request": {"url": "https://api.github.test/pulls/7"}},
        "comment": {
            "id": 42,
            "body": body,
            "author_association": association,
            "user": {"login": "alice", "type": user_type},
        },
    }
    path = directory / "event.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def run_command(event: Path, output: Path) -> str:
    result = runner.invoke(
        app, ["command"], env={"GITHUB_EVENT_PATH": str(event), "GITHUB_OUTPUT": str(output)}
    )
    assert result.exit_code == 0, result.output
    return output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("body", "action"),
    [
        ("@tiered-review review", "review"),
        ("@tiered-review full review", "full-review"),
        ("@tiered-review resume", "review"),
        ("@tiered-review pause", "none"),
        ("@tiered-review help", "none"),
        ("Thanks!", "none"),
    ],
)
def test_the_outputs_tell_the_workflow_what_to_run(
    tmp_path: Path, writes: Writes, body: str, action: str
):
    outputs = run_command(write_event(tmp_path, body), tmp_path / "outputs")

    assert outputs == f"action={action}\nnumber=7\n"


def test_a_trusted_pause_labels_the_pull_request(tmp_path: Path, writes: Writes):
    run_command(write_event(tmp_path, "@tiered-review pause"), tmp_path / "outputs")

    assert writes.reactions.reactions == [(REPOSITORY, 42, Reaction.EYES)]
    assert writes.labels.labels == {(REPOSITORY, 7): {SKIP_LABEL}}


@pytest.mark.parametrize(
    ("association", "user_type"), [("CONTRIBUTOR", "User"), ("NONE", "User"), ("MEMBER", "Bot")]
)
def test_an_untrusted_or_bot_comment_writes_nothing(
    tmp_path: Path, writes: Writes, association: str, user_type: str
):
    event = write_event(
        tmp_path, "@tiered-review pause", association=association, user_type=user_type
    )

    assert run_command(event, tmp_path / "outputs") == "action=none\nnumber=7\n"
    assert writes.reactions.reactions == []
    assert writes.labels.journal == []


def test_a_payload_that_is_no_comment_event_fails(tmp_path: Path, writes: Writes):
    event = tmp_path / "event.json"
    event.write_text('{"pull_request": {"number": 7}}', encoding="utf-8")

    result = runner.invoke(app, ["command", "--event-path", str(event)])

    assert result.exit_code == 1
    assert "unexpected response from the issue_comment event" in result.output
    assert writes.reactions.reactions == []
