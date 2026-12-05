"""Reads the `issue_comment` event payload GitHub Actions writes to GITHUB_EVENT_PATH."""

from pydantic import BaseModel, ConfigDict

from tiered_review.adapters.github.http import upstream_errors
from tiered_review.core.commands import CommentEvent

_BOT = "Bot"


class _Payload(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class _User(_Payload):
    type: str


class _Comment(_Payload):
    id: int
    body: str = ""
    author_association: str
    user: _User


class _Issue(_Payload):
    number: int
    # Present, with links, only when the issue is a pull request.
    pull_request: dict[str, object] | None = None


class _Repository(_Payload):
    full_name: str


class _CommentEventDto(_Payload):
    repository: _Repository
    issue: _Issue
    comment: _Comment


def read_comment_event(payload: bytes) -> CommentEvent:
    """Parse an `issue_comment` event.

    Raises MalformedResponseError when the payload is not one.
    """
    with upstream_errors("the issue_comment event"):
        event = _CommentEventDto.model_validate_json(payload)
    return CommentEvent(
        repository=event.repository.full_name,
        number=event.issue.number,
        comment_id=event.comment.id,
        body=event.comment.body,
        author_association=event.comment.author_association,
        author_is_bot=event.comment.user.type == _BOT,
        on_pull_request=event.issue.pull_request is not None,
    )
