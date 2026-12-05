"""Deciding which of the reviewer's findings can be posted.

The model proposes findings; this module decides. GitHub rejects a whole review when one
comment points at a line outside the diff, so every finding is checked before posting.
"""

from collections.abc import Iterable, Sequence
from enum import StrEnum

from tiered_review.core.diff import commentable_ranges
from tiered_review.core.models import ChangedFile, FileStatus, Finding, Schema, Severity


class DropReason(StrEnum):
    FILE_NOT_IN_DIFF = "file_not_in_diff"
    FILE_REMOVED = "file_removed"
    NO_PATCH = "no_patch"
    LINES_OUTSIDE_DIFF = "lines_outside_diff"
    DUPLICATE = "duplicate"
    OVER_LIMIT = "over_limit"


class DroppedFinding(Schema):
    finding: Finding
    reason: DropReason


class FindingsValidation(Schema):
    kept: tuple[Finding, ...]
    dropped: tuple[DroppedFinding, ...]


_SEVERITY_RANK = {Severity.BLOCKING: 0, Severity.SUGGESTION: 1, Severity.NIT: 2}


def validate_findings(
    findings: Iterable[Finding], files: Sequence[ChangedFile], *, max_findings: int = 30
) -> FindingsValidation:
    """Keep the findings GitHub can post, most severe first, and say why each other one went."""
    if max_findings < 0:
        raise ValueError(f"max_findings must not be negative, got {max_findings}")
    by_path = {changed.path: changed for changed in files}
    placed: list[Finding] = []
    dropped: list[DroppedFinding] = []
    for finding in findings:
        reason = _placement_problem(finding, by_path.get(finding.path))
        if reason is None:
            placed.append(finding)
        else:
            dropped.append(DroppedFinding(finding=finding, reason=reason))
    unique, duplicates = _dedupe(placed)
    ordered = sorted(unique, key=lambda f: (_SEVERITY_RANK[f.severity], f.path, f.start_line))
    kept, over_limit = _cap(ordered, max_findings)
    dropped += [DroppedFinding(finding=f, reason=DropReason.DUPLICATE) for f in duplicates]
    dropped += [DroppedFinding(finding=f, reason=DropReason.OVER_LIMIT) for f in over_limit]
    return FindingsValidation(kept=tuple(kept), dropped=tuple(dropped))


def _placement_problem(finding: Finding, changed: ChangedFile | None) -> DropReason | None:
    # A finding on a file the pull request did not touch is most likely a hallucination.
    if changed is None:
        return DropReason.FILE_NOT_IN_DIFF
    if changed.status is FileStatus.REMOVED:
        return DropReason.FILE_REMOVED
    if changed.patch is None:
        return DropReason.NO_PATCH
    # GitHub rejects a multi-line comment whose start and end lines sit in different hunks.
    wanted = range(finding.start_line, finding.end_line + 1)
    if any(_contains(hunk, wanted) for hunk in commentable_ranges(changed.patch)):
        return None
    return DropReason.LINES_OUTSIDE_DIFF


def _contains(hunk: range, wanted: range) -> bool:
    return hunk.start <= wanted.start and wanted.stop <= hunk.stop


def _dedupe(findings: Sequence[Finding]) -> tuple[list[Finding], list[Finding]]:
    """Visiting the most severe first means the survivor of a duplicate pair is the more
    severe one; the stable sort keeps the earlier of two equally severe findings."""
    unique: list[Finding] = []
    duplicates: list[Finding] = []
    for finding in sorted(findings, key=lambda f: _SEVERITY_RANK[f.severity]):
        if any(_same_issue(finding, kept) for kept in unique):
            duplicates.append(finding)
        else:
            unique.append(finding)
    return unique, duplicates


def _same_issue(a: Finding, b: Finding) -> bool:
    overlaps = a.start_line <= b.end_line and b.start_line <= a.end_line
    return a.path == b.path and overlaps and a.title.casefold() == b.title.casefold()


def _cap(ordered: Sequence[Finding], max_findings: int) -> tuple[list[Finding], list[Finding]]:
    """Trim the least severe findings first, but never a blocking one.

    Dropping a blocking finding would silently turn a failing review into a passing one, so
    every blocking finding is kept even when they alone exceed the limit.
    """
    blocking = [f for f in ordered if f.severity is Severity.BLOCKING]
    others = [f for f in ordered if f.severity is not Severity.BLOCKING]
    room = max(0, max_findings - len(blocking))
    return blocking + others[:room], others[room:]
