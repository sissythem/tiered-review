"""Commands a maintainer gives in a pull request comment, such as `@tiered-review full review`.

The comment is untrusted text. It is only ever matched against the fixed command words, and
only people the repository trusts may command at all.
"""

import re
from enum import StrEnum
from typing import Annotated, assert_never

from pydantic import Field

from tiered_review.core.models import Schema
from tiered_review.core.protocols import CommentPoster, LabelEditor, Reaction, ReactionAdder
from tiered_review.core.triage import SKIP_LABEL

MENTION = "@tiered-review"
# The mention must end at a word boundary, so `@tiered-reviewer` is someone else.
_ADDRESSED = re.compile(rf"{re.escape(MENTION)}(?![\w-])", re.IGNORECASE)
# Associations GitHub gives people with write access or membership; anyone else is ignored.
TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})


class Command(StrEnum):
    REVIEW = "review"
    FULL_REVIEW = "full review"
    PAUSE = "pause"
    RESUME = "resume"
    HELP = "help"


class Action(StrEnum):
    """What the workflow does after the command: run the pipeline, or nothing."""

    REVIEW = "review"
    FULL_REVIEW = "full-review"
    NONE = "none"


HELP_REPLY = "\n".join(
    (
        "Comment one of these on a pull request, on the comment's first line:",
        "",
        f"- `{MENTION} review`: review the changes since the last review.",
        f"- `{MENTION} full review`: review the whole pull request again.",
        f"- `{MENTION} pause`: stop reviewing this pull request, by adding `{SKIP_LABEL}`.",
        f"- `{MENTION} resume`: remove that label and review.",
        f"- `{MENTION} help`: show this list.",
    )
)
PAUSE_REPLY = f"Paused: reviews are off until `{MENTION} resume` or `{SKIP_LABEL}` is removed."


class CommentEvent(Schema):
    """The parts of an `issue_comment` event a command needs."""

    repository: Annotated[str, Field(min_length=1)]
    number: Annotated[int, Field(ge=1, description="The issue or pull request number")]
    comment_id: int
    body: str
    author_association: str
    author_is_bot: bool
    on_pull_request: Annotated[bool, Field(description="False for a comment on a plain issue")]


def parse_command(body: str) -> Command | None:
    """The command in the comment, or None when the comment is not addressed to us.

    A comment addressed to us whose words name no command asks for help.
    """
    first = next((line.strip() for line in body.splitlines() if line.strip()), "")
    mention = _ADDRESSED.match(first)
    if mention is None:
        return None
    words = first[mention.end() :].casefold().split()
    # Longest first, so `full review` is not read as an unknown `full`.
    for command in sorted(Command, key=lambda command: -len(command.split())):
        length = len(command.split())
        if words[:length] == command.split():
            return command
    return Command.HELP


def accepted_command(event: CommentEvent) -> Command | None:
    """The command to act on, or None when the comment must be ignored."""
    if not event.on_pull_request or event.author_is_bot:
        return None
    if event.author_association not in TRUSTED_ASSOCIATIONS:
        return None
    return parse_command(event.body)


class CommandService:
    """Acknowledges a command, makes its own writes and says what the workflow runs next."""

    def __init__(
        self, labels: LabelEditor, comments: CommentPoster, reactions: ReactionAdder
    ) -> None:
        self._labels = labels
        self._comments = comments
        self._reactions = reactions

    async def run(self, event: CommentEvent) -> Action:
        """Raises UpstreamError (or a subclass) when a GitHub write fails."""
        command = accepted_command(event)
        if command is None:
            return Action.NONE
        await self._reactions.add_reaction(event.repository, event.comment_id, Reaction.EYES)
        return await self._act(event, command)

    async def _act(self, event: CommentEvent, command: Command) -> Action:
        repository, number = event.repository, event.number
        match command:
            case Command.REVIEW:
                return Action.REVIEW
            case Command.FULL_REVIEW:
                return Action.FULL_REVIEW
            case Command.PAUSE:
                await self._labels.add_label(repository, number, label=SKIP_LABEL)
                await self._comments.post_comment(repository, number, body=PAUSE_REPLY)
                return Action.NONE
            case Command.RESUME:
                await self._labels.remove_label(repository, number, label=SKIP_LABEL)
                return Action.REVIEW
            case Command.HELP:
                await self._comments.post_comment(repository, number, body=HELP_REPLY)
                return Action.NONE
            case _:
                assert_never(command)
