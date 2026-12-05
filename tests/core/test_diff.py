import pytest

from tiered_review.core.diff import commentable_lines, commentable_ranges


@pytest.mark.parametrize(
    ("patch", "expected"),
    [
        ("@@ -1,2 +1,3 @@\n context\n-old\n+new\n+newer", {1, 2, 3}),
        ("@@ -10 +10 @@\n-old\n+new", {10}),
        ("@@ -10,3 +10 @@ def widget():\n-a\n-b\n b", {10}),
        ("@@ -0,0 +1,2 @@\n+first\n+second", {1, 2}),
        ("@@ -4,2 +3,0 @@\n-gone\n-also gone", set[int]()),
        ("@@ -1 +1,2 @@\n-old\n+new\n+newer\n\\ No newline at end of file", {1, 2}),
        ("@@ -1,2 +1,2 @@\n a\n\n+c", {1, 2, 3}),
        ("", set[int]()),
    ],
    ids=[
        "counts",
        "counts-omitted",
        "header-with-section-text",
        "new-file",
        "removed-only",
        "no-newline-marker",
        "stripped-blank-context",
        "empty",
    ],
)
def test_commentable_lines_are_the_added_and_context_lines_on_the_head_side(
    patch: str, expected: set[int]
):
    assert commentable_lines(patch) == expected


def test_each_hunk_is_its_own_range_and_removed_only_hunks_are_left_out():
    patch = (
        "@@ -1,3 +1,3 @@\n a\n-b\n+B\n c\n@@ -20,2 +20,0 @@\n-x\n-y\n@@ -40,2 +38,3 @@\n p\n+q\n r"
    )

    assert commentable_ranges(patch) == (range(1, 4), range(38, 41))


@pytest.mark.parametrize(
    "patch",
    [
        "@@ -1,2 +x,3 @@\n+new",
        "@@ broken @@\n+new",
        "+new\n@@ -1 +1 @@",
        "@@ -1 +1 @@\n*what",
    ],
    ids=["bad-number", "no-ranges", "line-before-header", "unknown-prefix"],
)
def test_a_malformed_patch_fails_loudly(patch: str):
    with pytest.raises(ValueError, match=r"hunk header|diff line"):
        commentable_lines(patch)
