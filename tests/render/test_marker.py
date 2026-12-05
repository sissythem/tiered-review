import pytest

from tests.builders import BASE_SHA, HEAD_SHA, review_state
from tiered_review.core.errors import MalformedResponseError
from tiered_review.core.models import Tier
from tiered_review.render.marker import MARKER_PREFIX, ReviewState, find_state, render_marker


def test_the_marker_is_a_compact_hidden_comment():
    marker = render_marker(review_state())

    assert marker.startswith(MARKER_PREFIX)
    assert marker.endswith(" -->")
    assert "\n" not in marker
    assert '"version":1' in marker


@pytest.mark.parametrize(
    "state",
    [
        review_state(),
        review_state(tier=Tier.COMPLEX, reviewed=False),
        review_state(patch_id="p-123", approved=True),
    ],
)
def test_the_state_round_trips_through_a_comment(state: ReviewState):
    body = f"### tiered-review\n\nSome text.\n\n{render_marker(state)}\n"

    assert find_state(body) == state


def test_a_marker_written_before_approval_was_recorded_reads_as_not_approved():
    body = (
        f'{MARKER_PREFIX}{{"version":1,"head_sha":"{HEAD_SHA}","base_sha":"{BASE_SHA}",'
        '"tier":"simple","reviewed":true,"patch_id":"p-1"} -->'
    )

    assert find_state(body) == review_state(patch_id="p-1", approved=False)


@pytest.mark.parametrize("body", ["", "LGTM", "<!-- some other bot -->"])
def test_a_comment_without_the_marker_has_no_state(body: str):
    assert find_state(body) is None


@pytest.mark.parametrize(
    "body",
    [
        f"{MARKER_PREFIX}{{not json -->",
        render_marker(review_state()).replace('"version":1', '"version":2'),
        f'{MARKER_PREFIX}{{"version":1,"head_sha":"a"}} -->',
        f'{MARKER_PREFIX}{{"version":1,"head_sha":"a","base_sha":"b"',
    ],
    ids=["invalid-json", "unknown-version", "missing-fields", "unclosed"],
)
def test_a_corrupt_marker_raises(body: str):
    with pytest.raises(MalformedResponseError, match="walkthrough marker"):
        find_state(body)


def test_the_last_marker_wins():
    older = review_state(tier=Tier.COMPLEX)
    newer = review_state(tier=Tier.SIMPLE)

    assert find_state(f"{render_marker(older)}\n{render_marker(newer)}") == newer


def test_a_value_cannot_close_the_comment_early():
    state = review_state().model_copy(update={"patch_id": "x --> <b>owned</b> <!--"})

    marker = render_marker(state)

    assert marker.count("-->") == 1
    assert ">" not in marker.removesuffix(" -->")
    assert find_state(f"{marker}\n") == state
