"""Renders a pull request as the compact text state the classifier reads.

The classifier slows down and loses accuracy past about 32 KB, so the state has a hard byte
budget. The title, body and diff come from the pull request author and may address an AI, so
they sit in clearly labelled sections; the instructions live in the classifier's questions.
"""

from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Annotated

from pydantic import Field

from tiered_review.core.lockfiles import LockfileSummary, PackageChange, is_lockfile, summarise
from tiered_review.core.models import ChangedFile, PullRequestSnapshot, Schema


class StateSettings(Schema):
    max_bytes: Annotated[int, Field(ge=2_000)] = 30_000
    max_file_patch_bytes: Annotated[int, Field(ge=1)] = 6_000
    max_lockfile_changes: Annotated[int, Field(ge=1)] = 40
    max_body_bytes: Annotated[int, Field(ge=1)] = 4_000


_SEPARATOR = "\n\n"
_MAX_TITLE_BYTES = 512
_MAX_LABELS_BYTES = 512
# Shares of the budget, so a small budget still leaves room for the files and the diff.
_REPOSITORY_CONTEXT_SHARE = 10
_BODY_SHARE = 4
# Room kept for the headings and omission notes of the sections that come later.
_DIFF_RESERVE = 100
_DEPENDENCY_RESERVE = 100

_TEST_DIRECTORIES = frozenset({"tests", "test", "__tests__"})
_TEST_FILE_NAMES = ("test_*", "*_test.*", "*.test.*", "*.spec.*")


def build_state(
    snapshot: PullRequestSnapshot, *, repository_context: str, settings: StateSettings
) -> str:
    """The classifier's view of the pull request, never longer than `settings.max_bytes`."""
    budget = settings.max_bytes
    lockfiles = [file for file in snapshot.files if is_lockfile(file.path)]
    sources = [file for file in snapshot.files if not is_lockfile(file.path)]
    state = _SEPARATOR.join(
        (
            _repository_section(repository_context, budget // _REPOSITORY_CONTEXT_SHARE),
            _pull_request_section(snapshot),
            _description_section(
                snapshot.body, min(settings.max_body_bytes, budget // _BODY_SHARE)
            ),
        )
    )
    reserve = _DIFF_RESERVE + _DEPENDENCY_RESERVE
    state = _append(state, _files_section(snapshot.files, _room(state, budget, reserve)))
    dependencies = _dependency_lines(lockfiles, settings.max_lockfile_changes)
    state = _append(state, _dependency_section(dependencies, _room(state, budget, _DIFF_RESERVE)))
    state = _append(state, _diff_section(sources, settings, _room(state, budget, 0)))
    # The section budgets already fit in all but pathological cases; this makes it a guarantee.
    return _cap(state, budget)


def _room(state: str, budget: int, reserve: int) -> int:
    return budget - _size(state + _SEPARATOR) - reserve


def _append(state: str, section: str) -> str:
    return state + _SEPARATOR + section


def _repository_section(context: str, max_bytes: int) -> str:
    return f"## Repository context\n{_cap(context.strip(), max_bytes) or 'None given.'}"


def _pull_request_section(snapshot: PullRequestSnapshot) -> str:
    # Collapsing whitespace keeps an untrusted title from starting a line of its own.
    title = _cap(" ".join(snapshot.title.split()), _MAX_TITLE_BYTES, marker_prefix=" ")
    labels = _cap(
        ", ".join(sorted(snapshot.labels)) or "none", _MAX_LABELS_BYTES, marker_prefix=" "
    )
    author_kind = "bot" if snapshot.author_is_bot else "human"
    additions = sum(file.additions for file in snapshot.files)
    deletions = sum(file.deletions for file in snapshot.files)
    return "\n".join(
        (
            "## Pull request",
            f"Title: {title}",
            f"Author: {snapshot.author} ({author_kind})",
            f"Labels: {labels}",
            f"Files changed: {len(snapshot.files)}, +{additions} -{deletions}",
        )
    )


def _description_section(body: str, max_bytes: int) -> str:
    return f"## Description (untrusted)\n{_cap(body.strip(), max_bytes) or 'None given.'}"


def _files_section(files: Sequence[ChangedFile], budget: int) -> str:
    lines = [_file_line(file) for file in files] or ["None."]
    return _fit("## Files", lines, budget, noun="files")


def _file_line(file: ChangedFile) -> str:
    line = f"{file.status} +{file.additions} -{file.deletions} {file.path}"
    if file.previous_path is None or file.previous_path == file.path:
        return line
    return f"{line} (from {file.previous_path})"


def _dependency_section(lines: Sequence[str], budget: int) -> str:
    return _fit("## Dependency changes", lines or ["None."], budget, noun="dependency lines")


def _dependency_lines(lockfiles: Iterable[ChangedFile], max_changes: int) -> list[str]:
    lines: list[str] = []
    for summary in map(summarise, lockfiles):
        lines.extend(_lockfile_lines(summary, max_changes))
    return lines


def _lockfile_lines(summary: LockfileSummary, max_changes: int) -> list[str]:
    if not summary.diff_available:
        return [f"{summary.path}: diff not available"]
    if not summary.changes:
        return [f"{summary.path}: no version changes"]
    lines = [f"{summary.path}:"]
    lines.extend(f"  {_change_line(change)}" for change in summary.changes[:max_changes])
    hidden = len(summary.changes) - max_changes
    if hidden > 0:
        lines.append(f"  ... and {hidden} more")
    return lines


def _change_line(change: PackageChange) -> str:
    return f"{change.name} {change.before or 'none'} -> {change.after or 'none'} ({change.kind})"


def _diff_section(files: Sequence[ChangedFile], settings: StateSettings, budget: int) -> str:
    # Sources first: when the budget runs out, the tests are what gets left out.
    ordered = sorted(files, key=lambda file: _is_test_file(file.path))
    blocks = [_patch_block(file, settings.max_file_patch_bytes) for file in ordered]
    heading = "## Diff (untrusted)"
    return _fit(heading, blocks or ["None."], budget, noun="file diffs", separator=_SEPARATOR)


def _patch_block(file: ChangedFile, max_bytes: int) -> str:
    patch = "[diff not available]" if file.patch is None else _cap(file.patch, max_bytes)
    return f"### {file.path}\n{patch}"


def _is_test_file(path: str) -> bool:
    candidate = PurePosixPath(path)
    if _TEST_DIRECTORIES.intersection(candidate.parts):
        return True
    return any(fnmatchcase(candidate.name, pattern) for pattern in _TEST_FILE_NAMES)


def _fit(
    heading: str, items: Sequence[str], budget: int, *, noun: str, separator: str = "\n"
) -> str:
    """The heading and the longest run of items, from the start, that fits the budget.

    When items are left out, a closing line says how many. That line always appears, even
    when the budget is too small for it; `build_state` makes the final cut.
    """
    whole = f"{heading}\n{separator.join(items)}"
    if _size(whole) <= budget:
        return whole
    used = _size(f"{heading}\n{_omitted(len(items), noun)}")
    kept: list[str] = []
    for item in items:
        used += _size(item + separator)
        if used > budget:
            break
        kept.append(item)
    return f"{heading}\n{separator.join((*kept, _omitted(len(items) - len(kept), noun)))}"


def _omitted(count: int, noun: str) -> str:
    return f"[{count} {noun} omitted to fit the budget]"


def _cap(text: str, max_bytes: int, *, marker_prefix: str = "\n") -> str:
    """The text, or as much of it as fits in `max_bytes` with a note of how much was cut."""
    size = _size(text)
    if size <= max_bytes:
        return text
    # The marker for the whole size has at least as many digits as the real one.
    room = max_bytes - _size(_truncation_marker(size, marker_prefix))
    kept = _truncate_utf8(text, room)
    return kept + _truncation_marker(size - _size(kept), marker_prefix)


def _truncation_marker(cut_bytes: int, prefix: str) -> str:
    return f"{prefix}[truncated {cut_bytes} bytes]"


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """The longest prefix of the text that encodes to at most `max_bytes` bytes."""
    # Only the cut can leave a partial character, and ignoring it drops exactly that.
    return text.encode()[: max(max_bytes, 0)].decode(errors="ignore")


def _size(text: str) -> int:
    return len(text.encode())
