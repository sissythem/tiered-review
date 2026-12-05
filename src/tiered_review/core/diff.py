"""Which head-side lines of a unified diff GitHub accepts review comments on."""

import re

_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_NO_NEWLINE = "\\"
# Some tools strip the single space from a blank context line, so an empty line counts as context.
_HEAD_SIDE = frozenset({"+", " ", ""})
_BASE_ONLY = "-"


def commentable_ranges(patch: str) -> tuple[range, ...]:
    """The head-side (RIGHT) lines of each hunk: added and context lines, one range per hunk.

    Removed lines do not advance the head counter, so each hunk's head lines are contiguous.
    A hunk that only removes lines has no head lines and is left out.
    Raises ValueError on a malformed hunk header or a line outside any hunk.
    """
    hunks: list[range] = []
    start: int | None = None
    line = 0
    for text in patch.splitlines():
        if text.startswith("@@"):
            if start is not None and line > start:
                hunks.append(range(start, line))
            start = line = _head_start(text)
        elif start is None:
            raise ValueError(f"diff line before the first hunk header: {text!r}")
        elif text[:1] in _HEAD_SIDE:
            line += 1
        elif text[:1] not in (_BASE_ONLY, _NO_NEWLINE):
            raise ValueError(f"unexpected diff line: {text!r}")
    if start is not None and line > start:
        hunks.append(range(start, line))
    return tuple(hunks)


def commentable_lines(patch: str) -> frozenset[int]:
    """Every head-side line number GitHub accepts a review comment on."""
    return frozenset(line for hunk in commentable_ranges(patch) for line in hunk)


def _head_start(header: str) -> int:
    match = _HUNK_HEADER.match(header)
    if match is None:
        raise ValueError(f"malformed hunk header: {header!r}")
    return int(match.group(1))
