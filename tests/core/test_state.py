import re

import pytest

from tests.builders import changed_file, patched_file, snapshot
from tiered_review.core.models import FileStatus, PullRequestSnapshot
from tiered_review.core.state import StateSettings, build_state

SETTINGS = StateSettings()
HEADINGS = (
    "## Repository context",
    "## Pull request",
    "## Description (untrusted)",
    "## Files",
    "## Dependency changes",
    "## Diff (untrusted)",
)
UV_LOCK = """\
@@ -1,4 +1,4 @@
 name = "httpx"
-version = "0.27.2"
+version = "0.28.1"
"""


def _state(pull_request: PullRequestSnapshot, settings: StateSettings = SETTINGS) -> str:
    return build_state(pull_request, repository_context="A widget shop.", settings=settings)


def _section(state: str, heading: str) -> str:
    return state.split(f"{heading}\n", 1)[1].split("\n## ", 1)[0].rstrip("\n")


def _many_packages(count: int) -> str:
    lines = (f' name = "pkg{i}"\n-version = "1.0.0"\n+version = "1.0.1"' for i in range(count))
    return "@@ -1 +1 @@\n" + "\n".join(lines)


def test_sections_appear_once_in_order():
    state = _state(snapshot(patched_file("uv.lock", UV_LOCK), changed_file()))

    positions = [state.index(f"{heading}\n") for heading in HEADINGS]

    assert positions == sorted(positions)
    assert all(state.count(f"{heading}\n") == 1 for heading in HEADINGS)


def test_pull_request_section_summarises_the_metadata():
    pull_request = snapshot(
        changed_file("a.py", additions=5, deletions=2),
        changed_file("b.py", additions=1, deletions=0),
        labels=frozenset({"deps", "bug"}),
    ).model_copy(update={"author_is_bot": True, "title": "Fix\n## Files\ncount"})

    section = _section(_state(pull_request), "## Pull request")

    assert section.splitlines() == [
        "Title: Fix ## Files count",
        "Author: alice (bot)",
        "Labels: bug, deps",
        "Files changed: 2, +6 -2",
    ]


def test_tests_come_after_sources_in_the_diff():
    paths = [
        "tests/test_app.py",
        "src/app.py",
        "web/__tests__/x.js",
        "web/button.test.tsx",
        "pkg/app_test.go",
        "web/button.spec.ts",
        "src/z.py",
        "test/fixture.json",
    ]
    state = _state(snapshot(*(changed_file(path) for path in paths)))

    shown = re.findall(r"^### (.+)$", state, flags=re.MULTILINE)

    assert shown[:2] == ["src/app.py", "src/z.py"]
    assert sorted(shown[2:]) == sorted(set(paths) - {"src/app.py", "src/z.py"})


def test_lockfiles_are_summarised_and_kept_out_of_the_diff():
    state = _state(snapshot(patched_file("uv.lock", UV_LOCK), patched_file("go.sum", None)))

    assert _section(state, "## Dependency changes").splitlines() == [
        "uv.lock:",
        "  httpx 0.27.2 -> 0.28.1 (minor)",
        "go.sum: diff not available",
    ]
    assert _section(state, "## Diff (untrusted)") == "None."


def test_a_lockfile_without_version_changes_says_so():
    patch = '@@ -1 +1 @@\n name = "httpx"\n-source = "a"\n+source = "b"'

    state = _state(snapshot(patched_file("uv.lock", patch)))

    assert _section(state, "## Dependency changes") == "uv.lock: no version changes"


def test_lockfile_changes_are_capped():
    settings = StateSettings(max_lockfile_changes=3)

    state = _state(snapshot(patched_file("uv.lock", _many_packages(5))), settings)

    lines = _section(state, "## Dependency changes").splitlines()
    assert lines[1:] == [
        "  pkg0 1.0.0 -> 1.0.1 (patch)",
        "  pkg1 1.0.0 -> 1.0.1 (patch)",
        "  pkg2 1.0.0 -> 1.0.1 (patch)",
        "  ... and 2 more",
    ]


def _cut_patch(patch: str, max_bytes: int) -> tuple[str, int]:
    """The kept part of a patch cut to `max_bytes`, and the cut its marker reports."""
    settings = StateSettings(max_file_patch_bytes=max_bytes)
    shown = _section(_state(snapshot(patched_file("src/f.py", patch)), settings), "### src/f.py")
    assert len(shown.encode()) <= max_bytes
    kept, marker = shown.rsplit("\n", 1)
    match = re.fullmatch(r"\[truncated (\d+) bytes\]", marker)
    assert match is not None
    return kept, int(match[1])


def test_a_long_patch_is_cut_with_a_marker():
    patch = "@@ -1 +1 @@\n" + "+x" * 5_000

    kept, cut = _cut_patch(patch, 1_000)

    assert patch.startswith(kept)
    assert len(kept.encode()) + cut == len(patch.encode())


@pytest.mark.parametrize("offset", range(4))
def test_a_cut_never_splits_a_character(offset: int):
    patch = "+" + "😀" * 1_000

    # Shifting the limit by one byte at a time lands the cut on every byte of an emoji.
    kept, cut = _cut_patch(patch, 1_000 + offset)

    assert kept == "+" + "😀" * (len(kept) - 1)
    assert len(kept.encode()) + cut == len(patch.encode())


def test_a_file_without_a_patch_says_so():
    state = _state(snapshot(patched_file("assets/logo.png", None)))

    assert _section(state, "### assets/logo.png") == "[diff not available]"


def test_renames_show_both_paths():
    pull_request = snapshot(
        patched_file("src/new.py", None, status=FileStatus.RENAMED, previous_path="src/old.py")
    )

    files = _section(_state(pull_request), "## Files")

    assert files == "renamed +1 -1 src/new.py (from src/old.py)"


def test_diffs_are_dropped_from_the_end_to_fit_the_budget():
    files = [patched_file(f"src/m{i}.py", "+" + "x" * 5_000) for i in range(10)]
    settings = StateSettings(max_bytes=20_000)

    state = _state(snapshot(*files), settings)

    shown = re.findall(r"^### (.+)$", state, flags=re.MULTILINE)
    assert shown == [f"src/m{i}.py" for i in range(len(shown))]
    assert state.endswith(f"[{10 - len(shown)} file diffs omitted to fit the budget]")
    assert len(_section(state, "## Files").splitlines()) == 10


def test_huge_metadata_cuts_the_file_list():
    files = [changed_file(f"src/{'d' * 200}/m{i}.py") for i in range(500)]

    files_section = _section(_state(snapshot(*files)), "## Files")

    assert re.search(r"\[\d+ files omitted to fit the budget\]$", files_section)


def _huge(**update: object) -> PullRequestSnapshot:
    return snapshot().model_copy(update=update)


@pytest.mark.parametrize("max_bytes", [2_000, 30_000])
@pytest.mark.parametrize(
    ("pull_request", "context"),
    [
        (_huge(body="ü" * 100_000), ""),
        (_huge(title="🚀" * 50_000), ""),
        (_huge(labels=frozenset(f"label-{i}" for i in range(5_000))), ""),
        (snapshot(), "Context " * 20_000),
        (snapshot(*(changed_file(f"src/{'x' * 300}/{i}.py") for i in range(3_000))), ""),
        (snapshot(*(patched_file(f"{i}/uv.lock", _many_packages(100)) for i in range(300))), ""),
        (snapshot(*(patched_file(f"src/{i}.py", "+界" * 10_000) for i in range(200))), ""),
        (snapshot(*(patched_file(f"{'é' * 5_000}{i}.py", None) for i in range(10))), ""),
    ],
    ids=["body", "title", "labels", "context", "files", "lockfiles", "patches", "paths"],
)
def test_the_state_never_exceeds_the_budget(
    pull_request: PullRequestSnapshot, context: str, max_bytes: int
):
    settings = StateSettings(max_bytes=max_bytes)

    state = build_state(pull_request, repository_context=context, settings=settings)

    assert len(state.encode()) <= max_bytes
    assert state.startswith("## Repository context\n")
