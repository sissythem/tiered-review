import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from tests.builders import HEAD_SHA, REPOSITORY
from tiered_review.adapters.github import GitHubWriter
from tiered_review.adapters.github.writer import SUMMARY_LIMIT, TRUNCATION_MARKER
from tiered_review.core.errors import UpstreamError
from tiered_review.core.models import CheckConclusion, CheckReport
from tiered_review.core.protocols import Reaction

TOKEN = "ghs_secret-installation-token"
API = "https://api.github.test"
BOT = "tiered-review[bot]"
MARKER = "<!-- tiered-review:walkthrough -->"
COMMENTS = f"/repos/{REPOSITORY}/issues/7/comments"
CHECK_RUNS = f"/repos/{REPOSITORY}/check-runs"
OUR_URL = f"https://github.test/{REPOSITORY}/pull/7#issuecomment-11"
NEW_URL = f"https://github.test/{REPOSITORY}/pull/7#issuecomment-99"

type Outcome = httpx.Response | Exception
type Json = Mapping[str, object]


def edit_path(comment_id: int) -> str:
    return f"/repos/{REPOSITORY}/issues/comments/{comment_id}"


@dataclass
class Script:
    """Serves scripted outcomes per (method, path), in order, and records every request."""

    routes: dict[tuple[str, str], list[Outcome]]
    requests: list[httpx.Request] = field(default_factory=list[httpx.Request])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        outcome = self.routes[(request.method, request.url.path)].pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def calls(self) -> list[tuple[str, str]]:
        return [(request.method, request.url.path) for request in self.requests]

    def body(self, index: int) -> dict[str, Any]:
        return json.loads(self.requests[index].content)


def ok(payload: object, *, status: int = 200, headers: dict[str, str] | None = None):
    return httpx.Response(status, json=payload, headers=headers)


def comment(comment_id: int, body: str, login: str | None = BOT, user_type: str = "Bot") -> Json:
    user = None if login is None else {"login": login, "type": user_type}
    url = f"https://github.test/{REPOSITORY}/pull/7#issuecomment-{comment_id}"
    return {"id": comment_id, "html_url": url, "body": body, "user": user}


CREATED = ok(comment(99, "new"), status=201)


def report(**overrides: object) -> CheckReport:
    fields: dict[str, object] = {
        "name": "tiered-review/gate",
        "conclusion": CheckConclusion.SUCCESS,
        "title": "Simple tier: no findings",
        "summary": "Nothing to block.",
    }
    return CheckReport.model_validate(fields | overrides)


@pytest.fixture
async def script() -> Script:
    return Script({})


@pytest.fixture
async def writer(script: Script) -> AsyncIterator[GitHubWriter]:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    transport = httpx.MockTransport(script)
    async with httpx.AsyncClient(base_url=API, transport=transport, headers=headers) as client:
        yield GitHubWriter(client, author_login=BOT, initial_wait=0, max_wait=0)


async def upsert(writer: GitHubWriter) -> str:
    return await writer.upsert_comment(REPOSITORY, 7, marker=MARKER, body=f"{MARKER}\nWalkthrough")


async def test_a_comment_is_created_when_none_carries_the_marker(
    script: Script, writer: GitHubWriter
):
    script.routes = {
        ("GET", COMMENTS): [ok([comment(5, "Looks good to me", "alice", "User")])],
        ("POST", COMMENTS): [CREATED],
    }

    assert await upsert(writer) == NEW_URL
    assert script.calls() == [("GET", COMMENTS), ("POST", COMMENTS)]
    assert script.body(1) == {"body": f"{MARKER}\nWalkthrough"}


async def test_our_own_marked_comment_is_updated_in_place(script: Script, writer: GitHubWriter):
    script.routes = {
        ("GET", COMMENTS): [ok([comment(11, f"{MARKER}\nOld walkthrough", "Tiered-Review[bot]")])],
        ("PATCH", edit_path(11)): [ok(comment(11, "updated"))],
    }

    assert await upsert(writer) == OUR_URL
    assert script.calls() == [("GET", COMMENTS), ("PATCH", edit_path(11))]
    assert script.body(1) == {"body": f"{MARKER}\nWalkthrough"}


@pytest.mark.parametrize(
    "theirs",
    [
        comment(5, f"Quoting it: {MARKER}", "mallory", "User"),
        comment(6, MARKER, "other-app[bot]", "Bot"),
        comment(7, MARKER, None),
    ],
)
async def test_a_marker_in_someone_elses_comment_is_never_edited(
    script: Script, writer: GitHubWriter, theirs: Json
):
    script.routes = {("GET", COMMENTS): [ok([theirs])], ("POST", COMMENTS): [CREATED]}

    assert await upsert(writer) == NEW_URL
    assert script.calls() == [("GET", COMMENTS), ("POST", COMMENTS)]


async def test_comments_are_searched_across_pages(script: Script, writer: GitHubWriter):
    next_link = {"Link": f'<{API}{COMMENTS}?per_page=100&page=2>; rel="next"'}
    script.routes = {
        ("GET", COMMENTS): [
            ok([comment(5, "first page", "alice", "User")], headers=next_link),
            ok([comment(11, MARKER)]),
        ],
        ("PATCH", edit_path(11)): [ok(comment(11, "updated"))],
    }

    assert await upsert(writer) == OUR_URL


async def test_listing_comments_is_retried_on_a_server_error(script: Script, writer: GitHubWriter):
    script.routes = {
        ("GET", COMMENTS): [httpx.Response(502), ok([])],
        ("POST", COMMENTS): [CREATED],
    }

    assert await upsert(writer) == NEW_URL
    assert script.calls().count(("GET", COMMENTS)) == 2


async def test_creating_a_comment_is_not_retried_on_a_server_error(
    script: Script, writer: GitHubWriter
):
    script.routes = {
        ("GET", COMMENTS): [ok([])],
        ("POST", COMMENTS): [httpx.Response(502), CREATED],
    }

    with pytest.raises(UpstreamError, match=f"HTTP 502 on {COMMENTS}"):
        await upsert(writer)

    assert script.calls().count(("POST", COMMENTS)) == 1


async def test_updating_a_comment_is_retried_on_a_server_error(
    script: Script, writer: GitHubWriter
):
    script.routes = {
        ("GET", COMMENTS): [ok([comment(11, MARKER)])],
        ("PATCH", edit_path(11)): [httpx.Response(502), ok(comment(11, "updated"))],
    }

    assert await upsert(writer) == OUR_URL
    assert script.calls().count(("PATCH", edit_path(11))) == 2


async def test_a_check_run_is_posted_completed_with_its_output(
    script: Script, writer: GitHubWriter
):
    script.routes = {("POST", CHECK_RUNS): [ok({"id": 1}, status=201)]}

    await writer.publish_check(REPOSITORY, HEAD_SHA, report(conclusion=CheckConclusion.FAILURE))

    assert script.body(0) == {
        "name": "tiered-review/gate",
        "head_sha": HEAD_SHA,
        "status": "completed",
        "conclusion": "failure",
        "output": {"title": "Simple tier: no findings", "summary": "Nothing to block."},
    }


async def test_creating_a_check_run_is_not_retried_on_a_server_error(
    script: Script, writer: GitHubWriter
):
    script.routes = {("POST", CHECK_RUNS): [httpx.Response(502), ok({"id": 1}, status=201)]}

    with pytest.raises(UpstreamError):
        await writer.publish_check(REPOSITORY, HEAD_SHA, report())

    assert len(script.requests) == 1


@pytest.mark.parametrize(
    ("length", "truncated"), [(SUMMARY_LIMIT, False), (SUMMARY_LIMIT + 1, True)]
)
async def test_a_summary_over_githubs_limit_is_truncated_with_a_marker(
    script: Script, writer: GitHubWriter, length: int, truncated: bool
):
    script.routes = {("POST", CHECK_RUNS): [ok({"id": 1}, status=201)]}

    await writer.publish_check(REPOSITORY, HEAD_SHA, report(summary="x" * length))

    summary: str = script.body(0)["output"]["summary"]
    assert len(summary) == SUMMARY_LIMIT
    assert summary.endswith(TRUNCATION_MARKER) is truncated


@pytest.mark.parametrize(
    "conclusion", [CheckConclusion.PENDING, CheckConclusion.CANCELLED, CheckConclusion.SKIPPED]
)
def test_a_check_report_concludes_only_success_failure_or_neutral(conclusion: CheckConclusion):
    with pytest.raises(ValidationError, match="cannot conclude"):
        report(conclusion=conclusion)


LABELS = f"/repos/{REPOSITORY}/issues/7/labels"
SKIP_LABEL_PATH = f"{LABELS}/tiered-review:skip"
REACTIONS = f"/repos/{REPOSITORY}/issues/comments/42/reactions"


async def test_a_plain_comment_is_posted_without_looking_for_ours(
    script: Script, writer: GitHubWriter
):
    script.routes = {("POST", COMMENTS): [CREATED]}

    assert await writer.post_comment(REPOSITORY, 7, body="Paused") == NEW_URL
    assert script.calls() == [("POST", COMMENTS)]
    assert script.body(0) == {"body": "Paused"}


async def test_a_label_is_added_and_retried_on_a_server_error(script: Script, writer: GitHubWriter):
    script.routes = {("POST", LABELS): [httpx.Response(502), ok([{"name": "tiered-review:skip"}])]}

    await writer.add_label(REPOSITORY, 7, label="tiered-review:skip")

    assert script.calls() == [("POST", LABELS), ("POST", LABELS)]
    assert script.body(1) == {"labels": ["tiered-review:skip"]}


@pytest.mark.parametrize("status", [200, 404])
async def test_removing_a_label_succeeds_whether_or_not_it_was_there(
    script: Script, writer: GitHubWriter, status: int
):
    script.routes = {("DELETE", SKIP_LABEL_PATH): [httpx.Response(status, json=[])]}

    await writer.remove_label(REPOSITORY, 7, label="tiered-review:skip")

    assert script.calls() == [("DELETE", SKIP_LABEL_PATH)]
    assert script.requests[0].url.raw_path.endswith(b"/labels/tiered-review%3Askip")


async def test_removing_a_label_fails_on_any_other_refusal(script: Script, writer: GitHubWriter):
    script.routes = {("DELETE", SKIP_LABEL_PATH): [httpx.Response(403)]}

    with pytest.raises(UpstreamError, match="HTTP 403"):
        await writer.remove_label(REPOSITORY, 7, label="tiered-review:skip")


async def test_a_reaction_is_sent_once_even_on_a_server_error(script: Script, writer: GitHubWriter):
    script.routes = {("POST", REACTIONS): [httpx.Response(502), ok({"id": 1}, status=201)]}

    with pytest.raises(UpstreamError, match="HTTP 502"):
        await writer.add_reaction(REPOSITORY, 42, Reaction.EYES)

    assert script.calls() == [("POST", REACTIONS)]


async def test_a_reaction_names_its_content(script: Script, writer: GitHubWriter):
    script.routes = {("POST", REACTIONS): [ok({"id": 1}, status=201)]}

    await writer.add_reaction(REPOSITORY, 42, Reaction.EYES)

    assert script.body(0) == {"content": "eyes"}
