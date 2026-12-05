from collections.abc import AsyncIterator

import httpx
import pytest

from tests.adapters.test_github_writer import API, BOT, TOKEN, Script, ok
from tests.builders import HEAD_SHA, REPOSITORY, finding_on
from tiered_review.adapters.github.reviews import GitHubReviewWriter
from tiered_review.core.errors import UpstreamError
from tiered_review.render.inline import render_finding_comment

REVIEWS = f"/repos/{REPOSITORY}/pulls/7/reviews"
POSTED = ok({"id": 1, "state": "APPROVED"})


@pytest.fixture
async def script() -> Script:
    return Script({})


@pytest.fixture
async def writer(script: Script) -> AsyncIterator[GitHubReviewWriter]:
    headers = {"Authorization": f"Bearer {TOKEN}"}
    transport = httpx.MockTransport(script)
    async with httpx.AsyncClient(base_url=API, transport=transport, headers=headers) as client:
        yield GitHubReviewWriter(client, author_login=BOT, initial_wait=0, max_wait=0)


@pytest.mark.parametrize(("approve", "event"), [(True, "APPROVE"), (False, "COMMENT")])
async def test_one_review_is_posted_on_the_head_commit(
    script: Script, writer: GitHubReviewWriter, approve: bool, event: str
):
    script.routes = {("POST", REVIEWS): [POSTED]}
    single = finding_on("src/app.py", 12)

    await writer.publish_review(
        REPOSITORY, 7, head_sha=HEAD_SHA, body="Summary", findings=(single,), approve=approve
    )

    assert script.body(0) == {
        "commit_id": HEAD_SHA,
        "event": event,
        "body": "Summary",
        "comments": [
            {
                "path": "src/app.py",
                "line": 12,
                "side": "RIGHT",
                "body": render_finding_comment(single),
            }
        ],
    }


async def test_a_multi_line_finding_is_commented_on_its_whole_range(
    script: Script, writer: GitHubReviewWriter
):
    script.routes = {("POST", REVIEWS): [POSTED]}

    await writer.publish_review(
        REPOSITORY,
        7,
        head_sha=HEAD_SHA,
        body="Summary",
        findings=(finding_on("src/app.py", 12, 14),),
        approve=False,
    )

    comment = script.body(0)["comments"][0]
    assert {key: comment[key] for key in ("start_line", "start_side", "line", "side")} == {
        "start_line": 12,
        "start_side": "RIGHT",
        "line": 14,
        "side": "RIGHT",
    }


async def test_an_approval_without_findings_has_no_comments(
    script: Script, writer: GitHubReviewWriter
):
    script.routes = {("POST", REVIEWS): [POSTED]}

    await writer.publish_review(
        REPOSITORY, 7, head_sha=HEAD_SHA, body="Looks good", findings=(), approve=True
    )

    assert script.body(0)["comments"] == []


async def test_nothing_is_posted_without_findings_or_an_approval(
    script: Script, writer: GitHubReviewWriter
):
    await writer.publish_review(
        REPOSITORY, 7, head_sha=HEAD_SHA, body="Summary", findings=(), approve=False
    )

    assert script.requests == []


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (
            {"message": "Unprocessable Entity", "errors": ["Line could not be resolved"]},
            "Unprocessable Entity; Line could not be resolved",
        ),
        (
            {"message": "Validation Failed", "errors": [{"code": "invalid", "message": "Bad"}]},
            "Validation Failed; Bad",
        ),
        ({"message": "Validation Failed"}, "Validation Failed"),
    ],
)
async def test_a_rejected_review_carries_githubs_reason(
    script: Script, writer: GitHubReviewWriter, payload: dict[str, object], reason: str
):
    script.routes = {("POST", REVIEWS): [ok(payload, status=422)]}

    with pytest.raises(UpstreamError, match=f"HTTP 422 on {REVIEWS}: {reason}$"):
        await writer.publish_review(
            REPOSITORY,
            7,
            head_sha=HEAD_SHA,
            body="Summary",
            findings=(finding_on("src/app.py", 99),),
            approve=False,
        )


async def test_posting_a_review_is_not_retried_on_a_server_error(
    script: Script, writer: GitHubReviewWriter
):
    script.routes = {("POST", REVIEWS): [httpx.Response(502), POSTED]}

    with pytest.raises(UpstreamError, match=f"HTTP 502 on {REVIEWS}"):
        await writer.publish_review(
            REPOSITORY, 7, head_sha=HEAD_SHA, body="Summary", findings=(), approve=True
        )

    assert len(script.requests) == 1
