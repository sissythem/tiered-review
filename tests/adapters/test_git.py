from pathlib import Path

import pytest

from tests.adapters.test_secrets import git
from tests.fakes import FakeCommandRunner
from tiered_review.adapters.git import GitHead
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
