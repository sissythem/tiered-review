from collections.abc import AsyncIterator

import httpx
import pytest

from tests.adapters.test_github_writer import API, BOT, TOKEN, Script, ok
from tests.builders import HEAD_SHA, REPOSITORY, finding_on
from tiered_review.adapters.github.reviews import GitHubReviewWriter
from tiered_review.core.errors import MalformedResponseError, UpstreamError
from tiered_review.core.protocols import AutoMergeResult
from tiered_review.render.inline import render_finding_comment

REVIEWS = f"/repos/{REPOSITORY}/pulls/7/reviews"
PULL = f"/repos/{REPOSITORY}/pulls/7"
MERGE = f"{PULL}/merge"
GRAPHQL = "/graphql"
NODE = ok({"node_id": "PR_kwDO123", "number": 7})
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


def dismissal(review_id: int) -> str:
    return f"{REVIEWS}/{review_id}/dismissals"


def review(review_id: int, state: str, login: str | None = BOT) -> dict[str, object]:
    user = None if login is None else {"login": login, "type": "Bot"}
    return {"id": review_id, "state": state, "user": user}


def graphql_errors(*messages: str) -> httpx.Response:
    errors = [{"type": "UNPROCESSABLE", "message": message} for message in messages]
    return ok({"data": None, "errors": errors})


async def test_only_our_own_approvals_are_dismissed(script: Script, writer: GitHubReviewWriter):
    next_link = {"Link": f'<{API}{REVIEWS}?per_page=100&page=2>; rel="next"'}
    first_page = [
        review(1, "APPROVED"),
        review(2, "APPROVED", "alice"),
        review(3, "COMMENTED"),
        review(4, "DISMISSED"),
    ]
    script.routes = {
        ("GET", REVIEWS): [
            ok(first_page, headers=next_link),
            ok([review(5, "APPROVED", "Tiered-Review[bot]"), review(6, "APPROVED", None)]),
        ],
        ("PUT", dismissal(1)): [ok({})],
        ("PUT", dismissal(5)): [ok({})],
    }

    dismissed = await writer.dismiss_own_approvals(REPOSITORY, 7, message="New commits")

    assert dismissed == 2
    assert [call for call in script.calls() if call[0] == "PUT"] == [
        ("PUT", dismissal(1)),
        ("PUT", dismissal(5)),
    ]
    assert script.body(2) == {"message": "New commits", "event": "DISMISS"}


async def test_without_our_approvals_nothing_is_dismissed(
    script: Script, writer: GitHubReviewWriter
):
    script.routes = {("GET", REVIEWS): [ok([review(2, "APPROVED", "alice")])]}

    assert await writer.dismiss_own_approvals(REPOSITORY, 7, message="New commits") == 0
    assert script.calls() == [("GET", REVIEWS)]


async def test_listing_and_dismissing_are_retried_on_a_server_error(
    script: Script, writer: GitHubReviewWriter
):
    script.routes = {
        ("GET", REVIEWS): [httpx.Response(502), ok([review(1, "APPROVED")])],
        ("PUT", dismissal(1)): [httpx.Response(503), ok({})],
    }

    assert await writer.dismiss_own_approvals(REPOSITORY, 7, message="New commits") == 1
    assert len(script.requests) == 4


@pytest.mark.parametrize(
    ("enabled", "mutation", "expected"),
    [
        (True, "enablePullRequestAutoMerge", AutoMergeResult.ENABLED),
        (False, "disablePullRequestAutoMerge", AutoMergeResult.DISABLED),
    ],
)
async def test_auto_merge_is_set_on_the_pull_requests_node(
    script: Script,
    writer: GitHubReviewWriter,
    enabled: bool,
    mutation: str,
    expected: AutoMergeResult,
):
    script.routes = {
        ("GET", PULL): [NODE],
        ("POST", GRAPHQL): [ok({"data": {mutation: {"clientMutationId": None}}})],
    }

    assert await writer.set_automerge(REPOSITORY, 7, enabled=enabled) is expected
    sent = script.body(1)
    assert mutation in sent["query"]
    assert ("mergeMethod: SQUASH" in sent["query"]) is enabled
    assert sent["variables"] == {"id": "PR_kwDO123"}


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Pull request Pull request is in clean status", AutoMergeResult.ALREADY_MERGEABLE),
        (
            "Pull request Auto merge is not allowed for this repository",
            AutoMergeResult.NOT_ALLOWED,
        ),
        ("Auto-merge is not allowed for this repository", AutoMergeResult.NOT_ALLOWED),
    ],
)
async def test_a_refusal_github_states_is_an_outcome_not_an_error(
    script: Script, writer: GitHubReviewWriter, message: str, expected: AutoMergeResult
):
    script.routes = {("GET", PULL): [NODE], ("POST", GRAPHQL): [graphql_errors(message)]}

    assert await writer.set_automerge(REPOSITORY, 7, enabled=True) is expected
    assert ("PUT", MERGE) not in script.calls()


async def test_disabling_auto_merge_that_is_not_enabled_is_already_done(
    script: Script, writer: GitHubReviewWriter
):
    script.routes = {
        ("GET", PULL): [NODE],
        ("POST", GRAPHQL): [graphql_errors("Can't disable auto-merge for this pull request.")],
    }

    assert await writer.set_automerge(REPOSITORY, 7, enabled=False) is AutoMergeResult.DISABLED


async def test_any_other_graphql_error_raises(script: Script, writer: GitHubReviewWriter):
    script.routes = {
        ("GET", PULL): [NODE],
        ("POST", GRAPHQL): [graphql_errors("Resource not accessible by integration")],
    }

    with pytest.raises(UpstreamError, match="GraphQL errors: Resource not accessible"):
        await writer.set_automerge(REPOSITORY, 7, enabled=True)


async def test_a_graphql_answer_without_data_or_errors_is_malformed(
    script: Script, writer: GitHubReviewWriter
):
    script.routes = {("GET", PULL): [NODE], ("POST", GRAPHQL): [ok({"data": None})]}

    with pytest.raises(MalformedResponseError, match="without data"):
        await writer.set_automerge(REPOSITORY, 7, enabled=False)


async def test_the_auto_merge_mutation_is_not_retried(script: Script, writer: GitHubReviewWriter):
    script.routes = {
        ("GET", PULL): [NODE],
        ("POST", GRAPHQL): [httpx.Response(502), ok({"data": {}})],
    }

    with pytest.raises(UpstreamError, match="HTTP 502 on /graphql"):
        await writer.set_automerge(REPOSITORY, 7, enabled=True)

    assert script.calls().count(("POST", GRAPHQL)) == 1


async def test_a_merge_is_a_squash_pinned_to_the_reviewed_head(
    script: Script, writer: GitHubReviewWriter
):
    script.routes = {("PUT", MERGE): [ok({"merged": True, "sha": "c" * 40})]}

    await writer.merge(REPOSITORY, 7, head_sha=HEAD_SHA)

    assert script.body(0) == {"merge_method": "squash", "sha": HEAD_SHA}


@pytest.mark.parametrize(
    ("status", "message", "reason"),
    [
        (409, "Head branch was modified. Review and try the merge again.", "head moved"),
        (405, "Pull Request is not mergeable", "not mergeable"),
        (502, "Bad Gateway", "HTTP 502"),
    ],
)
async def test_a_failed_merge_raises_with_the_reason_and_is_not_retried(
    script: Script, writer: GitHubReviewWriter, status: int, message: str, reason: str
):
    script.routes = {("PUT", MERGE): [ok({"message": message}, status=status), ok({})]}

    with pytest.raises(UpstreamError, match=reason):
        await writer.merge(REPOSITORY, 7, head_sha=HEAD_SHA)

    assert len(script.requests) == 1
