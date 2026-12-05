import sys
import time
from pathlib import Path

import pytest

from tiered_review.adapters.process import AsyncioCommandRunner, CompletedRun
from tiered_review.core.errors import Dependency, UpstreamError, UpstreamTimeoutError


async def test_captures_the_exit_code_output_and_environment(tmp_path: Path) -> None:
    script = (
        "import os, sys; print(os.environ['ONLY']); print('oops', file=sys.stderr); sys.exit(3)"
    )

    run = await AsyncioCommandRunner(dependency=Dependency.REVIEWER).run(
        [sys.executable, "-c", script], cwd=tmp_path, env={"ONLY": "this"}, timeout=10
    )

    assert run == CompletedRun(exit_code=3, stdout="this\n", stderr="oops\n")


@pytest.mark.parametrize("dependency", [Dependency.REVIEWER, Dependency.SECRET_SCANNER])
async def test_kills_the_process_when_it_overruns(tmp_path: Path, dependency: Dependency) -> None:
    started = time.monotonic()

    with pytest.raises(UpstreamTimeoutError, match=r"longer than 0\.2s") as caught:
        await AsyncioCommandRunner(dependency=dependency).run(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=tmp_path,
            env={},
            timeout=0.2,
        )

    assert time.monotonic() - started < 5
    assert caught.value.dependency is dependency


@pytest.mark.parametrize("dependency", [Dependency.REVIEWER, Dependency.SECRET_SCANNER])
async def test_a_missing_program_raises(tmp_path: Path, dependency: Dependency) -> None:
    with pytest.raises(UpstreamError, match="could not start") as caught:
        await AsyncioCommandRunner(dependency=dependency).run(
            [str(tmp_path / "no-such-program")], cwd=tmp_path, env={}, timeout=1
        )

    assert caught.value.dependency is dependency


async def test_feeds_stdin_to_the_process(tmp_path: Path) -> None:
    script = "import sys; print(sys.stdin.read().upper(), end='')"

    run = await AsyncioCommandRunner(dependency=Dependency.REVIEWER).run(
        [sys.executable, "-c", script], cwd=tmp_path, env={}, timeout=10, stdin=b"piped"
    )

    assert run.stdout == "PIPED"
