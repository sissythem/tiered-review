import pytest

from tests.builders import finding_on, patched_file
from tiered_review.core.findings import (
    DroppedFinding,
    DropReason,
    FindingsValidation,
    validate_findings,
)
from tiered_review.core.models import ChangedFile, FileStatus, Finding, Severity

# Head-side lines 1-3 in the first hunk, 20-22 in the second.
TWO_HUNKS = "@@ -1,2 +1,3 @@\n a\n+b\n c\n@@ -18,3 +20,3 @@\n x\n-y\n+Y\n z"
APP = patched_file("src/app.py", TWO_HUNKS)
LIB = patched_file("lib/app.py", TWO_HUNKS)


def validate(
    *findings: Finding, files: tuple[ChangedFile, ...] = (APP, LIB), limit: int = 30
) -> FindingsValidation:
    return validate_findings(findings, files, max_findings=limit)


def reasons(result: FindingsValidation) -> list[DropReason]:
    return [dropped.reason for dropped in result.dropped]


@pytest.mark.parametrize(("start", "end"), [(1, 1), (1, 3), (20, 22), (21, 21)])
def test_a_finding_inside_one_hunk_is_kept(start: int, end: int):
    found = finding_on("src/app.py", start, end)

    assert validate(found) == FindingsValidation(kept=(found,), dropped=())


@pytest.mark.parametrize(
    ("finding", "files", "reason"),
    [
        (finding_on("src/other.py", 1), (APP,), DropReason.FILE_NOT_IN_DIFF),
        (
            finding_on("src/gone.py", 1),
            (patched_file("src/gone.py", "@@ -1 +0,0 @@\n-a", status=FileStatus.REMOVED),),
            DropReason.FILE_REMOVED,
        ),
        (finding_on("logo.png", 1), (patched_file("logo.png", None),), DropReason.NO_PATCH),
        (finding_on("src/app.py", 10), (APP,), DropReason.LINES_OUTSIDE_DIFF),
        (finding_on("src/app.py", 3, 4), (APP,), DropReason.LINES_OUTSIDE_DIFF),
        (finding_on("src/app.py", 2, 21), (APP,), DropReason.LINES_OUTSIDE_DIFF),
    ],
    ids=["not-in-diff", "removed", "no-patch", "outside", "runs-off-hunk", "spans-hunks"],
)
def test_a_finding_github_cannot_place_is_dropped_with_its_reason(
    finding: Finding, files: tuple[ChangedFile, ...], reason: DropReason
):
    assert validate(finding, files=files) == FindingsValidation(
        kept=(), dropped=(DroppedFinding(finding=finding, reason=reason),)
    )


def test_a_renamed_file_is_found_under_its_new_path_only():
    renamed = patched_file(
        "src/new.py", "@@ -1 +1 @@\n-a\n+b", status=FileStatus.RENAMED, previous_path="src/old.py"
    )
    on_new, on_old = finding_on("src/new.py", 1), finding_on("src/old.py", 1)

    result = validate(on_new, on_old, files=(renamed,))

    assert result.kept == (on_new,)
    assert reasons(result) == [DropReason.FILE_NOT_IN_DIFF]


def test_a_duplicate_is_dropped_and_the_more_severe_copy_survives():
    nit = finding_on("src/app.py", 1, 2, severity=Severity.NIT, title="Rename the counter")
    blocking = finding_on(
        "src/app.py", 2, 3, severity=Severity.BLOCKING, title="rename THE counter"
    )

    result = validate(nit, blocking)

    assert result.kept == (blocking,)
    assert result.dropped == (DroppedFinding(finding=nit, reason=DropReason.DUPLICATE),)


def test_of_two_equally_severe_duplicates_the_first_survives():
    first = finding_on("src/app.py", 1)
    second = first.model_copy(update={"body": "Said again."})

    assert validate(first, second).kept == (first,)


@pytest.mark.parametrize(
    "other",
    [
        finding_on("src/app.py", 20),
        finding_on("src/app.py", 1, title="A different problem"),
        finding_on("lib/app.py", 1),
    ],
    ids=["no-overlap", "other-title", "other-path"],
)
def test_findings_that_differ_in_place_or_title_are_not_duplicates(other: Finding):
    assert len(validate(finding_on("src/app.py", 1), other).kept) == 2


def test_kept_findings_are_ordered_by_severity_then_path_then_line():
    findings = [
        finding_on("src/app.py", 1, severity=Severity.NIT, title="a"),
        finding_on("src/app.py", 20, severity=Severity.BLOCKING, title="b"),
        finding_on("src/app.py", 2, severity=Severity.SUGGESTION, title="c"),
        finding_on("src/app.py", 1, severity=Severity.BLOCKING, title="d"),
        finding_on("lib/app.py", 3, severity=Severity.SUGGESTION, title="e"),
    ]

    assert [f.title for f in validate(*findings).kept] == ["d", "b", "e", "c", "a"]


def test_the_cap_drops_the_least_severe_first():
    nit = finding_on("src/app.py", 1, severity=Severity.NIT, title="nit")
    suggestion = finding_on("src/app.py", 2, title="suggestion")
    blocking = finding_on("src/app.py", 3, severity=Severity.BLOCKING, title="blocking")

    result = validate(nit, suggestion, blocking, limit=2)

    assert result.kept == (blocking, suggestion)
    assert result.dropped == (DroppedFinding(finding=nit, reason=DropReason.OVER_LIMIT),)


def test_the_cap_never_drops_a_blocking_finding_even_above_the_limit():
    blocking = [
        finding_on("src/app.py", line, severity=Severity.BLOCKING, title=f"b{line}")
        for line in (1, 2, 3)
    ]
    suggestion = finding_on("src/app.py", 20, title="suggestion")

    result = validate(*blocking, suggestion, limit=1)

    assert result.kept == tuple(blocking)
    assert reasons(result) == [DropReason.OVER_LIMIT]


def test_a_negative_limit_is_rejected():
    with pytest.raises(ValueError, match="max_findings"):
        validate(limit=-1)
