import re

import pytest

from tests.builders import finding
from tiered_review.core.models import Dimension, Finding, Severity
from tiered_review.render.inline import render_finding_comment

ZWJ = "‍"


def with_text(**fields: object) -> Finding:
    return finding().model_copy(update=fields)


@pytest.mark.parametrize("severity", list(Severity))
def test_the_comment_opens_with_the_bold_severity_and_the_dimension(severity: Severity):
    comment = render_finding_comment(
        with_text(severity=severity, dimension=Dimension.TESTS, title="Missing test")
    )

    label, title, body = comment.split("\n\n")
    assert label == f"**{severity}** · tests"
    assert title == "**Missing test**"
    assert body == "The loop stops one widget early."


def test_a_suggestion_is_posted_as_a_github_suggestion_block():
    comment = render_finding_comment(with_text(suggestion="count = len(widgets)\n"))

    assert comment.endswith("\n\n```suggestion\ncount = len(widgets)\n```")


def test_an_empty_suggestion_suggests_deleting_the_lines():
    comment = render_finding_comment(with_text(suggestion=""))

    assert comment.endswith("\n\n```suggestion\n```")


def test_without_a_suggestion_there_is_no_block():
    assert "```" not in render_finding_comment(finding())


@pytest.mark.parametrize("inner", ["```", "````\nmore", "x = '`````'"])
def test_backticks_in_a_suggestion_cannot_close_its_fence(inner: str):
    comment = render_finding_comment(with_text(suggestion=f"before\n{inner}\nafter"))

    block = comment.split("\n\n")[-1]
    fence = re.match(r"`+", block)
    assert fence is not None
    longest_inside = max(len(run) for run in re.findall(r"`+", inner))
    assert len(fence.group()) > longest_inside
    assert block == f"{fence.group()}suggestion\nbefore\n{inner}\nafter\n{fence.group()}"


@pytest.mark.parametrize(
    ("field", "text"),
    [
        ("body", "Fine <!-- tiered-review:walkthrough --> really"),
        ("title", "Hidden <!-- note"),
    ],
)
def test_html_comments_in_model_text_are_broken(field: str, text: str):
    comment = render_finding_comment(with_text(**{field: text}))

    assert "<!--" not in comment


@pytest.mark.parametrize(
    ("field", "text", "expected"),
    [
        ("body", "Ask @alice and @octo/security", f"Ask @{ZWJ}alice and @{ZWJ}octo/security"),
        ("title", "Ping @bob", f"Ping @{ZWJ}bob"),
    ],
)
def test_mentions_in_model_text_do_not_notify_anyone(field: str, text: str, expected: str):
    comment = render_finding_comment(with_text(**{field: text}))

    assert expected in comment
    assert re.search(r"@\w", comment) is None


def test_the_suggestion_is_left_byte_for_byte_since_it_may_be_committed():
    code = "@decorator\n# <!-- kept -->\n"

    comment = render_finding_comment(with_text(suggestion=code))

    assert f"```suggestion\n{code}```" in comment


GITHUB_TOKEN = "ghp_" + "a1B2c3D4" * 5


@pytest.mark.parametrize("field", ["title", "body"])
def test_a_credential_in_model_text_is_redacted(field: str):
    comment = render_finding_comment(with_text(**{field: f"Leaked {GITHUB_TOKEN} here"}))

    assert GITHUB_TOKEN not in comment
    assert "Leaked [redacted] here" in comment


def test_a_suggestion_holding_a_credential_is_withheld_not_half_redacted():
    comment = render_finding_comment(with_text(suggestion=f'TOKEN = "{GITHUB_TOKEN}"\n'))

    assert GITHUB_TOKEN not in comment
    assert "```" not in comment
    assert comment.endswith("\n\n_A suggestion was withheld because it contained a credential._")
