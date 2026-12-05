from pathlib import Path

import pytest

from tests.adapters.test_secrets import git
from tests.fakes import FakeCommandRunner
from tiered_review.adapters.git import EMPTY_PATCH_ID, GitHead, GitHistory
from tiered_review.adapters.process import AsyncioCommandRunner, CompletedRun
from tiered_review.core.errors import Dependency, MalformedResponseError, UpstreamError


@pytest.mark.integration
async def test_reads_the_commit_a_real_checkout_is_at(tmp_path: Path) -> None:
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "first")

    head = await GitHead(AsyncioCommandRunner(dependency=Dependency.REVIEWER))(tmp_path)

    assert head == git(tmp_path, "rev-parse", "HEAD")


@pytest.mark.integration
async def test_a_directory_that_is_not_a_checkout_fails(tmp_path: Path) -> None:
    head_of = GitHead(
        AsyncioCommandRunner(dependency=Dependency.REVIEWER),
        environ={"PATH": "/usr/bin:/bin", "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)},
    )

    with pytest.raises(UpstreamError, match="reviewer: git rev-parse exited with 128"):
        await head_of(tmp_path)


async def test_passes_only_the_path_and_home_to_git() -> None:
    runner = FakeCommandRunner(CompletedRun(exit_code=0, stdout="a" * 40 + "\n", stderr=""))
    environ = {"PATH": "/usr/bin", "HOME": "/home/runner", "GITHUB_TOKEN": "ghs_secret"}

    await GitHead(runner, environ=environ)(Path("/checkout"))

    (run,) = runner.runs
    assert run.argv == ("git", "rev-parse", "--verify", "HEAD")
    assert (run.cwd, run.env) == (Path("/checkout"), {"PATH": "/usr/bin", "HOME": "/home/runner"})


async def test_output_that_is_not_a_sha_is_malformed() -> None:
    runner = FakeCommandRunner(CompletedRun(exit_code=0, stdout="HEAD\n", stderr=""))

    with pytest.raises(MalformedResponseError, match="no commit sha"):
        await GitHead(runner)(Path("/checkout"))


def commit_file(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "--quiet", "-m", f"change {name}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def history() -> GitHistory:
    return GitHistory(AsyncioCommandRunner(dependency=Dependency.REVIEWER))


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main has a base commit; the feature branch adds one file on top of it."""
    git(tmp_path, "init", "--quiet", "--initial-branch=main")
    commit_file(tmp_path, "base.txt", "base\n")
    git(tmp_path, "switch", "--quiet", "-c", "feature")
    commit_file(tmp_path, "feature.txt", "feature\n")
    return tmp_path


@pytest.mark.integration
async def test_a_rebase_that_keeps_the_diff_keeps_the_patch_id(
    repo: Path, history: GitHistory
) -> None:
    before = await history.patch_id(repo, "main", "feature")
    git(repo, "switch", "--quiet", "main")
    commit_file(repo, "unrelated.txt", "elsewhere\n")
    git(repo, "switch", "--quiet", "feature")
    git(repo, "rebase", "--quiet", "main")

    after = await history.patch_id(repo, "main", "feature")

    assert after == before
    assert after != EMPTY_PATCH_ID


@pytest.mark.integration
async def test_a_new_change_changes_the_patch_id(repo: Path, history: GitHistory) -> None:
    before = await history.patch_id(repo, "main", "feature")
    commit_file(repo, "feature.txt", "feature, revised\n")

    assert await history.patch_id(repo, "main", "feature") != before


@pytest.mark.integration
async def test_an_empty_diff_has_the_empty_patch_id(repo: Path, history: GitHistory) -> None:
    assert await history.patch_id(repo, "main", "main") == EMPTY_PATCH_ID


@pytest.mark.integration
@pytest.mark.parametrize(
    ("ancestor", "descendant", "expected"),
    [
        pytest.param("main", "feature", True, id="parent"),
        pytest.param("feature", "feature", True, id="itself"),
        pytest.param("feature", "main", False, id="child"),
        pytest.param("c" * 40, "feature", False, id="not-fetched"),
    ],
)
async def test_ancestry_follows_the_history(
    repo: Path, history: GitHistory, ancestor: str, descendant: str, expected: bool
) -> None:
    assert await history.is_ancestor(repo, ancestor, descendant) is expected


@pytest.mark.integration
async def test_a_rewritten_head_is_no_longer_an_ancestor(repo: Path, history: GitHistory) -> None:
    old_head = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--quiet", "--amend", "-m", "reworded")

    assert await history.is_ancestor(repo, old_head, "feature") is False


@pytest.mark.integration
async def test_an_unknown_descendant_fails(repo: Path, history: GitHistory) -> None:
    with pytest.raises(UpstreamError, match="git merge-base exited with 128"):
        await history.is_ancestor(repo, "main", "no-such-ref")


def failing_history() -> GitHistory:
    return GitHistory(FakeCommandRunner(CompletedRun(exit_code=129, stdout="", stderr="usage")))


async def test_a_failed_diff_fails_the_patch_id() -> None:
    with pytest.raises(UpstreamError, match="git diff exited with 129: usage"):
        await failing_history().patch_id(Path("/checkout"), "base", "head")


async def test_a_failed_lookup_fails_the_ancestry_check() -> None:
    with pytest.raises(UpstreamError, match="git rev-parse exited with 129: usage"):
        await failing_history().is_ancestor(Path("/checkout"), "old", "new")


async def test_the_diff_is_piped_into_patch_id() -> None:
    runner = FakeCommandRunner(CompletedRun(exit_code=0, stdout="diff --git a b\n", stderr=""))

    await GitHistory(runner).patch_id(Path("/checkout"), "base", "head")

    diff, patch_id = runner.runs
    assert diff.argv[-1] == "base...head"
    assert patch_id.argv == ("git", "patch-id", "--stable")
    assert patch_id.stdin == b"diff --git a b\n"
