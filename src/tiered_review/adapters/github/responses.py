"""The parts of GitHub's responses the reader uses, and their translation into the domain."""

from collections.abc import Mapping, Sequence
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pydantic.alias_generators import to_camel

from tiered_review.core.errors import Dependency, MalformedResponseError
from tiered_review.core.models import (
    ChangedFile,
    CheckConclusion,
    CheckRun,
    FileStatus,
    PullRequestSnapshot,
    ReviewThread,
)

_BOT = "Bot"
# GitHub shows a deleted account as this placeholder user.
_GHOST = "ghost"


class _Response(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class _GraphQLResponse(_Response):
    model_config = ConfigDict(alias_generator=to_camel)


class _User(_Response):
    login: str
    type: str


class _Label(_Response):
    name: str


class _Base(_Response):
    ref: str
    sha: str


class _Head(_Response):
    sha: str


class PullDto(_Response):
    title: str
    body: str | None = None
    user: _User
    draft: bool = False
    labels: tuple[_Label, ...] = ()
    base: _Base
    head: _Head


class FileDto(_Response):
    filename: str
    status: str
    additions: int
    deletions: int
    patch: str | None = None
    previous_filename: str | None = None


FILES = TypeAdapter(tuple[FileDto, ...])


class _CheckRunDto(_Response):
    name: str
    status: str
    conclusion: str | None = None


class CheckRunsPage(_Response):
    check_runs: tuple[_CheckRunDto, ...]


class _Author(_GraphQLResponse):
    login: str
    typename: Annotated[str, Field(alias="__typename")]


class _Comment(_GraphQLResponse):
    author: _Author | None = None


class _Comments(_GraphQLResponse):
    nodes: Annotated[tuple[_Comment, ...], Field(min_length=1)]


class _Thread(_GraphQLResponse):
    is_resolved: bool
    comments: _Comments


class _PageInfo(_GraphQLResponse):
    has_next_page: bool
    end_cursor: str | None = None


class ThreadsPage(_GraphQLResponse):
    page_info: _PageInfo
    nodes: tuple[_Thread, ...]


class _PullRequestNode(_GraphQLResponse):
    review_threads: ThreadsPage


class _RepositoryNode(_GraphQLResponse):
    pull_request: _PullRequestNode


class _ThreadsData(_GraphQLResponse):
    repository: _RepositoryNode


class _GraphQLError(_GraphQLResponse):
    message: str


class ThreadsResponse(_GraphQLResponse):
    data: _ThreadsData | None = None
    errors: tuple[_GraphQLError, ...] = ()


_FILE_STATUSES: Mapping[str, FileStatus] = {
    "added": FileStatus.ADDED,
    "removed": FileStatus.REMOVED,
    "modified": FileStatus.MODIFIED,
    "renamed": FileStatus.RENAMED,
    # A copy is new content at a new path; a mode-only change or no change still touches the file.
    "copied": FileStatus.ADDED,
    "changed": FileStatus.MODIFIED,
    "unchanged": FileStatus.MODIFIED,
}

_CONCLUSIONS: Mapping[str | None, CheckConclusion] = {
    "success": CheckConclusion.SUCCESS,
    "failure": CheckConclusion.FAILURE,
    "neutral": CheckConclusion.NEUTRAL,
    "cancelled": CheckConclusion.CANCELLED,
    "skipped": CheckConclusion.SKIPPED,
    "timed_out": CheckConclusion.TIMED_OUT,
    "action_required": CheckConclusion.ACTION_REQUIRED,
    "stale": CheckConclusion.NEUTRAL,
}


def _lookup[K, V](table: Mapping[K, V], key: K, what: str) -> V:
    if key not in table:
        raise MalformedResponseError(Dependency.GITHUB, f"unknown {what} {key!r}")
    return table[key]


def snapshot(
    pull: PullDto,
    *,
    repository: str,
    number: int,
    files: Sequence[ChangedFile],
    threads: Sequence[ReviewThread],
    checks: Sequence[CheckRun],
) -> PullRequestSnapshot:
    return PullRequestSnapshot(
        repository=repository,
        number=number,
        title=pull.title,
        body=pull.body or "",
        author=pull.user.login,
        author_is_bot=pull.user.type == _BOT,
        draft=pull.draft,
        labels=frozenset(label.name for label in pull.labels),
        base_ref=pull.base.ref,
        base_sha=pull.base.sha,
        head_sha=pull.head.sha,
        files=tuple(files),
        threads=tuple(threads),
        checks=tuple(checks),
    )


def changed_file(dto: FileDto) -> ChangedFile:
    return ChangedFile(
        path=dto.filename,
        status=_lookup(_FILE_STATUSES, dto.status, "file status"),
        additions=dto.additions,
        deletions=dto.deletions,
        patch=dto.patch,
        previous_path=dto.previous_filename,
    )


def review_thread(dto: _Thread) -> ReviewThread:
    author = dto.comments.nodes[0].author
    if author is None:
        return ReviewThread(author=_GHOST, author_is_bot=False, resolved=dto.is_resolved)
    return ReviewThread(
        author=author.login, author_is_bot=author.typename == _BOT, resolved=dto.is_resolved
    )


def check_runs(page: CheckRunsPage) -> list[CheckRun]:
    return [
        CheckRun(
            name=run.name,
            conclusion=CheckConclusion.PENDING
            if run.status != "completed"
            else _lookup(_CONCLUSIONS, run.conclusion, "check run conclusion"),
        )
        for run in page.check_runs
    ]


class CommentDto(_Response):
    id: int
    html_url: str
    body: str = ""
    # A deleted account's comments have no user.
    user: _User | None = None


COMMENTS = TypeAdapter(tuple[CommentDto, ...])
LABELS = TypeAdapter(tuple[_Label, ...])


class Created(_Response):
    """A check run or reaction GitHub created; only its id is read, to confirm the answer."""

    id: int
