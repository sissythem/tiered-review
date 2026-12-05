import pytest

from tests.builders import REPOSITORY
from tests.fakes import FakeCommentPoster, FakeLabelEditor, FakeReactionAdder
from tiered_review.core.commands import (
    HELP_REPLY,
    PAUSE_REPLY,
    Action,
    Command,
    CommandService,
    CommentEvent,
    parse_command,
)
from tiered_review.core.protocols import Reaction
from tiered_review.core.triage import SKIP_LABEL


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("@tiered-review review", Command.REVIEW),
        ("@Tiered-Review REVIEW", Command.REVIEW),
        ("@tiered-review full review", Command.FULL_REVIEW),
        ("@tiered-review   full   review", Command.FULL_REVIEW),
        ("@tiered-review pause", Command.PAUSE),
        ("@tiered-review resume", Command.RESUME),
        ("@tiered-review help", Command.HELP),
        ("\n  \n@tiered-review review", Command.REVIEW),
        ("  @tiered-review review", Command.REVIEW),
        ("@tiered-review review please, the tests changed", Command.REVIEW),
        ("@tiered-review full review\nThe base moved.", Command.FULL_REVIEW),
        ("@tiered-review", Command.HELP),
        ("@tiered-review merge it", Command.HELP),
        ("@tiered-review full", Command.HELP),
        ("@tiered-review reviewing", Command.HELP),
        ("@tiered-review, review", Command.HELP),
    ],
)
def test_a_comment_addressed_to_us_names_its_command(body: str, expected: Command):
    assert parse_command(body) == expected


@pytest.mark.parametrize(
    "body",
    [
        "",
        "Looks good to me",
        "Could @tiered-review review this?",
        "@alice @tiered-review review",
        "@tiered-reviewer review",
        "@tiered-review-bot review",
        "First line\n@tiered-review review",
    ],
)
def test_a_comment_not_addressed_to_us_is_none(body: str):
    assert parse_command(body) is None


def event(body: str, **overrides: object) -> CommentEvent:
    fields: dict[str, object] = {
        "repository": REPOSITORY,
        "number": 7,
        "comment_id": 42,
        "body": body,
        "author_association": "MEMBER",
        "author_is_bot": False,
        "on_pull_request": True,
    }
    return CommentEvent.model_validate(fields | overrides)


class Writes:
    def __init__(self, *labels: str) -> None:
        self.labels = FakeLabelEditor(labels={(REPOSITORY, 7): set(labels)})
        self.comments = FakeCommentPoster()
        self.reactions = FakeReactionAdder()

    async def run(self, comment: CommentEvent) -> Action:
        return await CommandService(self.labels, self.comments, self.reactions).run(comment)


@pytest.mark.parametrize(
    "ignored",
    [
        event("@tiered-review pause", author_association="CONTRIBUTOR"),
        event("@tiered-review pause", author_association="NONE"),
        event("@tiered-review pause", author_association="FIRST_TIME_CONTRIBUTOR"),
        event("@tiered-review pause", author_is_bot=True),
        event("@tiered-review pause", on_pull_request=False),
        event("Please pause this"),
    ],
)
async def test_an_ignored_comment_writes_nothing(ignored: CommentEvent):
    writes = Writes()

    assert await writes.run(ignored) == Action.NONE
    assert writes.reactions.reactions == []
    assert writes.labels.journal == []
    assert writes.comments.posted == []


@pytest.mark.parametrize("association", ["OWNER", "MEMBER", "COLLABORATOR"])
async def test_a_trusted_command_is_acknowledged_with_eyes(association: str):
    writes = Writes()

    await writes.run(event("@tiered-review review", author_association=association))

    assert writes.reactions.reactions == [(REPOSITORY, 42, Reaction.EYES)]


@pytest.mark.parametrize(
    ("body", "action"),
    [("@tiered-review review", Action.REVIEW), ("@tiered-review full review", Action.FULL_REVIEW)],
)
async def test_a_review_command_leaves_the_review_to_the_workflow(body: str, action: Action):
    writes = Writes()

    assert await writes.run(event(body)) == action
    assert writes.labels.journal == []
    assert writes.comments.posted == []


async def test_pause_adds_the_skip_label_and_says_so():
    writes = Writes()

    assert await writes.run(event("@tiered-review pause")) == Action.NONE
    assert writes.labels.labels[(REPOSITORY, 7)] == {SKIP_LABEL}
    assert writes.comments.posted == [(REPOSITORY, 7, PAUSE_REPLY)]


@pytest.mark.parametrize("labels", [(SKIP_LABEL, "docs"), ("docs",)])
async def test_resume_removes_the_skip_label_and_reviews(labels: tuple[str, ...]):
    writes = Writes(*labels)

    assert await writes.run(event("@tiered-review resume")) == Action.REVIEW
    assert writes.labels.labels[(REPOSITORY, 7)] == {"docs"}
    assert writes.comments.posted == []


@pytest.mark.parametrize("body", ["@tiered-review help", "@tiered-review do something"])
async def test_help_and_unknown_commands_reply_with_the_command_list(body: str):
    writes = Writes()

    assert await writes.run(event(body)) == Action.NONE
    assert writes.comments.posted == [(REPOSITORY, 7, HELP_REPLY)]
    assert all(f"`@tiered-review {command}`" in HELP_REPLY for command in Command)
