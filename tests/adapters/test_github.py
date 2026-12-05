import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field

import httpx
import pytest

from tests.builders import BASE_SHA, HEAD_SHA, REPOSITORY
from tiered_review.adapters.github import GitHubReader
from tiered_review.core.errors import MalformedResponseError, UpstreamError
from tiered_review.core.models import (
    ChangedFile,
    CheckConclusion,
    CheckRun,
    FileStatus,
    MarkedComment,
    PullRequestSnapshot,
    ReviewThread,
)

TOKEN = "ghp_secret-token-value"
API = "https://api.github.test"
PULL = f"/repos/{REPOSITORY}/pulls/7"
FILES = f"{PULL}/files"
GRAPHQL = "/graphql"
RUNS = f"/repos/{REPOSITORY}/commits/{HEAD_SHA}/check-runs"

type Outcome = httpx.Response | Exception
type Json = Mapping[str, object]


@dataclass
class Script:
    """Serves scripted outcomes per path, in order, and records every request."""

    routes: dict[str, list[Outcome]]
    requests: list[httpx.Request] = field(default_factory=list[httpx.Request])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        outcome = self.routes[request.url.path].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]


def ok(payload: object, *, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(200, json=payload, headers=headers)


def pull(*, user_type: str = "User", body: str | None = None) -> Json:
    return {
        "title": "Fix the widget count",
        "body": body,
        "user": {"login": "alice", "type": user_type},
        "draft": False,
        "labels": [{"name": "bug"}],
        "base": {"ref": "main", "sha": BASE_SHA},
        "head": {"sha": HEAD_SHA},
    }


def file(name: str = "src/app.py", status: str = "modified", **extra: object) -> Json:
    return {"filename": name, "status": status, "additions": 2, "deletions": 1, **extra}


def thread(author: Json | None, *, resolved: bool = False) -> Json:
    return {"isResolved": resolved, "comments": {"nodes": [{"author": author}]}}


def threads(*nodes: Json, next_cursor: str | None = None) -> Json:
    page_info = {"hasNextPage": next_cursor is not None, "endCursor": next_cursor}
    connection = {"pageInfo": page_info, "nodes": list(nodes)}
    return {"data": {"repository": {"pullRequest": {"reviewThreads": connection}}}}


def runs(*items: Json) -> Json:
    return {"total_count": len(items), "check_runs": list(items)}


def run(status: str = "completed", conclusion: str | None = "success") -> Json:
    return {"name": "tests", "status": status, "conclusion": conclusion}


def routes(**overrides: list[Outcome]) -> dict[str, list[Outcome]]:
    served: dict[str, list[Outcome]] = {
        PULL: [ok(pull())],
        FILES: [ok([file()])],
        GRAPHQL: [ok(threads())],
        RUNS: [ok(runs(run()))],
    }
    named = {"pull": PULL, "files": FILES, "graphql": GRAPHQL, "runs": RUNS}
    return served | {named[key]: value for key, value in overrides.items()}


@pytest.fixture
async def script() -> Script:
    return Script(routes())


@pytest.fixture
async def reader(script: Script) -> AsyncIterator[GitHubReader]:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    transport = httpx.MockTransport(script)
    async with httpx.AsyncClient(base_url=API, transport=transport, headers=headers) as client:
        yield GitHubReader(client, initial_wait=0, max_wait=0)


async def test_a_snapshot_gathers_the_pull_its_files_threads_and_checks(
    script: Script, reader: GitHubReader
):
    script.routes = routes(
        files=[ok([file(patch="@@ -1 +1 @@\n-a\n+b")])],
        graphql=[ok(threads(thread({"login": "bob", "__typename": "User"}, resolved=True)))],
    )

    snapshot = await reader.snapshot(REPOSITORY, 7)

    assert snapshot == PullRequestSnapshot(
        repository=REPOSITORY,
        number=7,
        title="Fix the widget count",
        author="alice",
        author_is_bot=False,
        draft=False,
        labels=frozenset({"bug"}),
        base_ref="main",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        files=(
            ChangedFile(
                path="src/app.py",
                status=FileStatus.MODIFIED,
                additions=2,
                deletions=1,
                patch="@@ -1 +1 @@\n-a\n+b",
            ),
        ),
        threads=(ReviewThread(author="bob", author_is_bot=False, resolved=True),),
        checks=(CheckRun(name="tests", conclusion=CheckConclusion.SUCCESS),),
    )


async def test_files_stop_at_githubs_limit_of_3000(script: Script, reader: GitHubReader):
    next_link = {"Link": f'<{API}{FILES}?per_page=100&page=2>; rel="next"'}
    full = [file(f"f{index}.py") for index in range(3000)]
    script.routes = routes(files=[ok(full, headers=next_link)])

    assert len((await reader.snapshot(REPOSITORY, 7)).files) == 3000
    assert script.paths().count(FILES) == 1


async def test_review_threads_are_read_page_by_page(script: Script, reader: GitHubReader):
    alice = {"login": "alice", "__typename": "User"}
    script.routes = routes(
        graphql=[ok(threads(thread(alice), next_cursor="c1")), ok(threads(thread(alice)))]
    )

    snapshot = await reader.snapshot(REPOSITORY, 7)

    assert len(snapshot.threads) == 2
    second_query = json.loads(script.requests[3].content)
    assert second_query["variables"]["after"] == "c1"


@pytest.mark.parametrize(("user_type", "is_bot"), [("Bot", True), ("User", False)])
async def test_the_author_is_a_bot_when_github_says_so(
    script: Script, reader: GitHubReader, user_type: str, is_bot: bool
):
    script.routes = routes(pull=[ok(pull(user_type=user_type))])

    assert (await reader.snapshot(REPOSITORY, 7)).author_is_bot is is_bot


@pytest.mark.parametrize(
    ("author", "expected"),
    [
        ({"login": "linter[bot]", "__typename": "Bot"}, ("linter[bot]", True)),
        ({"login": "bob", "__typename": "User"}, ("bob", False)),
        (None, ("ghost", False)),
    ],
)
async def test_a_thread_is_from_a_bot_only_when_its_author_is_one(
    script: Script, reader: GitHubReader, author: Json | None, expected: tuple[str, bool]
):
    script.routes = routes(graphql=[ok(threads(thread(author)))])

    (only,) = (await reader.snapshot(REPOSITORY, 7)).threads

    assert (only.author, only.author_is_bot) == expected


@pytest.mark.parametrize(
    ("github", "status"),
    [
        ("added", FileStatus.ADDED),
        ("removed", FileStatus.REMOVED),
        ("modified", FileStatus.MODIFIED),
        ("renamed", FileStatus.RENAMED),
        ("copied", FileStatus.ADDED),
        ("changed", FileStatus.MODIFIED),
        ("unchanged", FileStatus.MODIFIED),
    ],
)
async def test_every_github_file_status_has_a_nearest_status(
    script: Script, reader: GitHubReader, github: str, status: FileStatus
):
    script.routes = routes(files=[ok([file(status=github)])])

    assert (await reader.snapshot(REPOSITORY, 7)).files[0].status is status


@pytest.mark.parametrize(
    ("status", "conclusion", "expected"),
    [
        ("queued", None, CheckConclusion.PENDING),
        ("in_progress", None, CheckConclusion.PENDING),
        ("completed", "failure", CheckConclusion.FAILURE),
        ("completed", "timed_out", CheckConclusion.TIMED_OUT),
        ("completed", "stale", CheckConclusion.NEUTRAL),
    ],
)
async def test_a_check_run_is_pending_until_it_completes_with_a_conclusion(
    script: Script,
    reader: GitHubReader,
    status: str,
    conclusion: str | None,
    expected: CheckConclusion,
):
    script.routes = routes(runs=[ok(runs(run(status, conclusion)))])

    assert (await reader.snapshot(REPOSITORY, 7)).checks[0].conclusion is expected


@pytest.mark.parametrize(
    "overrides",
    [
        {"files": [ok([file(status="exploded")])]},
        {"runs": [ok(runs(run("completed", "maybe")))]},
        {"pull": [ok({"title": "no user"})]},
        {"files": [httpx.Response(200, text="not json")]},
    ],
)
async def test_an_unusable_payload_is_a_malformed_response(
    script: Script, reader: GitHubReader, overrides: dict[str, list[Outcome]]
):
    script.routes = routes(**overrides)

    with pytest.raises(MalformedResponseError):
        await reader.snapshot(REPOSITORY, 7)


async def test_graphql_errors_in_a_successful_response_fail_the_read(
    script: Script, reader: GitHubReader
):
    script.routes = routes(graphql=[ok({"data": None, "errors": [{"message": "rate limited"}]})])

    with pytest.raises(UpstreamError, match="rate limited"):
        await reader.snapshot(REPOSITORY, 7)


async def test_a_server_error_is_retried(script: Script, reader: GitHubReader):
    script.routes = routes(pull=[httpx.Response(502), ok(pull())])

    await reader.snapshot(REPOSITORY, 7)

    assert script.paths()[:2] == [PULL, PULL]


async def test_a_client_error_is_not_retried_and_never_shows_the_token(
    script: Script, reader: GitHubReader
):
    script.routes = routes(pull=[httpx.Response(404)])

    with pytest.raises(UpstreamError, match=f"HTTP 404 on {PULL}") as raised:
        await reader.snapshot(REPOSITORY, 7)

    assert script.paths() == [PULL]
    assert TOKEN not in str(raised.value)


async def test_read_file_returns_the_raw_text_at_the_ref(script: Script, reader: GitHubReader):
    path = f"/repos/{REPOSITORY}/contents/.github/tiered-review.yml"
    script.routes = {path: [httpx.Response(200, text="tier: auto\n")]}

    text = await reader.read_file(REPOSITORY, ".github/tiered-review.yml", "main")

    assert text == "tier: auto\n"
    (request,) = script.requests
    assert request.url.params["ref"] == "main"
    assert request.headers["Accept"] == "application/vnd.github.raw+json"


async def test_read_file_returns_none_when_the_file_is_absent(script: Script, reader: GitHubReader):
    script.routes = {f"/repos/{REPOSITORY}/contents/missing.yml": [httpx.Response(404)]}

    assert await reader.read_file(REPOSITORY, "missing.yml", "main") is None


COMMENTS = f"/repos/{REPOSITORY}/issues/7/comments"
MARKER = "<!-- tiered-review:state "


def comment(body: str, login: str | None = "app[bot]") -> Json:
    user = None if login is None else {"login": login, "type": "Bot"}
    return {"id": 1, "html_url": "https://github.test/c", "body": body, "user": user}


async def test_the_newest_marked_comment_wins_across_pages(script: Script, reader: GitHubReader):
    next_link = {"Link": f'<{API}{COMMENTS}?per_page=100&page=2>; rel="next"'}
    first = [comment(f"{MARKER}one -->"), comment(f"{MARKER}two -->", "mallory")]
    second = [comment(f"{MARKER}three -->", "bob"), comment("no marker here")]
    script.routes = {COMMENTS: [ok(first, headers=next_link), httpx.Response(502), ok(second)]}

    found = await reader.last_marked_comment(REPOSITORY, 7, marker=MARKER)

    assert found == MarkedComment(body=f"{MARKER}three -->", author="bob")
    assert script.paths() == [COMMENTS] * 3


@pytest.mark.parametrize(
    ("comments", "expected"),
    [
        pytest.param([comment("plain")], None, id="no-marker"),
        pytest.param([], None, id="no-comments"),
        pytest.param(
            [comment(f"{MARKER}x -->", None)],
            MarkedComment(body=f"{MARKER}x -->", author=None),
            id="deleted-account",
        ),
    ],
)
async def test_a_marked_comment_may_be_absent_or_authorless(
    script: Script, reader: GitHubReader, comments: list[Json], expected: MarkedComment | None
):
    script.routes = {COMMENTS: [ok(comments)]}

    assert await reader.last_marked_comment(REPOSITORY, 7, marker=MARKER) == expected
